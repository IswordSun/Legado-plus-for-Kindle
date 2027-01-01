#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise confirmed deletion against disposable V2 libraries, never a configured account."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json, sys
from android_webdav_replay import OTHER
from webdav_v2_replay import Legacy, SESSIONS
from android_webdav_guest import (
    server,
    URL,
    ANNOTATIONS,
    BASE,
    PROGRESS,
    LIBRARY,
    RESOURCES,
    STATS,
    NAME,
    RAW,
)
from webdav_edits_replay import ref
from android_stats_replay import native
from hashlib import sha256


def rows(dav, path):
    return json.loads(dav.files[path])["books"]


def delete(device):
    return device.require(
        "delete_book", config=device.config, progress=device.progress, **ref(device.book)
    )


def driver(exe):
    with TemporaryDirectory() as tmp, server(nutstore=True) as dav:
        a = Legacy(Path(tmp) / "a", exe, dav.url)
        b = Legacy(Path(tmp) / "b", exe, dav.url)
        binding, _ = a.seed()
        stale = Legacy(Path(tmp) / "stale", exe, dav.url)
        stale.receive()
        assert len(stale.marks()) == 2
        b.receive()
        stats = dav.files[STATS]
        assert binding in rows(dav, PROGRESS) and len(b.marks()) == 2
        (a.path / "inbox/books" / (NAME + ".txt")).write_text(OTHER)
        assert a.require("import_local_books", inbox=a.root + "/inbox")["added"] == 1
        a.sync()
        assert a.require("publish_webdav_books", config=a.config)["uploaded"] == 1
        (other,) = [v for v in a.require("shelf") if v["bookUrl"] != URL]
        assert other["name"] == a.name
        oid = other["bindingId"]
        b.sync()
        assert oid in rows(dav, LIBRARY)
        assert len(rows(dav, RESOURCES)) == 2
        assert (a.path / "state/reading-time-v2").read_bytes() == native(binding, SESSIONS)
        before = dict(dav.files)
        dav.offline = True
        try:
            result = delete(a)
            assert result["deleted"] and result["pending"], result
            assert not Path(a.marks_file).exists() and not Path(a.progress_file).exists()
            assert [v["bindingId"] for v in a.require("shelf")] == [oid]
        finally:
            dav.offline = False
        assert dav.files == before
        print("offline and explicit identity passed", flush=True)
        dav.stale_once(BASE + "Sync/deletions.json")
        dav.stale_once(ANNOTATIONS)
        dav.stale_once(PROGRESS)
        dav.stale_once(LIBRARY)
        a.sync()
        for path in [LIBRARY, PROGRESS, ANNOTATIONS]:
            assert binding not in rows(dav, path), path
        assert oid in rows(dav, LIBRARY)
        assert sha256(RAW).hexdigest() not in rows(dav, RESOURCES)
        assert sha256(OTHER.encode()).hexdigest() in rows(dav, RESOURCES)
        assert RAW not in dav.files.values() and OTHER.encode() in dav.files.values()
        assert (a.path / "state/reading-time-v2").read_bytes() == native(binding, SESSIONS)
        assert dav.files[STATS] == stats
        print("pruned metadata, original, marks; stats, duplicate title unaffected", flush=True)
        b.sync()
        assert not Path(b.marks_file).exists() and not Path(b.progress_file).exists()
        assert not any(v["bookUrl"] == URL for v in b.require("shelf"))
        archive = b.path / "state/kindle-shelf-removed.json"
        if archive.exists():
            assert not any(v["bookUrl"] == URL for v in json.loads(archive.read_text()))
        assert len([c for c in dav.calls if c[0] == "DELETE" and c[2] == 204]) == 1
        b.sync()
        a.sync()
        assert binding not in rows(dav, LIBRARY)
        assert dav.files[STATS] == stats
        print("no resurrection after stale peer sync", flush=True)
        (a.path / "inbox/books" / (NAME + ".txt")).write_bytes(RAW)
        assert a.require("import_local_books", inbox=a.root + "/inbox")["added"] == 1
        a.sync()
        a.require("publish_webdav_books", config=a.config)
        b.sync()
        assert binding in rows(dav, LIBRARY) and binding not in rows(dav, PROGRESS)
        assert not rows(dav, ANNOTATIONS).get(binding, {}).get("marks")
        assert any(v["bookUrl"] == URL for v in b.require("shelf"))
        print("clean explicit reimport after deletion", flush=True)
        c = Legacy(Path(tmp) / "c", exe, dav.url)
        c.receive()
        assert not c.marks()
        print("PASS reimport also visible on clean installation", flush=True)
        stale.sync()
        assert (
            not stale.marks() and not Path(stale.progress_file).exists()
        ), "peer skipped deletion and retained old notes"
        assert not rows(dav, ANNOTATIONS).get(binding, {}).get("marks")
        assert binding not in rows(dav, PROGRESS)
        assert any(v["bindingId"] == binding for v in stale.require("shelf"))
        print("PASS peer skipped delete and saw explicit new import", flush=True)


def conflicts(exe):
    for mode in ("changed", "etag", "weak"):
        with TemporaryDirectory() as tmp, server() as dav:
            a = Legacy(Path(tmp) / "a", exe, dav.url)
            binding, _ = a.seed()
            name = BASE + "Books/" + NAME + ".txt"
            stats = dav.files[STATS]
            if mode == "changed":
                dav.files[name] = OTHER.encode()
            elif mode == "etag":
                dav.stale_once(name)
            else:
                dav.weak_once(name)
            result = delete(a)
            assert result["deleted"] and result["pending"], (mode, result)
            assert dav.files[name] == (OTHER.encode() if mode == "changed" else RAW)
            assert dav.files[STATS] == stats and not a.require("shelf")
            assert not any(method == "DELETE" and code != 412 for method, _, code in dav.calls)
            if mode == "changed":
                assert not any(method == "DELETE" for method, _, _ in dav.calls)
                dav.files[name] = RAW
            a.sync()
            assert name not in dav.files
            assert binding not in rows(dav, LIBRARY)
            assert dav.files[STATS] == stats
            print("PASS original protected and retry succeeded", mode, flush=True)


def offline_reimport(exe):
    with TemporaryDirectory() as tmp, server() as dav:
        a = Legacy(Path(tmp) / "a", exe, dav.url)
        binding, _ = a.seed()
        stats = dav.files[STATS]
        dav.offline = True
        try:
            assert delete(a)["pending"]
            (a.path / "inbox/books" / (NAME + ".txt")).write_bytes(RAW)
            assert a.require("import_local_books", inbox=a.root + "/inbox")["added"] == 1
        finally:
            dav.offline = False
        a.sync()
        assert not a.marks() and not Path(a.progress_file).exists()
        assert binding in rows(dav, LIBRARY)
        assert binding not in rows(dav, PROGRESS) and not rows(dav, ANNOTATIONS).get(binding, {}).get(
            "marks"
        )
        a.require("publish_webdav_books", config=a.config)
        other = Legacy(Path(tmp) / "other", exe, dav.url)
        other.receive()
        assert not other.marks()
        assert dav.files[STATS] == stats
        print("PASS explicit reimport offline, no old annotations")


def online_editions(exe):
    from webdav_replay import ONLINE, PEER
    from webdav_editions_replay import switch, A, B
    from webdav_annotations_replay import annotation

    with TemporaryDirectory() as tmp, server() as dav:
        a = Legacy(Path(tmp) / "a", exe, dav.url)
        b = Legacy(Path(tmp) / "b", exe, dav.url)
        a.require("add_book", book=ONLINE)
        switch(a, ONLINE, PEER)
        (a.book,) = a.require("shelf")
        assert a.book["bindingId"] == B
        progress = Path(a.progress)
        for rule, file in [(ONLINE, A), (PEER, A + "." + B)]:
            chapter = rule["bookUrl"] + "/0"
            a.write(
                progress / (file + ".json"),
                dict(
                    version=1,
                    source=rule["source"],
                    toc=rule["tocUrl"],
                    chapter=chapter,
                    document="0000000000000000",
                    offset=13,
                    context="风吹",
                    px=42,
                ),
            )
            note = annotation(chapter, "虚构笔记", "云朵", nonce=81)
            a.write(progress / (file + ".json.annotations.json"), dict(version=1, items=[note]))
        a.sync()
        b.sync()
        assert len(b.require("shelf")) == 1 and not b.require("sources")
        for key in [ANNOTATIONS, PROGRESS, LIBRARY]:
            assert set(rows(dav, key)) == {A, B}
        assert not delete(a)["pending"]
        b.sync()
        for key in [ANNOTATIONS, PROGRESS, LIBRARY]:
            assert not rows(dav, key), key
        assert set(rows(dav, BASE + "Sync/deletions.json")) == {A, B}
        assert not json.loads(dav.files[BASE + "Sync/editions.json"])
        for device in a, b:
            assert not device.require("shelf")
            assert not list(Path(device.progress).glob("*.json"))
        print("PASS switched online book, both editions, absent source, both devices")


if __name__ == "__main__":
    worker = Path(sys.argv[1]).resolve()
    conflicts(worker)
    driver(worker)
    offline_reimport(worker)
    online_editions(worker)
