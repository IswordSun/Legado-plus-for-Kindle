"""Verify offline coverage and targeted repairs in the disposable Android lab.

Only the two synthetic loopback editions and the existing lab DAV are used.
The read-only checks assert that neither a book site nor DAV was contacted.
"""
from hashlib import sha256
import json
from pathlib import PurePosixPath

from android_webdav_guest import catalog_with_positions
from android_downloads_replay import cache, install, local, path, read, tasks, wait
from android_illustrated_replay import LIGHT, PANEL, check_dav, read_phone
from android_online_replay import PHONE_NOTE
from android_sources_faults import restart, scopes
from android_sources_replay import initialize, phone, reverse, server, source
from android_webdav_replay import ANNOTATIONS
from source_chapter_art_replay import ART, make_art


def check(dav, site, book, current, ready, *, broken=(), unknown=0, images=(0, 0),
          repair=None, total=None, stop=None):
    """Compare the scanner to independently known chapter indices and placements."""
    total = len(book.texts) if total is None else total
    checked = total if stop is None else stop
    ready, broken = sorted(ready), sorted(broken)
    continuous = 0
    while current + continuous in ready:
        continuous += 1
    extra = {}
    if stop is not None:
        extra["stopAfter"] = stop
    if repair:
        extra["repair"] = repair
    logs = dav.hits, site.hits, dav.calls, site.calls
    before = [len(log) for log in logs]
    row = phone(dav, "online", action="offline", id=book.mobile, current=current,
                images=True, **extra)["result"]
    if not repair:
        for log, start in zip(logs, before):
            assert len(log) == start, ("unexpected network during offline check", log[start:])
    expected = dict(total=total, checked=checked, complete=checked == total,
                    ready=len(ready), broken=len(broken), missing=checked-len(ready)-len(broken),
                    unknown=unknown, continuous=continuous, missingImages=images[0], imageChapters=images[1])
    assert not row["error"] and all(row[k] == v for k, v in expected.items()), (expected, row)
    assert sorted(row["readable"]) == ready and sorted(row["damaged"]) == broken, row
    if repair:
        assert row["enqueued"], row


def unchanged(path):
    # Atomic replacement with identical bytes should also be caught.
    return local("stat", "-c", "%i", path), local("cat", path)


def visual(book, index):
    return PurePosixPath(cache(book, index)).with_suffix(".visual")


def art_repair(dav, site, book):
    # Editing a note during install cached only chapter 2's prose. Its two
    # images are an inline data URI and the same remote panel used in chapter 1.
    second = cache(book, 1)
    saved = unchanged(second)
    assert not tasks(dav)
    check(dav, site, book, 0, [1], images=(2, 1))
    check(dav, site, book, 1, [1], images=(2, 1), repair="art")
    wait(dav, book, "done")
    assert dav.hits == [PANEL] and not site.hits, (dav.hits, site.hits)
    check(dav, site, book, 1, [1])
    read_phone(dav, book, 1, (True, True), repair=False)
    assert unchanged(second) == saved
    print("PASS offline check made no requests, art repair fetched one panel and skipped the absent chapter")

    dav.hits.clear()
    read_phone(dav, book, 0, (True, False, True), repair=False)
    assert dav.hits == ["/html/chapter-1", "/html/part/tail"], dav.hits
    first = cache(book, 0)
    old = unchanged(first)
    dav.hits.clear()
    source(dav, "enable", urls=[book.origin], enabled=False, sync=False)
    restart()
    check(dav, site, book, 0, [0, 1], images=(1, 1))
    assert not dav.hits, dav.hits
    source(dav, "enable", urls=[book.origin], enabled=True, sync=False)
    check(dav, site, book, 0, [0, 1], images=(1, 1), repair="art")
    wait(dav, book, "failed", missing=1)
    check(dav, site, book, 0, [0, 1], images=(1, 1))
    assert dav.hits == [LIGHT], dav.hits
    dav.damaged = False
    tasks(dav, book, "resume")
    wait(dav, book, "done")
    assert dav.hits == [LIGHT, LIGHT], dav.hits
    check(dav, site, book, 0, [0, 1])
    print("PASS disabled source remained inspectable and a damaged BMP could be retried without fetching text")

    # Replace just the shared URL's file with another decodable PNG. The
    # independent data URI has matching pixels but must remain untouched.
    sidecar = visual(book, 0)
    meta = json.loads(local("cat", str(sidecar))[128:])
    url = meta["illustrations"][0]["url"]
    assert url.endswith(PANEL) and meta["illustrations"][2]["url"] == url
    key = "\n".join([meta["account"], meta["headers"], book.origin, url])
    panel = str(sidecar.parent / (sha256(key.encode()).hexdigest() + ".pic"))
    assert local("cat", panel) == ART
    swapped = make_art(32)
    assert local("tee", panel, data=swapped) == swapped != ART
    dav.hits.clear()
    check(dav, site, book, 1, [0, 1], images=(3, 2))
    check(dav, site, book, 1, [0, 1], images=(3, 2), repair="art")
    wait(dav, book, "done")
    assert dav.hits == [PANEL] and local("cat", panel) == ART, dav.hits
    check(dav, site, book, 0, [0, 1])
    read_phone(dav, book, 0, (True, True, True), repair=False)
    read_phone(dav, book, 1, (True, True), repair=False)
    assert unchanged(first) == old and unchanged(second) == saved
    print("PASS one cached image damaged three placements in two chapters, one GET repaired all three")


def legacy(dav, site, book):
    prose = cache(book, 1)
    saved = unchanged(prose)
    old = str(visual(book, 1))
    local("rm", old)
    dav.hits.clear()
    check(dav, site, book, 0, [0, 1], unknown=1)
    assert not dav.hits, dav.hits
    pages = ["/html/chapter-2", "/html/part/end"]
    tail = dav.routes[pages[-1]]
    try:
        # Same byte count, different chapter. Never attach these positions
        # to the old prose, or replace it and invalidate the existing note.
        dav.routes[pages[-1]] = tail.replace("桥头", "桥西")
        assert dav.routes[pages[-1]] != tail
        check(dav, site, book, 1, [0, 1], unknown=1, repair="art")
        wait(dav, book, "failed")
        check(dav, site, book, 1, [0, 1], unknown=1)
        assert dav.hits == pages and unchanged(prose) == saved, dav.hits
    finally:
        dav.routes[pages[-1]] = tail
    tasks(dav, book, "resume")
    wait(dav, book, "done")
    assert dav.hits == pages * 2 and unchanged(prose) == saved, dav.hits
    check(dav, site, book, 1, [0, 1])
    read_phone(dav, book, 1, (True, True), repair=False)
    assert local("cat", old)[128:]
    print("PASS legacy chapter kept its original text and accepted new notes and art only on an exact match")


def gaps(dav, site, book):
    # Seed islands on both sides of a middle gap. Corrupt the chapter body
    # without changing its length, and separately break one metadata digest.
    have = {0, 3, 4, 5, 7, 16, 18}
    for index in sorted(have):
        read(dav, book, index)
    target = cache(book, 5)
    original = local("cat", target)
    damaged = original.replace("星港".encode(), "荒岛".encode())
    assert local("tee", target, data=damaged) == damaged != original
    sidecar = str(visual(book, 7))
    raw = local("cat", sidecar)
    invalid = raw[:64] + b"!" * 64 + raw[128:]
    assert local("tee", sidecar, data=invalid) == invalid != raw
    valid = unchanged(cache(book, 7))
    ready = have - {5}
    site.hits.clear()
    check(dav, site, book, 3, ready, broken=[5], unknown=1)
    check(dav, site, book, 5, ready, broken=[5], unknown=1)
    check(dav, site, book, 7, ready, broken=[5], unknown=1, repair="art")
    wait(dav, book, "done")
    assert site.hits == [path(7)] and unchanged(cache(book, 7)) == valid, site.hits
    assert local("cat", target) == damaged
    print("PASS a damaged chapter interrupted continuous reading, metadata repair touched only the old sidecar")

    site.hits.clear()
    check(dav, site, book, 3, ready, broken=[5], repair="ahead")
    wait(dav, book, "done")
    assert site.hits == [path(i) for i in range(3, 13) if i not in ready], site.hits
    assert local("cat", target) == original
    ready.update(range(3, 13))
    check(dav, site, book, 3, ready)
    site.hits.clear()
    check(dav, site, book, 18, ready, repair="ahead")
    wait(dav, book, "done")
    assert site.hits == [path(19), path(20)], site.hits
    ready.update((19, 20))
    check(dav, site, book, 18, ready)
    print("PASS ten-chapter repair replaced bad prose and stopped at the end without wrapping")

    site.hits.clear()
    check(dav, site, book, 14, ready, repair="all")
    wait(dav, book, "done")
    assert site.hits == [path(i) for i in (14, 15, 17, 1, 2, 13)], site.hits
    restart()
    check(dav, site, book, 14, range(21))
    check(dav, site, book, 0, range(21))
    assert unchanged(cache(book, 7)) == valid
    print("PASS full repair started at the current chapter, wrapped once and fetched only the remaining gaps")


def damaged_text(dav, site, book):
    # A matching checksum on its own does not make binary/blank data readable.
    payloads = (b"", b"\xff\xf0", b"first\0last", b"  \r\n\t")
    damaged = range(len(payloads))
    original = [local("cat", cache(book, i)) for i in damaged]
    for i, payload in enumerate(payloads):
        raw = sha256(payload).hexdigest().encode() + payload if payload else b""
        assert local("tee", cache(book, i), data=raw) == raw
    site.hits.clear()
    check(dav, site, book, 0, range(4, 21), broken=damaged, repair="ahead")
    wait(dav, book, "done")
    assert site.hits == [path(i) for i in damaged]
    assert [local("cat", cache(book, i)) for i in damaged] == original
    print("PASS empty, invalid UTF-8, embedded NUL and blank text were replaced selectively")


def visual_outage(dav, site, book):
    affected = [12, 14, 18, 0, 2]
    for i in affected:
        local("rm", str(visual(book, i)))
    site.hits.clear()
    site.errors.update(path(i) for i in affected)
    check(dav, site, book, 12, range(21), unknown=5, repair="art")
    wait(dav, book, "failed", artwork=True, total=5, done=3)
    assert site.hits == [path(i) for i in affected[:3]], site.hits
    restart()
    site.errors.clear()
    site.hits.clear()
    tasks(dav, book, "resume")
    wait(dav, book, "done", artwork=True, total=5)
    assert site.hits == [path(i) for i in affected], site.hits
    check(dav, site, book, 12, range(21))
    print("PASS three 503s stopped metadata repair, five sparse targets retained order across restart")


def account_change(dav, site, art):
    scopes(site, enabled=False)
    check(site, dav, art, 0, [0, 1], unknown=2)
    before = len(dav.hits)
    data = phone(site, "online", action="illustrations", id=art.mobile, chapter=0, repair=True)["result"]
    assert data["canRefresh"] and not data["images"] and len(dav.hits) == before
    phone(dav, "connect", auto=False, sources=True)
    check(dav, site, art, 0, [0, 1])
    print("PASS switching accounts hid old pictures without deleting them or contacting the source")


def large_catalog(dav, site, book, info):
    # Reuse three verified URLs inside the first batch, one just outside,
    # and plenty at the beginning of the TOC, without downloading 16k pages.
    total, current = 16384, 11973
    toc = [{"name": str(i+1), "url": book.url(i)} for i in range(total)]
    for old, new in enumerate((current, current+1, current+99, current+100), 1):
        toc[old], toc[new] = toc[new], toc[old]
    assert phone(dav, "online", action="add", info=info, chapters=toc)["result"]["id"] == book.mobile
    check(dav, site, book, current, [current, current+1, current+99], total=total, stop=100)
    print("PASS 16,384 chapters, first 100 checked from the current position without counting unscanned rows")


def run():
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        art, book, info = install(dav, site)
        marks = json.loads(dav.files[ANNOTATIONS])["books"][art.key]["marks"]
        art_repair(dav, site, art)
        legacy(dav, site, art)
        gaps(dav, site, book)
        damaged_text(dav, site, book)
        visual_outage(dav, site, book)
        account_change(dav, site, art)
        dav.site_down = site.site_down = True
        large_catalog(dav, site, book, info)
        saved = phone(dav, "sync", id=art.mobile)
        art.check_phone(saved, 1, {1: PHONE_NOTE})
        check_dav(dav, art, 1, {1: PHONE_NOTE})
        assert json.loads(dav.files[ANNOTATIONS])["books"][art.key]["marks"] == marks
        assert not catalog_with_positions(dav)[book.key]["positions"]
        assert not phone(dav, "snapshot", id=book.mobile)["marks"]
        assert not dav.leaks and not site.leaks
        print("PASS local checks and repairs left DAV progress, bookmark and annotation records unchanged")


if __name__ == "__main__":
    run()
