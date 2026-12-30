"""Exercise batch chapter downloads only on the disposable --plus-lab emulator.

Two loopback ports serve independent HTML and JSON editions of the same book.
The HTML port also hosts a synthetic DAV account. Use request barriers, not
sleep-based guesses about how fast the emulator downloads each chapter.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
from threading import Event, Timer
import time
from urllib.parse import urlsplit

from android_webdav_guest import catalog_with_positions
from android_illustrated_replay import (
    LIGHT, PANEL, TEXT, IllustratedSite, check_dav, configure, read_phone,
)
from android_online_replay import Edition, PHONE_NOTE, QUOTES, discover
from android_sources_faults import restart
from android_sources_replay import initialize, phone, reverse, server, source, sources
from android_webdav_replay import ANNOTATIONS, PACKAGE, adb
from source_replay import BOOK, make_sources


def path(i):
    # All bridge command indices are zero-based, fixture links start at 1.
    return f"/json/chapter-{i+1}"


class Serial(Edition):
    def check_toc(self, rows):
        assert [r["url"] for r in rows] == [self.url(i) for i in range(len(self.texts))], rows


class Chapters(IllustratedSite):
    def do_GET(self):
        site = self.server
        route = urlsplit(self.path).path
        if route.startswith(("/html/", "/json/")):
            site.hits.append(route)
            if self.headers.get("Authorization") or self.headers.get("Cookie"):
                site.leaks.append(route)
                return self.reply(403)
            gate = site.gate
            if gate and route == gate[0]:
                site.gate = None  # Only the interrupted attempt is held.
                gate[1].set()
                if not gate[2].wait(25):
                    site.timeouts.append(route)
                    return
            if route in site.refusals:
                # This case tests stopping a batch, then deliberately releases
                # the origin for the next independent catalogue scenario.
                if site.refusals[route] == 429:
                    return self.reply(429, **{"Retry-After": "0"})
                return self.reply(site.refusals[route])
            if route in site.errors:
                return self.reply(503)
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            # Expected after cancellation or a killed Android process.
            pass


@contextmanager
def hold(site, index, release=None):
    entered, release = Event(), release or Event()
    site.gate = path(index) if isinstance(index, int) else index, entered, release
    try:
        yield entered
    finally:
        site.gate = None
        release.set()


def prepare(dav, site):
    for host in (dav, site):
        host.hits, host.errors, host.gate, host.timeouts = [], set(), None, []
        host.refusals = {}
    html = configure(dav, f"http://127.0.0.1:{dav.server_port}", numbered=False)
    base = f"http://127.0.0.1:{site.server_port}"
    api = make_sources(base)[1]
    site.visits, site.leaks, site.site_down = [], [], False
    site.images, site.redirects = {}, {}
    site.routes = dict(IllustratedSite.routes)
    texts = tuple(f"第{i+1}封信🌊来自星港。\n远处的灯塔闪了{i+1}次。" for i in range(21))
    site.routes["/json/toc"] = {"items": [
        {"title": f"来信 {i+1}", "url": path(i)} for i in range(len(texts))
    ]}
    for i, body in enumerate(texts):
        site.routes[path(i)] = {"body": body}
    dav.RequestHandlerClass = site.RequestHandlerClass = Chapters
    return html, api, texts


def install(dav, site):
    html, api, texts = prepare(dav, site)
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html, api])
    rules = sources(dav)

    def add(kind, rule, prose):
        url = rule["bookSourceUrl"]
        book = kind(url, rules[url]["kindleSourceFile"], prose)
        info, toc = discover(dav, book)
        result = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
        assert result["id"] == book.mobile, result
        return book, info

    art, _ = add(Edition, html, TEXT)
    serial, info = add(Serial, api, texts)
    assert art.mobile != serial.mobile
    # The second HTML chapter is already cached, but its images are not.
    edit = phone(dav, "edit", id=art.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    art.check_phone(edit, 1, {1: PHONE_NOTE})
    check_dav(dav, art, 1, {1: PHONE_NOTE})
    dav.hits.clear()
    site.hits.clear()
    return art, serial, info


def tasks(dav, book=None, command="list", **params):
    if book is not None:
        params["id"] = book.mobile
    result = phone(dav, "online", action="download", command=command, **params)["result"]
    rows = result["tasks"]
    by_id = {r["id"]: r for r in rows}
    assert len(by_id) == len(rows), rows
    for r in rows:
        span = r["last"] - r["first"] + 1
        assert r["title"] == BOOK and 0 < r["total"] <= span, r
        if not r.get("artwork"):
            assert r["total"] == span, r
        assert 0 <= r["done"] <= r["total"] and r["failed"] >= 0 and r["missing"] >= 0, r
    return by_id


def enqueue(dav, book, first, last):
    row = tasks(dav, book, "enqueue", first=first, last=last)[book.mobile]
    assert (row["first"], row["last"]) == (first, last), row


def wait(dav, book, state, **fields):
    deadline = time.monotonic() + 30
    while True:
        row = tasks(dav).get(book.mobile)
        assert row and time.monotonic() < deadline, (state, row)
        if row["state"] not in ("queued", "running"):
            break
        time.sleep(.12)
    assert row["state"] == state, row
    if state == "done":
        fields.update(done=row["total"], failed=0, missing=0)
    if state == "failed":
        assert row["error"], row
    assert all(row[k] == v for k, v in fields.items()), (fields, row)


def read(dav, book, i):
    row = phone(dav, "online", action="read", id=book.mobile, chapter=i)["result"]
    assert (row["url"], row["text"]) == (book.url(i), book.texts[i]), row


def local(*args, data=None):
    assert PACKAGE == "org.legado.plus.lab"
    return adb("shell", "-T", "run-as", PACKAGE, *args, data=data)


def cache(book, index):
    folder = "app_books/" + sha256(book.mobile.encode()).hexdigest() + ".online"
    return folder + "/" + sha256(book.url(index).encode()).hexdigest() + ".txt"


def queue(dav, site, art, book):
    with hold(site, 2) as entered:
        enqueue(dav, book, 1, 3)
        assert entered.wait(12), site.hits
        completed = cache(book, 1)
        inode = local("stat", "-c", "%i", completed)
        rejected = phone(dav, "online", action="download", command="enqueue", id=book.mobile,
                         first=0, last=0, expect=False)
        assert "range" in rejected["status"], rejected
        enqueue(dav, art, 0, 1)
        rows = tasks(dav)
        assert rows[book.mobile]["state"] == "running" and rows[art.mobile]["state"] == "queued", rows
        assert [rows[book.mobile][k] for k in ("first", "last", "done")] == [1, 3, 1], rows
        assert not dav.hits, dav.hits
        # Read an uncached page from this very same book before the background
        # response is released. A shared I/O lock would wait for a read timeout.
        start = time.monotonic()
        read(dav, book, 0)
        elapsed = time.monotonic() - start
        assert elapsed < 8 and site.hits == [path(1), path(2), path(0)], (elapsed, site.hits)
        print(f"PASS uncached foreground chapter completed in {elapsed:.2f}s during blocked download")
        restart()
    # As on Kindle, an interrupted batch must not silently spend more data.
    wait(dav, book, "paused", first=1, last=3)
    wait(dav, art, "paused", first=0, last=1)
    assert not dav.hits and site.hits == [path(i) for i in (1, 2, 0)], (dav.hits, site.hits)
    release = Event()
    with hold(site, 2, release) as entered:
        tasks(dav, book, "resume")
        assert entered.wait(12), site.hits
        tasks(dav, art, "resume")
        assert tasks(dav)[art.mobile]["state"] == "queued" and not dav.hits
        # A second reader of this exact chapter must join the pending transfer.
        # Only the first request is gated, so a duplicate would also finish early.
        timer = Timer(2, release.set)
        timer.start()
        try:
            read(dav, book, 2)
            assert release.is_set(), site.hits
        finally:
            timer.cancel()
    wait(dav, book, "done", first=1, last=3)
    assert site.hits == [path(i) for i in (1, 2, 0, 2, 3)], site.hits
    assert local("stat", "-c", "%i", completed) == inode
    print("PASS duplicate enqueue rejected, one shared foreground/background request, no rewrite on resume")
    wait(dav, art, "failed", done=2, missing=1)
    assert dav.hits == ["/html/chapter-1", "/html/part/tail", PANEL, LIGHT], dav.hits
    print("PASS cold startup parked both tasks, explicit resume kept completed chapters and range limits")

    read_phone(dav, art, 0, (True, False, True), repair=False)
    dav.damaged = False
    start = len(dav.hits)
    tasks(dav, art, "resume")
    wait(dav, art, "done")
    read_phone(dav, art, 0, (True, True, True), repair=False)
    read_phone(dav, art, 1, (True, True), repair=False)
    assert dav.hits[start:] == [LIGHT], dav.hits[start:]
    print("PASS missing image retry fetched only the failed BMP, preserved inline image and UTF-8 notes")


def retry(dav, site, book):
    site.hits.clear()
    site.errors.add(path(5))
    enqueue(dav, book, 4, 6)
    wait(dav, book, "failed", done=2, failed=1)
    assert site.hits == [path(i) for i in (4, 5, 6)], site.hits
    restart()
    wait(dav, book, "failed", done=2, failed=1)
    site.errors.clear()
    tasks(dav, book, "resume")
    wait(dav, book, "done")
    # A visible terminal result must survive an immediate process death,
    # including success after a previously persisted failure.
    restart()
    wait(dav, book, "done", first=4, last=6)
    for i in (4, 5, 6):
        read(dav, book, i)
    assert site.hits == [path(i) for i in (4, 5, 6, 5)], site.hits
    print("PASS 503 in the middle did not drop later chapters; retry fetched only the failed URL")

    # Simulate a damaged cache without changing file length. Touch the
    # disposable lab package only, never the APK's production data directory.
    target = cache(book, 5)
    original = local("cat", target)
    assert original[64:] == book.texts[5].encode()
    broken = original[:64] + original[64:].replace("星港".encode(), "荒岛".encode())
    assert broken != original and len(broken) == len(original)
    assert local("tee", target, data=broken) == broken
    site.hits.clear()
    enqueue(dav, book, 4, 6)
    wait(dav, book, "done")
    assert site.hits == [path(5)], site.hits
    assert local("cat", target) == original
    print("PASS re-enqueue verified cached bytes and replaced only the corrupt chapter")


def interrupt(dav, site, book, first, command):
    # At least one completed chapter and one not yet requested.
    site.hits.clear()
    with hold(site, first+1) as entered:
        enqueue(dav, book, first, first+2)
        assert entered.wait(12), site.hits
        tasks(dav, book, command)
    state = "paused" if command == "pause" else "cancelled"
    wait(dav, book, state)
    assert site.hits == [path(first), path(first+1)], site.hits
    site.site_down = True
    restart()
    wait(dav, book, state)
    if command == "cancel":
        tasks(dav, book, "remove")
        assert book.mobile not in tasks(dav)
    read(dav, book, first)
    assert site.hits == [path(first), path(first+1)], site.hits
    site.site_down = False
    if command == "pause":
        tasks(dav, book, "resume")
        wait(dav, book, "done")
        # The interrupted response may already have completed at pause time.
        assert site.hits[2:] in ([path(first+2)], [path(first+1), path(first+2)]), site.hits
    print(f"PASS {command} survived restart without requests, completed chapter still readable offline")


def catalog(dav, site, book, info):
    def publish():
        toc = phone(dav, "online", action="toc", info=info)["result"]
        result = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
        assert result["id"] == book.mobile
        site.hits.clear()

    def park(index):
        with hold(site, index) as entered:
            enqueue(dav, book, 13, 14)
            assert entered.wait(12), site.hits
            tasks(dav, book, "pause")
        wait(dav, book, "paused")

    items = site.routes["/json/toc"]["items"]
    park(13)
    items[13:17] = items[15:17] + items[13:15]
    publish()
    tasks(dav, book, "resume")
    wait(dav, book, "done")
    assert site.hits in ([path(13), path(14)], [path(14)]), site.hits
    site.site_down = True
    for i in (13, 14):
        row = phone(dav, "online", action="read", id=book.mobile, chapter=i+2)["result"]
        assert (row["url"], row["text"]) == (book.url(i), book.texts[i]), row
    site.site_down = False

    # Park the new pair occupying these indices. Remove its last URL from
    # the catalogue so that reusing the numeric index would fetch another book page.
    park(15)
    gone = items.pop(14)
    publish()
    tasks(dav, book, "resume")
    wait(dav, book, "failed")
    assert set(site.hits) <= {path(15)}, site.hits
    tasks(dav, book, "remove")
    items.insert(14, gone)
    publish()
    print("PASS refreshed TOC followed the original URLs, rejected a missing chapter without substitution")


def lifecycle(dav, site, book):
    with hold(site, 17) as entered:
        enqueue(dav, book, 17, 20)
        assert entered.wait(12), site.hits
        source(dav, "enable", urls=[book.origin], enabled=False, sync=False)
    wait(dav, book, "failed")
    assert site.hits == [path(17)], site.hits
    source(dav, "enable", urls=[book.origin], enabled=True, sync=False)
    with hold(site, 18) as entered:
        tasks(dav, book, "resume")
        assert entered.wait(12), site.hits
        removed = phone(dav, "remove", id=book.mobile)
        assert "name" not in removed, removed
    assert book.mobile not in tasks(dav)
    before = site.hits.copy()
    restart()
    assert book.mobile not in tasks(dav) and before == site.hits, site.hits
    assert set(site.hits) == {path(17), path(18)}, site.hits
    print("PASS disabled source stopped requests, removal deleted the task even after restart")


def run():
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        art, book, info = install(dav, site)
        marks = json.loads(dav.files[ANNOTATIONS])["books"][art.key]["marks"]
        queue(dav, site, art, book)
        retry(dav, site, book)
        interrupt(dav, site, book, 7, "pause")
        interrupt(dav, site, book, 10, "cancel")
        catalog(dav, site, book, info)

        dav.site_down = True
        before = dav.hits.copy()
        read_phone(dav, art, 0, (True, True, True), repair=False)
        read_phone(dav, art, 1, (True, True), repair=False)
        assert before == dav.hits, dav.hits
        saved = phone(dav, "sync", id=art.mobile)
        art.check_phone(saved, 1, {1: PHONE_NOTE})
        check_dav(dav, art, 1, {1: PHONE_NOTE})
        assert json.loads(dav.files[ANNOTATIONS])["books"][art.key]["marks"] == marks
        assert not catalog_with_positions(dav)[book.key]["positions"]
        assert not phone(dav, "snapshot", id=book.mobile)["marks"]
        print("PASS offline art and footnotes survived, progress and bookmarks unchanged on both editions")
        lifecycle(dav, site, book)
        assert not dav.leaks and not site.leaks and not dav.timeouts and not site.timeouts
        assert not any(b"panel.png" in data or b"light.bmp" in data for data in dav.files.values())


if __name__ == "__main__":
    run()
