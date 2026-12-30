"""Batch-switch seven books in LegadoLab and verify four loopback Kindle workers.

Use the --ports, --key, --soft and --hard options of android_switch_replay.py.
The same seed_batch fixture can populate a smaller shelf for UI tests.
"""
from dataclasses import dataclass
import json
from urllib.parse import parse_qs, urlsplit

from android_webdav_guest import catalog_with_positions
from android_switch_replay import (
    ANNOTATIONS, AUTHOR, EDITIONS, FIRST_NOTE, GROUP, MODELS, SECOND_NOTE,
    SwitchBook, SwitchSite, configure, edit, kindle_state, main, organize, phone,
    phone_state, restart, source, source_spec, sources, switch,
)
from source_replay import KEYWORD
from source_switch_replay import CHAPTER_BODY, SwitchHandler


TITLES = {
    "failed": "迷雾航线",
    "read": "海岛来信",
    "fresh": "初夏潮汐",
    "same": "海边小站",
    "none": "白帆归处",
    "many": "北岸旧事",
    "ambiguous": "重逢的海风",
}
SWITCHED = {"read", "fresh"}
PREFIX = "备用源补录了章首。"


@dataclass(frozen=True)
class BatchBook(SwitchBook):
    label: str

    @property
    def name(self):
        return TITLES[self.label]

    @property
    def binding(self):
        base = f"{self.origin}/{self.label}"
        return dict(source=self.source, bookUrl=base + "/book", tocUrl=base + "/toc")

    def url(self, index):
        return f"{self.origin}/{self.label}/chapter-{index+1}"

    def bind_guest(self, guest):
        row, = [r for r in guest.require("shelf") if r["name"] == self.name]
        root = row["id"]
        stem = root if root == self.key else f"{root}.{self.key}"
        guest.progress_file = f"{guest.progress}/{stem}.json"
        guest.marks_file = guest.progress_file + ".annotations.json"


class BatchSite(SwitchSite):
    def do_GET(self):
        request = urlsplit(self.path)
        if request.path not in ("/first/search", "/second/search"):
            return super().do_GET()
        site = self.server
        site.visits.append(request.path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            site.leaks.append(request.path)
            return self.reply(403)
        if site.site_down:
            return self.reply(503)
        source_name = request.path.split("/")[1]
        key = parse_qs(request.query).get("key", [""])[0]
        site.queries.append((source_name, key))
        hits = []
        for label, title in TITLES.items():
            if key not in (title, KEYWORD):
                continue
            target = source_name == "second" and key != KEYWORD
            author = "另一位作者" if target and label == "none" else AUTHOR
            for suffix in (("book", "other") if target and label == "many" else ("book",)):
                hits.append(f'<div class="result"><a class="name" href="/{source_name}/{label}/{suffix}">'
                            f'{title}</a><span class="author">{author}</span></div>')
        self.reply(200, ("<html><body>" + "".join(hits) + "</body></html>").encode(),
                   **{"Content-Type": "text/html; charset=utf-8"})


def make_book(dav, imported, label, site):
    directory = f"/{site}/{label}"
    origin = f"http://127.0.0.1:{dav.server_port}/{site}"
    titles = SwitchHandler.catalogs[site]
    if site == "second" and label == "ambiguous":
        titles = SwitchHandler.catalogs["first"] * 2
    # Distinct bodies expose crossed caches, including the UTF-16/UTF-8 boundary.
    texts = tuple((PREFIX if site == "second" and i == 4 else "") +
                  f"{TITLES[label]}🌊{title}。" + CHAPTER_BODY for i, title in enumerate(titles))
    book = BatchBook(origin, imported[origin]["kindleSourceFile"], texts, titles, label)
    dav.routes[directory + "/book"] = (
        f'<h1>{book.name}</h1><span class="author">{AUTHOR}</span>'
        f'<a class="toc" href="{directory}/toc">目录</a>')
    chapters = []
    for i, title in enumerate(titles):
        path = urlsplit(book.url(i)).path
        chapters.append(f'<div class="chapter"><a class="title" href="{path}">{title}</a></div>')
        dav.routes[path] = f"<article>{texts[i]}</article>"
    dav.routes[directory + "/toc"] = f'<section class="{site}">' + "".join(chapters) + "</section>"
    return book


def seed_batch(dav, labels=tuple(TITLES), *, grouped=True):
    """Return {label: (original, target)}, group ID. Both sources are on loopback."""
    configure(dav)
    dav.RequestHandlerClass = BatchSite
    dav.queries = []
    dav.blocked = "/second/failed/chapter-5"
    base = f"http://127.0.0.1:{dav.server_port}"
    phone(dav, "connect", auto=False, groups=True, sources=True)
    source(dav, "import", rules=[source_spec(base, site) for site in ("first", "second")])
    rules = sources(dav)
    cases, results = {}, {}
    for label in labels:
        target = make_book(dav, rules, label, "second")
        old = target if label == "same" else make_book(dav, rules, label, "first")
        cases[label] = old, target
        if old.origin not in results:
            hits = phone(dav, "online", action="search", url=old.origin, keyword=KEYWORD)["result"]["items"]
            results[old.origin] = {hit["name"]: hit for hit in hits}
        hit = results[old.origin][old.name]
        info = phone(dav, "online", action="info", hit=hit)["result"]
        assert all(info[k] == v for k, v in old.binding.items()), info
        toc = phone(dav, "online", action="toc", info=info)["result"]
        old.check_toc(toc)
        added = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
        assert added["id"] == old.mobile, added
    for label in ("failed", "ambiguous", "read"):
        if label in cases:
            edit(dav, cases[label][0], 1, FIRST_NOTE if label == "read" else None)
    group = None
    if grouped:
        ids = [old.mobile for old, _ in cases.values()]
        group = organize(dav, "create", books=ids, name=GROUP)["movedTo"]
        organize(dav, "set_group_pinned", group=group, enabled=True)
        if "read" in cases:
            organize(dav, "set_pinned", books=[cases["read"][0].mobile], enabled=True)
    else:
        phone(dav, "sync")
    dav.queries.clear()
    dav.visits.clear()
    return cases, group


def batch(dav, cases, labels, expected, **options):
    ids = [cases[label][0].mobile for label in labels]
    site = cases[labels[0]][1].origin
    rows = phone(dav, "online", action="batch", ids=ids, url=site, **options)["result"]
    assert [row["id"] for row in rows] == ids, rows
    assert [row["status"] for row in rows] == expected, rows
    assert all(row["message"].strip() for row in rows), rows


def active_books(cases, changed):
    return {label: pair[int(label in changed)] for label, pair in cases.items()}


def check_phone(dav, cases, group, changed):
    active = active_books(cases, changed)
    row = phone(dav, "folders")
    ids = {book.mobile for book in active.values()}
    assert sorted(key for key in row["visible"] if key.startswith("cloud://")) == sorted(ids), row
    folder, = row["groups"]
    assert not row["groupError"] and folder["id"] == group and folder["name"] == GROUP, row
    assert folder["pinned"] and set(folder["members"]) == ids, row
    assert row["pinned"] == [active["read"].mobile], row
    for label in ("failed", "ambiguous"):
        phone_state(dav, active[label], 1, {})
    if "read" in changed:
        phone_state(dav, active["read"], 4, {4: SECOND_NOTE})
    else:
        phone_state(dav, active["read"], 1, {1: FIRST_NOTE})


def check_cloud(dav, cases, original, returned=False):
    records = catalog_with_positions(dav)
    assert set(records) == set(original) | {cases[k][1].key for k in SWITCHED}, records.keys()
    expected = {}
    for label, (a, b) in cases.items():
        assert records[a.key]["positions"] == original[a.key]["positions"], label
        if label not in SWITCHED:
            continue
        back = returned and label == "read"
        expected[a.key] = dict(revision=2 if back else 1, selected=a.key if back else b.key,
                               members=sorted((a.key, b.key)))
        assert records[b.key]["binding"] == b.binding, records[b.key]
        if label == "fresh":
            assert not records[a.key]["positions"] and not records[b.key]["positions"]
        else:
            for edition, index in ((a, 1), (b, 4)):
                pos, = records[edition.key]["positions"].values()
                edition.check_anchor(pos, index)
    families = json.loads(dav.files[EDITIONS])
    assert families == expected, families


def check_kindle(guest, cases, group, changed):
    guest.sync()
    view = guest.require("shelf_view")
    folder, = view["groups"]
    assert folder["id"] == group and folder["name"] == GROUP and folder["pinned"], folder
    rows = {row["id"]: row for row in view["books"]}
    assert len(rows) == len(view["books"]) == len(cases), view
    for label, active in active_books(cases, changed).items():
        a, b = cases[label]
        row = rows[a.key]
        assert row["name"] == active.name and row["author"] == AUTHOR and row["bindingId"] == active.key, row
        assert all(row.get(k) == v for k, v in active.binding.items()), row
        assert row["groupMask"] == 1 and row["pinned"] == (label == "read"), row
        other = a if label in changed else b
        assert row.get("previousBindings", []) == ([other.binding] if label in SWITCHED else []), row
    a, b = cases["read"]
    kindle_state(guest, a, 1, 1, FIRST_NOTE)
    kindle_state(guest, b, 4, 4, SECOND_NOTE)


def roundtrip(dav, guests):
    cases, group = seed_batch(dav)
    old, new = cases["read"]
    # The probe must be inside the paragraph. Offset zero means chapter
    # start and deliberately stays zero when a preface is inserted.
    assert old.offset(1) > 0 and new.offset(4) == old.offset(1) + len(PREFIX.encode())
    original = catalog_with_positions(dav)
    assert set(original) == {book.key for book, _ in cases.values()}
    before_marks = json.loads(dav.files[ANNOTATIONS])["books"][old.key]
    check_phone(dav, cases, group, set())
    batch(dav, cases, ["same", "read", "fresh"], ["skipped", "stopped", "stopped"], stopAfter=1)
    assert not dav.visits, dav.visits
    batch(dav, cases, list(TITLES), ["failed", "switched", "unread"] + ["skipped"] * 4)
    assert dav.queries == [("second", name) for label, name in TITLES.items() if label != "same"], dav.queries
    visits = dav.visits
    assert visits.index(dav.blocked) < visits.index("/second/read/chapter-5") < visits.index("/second/fresh/chapter-1")
    assert ("GET", dav.blocked, 503) in dav.calls
    assert "/second/ambiguous/toc" in visits and not any("/ambiguous/chapter-" in path for path in visits)
    assert not any("/many/" in path or "/none/" in path for path in visits), visits
    phone_state(dav, new, 4, {})
    assert new.offset(4) == old.offset(1) + len(PREFIX.encode())
    phone(dav, "sync")
    check_cloud(dav, cases, original)
    assert json.loads(dav.files[ANNOTATIONS])["books"][old.key] == before_marks
    print("PASS batch stop, HTTP 503 then two successes, unread preserved, four safe skips", flush=True)

    edit(dav, new, 4, SECOND_NOTE)
    check_phone(dav, cases, group, SWITCHED)
    for model, guest in zip(MODELS, guests):
        check_kindle(guest, cases, group, SWITCHED)
        # Resolve the new rule, catalogue and actual chapter on each ARM worker.
        for book, index in ((new, 4), (cases["fresh"][1], 0)):
            args = dict(source=book.source, book_url=book.binding["bookUrl"])
            toc = guest.require("toc", url=book.binding["tocUrl"], **args)
            book.check_toc(toc)
            body = guest.require("content", url=book.url(index), toc_url=book.binding["tocUrl"], **args)
            assert body["body"] == book.texts[index], body
        print("PASS", model, "received selections, pins, anchors and edition-specific bookmarks and notes", flush=True)
    check_cloud(dav, cases, original)

    dav.site_down = True
    visits = list(dav.visits)
    restart()
    cases["fresh"][1].read_phone(dav, 0)
    new.read_phone(dav, 4)
    assert switch(dav, new, old, cached=True)["id"] == old.mobile
    old.read_phone(dav, 1)
    check_phone(dav, cases, group, {"fresh"})
    phone(dav, "sync")
    for guest in guests:
        check_kindle(guest, cases, group, {"fresh"})
    check_cloud(dav, cases, original, returned=True)
    assert dav.visits == visits, dav.visits[len(visits):]
    assert not dav.leaks and not any("/books/" in path.lower() for _, path, _ in dav.calls)
    print("PASS offline switch back after restart, independent notes intact, unrelated unread edition unchanged")


if __name__ == "__main__":
    main(__doc__, roundtrip)
