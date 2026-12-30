"""Two synthetic sites and one DAV, shared by LegadoLab and four local Kindle guests.

Use the normal reader code via --plus-lab, never a real account or a public URL.
As in android_webdav_guest, only Kindle reader actions (position and annotation
edits) use fixture files. The ARM worker parses sites and performs all DAV I/O.
"""
import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

from android_webdav_guest import catalog_with_positions, PROGRESS
from android_sources_replay import (
    Fixture, device, initialize, manifest, phone, reverse, server, source, sources,
)
from android_sources_faults import restart
from android_covers_replay import Edition as CoverEdition, thumbnail
from android_webdav_replay import ANNOTATIONS, LIBRARY
from source_illustrations_replay import document_id
from source_replay import AUTHOR, BOOK, CHAPTERS, KEYWORD, make_sources
from webdav_replay import binding_id


# Place supplementary characters before anchors. UTF-16 and UTF-8 offsets must
# differ, and editions with identical names and authors must not share notes.
HTML = ("海风🌊吹过船舷。\n灯塔的灯依旧亮着，远处传来了汽笛声。",
        "她拆开了🌙下的信。\n船只在黎明前靠岸，桥头只剩一盏路灯。")
JSON = ("第一封信写于𠮷野。\n灯塔外有人敲门，来客递上一本日记。",
        "码头清晨下着雨。\n一只海鸥飞出港湾，向着日出的方向。")
QUOTES = ("灯塔", "船只")
PHONE_NOTE = "手机读到黎明"
KV_NOTE = "海风与船"
PW6_NOTE = "另一版的来信"


class Sites(Fixture):
    routes = dict(Fixture.routes)
    routes.update({f"/html/chapter-{i}": "<article>" + body.replace("\n", "<br>") + "</article>"
                   for i, body in enumerate(HTML, 1)})
    routes.update({f"/json/chapter-{i}": {"body": body} for i, body in enumerate(JSON, 1)})

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith(("/html/", "/json/")):
            if self.headers.get("Authorization") or self.headers.get("Cookie"):
                self.server.leaks.append(path)
            if self.server.site_down:
                self.server.visits.append(path)
                self.send_error(503, "offline")
                return
        super().do_GET()


@dataclass(frozen=True)
class Edition:
    origin: str
    source: str
    texts: tuple

    @property
    def binding(self):
        return dict(source=self.source, bookUrl=self.origin + "/book", tocUrl=self.origin + "/toc")

    @property
    def key(self):
        return binding_id(self.binding)

    @property
    def mobile(self):
        return "cloud://" + self.key

    def url(self, index):
        return self.origin + "/chapter-" + str(index + 1)

    def offset(self, index):
        return self.texts[index].encode().index(QUOTES[index].encode())

    def chapter(self, index):
        return self.url(index), document_id(self.texts[index])

    def check_toc(self, rows):
        assert [(r["name"], r["url"]) for r in rows] == [
            (title, self.url(i)) for i, (title, _) in enumerate(CHAPTERS)
        ], rows

    def check_anchor(self, value, index):
        assert (value["chapter"], value["document"]) == self.chapter(index), value
        assert value["offset"] == self.offset(index), value

    def check_cloud(self, dav, index):
        entry = catalog_with_positions(dav)[self.key]
        assert entry["binding"] == self.binding and entry["name"] == BOOK and entry["author"] == AUTHOR
        position, = entry["positions"].values()
        self.check_anchor(position, index)
        assert json.loads(dav.files[ANNOTATIONS])["books"][self.key]["binding"] == self.binding

    def check_phone(self, reply, index, notes):
        assert reply["name"] == BOOK and not reply["cloud"] and reply["count"] == len(self.texts), reply
        self.check_anchor(reply["position"], index)
        rows = reply["marks"]
        assert len(rows) == 2 * len(notes), rows
        for i, note in notes.items():
            matches = [r for r in rows if r["index"] == i and r["start"] == self.offset(i)]
            assert len(matches) == 2 and sum(r["bookmark"] for r in matches) == 1, rows
            assert any(r["note"] == note and r["quote"] == QUOTES[i] for r in matches), matches

    def bind_guest(self, guest):
        book, = [b for b in guest.require("shelf") if b["bindingId"] == self.key]
        assert all(book.get(k) == v for k, v in self.binding.items()), book
        assert book["name"] == BOOK and book["author"] == AUTHOR
        assert re.fullmatch("[0-9a-f]{32}", book["id"]), book
        guest.progress_file = f"{guest.progress}/{book['id']}.json"
        guest.marks_file = guest.progress_file + ".annotations.json"

    def check_guest(self, guest, index, notes):
        self.bind_guest(guest)
        self.check_anchor(guest.position(), index)
        rows = guest.marks()
        assert len(rows) == 2 * len(notes), rows
        for i, note in notes.items():
            start = self.offset(i)
            matches = [r for r in rows if (r["chapter"], r["document"]) == self.chapter(i)
                       and r["start"] == start]
            assert len(matches) == 2 and sum(r["end"] == start for r in matches) == 1, rows
            assert any(r["note"] == note and r["quote"] == QUOTES[i] and
                       r["end"] == start + len(QUOTES[i].encode()) for r in matches), matches

    def read_guest(self, guest):
        self.bind_guest(guest)
        toc = guest.require("toc", source=self.source, url=self.binding["tocUrl"],
                            book_url=self.binding["bookUrl"])
        self.check_toc(toc)
        for i, expected in enumerate(self.texts):
            body = guest.require("content", source=self.source, url=self.url(i),
                                 toc_url=self.binding["tocUrl"], book_url=self.binding["bookUrl"])["body"]
            assert body == expected, (i, body, expected)

    def edit_guest(self, guest, index, note):
        self.bind_guest(guest)
        raw = self.texts[index].encode()
        start = self.offset(index)
        chapter, doc = self.chapter(index)
        context = raw[start:start + 96].decode(errors="ignore")
        guest.write(guest.progress_file, dict(version=1, source=self.source, toc=self.binding["tocUrl"],
                                              chapter=chapter, document=doc, offset=start,
                                              context=context, px=42))
        data = guest._annotations()
        for bookmark in (True, False):
            quote = context if bookmark else QUOTES[index]
            end = start + len(quote.encode())
            data["items"].append(dict(chapter=chapter, document=doc, start=start,
                                      end=start if bookmark else end, quote=quote,
                                      note="" if bookmark else note, uniqueQuote=True,
                                      before=raw[max(0, start-48):start].decode(errors="ignore"),
                                      after=raw[end:end+48].decode(errors="ignore"),
                                      syncNonce=secrets.token_hex(16)))
        guest.write(guest.marks_file, data)
        guest.sync()

    def read_phone(self, dav, index):
        row = phone(dav, "online", action="read", id=self.mobile, chapter=index)["result"]
        assert (row["url"], row["title"], row["text"]) == (
            self.url(index), CHAPTERS[index][0], self.texts[index]
        ), row


def discover(dav, edition):
    result = phone(dav, "online", action="search", url=edition.origin, keyword=KEYWORD, page=1)["result"]
    item, = result["items"]
    assert item["sourceUrl"] == edition.origin
    info = phone(dav, "online", action="info", hit=item)["result"]
    for row in (item, info):
        assert (row["name"], row["author"], row["bookUrl"]) == (
            BOOK, AUTHOR, edition.binding["bookUrl"]
        ), row
    assert info["tocUrl"] == edition.binding["tocUrl"], info
    rows = phone(dav, "online", action="toc", info=info)["result"]
    edition.check_toc(rows)
    return info, rows


def serial_exchange(dav, guests, first):
    """Insert before both chapters, keeping existing notes on the original URL."""
    extra = "序章🌙海风里的灯塔。"
    url = first.url(2)

    class Updated(Sites):
        routes = dict(Sites.routes)
        routes["/html/toc"] = (
            '<div class="chapter"><a class="title" href="chapter-3">港口序章</a></div>' +
            routes["/html/toc"]
        )
        routes["/html/chapter-3"] = f"<article>{extra}</article>"

    # Key the two annotated chapters by identity, independent of display order.
    class Annotated(Edition):
        def url(self, index):
            return url if index == 0 else first.url(index)

    annotated = Annotated(first.origin, first.source, (extra, HTML[1]))
    dav.RequestHandlerClass = Updated
    count = len(dav.visits)
    refreshed = phone(dav, "online", id=first.mobile, action="refresh")["result"]
    assert refreshed["unread"] == [url] and refreshed["chapter"] == 2, refreshed
    snap = phone(dav, "sync", id=first.mobile)
    first.check_anchor(snap["position"], 1)
    first.check_cloud(dav, 1)
    assert len(snap["marks"]) == 2 and all(m["index"] == 2 for m in snap["marks"]), snap
    assert dav.visits[count:] == ["/html/toc"], dav.visits[count:]
    for guest in guests:
        guest.sync()
        first.check_guest(guest, 1, {1: PHONE_NOTE})
        # The synced binding is shared, each device owns its offline catalogue.
        # Use the same explicit refresh as the Kindle contents panel.
        fields = dict(source=first.source, url=first.binding["tocUrl"], book_url=first.binding["bookUrl"])
        old = guest.require("toc", **fields)
        first.check_toc(old)
        toc = guest.require("toc", **fields, refresh=True, include_updates=True)
        assert [row["url"] for row in toc] == [url, first.url(0), first.url(1)], toc
        assert [row["url"] for row in toc if row.get("newChapter")] == [url], toc
        chapter = guest.require("content", source=first.source, url=url,
                                toc_url=first.binding["tocUrl"], book_url=first.binding["bookUrl"],
                                mark_read=guest is guests[2])
        assert chapter["body"] == extra, chapter
        rows = guest.require("toc", **fields, include_updates=True)
        assert bool(rows[0].get("newChapter")) == (guest is not guests[2]), rows
    print("PASS Android refresh fetched only TOC, four Kindles resolved the insert and kept the existing anchors")

    annotated.edit_guest(guests[2], 0, KV_NOTE)
    annotated.check_cloud(dav, 0)
    phone(dav, "connect", auto=True, sources=True)
    opened = phone(dav, "open", id=first.mobile)
    annotated.check_anchor(opened["position"], 0)
    assert opened["count"] == 3 and len(opened["marks"]) == 4, opened
    for slot, note in ((0, KV_NOTE), (2, PHONE_NOTE)):
        marks = [m for m in opened["marks"] if m["index"] == slot]
        assert len(marks) == 2 and sum(m["bookmark"] for m in marks) == 1
        assert any(m["note"] == note for m in marks), marks
    for guest in guests:
        guest.sync()
        annotated.check_guest(guest, 0, {0: KV_NOTE, 1: PHONE_NOTE})
    assert not dav.leaks and not any("/books/" in p.lower() for _, p, _ in dav.calls)
    print("PASS KV insert position and marks reached Android, PW2, KPW3 and PW6 alongside the original note")


def roundtrip(dav, guests, serial=False):
    pw2, pw3, kv, pw6 = guests
    base = f"http://127.0.0.1:{dav.server_port}"
    html, api = make_sources(base)
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html])
    first = Edition(html["bookSourceUrl"], sources(dav)[html["bookSourceUrl"]]["kindleSourceFile"], HTML)
    info, toc = discover(dav, first)
    assert LIBRARY not in dav.files or not catalog_with_positions(dav)
    added = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
    assert added["id"] == first.mobile, (added, first)
    first.read_phone(dav, 0)
    first.read_phone(dav, 1)
    assert dav.visits == ["/html/" + x for x in ("search", "book", "toc", "chapter-1", "chapter-2")], dav.visits
    phone(dav, "sync", id=first.mobile)
    assert not catalog_with_positions(dav)[first.key]["positions"], "read-ahead advanced position"
    dav.stale_once(PROGRESS)
    dav.stale_once(ANNOTATIONS)
    start = len(dav.calls)
    edited = phone(dav, "edit", id=first.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    for path in (PROGRESS, ANNOTATIONS):
        assert ("PUT", path, 412) in dav.calls[start:], dav.calls[start:]
    first.check_phone(edited, 1, {1: PHONE_NOTE})
    first.check_cloud(dav, 1)
    print("PASS Android HTML search, detail, TOC and two chapters, binding, 412 retry, UTF-8 note and bookmark")

    for guest in guests:
        guest.sync()
        first.read_guest(guest)
        first.check_guest(guest, 1, {1: PHONE_NOTE})
    print("PASS PW2, KPW3, KV and PW6 independently read matching chapters and received the phone's annotations")
    if serial:
        return serial_exchange(dav, guests, first)
    first.edit_guest(kv, 0, KV_NOTE)
    first.check_cloud(dav, 0)
    phone(dav, "connect", auto=True, sources=True)
    notes = {0: KV_NOTE, 1: PHONE_NOTE}
    first.check_phone(phone(dav, "open", id=first.mobile), 0, notes)
    print("PASS KV moved to chapter one and the phone retained both chapters' annotations")

    name, = pw6.require("import", sources=[api])["files"]
    second = Edition(api["bookSourceUrl"], name, JSON)
    match, = pw6.require("search", source=name, key=KEYWORD, page=1)
    details = pw6.require("detail", source=name, url=match["bookUrl"])
    pw6.require("add_book", book=dict(details, source=name))
    second.read_guest(pw6)
    second.edit_guest(pw6, 0, PW6_NOTE)
    second.check_cloud(dav, 0)
    assert set(catalog_with_positions(dav)) == {first.key, second.key}
    assert manifest(dav)["sources"][second.origin]["kindleSourceFile"] == name
    phone(dav, "connect", auto=False, sources=True)
    cloud = phone(dav, "sync", id=second.mobile)
    assert cloud["cloud"] and cloud["name"] == BOOK, cloud
    count = len(dav.visits)
    start = len(dav.calls)
    second.check_phone(phone(dav, "open", id=second.mobile), 0, {0: PW6_NOTE})
    assert all(path not in (LIBRARY, PROGRESS, ANNOTATIONS) for _, path, _ in dav.calls[start:]), dav.calls[start:]
    print("PASS manual exchange made the online position, bookmark and note available without a second DAV fetch")
    second.read_phone(dav, 0)
    second.read_phone(dav, 1)
    assert "/json/toc" in dav.visits[count:]
    discover(dav, second)
    first.check_phone(phone(dav, "snapshot", id=first.mobile), 0, notes)
    print("PASS PW6 JSON book and rule reached Android, open restored progress, same-title books remained separate")

    restart()
    before = len(dav.visits)
    dav.site_down = True
    try:
        for edition in (first, second):
            for chapter in (0, 1):
                edition.read_phone(dav, chapter)
        assert dav.visits[before:] == [], dav.visits[before:]
        first.check_phone(phone(dav, "snapshot", id=first.mobile), 0, notes)
        second.check_phone(phone(dav, "snapshot", id=second.mobile), 0, {0: PW6_NOTE})
    finally:
        dav.site_down = False
    print("PASS four cached chapters survived restart with both sites down, no request or progress change")

    phone(dav, "delete", id=first.mobile, note=KV_NOTE)
    for guest in guests:
        guest.sync()
        first.bind_guest(guest)
        rows = guest.marks()
        assert len(rows) == 3 and sum(not m["note"] for m in rows) == 2
        assert all(m["note"] != KV_NOTE for m in rows)
        second.check_guest(guest, 0, {0: PW6_NOTE})
    assert not any("/books/" in path.lower() for _, path, _ in dav.calls), "online books uploaded as originals"
    assert not dav.leaks, "DAV credentials sent to a book source"
    print("PASS targeted deletion preserved the other edition and bookmarks, no original transfer or DAV auth leakage")

    # Cover keys for online books must use the original binding, not a hash of cloud://...
    custom = CoverEdition(first.mobile, first.key, "", "")
    untouched = CoverEdition(second.mobile, second.key, "", "")
    choice = custom.android(dav, "choose", 93)
    phone(dav, "sync", id=first.mobile)
    assert custom.edit(dav)["value"] == choice["hash"]
    image = thumbnail(dav, choice["hash"])
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        rows = {b["bindingId"]: b for b in guest.require("shelf")}
        assert rows[first.key]["coverFile"] == first.key + ".img"
        assert rows[second.key].get("coverFile") != first.key + ".img"
        assert guest.run(f"cat {guest.root}/state/covers/{first.key}.img") == image
    untouched.verify_android(dav)
    assert not any("/books/" in path.lower() for _, path, _ in dav.calls)
    print("PASS online book cover reached all four Kindles, other source with the same title kept its own cover")


def run(args):
    assert len(set(args.ports)) == 4
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        dav.leaks, dav.visits, dav.site_down = [], [], False
        dav.RequestHandlerClass = Sites
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.soft if i < 3 else args.hard, dav))
                  for i, p in enumerate(args.ports)]
        roundtrip(dav, guests, args.serial)
        print("PASS", len(dav.calls), "loopback DAV operations and", len(dav.visits), "source requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=4, required=True, metavar=("PW2", "KPW3", "KV", "PW6"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--soft", type=Path, required=True)
    parser.add_argument("--hard", type=Path, required=True)
    parser.add_argument("--serial", action="store_true", help="check a refreshed catalogue and KV insert instead")
    run(parser.parse_args())
