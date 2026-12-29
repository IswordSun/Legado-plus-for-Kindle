"""Document parity on four disposable guests with a loopback WebDAV server."""
import argparse
import json
from base64 import b64decode
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path

from android_companion_replay import PACKAGE, adb, reverse
from android_formats_replay import check_kindle, check_phone
from android_groups_replay import initialize
from android_webdav_guest import Kindle, LIBRARY, NOTE, device, server
from android_webdav_replay import PHONE_NOTE, phone
from local_documents_replay import html, docx, rtf
from local_fb2_replay import fb2, zipped_fb2, PNG
from source_illustrations_replay import document_id


class Document(Kindle):
    def __init__(self, guest, fmt, name, raw):
        self.root, self.run = guest.root, guest.run
        self.progress, self.config = guest.progress, guest.config
        self.fmt, self.raw, self.name = fmt, raw, name
        self.url = "local://" + sha256(raw).hexdigest()
        self.spine = (0, 1)
        if fmt in ("fb2", "fbz"):
            self.chapters = ("第一章\n等车\n窗外落雨[1]。\n【图片】", "第二章\n灯仍亮着。")
            self.quotes = ("落雨", "灯仍亮着")
        else:
            start = ("[1]。\n【图片：雨夜】\n雨夜\n远程插图" if fmt == "html" else
                     ("1😀" if fmt == "rtf" else "1") + "\n【图片】")
            end = "\n此前的文字仍在第一章。" if fmt == "html" else ""
            self.chapters = ("第一章 归家\n窗外落雨" + start + "\n东门　｜　西门" + end,
                             "第二章 来信\n她在灯下读信。", "注释与题记。")
            self.quotes = ("落雨", "灯下读信")
        self.offsets = tuple(body.encode().index(q.encode()) for body, q in zip(self.chapters, self.quotes))

    def seed(self):
        suffix = {"fbz": "FB2.ZIP", "html": "HTM"}.get(self.fmt, self.fmt)
        self.run(f"cat > {self.root}/inbox/books/fixture.{suffix}", self.raw)
        assert self.require("import_local_books", inbox=self.root + "/inbox")["added"] == 1
        self.open_sample()
        self.set_position(0)
        self.add_mark(0, bookmark=True)
        self.add_mark(0, note=NOTE)
        self.sync()
        assert self.require("publish_webdav_books", config=self.config)["uploaded"] == 1

    def inspect(self, toc):
        self.toc = toc
        assert toc.get("linearChapterCount", len(toc["chapters"])) == 2, toc
        assert len(toc["chapters"]) == len(self.chapters)
        first = self.require("content", source="local-book", url=toc["chapters"][0]["url"])
        self.footnote, = first["epubNotes"]
        assert "落雨" in b64decode(first["bodyBase64"]).decode()
        assert self.run("cat " + first["images"][0]["file"]) == b64decode(PNG)
        assert self.run(f"cat {self.root}/state/books/{self.url[8:]}/original.{self.fmt}") == self.raw


def run_case(dav, books, origin):
    pw2, pw3, kv = books

    def mobile(op, **kwargs):
        return phone(dav, op, id=pw2.url, **kwargs)

    if origin == "android":
        adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample." + pw2.fmt, data=pw2.raw)
        result = mobile("file", format=pw2.fmt)
        assert result["name"] == pw2.name and not result["temporary"]
        first = mobile("edit", index=0, quote=pw2.quotes[0], note=NOTE)
        pw2.receive()
    else:
        pw2.seed()
        assert mobile("sync")["cloud"]
        first = mobile("open")
        assert first["temporary"] and not mobile("keep")["temporary"]
    marks = [(0, ""), (0, NOTE)]
    check_phone(pw2, first, 0, marks)
    check_kindle(pw2, 0, marks)
    location = LIBRARY.replace("library_v1", "book_file_" + pw2.url[8:])
    name = json.loads(dav.files[location])
    assert name.endswith("." + pw2.fmt) and dav.files["/dav/legado/books/" + name] == pw2.raw

    def nav(rows):
        return [(r["name"], r["chapter"], r["depth"], r.get("fragment", "")) for r in rows]

    # Stop scheduled DAV traffic during the offline-only probes. Automatic
    # shelf sync must remain enabled during original upload and resume.
    phone(dav, "connect", auto=False)
    dav.offline = True
    before = len(dav.calls)
    try:
        for i, expected in enumerate(pw2.chapters):
            reply = mobile("probe", index=i)
            assert nav(reply["navigation"]) == nav(pw2.toc["navigation"])
            page = reply["page"]
            assert page["text"] == expected and page["document"] == document_id(expected), page
            if i == 0:
                note, = page["notes"]
                assert note["text"] == pw2.footnote["text"]
                picture, = page["images"]
                assert adb("exec-out", "run-as", PACKAGE, "cat", picture["file"]) == b64decode(PNG)
        found = mobile("find", query=pw2.quotes[0], pause=False)["result"]
        assert found["total"] == 1 and found["missing"] == 0, found
        hit, = found["hits"]
        assert (hit["chapter"], hit["byte"]) == (0, pw2.offsets[0]), found
        assert len(dav.calls) == before, dav.calls[before:]
    finally:
        dav.offline = False
    phone(dav, "connect", auto=True)
    marks += [(1, ""), (1, PHONE_NOTE)]
    check_phone(pw2, mobile("edit", index=1, quote=pw2.quotes[1], note=PHONE_NOTE), 1, marks)
    pw3.receive()
    kv.receive()
    pw2.sync()
    for book in books:
        check_kindle(book, 1, marks)
    kv.set_position(0)
    kv.sync()
    check_phone(pw2, mobile("open"), 0, marks)
    print("PASS", pw2.fmt, origin, "original, offline chapters and search, images, notes, bookmarks and both positions")


def run(args):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        phone(dav, "connect", auto=True)
        for fmt, name, data in [("fb2", "夜雨 & 灯", fb2()), ("fbz", "夜雨 & 灯", zipped_fb2(fb2())),
                                ("html", "雨中的灯", html()), ("docx", "灯下的信", docx()),
                                ("rtf", "夜雨来信", rtf())]:
            print("Testing", fmt, args.origin)
            run_case(dav, [Document(g, fmt, name, data) for g in guests], args.origin)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--origin", choices=("pw2", "android"), required=True)
    run(parser.parse_args())
