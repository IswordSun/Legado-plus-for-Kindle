"""Switch online editions on LegadoLab with four local Kindle workers.

Only the disposable loopback source and WebDAV fixtures are used. Every shelf
should show one active edition while DAV keeps independent bindings.
"""
import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from android_webdav_guest import BASE, catalog_with_positions, PROGRESS
from android_groups_replay import organize
from android_online_replay import Edition, discover
from android_sources_faults import restart
from android_sources_replay import device, initialize, phone, reverse, server, source, sources
from android_webdav_guest import Dav
from android_webdav_replay import ANNOTATIONS, LIBRARY
from source_replay import AUTHOR, BOOK, KEYWORD
from source_switch_replay import CHAPTER_BODY, SwitchHandler, source_spec


FIRST_NOTE = "第一版来信里的灯塔"
SECOND_NOTE = "备用版海风里的船声"
GROUP = "海边来信"
EDITIONS = BASE + "Sync/editions.json"
MODELS = ("PW2", "KPW3", "KV", "PW6")
LABELS = ("first", "second", "third", "wrong")
QUOTES = {1: "灯塔", 4: "灯塔", 2: "远处", 5: "远处", 6: "灯塔"}


class SwitchSite(Dav):
    def do_GET(self):
        request = urlsplit(self.path)
        path = request.path
        if path.split("/")[1] not in (*LABELS, "shared"):
            return super().do_GET()
        dav = self.server
        dav.visits.append(path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            dav.leaks.append(path)
            return self.reply(403)
        if dav.site_down or path == dav.blocked:
            return self.reply(503)
        if path.endswith("/search") and parse_qs(request.query).get("key") not in ([KEYWORD], [BOOK]):
            return self.reply(400)
        if path not in dav.routes:
            return self.reply(404)
        doc = "<!doctype html><html><body>" + dav.routes[path] + "</body></html>"
        self.reply(200, doc.encode(), **{"Content-Type": "text/html; charset=utf-8"})


def configure(dav, *, ambiguous=False):
    dav.RequestHandlerClass = SwitchSite
    dav.visits, dav.leaks, dav.blocked, dav.site_down = [], [], "", False
    dav.routes = dict(SwitchHandler.routes)
    dav.catalogs = dict(SwitchHandler.catalogs)
    if ambiguous:
        # Both occurrences of 海风 have identical neighbours. Choosing the
        # one with the same ordinal would silently jump to a different story.
        titles = dav.catalogs["third"] = dav.catalogs["first"] * 2
        html = "".join(f'<div class="chapter"><a class="title" href="/third/chapter-{n}">{title}</a></div>'
                       for n, title in enumerate(titles, 1))
        toc = dav.routes["/shared/toc"].split('<section class="third">')[0]
        dav.routes["/shared/toc"] = toc + '<section class="third">' + html + "</section>"
        for n in range(1, len(titles) + 1):
            dav.routes[f"/third/chapter-{n}"] = f"<article>副本{n}。{CHAPTER_BODY}</article>"
    for label in LABELS:
        author = "另一位作者" if label == "wrong" else AUTHOR
        dav.routes[f"/{label}/search"] = (
            f'<div class="result"><a class="name" href="/{label}/book">{BOOK}</a>'
            f'<span class="author">{author}</span></div>')
    dav.routes["/wrong/book"] = dav.routes["/first/book"].replace(AUTHOR, "另一位作者")


@dataclass(frozen=True)
class SwitchBook(Edition):
    titles: list

    @property
    def binding(self):
        # All sites intentionally share one catalogue URL but select different rows.
        return dict(super().binding, tocUrl=self.origin.rsplit("/", 1)[0] + "/shared/toc")

    def offset(self, index):
        return self.texts[index].encode().index(QUOTES[index].encode())

    def bind_guest(self, guest):
        # A switch keeps the shelf ID. Only the original binding uses the short
        # bookmark path, even when a different edition is currently visible.
        row, = guest.require("shelf")
        assert row["name"] == BOOK and row["author"] == AUTHOR, row
        if row["bindingId"] == self.key:
            assert all(row.get(k) == v for k, v in self.binding.items()), row
        else:
            assert self.binding in row["previousBindings"], row
        root = row["id"]
        assert re.fullmatch("[0-9a-f]{32}", root)
        stem = root if root == self.key else f"{root}.{self.key}"
        guest.progress_file = f"{guest.progress}/{stem}.json"
        guest.marks_file = guest.progress_file + ".annotations.json"

    def check_toc(self, rows):
        assert [(row["name"], row["url"]) for row in rows] == [
            (title, self.url(i)) for i, title in enumerate(self.titles)
        ], rows

    def read_phone(self, dav, index):
        row = phone(dav, "online", action="read", id=self.mobile, chapter=index)["result"]
        assert (row["url"], row["title"], row["text"]) == (
            self.url(index), self.titles[index], self.texts[index]
        ), row


def seed(dav):
    base = f"http://127.0.0.1:{dav.server_port}"
    phone(dav, "connect", auto=False, groups=True, sources=True)
    source(dav, "import", rules=[source_spec(base, label) for label in LABELS])
    imported = sources(dav)
    editions = []
    for label in LABELS:
        origin = f"{base}/{label}"
        titles = dav.catalogs.get(label, [])
        texts = tuple(dav.routes[f"/{label}/chapter-{i}"].removeprefix("<article>").removesuffix("</article>")
                      for i in range(1, len(titles) + 1))
        editions.append(SwitchBook(origin, imported[origin]["kindleSourceFile"], texts, titles))
    first = editions[0]
    info, toc = discover(dav, first)
    added = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
    assert added["id"] == first.mobile
    first.read_phone(dav, 1)
    first.read_phone(dav, 2)  # The offline return must use A3, not A2's stale bookmark.
    edit(dav, first, 1, FIRST_NOTE)
    group = organize(dav, "create", books=[first.mobile], name=GROUP)["movedTo"]
    organize(dav, "set_pinned", books=[first.mobile], enabled=True)
    return (*editions, group)


def edit(dav, edition, index, note=None):
    fields = {"note": note} if note else {}
    return phone(dav, "edit", id=edition.mobile, index=index, quote=QUOTES[index], **fields)


def switch(dav, active, target, **opts):
    row = phone(dav, "online", action="switch", id=active.mobile, url=target.origin, **opts)
    return row.get("result", {})


def shelf(dav, active, group):
    row = phone(dav, "folders")
    online = [key for key in row["visible"] if key.startswith("cloud://")]
    assert not row["groupError"] and online == [active.mobile], row
    folder, = row["groups"]
    assert folder["id"] == group and folder["name"] == GROUP and folder["members"] == [active.mobile], row
    assert row["pinned"] == [active.mobile], row


def plan(dav, active, current, target, expected, **opts):
    row = switch(dav, active, target, preview=True, **opts)
    assert row["matches"] == 1 and row["matched"] == expected, row
    assert active.titles[current] in row["current"] and row["titles"] == target.titles, row
    assert "id" not in row, row


def phone_state(dav, edition, index, notes):
    row = phone(dav, "snapshot", id=edition.mobile)
    edition.check_anchor(row["position"], index)
    assert not row["conflicts"] and len(row["marks"]) == 2 * len(notes), row
    for n, message in notes.items():
        pair = [m for m in row["marks"] if m["index"] == n and m["start"] == edition.offset(n)]
        assert len(pair) == 2 and sum(m["bookmark"] for m in pair) == 1, row
        assert any(m["note"] == message and m["quote"] == QUOTES[n] for m in pair), row


def cloud_state(dav, first, index, second):
    first.check_cloud(dav, index)
    second.check_cloud(dav, 5)
    for path in (LIBRARY, PROGRESS, ANNOTATIONS):
        assert set(json.loads(dav.files[path])["books"]) == {first.key, second.key}, path


def editions(dav, root, active, revision, *members):
    expected = {root.key: dict(revision=revision, selected=active.key, members=sorted(b.key for b in members))}
    actual = json.loads(dav.files[EDITIONS])
    assert actual == expected, (expected, actual)


def kindle_shelf(guest, group, root, active, *members):
    view = guest.require("shelf_view")
    folder, = view["groups"]
    assert folder["id"] == group and folder["name"] == GROUP, view
    book, = view["books"]
    assert book["id"] == root.key and book["bindingId"] == active.key, book
    assert all(book.get(k) == v for k, v in active.binding.items()), book
    assert book["groupMask"] == 1 and book["pinned"], book
    previous = book.get("previousBindings", [])
    assert len(previous) == len(members) - 1, book
    assert all(b.binding in previous for b in members if b.key != active.key), book
    return book


def kindle_state(guest, edition, index, mark, message):
    edition.bind_guest(guest)
    position = guest.position()
    assert position["source"] == edition.source and position["toc"] == edition.binding["tocUrl"], position
    edition.check_anchor(position, index)
    rows = guest.marks()
    assert len(rows) == 2, rows
    for m in rows:
        assert (m["chapter"], m["document"]) == edition.chapter(mark), m
        assert m["start"] == edition.offset(mark), m
    bookmark, line = sorted(rows, key=lambda r: r["end"])
    assert bookmark["start"] == bookmark["end"] and not bookmark["note"], bookmark
    assert line["quote"] == QUOTES[mark] and line["note"] == message, line
    assert line["end"] == line["start"] + len(QUOTES[mark].encode()), line


def roundtrip(dav, guests):
    first, second, third, wrong, group = seed(dav)
    original = {1: FIRST_NOTE}
    alternate = {5: SECOND_NOTE}
    shelf(dav, first, group)
    phone_state(dav, first, 1, original)
    first.check_cloud(dav, 1)
    before = dict(dav.files)
    assert switch(dav, first, wrong, preview=True)["matches"] == 0
    plan(dav, first, 1, second, 4)
    assert "/second/chapter-5" not in dav.visits
    dav.blocked = "/second/chapter-5"
    switch(dav, first, second, expect=False)
    assert dav.blocked in dav.visits and dav.files == before, dav.visits
    dav.blocked = ""
    shelf(dav, first, group)
    phone_state(dav, first, 1, original)
    print("PASS wrong author excluded, duplicate title matched by neighbours, failed fetch kept A", flush=True)

    switch(dav, first, second, race=True, expect=False)
    newer = phone(dav, "snapshot", id=first.mobile)
    assert newer["position"]["chapter"] == first.url(2) and newer["position"]["offset"] == 0, newer
    shelf(dav, first, group)
    edit(dav, first, 1)
    phone_state(dav, first, 1, original)
    assert set(catalog_with_positions(dav)) == {first.key}
    print("PASS newer reading position won the race, no orphan binding was published", flush=True)

    assert switch(dav, first, second)["id"] == second.mobile
    phone_state(dav, second, 4, {})
    assert second.offset(4) == first.offset(1) + len("备用源补录了章首。".encode())
    shelf(dav, second, group)
    phone(dav, "sync", id=second.mobile)
    shelf(dav, second, group)
    entry = catalog_with_positions(dav)[second.key]
    position, = entry["positions"].values()
    second.check_anchor(position, 4)
    first.check_cloud(dav, 1)
    second.read_phone(dav, 5)
    edit(dav, second, 5, SECOND_NOTE)
    phone_state(dav, second, 5, alternate)
    cloud_state(dav, first, 1, second)
    editions(dav, first, second, 1, first, second)
    print("PASS A2 → B5 relocated past the inserted prefix, B6 annotated independently", flush=True)

    for guest in guests:
        guest.sync()
        kindle_shelf(guest, group, first, second, first, second)
        kindle_state(guest, first, 1, 1, FIRST_NOTE)
        kindle_state(guest, second, 5, 5, SECOND_NOTE)
        for edition, chapters in ((first, (1, 2)), (second, (4, 5))):
            toc = guest.require("toc", source=edition.source, url=edition.binding["tocUrl"],
                                book_url=edition.binding["bookUrl"])
            edition.check_toc(toc)
            for index in chapters:
                content = guest.require("content", source=edition.source, url=edition.url(index),
                                        toc_url=edition.binding["tocUrl"], book_url=edition.binding["bookUrl"])
                assert content["body"] == edition.texts[index], content["body"]
    print("PASS four Kindle workers resolved the shared TOC and read both editions' anchored chapters", flush=True)

    dav.site_down = True
    visits = list(dav.visits)
    restart()
    shelf(dav, second, group)
    plan(dav, second, 5, first, 2, cached=True)
    assert switch(dav, second, first, cached=True)["id"] == first.mobile
    first.read_phone(dav, 2)
    phone_state(dav, first, 2, original)
    shelf(dav, first, group)
    assert dav.visits == visits, dav.visits[len(visits):]
    phone(dav, "sync", id=first.mobile)
    restart()
    shelf(dav, first, group)
    phone_state(dav, first, 2, original)
    cloud_state(dav, first, 2, second)
    editions(dav, first, first, 2, first, second)
    assert dav.visits == visits, dav.visits[len(visits):]
    print("PASS B6 → A3 after restart, no source requests, one pinned book and original A2 notes", flush=True)

    for model, guest in zip(MODELS, guests):
        guest.sync()
        kindle_state(guest, first, 2, 1, FIRST_NOTE)
        kindle_state(guest, second, 5, 5, SECOND_NOTE)
        kindle_shelf(guest, group, first, first, first, second)
        print("PASS", model, "received A3 without displacing the B6 position or either annotation pair", flush=True)
    dav.site_down = False

    plan(dav, first, 2, third, -1)
    switch(dav, first, third, expect=False)
    shelf(dav, first, group)
    phone_state(dav, first, 2, original)
    assert switch(dav, first, third, manual=6)["id"] == third.mobile
    chosen = phone(dav, "snapshot", id=third.mobile)
    assert chosen["position"]["chapter"] == third.url(6) and chosen["position"]["offset"] == 0, chosen
    assert not chosen["marks"]
    shelf(dav, third, group)
    print("PASS tied matches required manual choice")

    # A real ARM worker publishes a position for an inactive edition.
    # Its last chapter has never been cached on the Android emulator.
    phone(dav, "sync")
    editions(dav, first, third, 3, first, second, third)
    kv = guests[2]
    second.bind_guest(kv)
    chapter, document = second.chapter(6)
    offset = second.offset(6)
    kv.write(kv.progress_file, dict(version=1, source=second.source, toc=second.binding["tocUrl"],
                                     chapter=chapter, document=document, offset=offset, px=42,
                                     context=second.texts[6].encode()[offset:].decode()))
    kv.sync()
    kindle_shelf(kv, group, first, third, first, second, third)
    second.check_cloud(dav, 6)
    phone(dav, "sync")
    review = switch(dav, third, second, cached=True, preview=True)
    assert review["cloud"] and review["matched"] == 6, review
    shelf(dav, third, group)
    visits = len(dav.visits)
    assert switch(dav, third, second, cached=True)["id"] == second.mobile
    assert dav.visits[visits:] == ["/second/chapter-7"], dav.visits[visits:]
    phone_state(dav, second, 6, alternate)
    phone(dav, "sync")
    second.check_cloud(dav, 6)
    shelf(dav, second, group)
    for guest in guests:
        guest.sync()
        kindle_shelf(guest, group, first, second, first, second, third)
        kindle_state(guest, first, 2, 1, FIRST_NOTE)
        kindle_state(guest, second, 6, 5, SECOND_NOTE)
    editions(dav, first, second, 4, first, second, third)
    assert not dav.leaks and not any("/books/" in path.lower() for _, path, _ in dav.calls)
    print("PASS KV → inactive B7 required confirmation and a single chapter fetch, no credential leak or book upload")


def run(args, replay=roundtrip):
    assert len(set(args.ports)) == 4
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        configure(dav, ambiguous=True)
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.soft if i < 3 else args.hard, dav))
                  for i, p in enumerate(args.ports)]
        replay(dav, guests)


def main(description, replay):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--ports", type=int, nargs=4, required=True, metavar=("PW2", "KPW3", "KV", "PW6"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--soft", type=Path, required=True)
    parser.add_argument("--hard", type=Path, required=True)
    run(parser.parse_args(), replay)


if __name__ == "__main__":
    main(__doc__, roundtrip)
