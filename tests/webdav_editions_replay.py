"""Explicit online edition associations on a local DAV. No network book access."""
import argparse
from fcntl import LOCK_EX, flock
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from webdav_annotations_replay import annotation, server
from webdav_replay import Device, ONLINE, PEER, binding_id

EDITIONS = "/dav/kindle-legado/legado/shelf_editions_v1.json"
EDITS = "/dav/kindle-legado/legado/shelf_edits_v1.json"
A, B = map(binding_id, (ONLINE, PEER))
OTHER = dict(PEER, source="another.legado.json", bookUrl="https://example.test/another")
C = binding_id(OTHER)


def binding(book):
    return {key: book[key] for key in ("source", "bookUrl", "tocUrl")}


def choice(revision, selected, *members):
    return {A: dict(revision=revision, selected=selected, members=sorted(members or (A, B)))}


def snapshot(http):
    return json.loads(http.covers[EDITIONS][1])


def put(http, value, path=EDITIONS):
    version = http.covers.get(path, (0,))[0] + 1
    http.covers[path] = version, json.dumps(value).encode()


def visible(device, active, members=(A, B)):
    book, = device.require("shelf_view")["books"]
    assert book["id"] == A and book["bindingId"] == active, book
    assert {binding_id(b) for b in book.get("previousBindings", [])} == set(members) - {active}, book


def switch(device, origin, target):
    device.require("switch_book", id=A, current=binding(origin), target=binding(target))


def replace_local(root, worker):
    with server() as http:
        device = Device(root, worker, http)
        device.require("add_book", book=PEER)
        device.require("add_book", book=ONLINE)
        device.save_position(ONLINE, 5, "甲版")
        device.save_position(PEER, 15, "乙版")
        path = device.bookmark(PEER)
        note = annotation(PEER["bookUrl"] + "/0", "乙版的笔记", "乙版", nonce=31)
        path.with_suffix(".json.annotations.json").write_text(json.dumps(dict(version=1, items=[note])))
        device.sync()
        assert len(device.shelf()) == 2 and EDITIONS not in http.covers
        put(http, choice(1, B))
        with (device.state / "kindle-reading.lock").open("wb") as lock:
            flock(lock, LOCK_EX)
            device.sync()
            assert len(device.shelf()) == 2
        assert device.sync(background=True)["changed"]
        visible(device, B)
        new = device.progress / f"{A}.{B}.json"
        assert json.loads(new.read_bytes())["offset"] == 15
        assert json.loads(new.with_suffix(".json.annotations.json").read_bytes())["items"] == [note]
        assert device.position(ONLINE)["offset"] == 5
        assert not device.sync(background=True)["changed"]
        assert snapshot(http) == choice(1, B)
        print("PASS delayed until reader close, merged two old rows with positions and annotations intact")
        put(http, {B: dict(revision=1, value=True)}, EDITS)
        with (device.state / "kindle-reading.lock").open("wb") as lock:
            flock(lock, LOCK_EX)
            device.sync()
            visible(device, B)
        device.sync()
        visible(device, A, [A])
        device.sync()
        assert snapshot(http) == choice(1, B)
        put(http, {B: dict(revision=2, value=False)}, EDITS)
        device.sync()
        visible(device, B)
        put(http, {A: dict(revision=1, value=True), B: dict(revision=2, value=False)}, EDITS)
        device.sync()
        visible(device, B, [B])
        device.sync()
        assert snapshot(http) == choice(1, B)
        print("PASS hidden selection falls back, restore returns to B, hidden root keeps its stable shelf ID")
        switch(device, PEER, OTHER)
        device.sync()
        assert snapshot(http) == choice(2, C, A, B, C), snapshot(http)
        visible(device, C, [B, C])
        print("PASS an explicit switch after removing the original edition still synchronizes")
        put(http, {A: dict(revision=1, value=True), C: dict(revision=1, value=True)}, EDITS)
        put(http, choice(0, C, A, B, C))
        assert device.sync()["editionsFailed"]
        assert device.shelf(), "bad or unavailable edition response must not archive the other editions"
        put(http, choice(2, C, A, B, C))
        device.sync()
        visible(device, B, [B])
        print("PASS partial sync failure never archived the only remaining visible edition")


def conflict(root, worker):
    with server() as http:
        left, right = (Device(root / name, worker, http) for name in ('left', 'right'))
        left.require("add_book", book=ONLINE)
        left.save_position(ONLINE, 1, "原版")
        left.sync()
        assert EDITIONS not in http.cover_reads
        right.sync()
        switch(left, ONLINE, PEER)
        switch(right, ONLINE, OTHER)
        left.sync()
        assert snapshot(http) == choice(1, B)
        right.sync()
        expected = choice(1, max(B, C), A, B, C)
        assert snapshot(http) == expected
        left.sync()
        for d in (left, right):
            visible(d, max(B, C), (A, B, C))
        switch(left, PEER if B > C else OTHER, ONLINE)
        http.edit_race = (EDITIONS, choice(3, C, A, B, C))
        left.sync()
        assert snapshot(http) == choice(3, C, A, B, C)
        visible(left, C, (A, B, C))
        print("PASS same revision merged sibling versions, conditional retry respected newer selection")

        # Current selection changes between snapshot and HTTP completion.
        put(http, choice(4, B, A, B, C))
        http.before_get = lambda: switch(left, OTHER, ONLINE)
        left.sync()
        visible(left, A, (A, B, C))
        left.sync()
        visible(left, A, (A, B, C))
        assert snapshot(http) == choice(5, A, A, B, C)
        print("PASS in-flight DAV response could not undo a later local switch")


def bad_data(root, worker):
    with server() as http:
        device = Device(root, worker, http)
        for b in (ONLINE, PEER, dict(OTHER, author="另一个人")):
            device.require("add_book", book=b)
        device.sync()
        for wrong in (choice(1, C), choice(1, B, A, B, B), choice(1, C, A, C), choice(0, A),
                      choice(2**53, A), choice(1, B) | {C: choice(1, B, B, C)[A]}):
            put(http, wrong)
            result = device.sync()
            assert result["editionsFailed"], result
            assert snapshot(http) == wrong and len(device.shelf()) == 3
        put(http, choice(1, B))
        device.save_position(PEER, 9, "原有版本")
        merged = device.progress / f"{A}.{B}.json"
        merged.write_text("must not overwrite")
        result = device.sync()
        assert result["editionsFailed"] and len(device.shelf()) == 3, result
        assert device.position(PEER)["offset"] == 9 and merged.read_text() == "must not overwrite"
        print("PASS rejected corrupt, overlapping and mismatched editions, preserved conflicting local history")


def refreshed_catalogue(root, worker):
    with server() as http:
        first, second = (Device(root / name, worker, http) for name in ("first", "second"))
        extra = dict(OTHER, name="单独上架")
        for book in (ONLINE, PEER, extra):
            first.require("add_book", book=book)
        first.sync()
        put(http, choice(2, B))
        local = dict(PEER, tocUrl="https://peer.test/refreshed/toc")
        second.require("add_book", book=local)
        second.save_position(local, 23, "刷新目录后")
        # A was opened more recently than the unrelated book, B less recently.
        stamps = [(A, 1800000000003), (C, 1800000000002), (B, 1800000000001)]
        http.shelf_order = {"books": [dict(book=key, lastOpened=stamp) for key, stamp in stamps]}
        http.order_revision += 1
        for _ in range(2):
            second.sync()
            linked, standalone = second.shelf()
            assert linked["id"] == A and linked["bindingId"] == B and standalone["id"] == C
            assert linked["lastOpened"] == stamps[0][1] and linked["tocUrl"] == local["tocUrl"]
            saved = json.loads((second.progress / f"{A}.{B}.json").read_bytes())
            assert saved["offset"] == 23 and saved["toc"] == local["tocUrl"]
        print("PASS most recent open of either edition controlled order while the local catalogue stayed current")


def overlapping_roots(root, worker):
    with server() as http:
        left, right, reader = (Device(root / name, worker, http) for name in ("left", "right", "reader"))
        original = dict(ONLINE, name="另一本书", bookUrl="https://example.test/d", tocUrl="https://example.test/d/toc")
        alternate = dict(PEER, name="另一本书", bookUrl="https://peer.test/e", tocUrl="https://peer.test/e/toc")
        d, e = map(binding_id, (original, alternate))

        # Neither device has seen the other's shelf when the two roots diverge.
        left.require("add_book", book=ONLINE)
        switch(left, ONLINE, PEER)
        right.require("add_book", book=PEER)
        right.save_position(PEER, 15, "乙版本机位置")
        right.require("switch_book", id=B, current=binding(PEER), target=binding(ONLINE))
        right.require("add_book", book=original)
        right.require("switch_book", id=d, current=binding(original), target=binding(alternate))

        def check(device, root_id, selected):
            rows = device.require("shelf_view")["books"]
            assert len(rows) == 2, rows
            for key, active in ((root_id, selected), (d, e)):
                row, = [item for item in rows if item["id"] == key]
                assert row["bindingId"] == active, row
                assert [binding_id(old) for old in row["previousBindings"]] == [key], row

        left.sync()
        assert snapshot(http) == choice(1, B)
        expected = choice(1, B) | {d: dict(revision=1, selected=e, members=sorted((d, e)))}
        for _ in range(2):
            result = right.sync()
            assert result.get("editionsFailed"), result
            assert snapshot(http) == expected, snapshot(http)
            check(right, B, A)
            assert right.position(PEER)["offset"] == 15
        for device in (left, reader):
            result = device.sync()
            assert not result.get("editionsFailed"), result
            check(device, A, B)
        assert snapshot(http) == expected

        # Independent local roots can be quarantined. A single malformed
        # remote document claiming the same members twice is never accepted.
        duplicate = expected | {B: choice(1, A)[A]}
        put(http, duplicate)
        result = reader.sync()
        assert result.get("editionsFailed") and snapshot(http) == duplicate, result
        check(reader, A, B)
        print("PASS opposite offline roots stayed local while an independent family synced to both peers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="kindle-editions-") as name:
        for scenario in (replace_local, conflict, bad_data, overlapping_roots, refreshed_catalogue):
            scenario(Path(name) / scenario.__name__, args.worker.resolve())
