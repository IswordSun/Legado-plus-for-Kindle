"""Export a cold, offline serial on LegadoLab and read the EPUB on all five emulators.

All book, source, and DAV data come from the disposable loopback fixture.
Requires the lab APK and four local SSH forwards, as in android_illustrated_replay.
"""
import argparse
from base64 import b64decode
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from operator import itemgetter
from pathlib import Path
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

from PIL import Image

from android_illustrated_replay import (
    ART, LIGHT_BYTES, NOTES, OFFSETS, TEXT, add, check_dav, configure, read_phone,
)
from android_online_replay import PHONE_NOTE, QUOTES
from android_sources_faults import restart
from android_sources_replay import device, initialize, phone, reverse, server
from android_webdav_replay import PACKAGE, adb
from source_illustrations_replay import document_id
from source_replay import AUTHOR, BOOK, CHAPTERS


HEADINGS = [title for title, _ in CHAPTERS]
IMAGE = "\ufffc"  # Differentiate an inserted picture from the literal 〔插图〕 in chapter 2.


def marked(index, marker):
    raw = TEXT[index].encode()
    for offset in reversed(OFFSETS[index]):
        raw = raw[:offset] + marker.encode() + raw[offset:]
    return raw.decode()


def compact(text):
    # Importers may put inline pictures on separate lines.
    return "".join(text.split())


def check_text(data):
    text = data.decode("utf-8-sig")
    expected = [BOOK, "作者　" + AUTHOR]
    for i, heading in enumerate(HEADINGS):
        expected.extend(("", heading, "", marked(i, "〔插图〕"), "", "脚注", NOTES[i]))
    assert text == "\n".join(expected) + "\n", text


def pixels(data):
    with Image.open(BytesIO(data)) as picture:
        assert picture.size == (360, 96)
        return picture.convert("RGBA").tobytes()


def relative(doc, href):
    return posixpath.normpath(posixpath.join(posixpath.dirname(doc), href))


def check_epub(data):
    pages = []
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.namelist()
        assert archive.testzip() is None and len(entries) == len(set(entries))
        assert entries[0] == "mimetype" and archive.getinfo("mimetype").compress_type == ZIP_STORED
        assert archive.read("mimetype") == b"application/epub+zip"
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        package = container.find(".//{*}rootfile").attrib["full-path"]
        opf = ET.fromstring(archive.read(package))
        assert opf.findtext(".//{*}title") == BOOK and opf.findtext(".//{*}creator") == AUTHOR
        items = opf.findall(".//{*}item")
        paths = {item.attrib["id"]: relative(package, item.attrib["href"]) for item in items}
        spine = [paths[item.attrib["idref"]] for item in opf.findall(".//{*}itemref")
                 if item.get("linear") != "no"]
        resources = {paths[item.attrib["id"]] for item in items if item.get("media-type", "").startswith("image/")}
        assert len(spine) == len(HEADINGS), spine
        assert len(resources) == 2, resources
        for path in entries:
            if path.endswith((".xhtml", ".opf", ".ncx")):
                check_private(archive.read(path))
        placements = []
        for i, path in enumerate(spine):
            html = archive.read(path)
            body = ET.fromstring(html).find("{*}body")
            assert body.findtext(".//{*}h1") == HEADINGS[i]
            ref, = body.findall(".//{*}a[@{http://www.idpf.org/2007/ops}type='noteref']")
            assert ref.text == str(i + 1)
            href = ref.attrib["href"]
            doc, fragment = href.split("#")
            notes = ET.fromstring(archive.read(relative(path, doc)))
            target, = [el for el in notes.iter() if el.get("id") == fragment]
            assert "".join(target.itertext()) == NOTES[i].split(" ", 1)[1]
            images = {}
            for img in body.findall(".//{*}img"):
                src = img.attrib["src"]
                asset = relative(path, src)
                placements.append(asset)
                images[src] = archive.read(asset)
                img.text = IMAGE
            actual = compact("".join(body.itertext()))
            assert actual == compact(HEADINGS[i] + marked(i, IMAGE)), actual
            pages.append((html, images, href))
        panel, light, again, inline, last = placements
        assert panel == again == inline == last and resources == {panel, light}, placements
        assert pixels(archive.read(panel)) == pixels(ART)
        assert pixels(archive.read(light)) == pixels(LIGHT_BYTES)
    return pages


def check_private(data):
    for value in ("127.0.0.1", "X-Requested-With", "base64,", PHONE_NOTE):
        assert value.encode() not in data, value


def android_image(image):
    if "sha256" in image:
        return image["sha256"]
    path = image["file"]
    prefix = rf"/data/(?:user/0|data)/{re.escape(PACKAGE)}/(?:files|cache|app_books)/"
    assert re.fullmatch(prefix + r"[A-Za-z0-9_./-]+", path) and ".." not in path
    return sha256(adb("exec-out", "run-as", PACKAGE, "cat", path)).hexdigest()


def read_android(dav, epub, url, pages):
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample.epub", data=epub)
    entry = phone(dav, "file", id=url, format="epub")
    assert entry["name"] == BOOK and not entry["cloud"] and not entry["temporary"], entry
    for i, (html, assets, _) in enumerate(pages):
        reply = phone(dav, "probe", id=url, index=i)
        assert [(row["name"], row["chapter"]) for row in reply["navigation"][:2]] == list(zip(HEADINGS, range(2)))
        page = reply["page"]
        assert page["document"] == document_id(page["text"])
        raw = page["text"].encode()
        note, = page["notes"]
        # The C projection decorates the one-byte marker for the reading UI.
        assert raw[note["start"]:note["end"]].decode() == str(i + 1), note
        assert note["label"] == f"[{i+1}]", note
        assert note["text"] == str(i + 1) + " " + NOTES[i].split(" ", 1)[1], note
        expected = [sha256(assets[p.attrib["src"]]).hexdigest() for p in ET.fromstring(html).findall(".//{*}img")]
        assert [android_image(p) for p in page["images"]] == expected, page
        for image in reversed(page["images"]):
            raw = raw[:image["start"]] + IMAGE.encode() + raw[image["end"]:]
        assert compact(raw.decode()) == compact(HEADINGS[i] + marked(i, IMAGE)), raw.decode()
    print("PASS Android imported and parsed the exported EPUB", flush=True)


def read_kindle(guest, epub, url, pages):
    guest.run(f"cat > {guest.root}/inbox/books/offline.epub", epub)
    assert guest.require("import_local_books", inbox=guest.root + "/inbox")["added"] == 1
    book, = guest.require("shelf")
    assert book["bookUrl"] == url and book["source"] == "local-book", book
    toc = guest.require("toc", source=book["source"], url=book["tocUrl"])
    folder = f"{guest.root}/state/books/{sha256(epub).hexdigest()}/images/"
    for i, (html, assets, href) in enumerate(pages):
        chapter = toc["chapters"][i]
        assert chapter["url"] == f"{url}/{i}", chapter
        page = guest.require("content", source=book["source"], url=chapter["url"])
        assert b64decode(page["bodyBase64"]) == html
        assert sorted(p["target"] for p in page["images"]) == sorted(assets), page["images"]
        for pic in page["images"]:
            assert re.fullmatch(re.escape(folder) + r"[0-9a-f]{32}\.png", pic["file"]), pic
            assert guest.run("cat " + pic["file"]) == assets[pic["target"]]
        note, = page["epubNotes"]
        assert note["target"] == href and note["label"] == str(i + 1), note
        assert note["text"] == str(i + 1) + " " + NOTES[i].split(" ", 1)[1], note


def roundtrip(dav, guests, rule):
    dav.damaged = False
    book = add(dav, rule, TEXT)
    for i, offsets in enumerate(OFFSETS):
        read_phone(dav, book, i, (True,) * len(offsets))
    phone(dav, "sync", id=book.mobile)
    notes = {1: PHONE_NOTE}
    edited = phone(dav, "edit", id=book.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    book.check_phone(edited, 1, notes)
    check_dav(dav, book, 1, notes)
    dav.site_down = True
    visits = list(dav.visits)
    restart()
    calls, files = len(dav.calls), dict(dav.files)
    epub = None
    for fmt in ("txt", "epub", "epub"):
        reply = phone(dav, "online", action="export", id=book.mobile, format=fmt)
        result = reply["result"]
        data = b64decode(result.pop("data"), validate=True)
        assert result["name"] == f"{BOOK}.{fmt}" and result["length"] == len(data), result
        assert result["exported"] == result["total"] == len(TEXT), result
        assert result["missing"] == result["unknown"] == 0, result
        if fmt == "txt":
            check_private(data)
            check_text(data)
        elif epub is not None:
            assert data == epub, "re-export changed the book ID"
        else:
            assert result["images"] == 5, result
            epub, pages = data, check_epub(data)
        current = phone(dav, "snapshot", id=book.mobile)
        book.check_phone(current, 1, notes)
        assert current["position"] == edited["position"], current["position"]
        by_type = itemgetter("bookmark")
        assert sorted(current["marks"], key=by_type) == sorted(edited["marks"], key=by_type)
        assert len(dav.calls) == calls and dav.files == files, dav.calls[calls:]
        print("PASS offline", fmt, result, flush=True)
    for i, offsets in enumerate(OFFSETS):
        read_phone(dav, book, i, (True,) * len(offsets), repair=False)
    assert dav.visits == visits, dav.visits[len(visits):]
    url = "local://" + sha256(epub).hexdigest()
    read_android(dav, epub, url, pages)
    for model, guest in zip(("PW2", "KPW3", "KV", "PW6"), guests):
        read_kindle(guest, epub, url, pages)
        print("PASS", model, "read back both chapters, images and notes", flush=True)
    book.check_phone(phone(dav, "snapshot", id=book.mobile), 1, notes)
    check_dav(dav, book, 1, notes)
    assert dav.visits == visits and not dav.leaks, dav.visits[len(visits):]
    print("PASS source remained offline and reading position, bookmark and private note survived")


def run(args):
    assert len(set(args.ports)) == 4
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        rule = configure(dav, f"http://127.0.0.1:{dav.server_port}", args.numbered)
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.soft if i < 3 else args.hard, dav))
                  for i, p in enumerate(args.ports)]
        roundtrip(dav, guests, rule)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--numbered", action="store_true", help="use chapter-2_2 for the last continuation")
    parser.add_argument("--ports", type=int, nargs=4, required=True, metavar=("PW2", "KPW3", "KV", "PW6"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--soft", type=Path, required=True)
    parser.add_argument("--hard", type=Path, required=True)
    run(parser.parse_args())
