"""Seed a genuine V1 store and migrate it in either direction on isolated emulators.

Pass a pre-V2 native host worker as --legacy-worker, and the ARM build as --worker.
No network requests leave the loopback lab. The V1 fixture is never user data.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from android_companion_replay import reverse
from android_groups_replay import initialize, android
from android_stats_replay import check_book, ledger, native
from android_webdav_guest import (ANNOTATIONS, BASE, LIBRARY, PROGRESS, V1, Kindle,
                                  NAME, NOTE, RAW, URL, device, server)
from android_webdav_replay import phone
from source_replay import make_sources, request
from webdav_edits_replay import png, ref
from webdav_groups_replay import edit

SESSIONS = [(20260125, 185)]
SOURCE = make_sources("https://example.test")[0]
GROUP = "航海"


class Legacy(Kindle):
    """Use the production V1 writer with only synthetic documents."""

    def __init__(self, root, exe, url):
        self.path = root
        self.command = [str(exe), str(root / "state")]
        for sub in ("inbox/books", "inbox/covers", "progress"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        super().__init__(str(root), None, url)

    def write(self, path, data):
        Path(path).write_text(json.dumps(data, ensure_ascii=False))

    def reply(self, op, **fields):
        return request(self.command, op, **fields)

    def position(self):
        return json.loads(Path(self.progress_file).read_bytes())

    def _annotations(self):
        file = Path(self.marks_file)
        return json.loads(file.read_bytes()) if file.exists() else dict(version=1, items=[])

    def seed(self):
        (self.path / "inbox/books" / (self.name + ".txt")).write_bytes(RAW)
        assert self.require("import_local_books", inbox=self.root + "/inbox")["added"] == 1
        self.open_sample()
        self.set_position(0)
        self.add_mark(0, bookmark=True)
        self.add_mark(0, note=NOTE)
        self.require("import", sources=[SOURCE])
        (self.path / "inbox/covers/lab.png").write_bytes(png(108))
        self.require("set_shelf_cover", inbox=self.root + "/inbox",
                     edit=dict(action="choose", name="lab.png"), **ref(self.book))
        group = edit(self, "create", name=GROUP, books=[ref(self.book)])["movedTo"]
        (self.path / "state/reading-time-v2").write_bytes(native(self.book["bindingId"], SESSIONS))
        self.sync()
        assert self.require("publish_webdav_books", config=self.config)["uploaded"] == 1
        return self.book["bindingId"], group


def check_v2(dav, binding):
    files = dav.files
    assert RAW == files[BASE + "Books/" + NAME + ".txt"]
    for p in ("Sync/groups.json", "Sync/statistics.json", "Sources/rules.json", "Sync/resources.json"):
        assert BASE + p in files, list(files)
    assert list(json.loads(files[BASE + "Sources/rules.json"])) == [SOURCE["bookSourceUrl"]]
    assert json.loads(files[BASE + "Sync/resources.json"])["books"][sha256(RAW).hexdigest()] == NAME+".txt"
    book = json.loads(files[LIBRARY])["books"][binding]
    assert book["name"] == NAME and "positions" not in book
    assert json.loads(files[PROGRESS])["books"][binding]
    assert json.loads(files[ANNOTATIONS])
    digest = json.loads(files[BASE + "Covers/changes.json"])[binding]["value"]
    cover = files[BASE + "Covers/" + digest + ".png"]
    assert cover.startswith(b"\x89PNG") and sha256(cover).hexdigest() == digest


def migrate(args, leader):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        temp = Path(stack.enter_context(TemporaryDirectory()))
        binding, group = Legacy(temp, args.legacy_worker, dav.url).seed()
        old = dict(dav.files)
        assert V1 + "library_v1.json" in old and all(not p.startswith(BASE) for p in old)
        begin = len(dav.calls)
        print("Seeded V1", leader, len(old), "files", flush=True)
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        dav.stale_once(PROGRESS)
        dav.allow_copy = leader != "manual"

        def connect():
            phone(dav, "connect", auto=leader != "manual", groups=True, sources=True)

        try:
            if leader == "race":
                with ThreadPoolExecutor(4) as executor:
                    jobs = [executor.submit(k.sync) for k in guests] + [executor.submit(connect)]
                    for job in jobs:
                        job.result()
            elif leader in ("android", "manual"):
                connect()
            else:
                guests[0].sync()
            check_v2(dav, binding)
            original = quote("/dav/legado/books/" + NAME + ".txt")
            if leader == "manual":
                assert ("COPY", original, 405) in dav.calls and ("GET", original, 200) in dav.calls
            elif leader != "race":
                assert ("COPY", original, 201) in dav.calls
                assert ("GET", original, 200) not in dav.calls[begin:]
            assert ("PUT", PROGRESS, 412) in dav.calls[begin:]
            assert all(dav.files[p] == v for p, v in old.items())
            assert not any(m in ("MKCOL", "PUT", "DELETE", "MOVE") and not p.startswith(BASE)
                           for m, p, _ in dav.calls[begin:])
            print("Originals intact, V2 split and verified. Removing V1 from mock server for cold read.", flush=True)
            with dav.lock:
                for path in old:
                    del dav.files[path], dav.etags[path]
            if leader == "pw2":
                connect()
            opening = len(dav.calls)
            check_book(phone(dav, "open"))
            if leader == "manual":
                assert not any(path == ANNOTATIONS for _,path,_ in dav.calls[opening:])
            assert phone(dav, "snapshot")["stats"] == ledger(binding, SESSIONS)
            android(dav, {group: (GROUP, {URL}, False)})
            for guest in guests:
                guest.receive()
                guest.assert_position(0)
                assert len(guest.marks()) == 2 and any(m["note"] == NOTE for m in guest.marks())
                assert guest.run("cat " + guest.root + "/state/reading-time-peers-v1") == native(binding, SESSIONS)
                view = guest.require("shelf_view")
                assert view["groups"][0]["id"] == group and view["books"][0]["groupMask"] == 1
            print("PASS", leader, "-> Android, PW2, KPW3, KV, incl. original, stats, position, marks, groups", flush=True)
        except Exception:
            print("Files", list(dav.files), "recent", dav.calls[-12:], flush=True)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--legacy-worker", type=Path, required=True)
    parser.add_argument("--lead", nargs="+", choices=("android","pw2","race","manual"), default=["manual","android","pw2","race"])
    args = parser.parse_args()
    for leader in args.lead:
        migrate(args, leader)
