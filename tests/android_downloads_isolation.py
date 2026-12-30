"""Queue isolation and consecutive failures on the disposable --plus-lab emulator.

Each existing loopback site also hosts its own synthetic DAV account. No
real account, external server or Kindle guest participates in this replay.
"""
import json

from android_webdav_guest import BASE
from android_downloads_replay import cache, enqueue, hold, install, local, path, read, tasks, wait
from android_illustrated_replay import check_dav
from android_online_replay import PHONE_NOTE
from android_sources_faults import replace, restart, scopes
from android_sources_replay import initialize, phone, reverse, server
from android_webdav_replay import ANNOTATIONS, LIBRARY

MEMBERSHIP = BASE + "Sync/changes.json"


def assert_unpublished(book, index):
    folder, file = cache(book, index).rsplit("/", 1)
    files = local("ls", "-1", folder).decode().splitlines()
    assert file not in files and file[:-4] + ".visual" not in files, files


def switch_account(dav, site, art, book):
    with hold(site, 1) as entered:
        enqueue(dav, book, 0, 2)
        assert entered.wait(12), site.hits
        enqueue(dav, art, 0, 1)
        before = tasks(dav)
        assert before[book.mobile]["state"] == "running" and before[art.mobile]["state"] == "queued"
        # Account B enables only statistics, avoiding an unrelated shelf import.
        scopes(site, enabled=False)
        assert not tasks(site)
    # A stale command for A's ID must not resume its transfer in B's process.
    assert not tasks(site, book, "resume")
    restart()
    assert not tasks(site)
    assert not dav.hits and site.hits == [path(0), path(1)], (dav.hits, site.hits)
    assert_unpublished(book, 1)
    assert LIBRARY not in site.files and ANNOTATIONS not in site.files
    assert not any(book.key.encode() in v or art.key.encode() in v for v in site.files.values())

    phone(dav, "connect", auto=False, sources=True)
    wait(dav, art, "paused", first=0, last=1)
    wait(dav, book, "paused", first=0, last=2, done=1)
    assert not dav.hits and site.hits == [path(0), path(1)], (dav.hits, site.hits)
    tasks(dav, book, "resume")
    wait(dav, book, "done")
    for i in range(3):
        read(dav, book, i)
    assert site.hits == [path(i) for i in (0, 1, 1, 2)], site.hits
    assert not dav.hits, dav.hits
    print("PASS switching DAV interrupted active and queued jobs, only the original account could resume")


def outage(dav, site, book):
    site.hits.clear()
    site.errors.update(path(i) for i in range(5, 10))
    enqueue(dav, book, 3, 9)
    wait(dav, book, "failed", done=2, failed=3, missing=0)
    attempts = [path(i) for i in range(3, 8)]
    assert site.hits == attempts, site.hits
    assert [(verb, url, code) for verb, url, code in site.calls if url in site.errors] == [
        ("GET", path(i), 503) for i in range(5, 8)
    ], site.calls
    site.errors.clear()
    restart()
    wait(dav, book, "failed", done=2, failed=3)
    assert site.hits == attempts, site.hits
    tasks(dav, book, "resume")
    wait(dav, book, "done", first=3, last=9)
    expected = attempts + [path(i) for i in range(5, 10)]
    assert site.hits == expected, site.hits
    site.site_down = True
    for i in range(3, 10):
        read(dav, book, i)
    assert site.hits == expected, site.hits
    site.site_down = False
    print("PASS three HTTP 503s stopped the batch, a manual retry fetched only failed and untouched chapters")


def refusal(dav, site, book):
    for code in (401, 403, 429):
        site.hits.clear()
        site.refusals[path(14)] = code
        enqueue(dav, book, 14, 20)
        wait(dav, book, "failed", failed=1, done=0)
        assert site.hits == [path(14)], (code, site.hits)
        assert_unpublished(book, 14)
    site.refusals.clear()
    print("PASS authentication refusal and HTTP 429 stopped on the first response")


def queued_catalog(dav, site, art, book, info):
    items = site.routes["/json/toc"]["items"]

    def swap():
        items[14:18] = items[16:18] + items[14:16]
        toc = phone(dav, "online", action="toc", info=info)["result"]
        assert phone(dav, "online", action="add", info=info, chapters=toc)["result"]["id"] == book.mobile

    with hold(dav, "/html/chapter-1") as entered:
        tasks(dav, art, "resume")
        assert entered.wait(12), dav.hits
        enqueue(dav, book, 14, 15)
        swap()
        rows = tasks(dav)
        assert rows[book.mobile]["state"] == "queued"
        assert rows[art.mobile]["sourceName"] != rows[book.mobile]["sourceName"]
        site.hits.clear()
        tasks(dav, art, "pause")
    wait(dav, book, "done", done=2)
    assert site.hits == [path(14), path(15)], site.hits
    swap()
    dav.hits.clear()
    print("PASS queued window survived TOC replacement before the first chapter was fetched")


def remote_removal(dav, site, art, book):
    site.hits.clear()
    with hold(site, 11) as entered:
        enqueue(dav, book, 10, 13)
        assert entered.wait(12), site.hits
        # A synthetic peer publishes a newer removal to DAV. No local
        # 'remove' command runs: normal sync must notice and prune the job.
        with dav.lock:
            edits = json.loads(dav.files.get(MEMBERSHIP, b"{}"))
            revision = edits.get(book.key, {}).get("revision", 0) + 1
            edits[book.key] = {"revision": revision, "value": True}
            replace(dav, MEMBERSHIP, json.dumps(edits).encode())
            start = len(dav.calls)
        snapshot = phone(dav, "sync", id=book.mobile)
        assert ("GET", MEMBERSHIP, 200) in dav.calls[start:], dav.calls[start:]
        assert "name" not in snapshot, snapshot
        assert set(tasks(dav)) == {art.mobile}
    restart()
    assert "name" not in phone(dav, "sync", id=book.mobile)
    remaining = tasks(dav, book, "resume")
    assert set(remaining) == {art.mobile} and remaining[art.mobile]["state"] == "paused", remaining
    assert_unpublished(book, 11)
    assert site.hits == [path(10), path(11)], site.hits
    assert json.loads(dav.files[MEMBERSHIP])[book.key] == edits[book.key]
    art.check_phone(phone(dav, "snapshot", id=art.mobile), 1, {1: PHONE_NOTE})
    check_dav(dav, art, 1, {1: PHONE_NOTE})
    assert not dav.hits, dav.hits
    print("PASS remote shelf removal stopped only the matching job and survived another sync after restart")


def run():
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        art, book, info = install(dav, site)
        switch_account(dav, site, art, book)
        outage(dav, site, book)
        refusal(dav, site, book)
        queued_catalog(dav, site, art, book, info)
        remote_removal(dav, site, art, book)
        assert not dav.leaks and not site.leaks and not dav.timeouts and not site.timeouts


if __name__ == "__main__":
    run()
