#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Delete only synthetic books on loopback WebDAV, a lab AVD and disposable QEMU guests."""
from argparse import ArgumentParser
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import time
from urllib.parse import unquote

from android_groups_replay import initialize
from android_groups_ui import cards, control, launch, press, tap
from android_stats_replay import native, ledger, check_book
from android_companion_replay import reverse, adb, PACKAGE, ENTRY
from android_webdav_replay import phone
from android_webdav_guest import (
    ANNOTATIONS,
    LIBRARY,
    PROGRESS,
    GROUPS,
    RESOURCES,
    STATS,
    NAME,
    RAW,
    BASE,
    URL,
    server,
    device,
)
from webdav_edits_replay import png, ref
from webdav_groups_replay import edit

SESSIONS = [(20260125, 185)]
DELETED = BASE + "Sync/deletions.json"


def books(dav, path):
    return json.loads(dav.files[path])["books"]


def verify_cloud(dav, binding, stats):
    for path in (LIBRARY, PROGRESS, ANNOTATIONS):
        assert binding not in books(dav, path), path
    assert binding in books(dav, DELETED)
    assert sha256(RAW).hexdigest() not in books(dav, RESOURCES)
    assert RAW not in dav.files.values()
    assert dav.files[STATS] == stats
    assert not any(
        book["book"] == binding
        for book in json.loads(dav.files.get(BASE + "Sync/order.json", b'{"books":[]}'))["books"]
    )
    assert binding not in json.loads(dav.files.get(BASE + "Covers/changes.json", b"{}"))
    groups = json.loads(dav.files[GROUPS])
    assert not groups.get("pins", {}).get(binding, {}).get("value")
    assert all(not r.get(binding, {}).get("value") for r in groups["members"].values())


def phone_delete(dav, evidence):
    def snap(name):
        if evidence:
            time.sleep(0.3)
            (evidence / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))

    cards(NAME)
    press(NAME, hold=True)
    snap("android-menu")
    tap("删除书籍")
    snap("android-confirm")
    before = dict(dav.files)
    tap("取消")
    cards(NAME)
    assert before == dav.files
    press(NAME, hold=True)
    tap("删除书籍")
    tap("确认删除")
    deadline = time.monotonic() + 22
    while time.monotonic() < deadline and books(dav, LIBRARY) and not dav.offline and RAW in dav.files.values():
        time.sleep(0.2)
    cards(absent=(NAME,))
    snap("android-after")


def run(args, sender):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=sender.startswith("android")))
        stack.enter_context(reverse(dav.server_port))
        kindle = [stack.enter_context(device(port, args.key, args.worker, dav)) for port in args.ports]
        author = kindle[0]
        binding = author.seed()["bindingId"]
        entry = ref(author.book)
        edit(author, "create", name="测试分组", books=[entry])
        edit(author, "set_pinned", pinned=True, books=[entry])
        inbox = author.root + "/inbox"
        author.run(f"mkdir -p {inbox}/covers && cat >{inbox}/covers/lab.png", png(105))
        author.require("set_shelf_cover", inbox=inbox, edit=dict(action="choose", name="lab.png"), **entry)
        author.run(f"cat >{author.root}/state/reading-time-v2", native(binding, SESSIONS))
        author.sync()
        groups = json.loads(dav.files[GROUPS])
        assert any(r.get(binding, {}).get("value") for r in groups["members"].values()), groups
        assert groups["pins"][binding]["value"]
        assert json.loads(dav.files[BASE + "Covers/changes.json"])[binding]["value"]
        for peer in kindle[1:]:
            peer.receive()
            assert len(peer.marks()) == 2
        phone(dav, "connect", auto=False, groups=False, sources=False)
        assert phone(dav, "sync").get("name") == NAME
        if sender != "android":
            check_book(phone(dav, "open"))
            phone(dav, "keep")
        assert phone(dav, "snapshot")["stats"] == ledger(binding, SESSIONS)
        stats = dav.files[STATS]
        for path in (DELETED, PROGRESS, LIBRARY, ANNOTATIONS):
            dav.stale_once(path)
        if sender == "android":
            phone_delete(dav, args.evidence)
        elif sender in ("android-offline", "android-changed"):
            # The user can close the app after local removal. A failed delete
            # must resume on the next sync, only for the original bytes.
            path, = [k for k, v in dav.files.items() if v == RAW]
            if sender == "android-offline":
                dav.offline = True
            else:
                dav.files[path] = b"replacement with same filename"
            before = dict(dav.files)
            phone_delete(dav, None)
            assert dav.files[path] == before[path]
            assert not any(m == "DELETE" for m, _, _ in dav.calls)
            if dav.offline:
                assert before == dav.files and any(code == 503 for _, _, code in dav.calls)
            else:
                assert binding in books(dav, DELETED)
            adb("shell", "am", "force-stop", PACKAGE)
            dav.offline = False
            dav.files[path] = RAW
            adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
            cards(absent=(NAME,))
            assert "name" not in phone(dav, "sync")
        else:
            # Include the original importing device as well as both peers.
            index = {"kindle-author": 0, "kindle-peer": 1, "kindle": 2}[sender]
            origin = kindle[index]
            print(f"Kindle sender {args.ports[index]}", flush=True)
            before = dict(dav.files)
            dav.offline = True
            try:
                result = origin.require(
                    "delete_book", config=origin.config, progress=origin.progress, **ref(origin.book)
                )
                assert result["deleted"] and result["pending"] and not origin.require("shelf")
            finally:
                dav.offline = False
            assert before == dav.files
            origin.sync()
        verify_cloud(dav, binding, stats)
        for peer in kindle:
            peer.sync()
            assert not peer.require("shelf") and not peer.marks()
            peer.run(f"test ! -e {peer.progress_file}")
            ranking = peer.require("reading_statistics")["ranking"]
            assert ranking == [{"title": NAME, "seconds": "185"}], ranking
        assert "name" not in phone(dav, "sync")
        assert phone(dav, "snapshot")["stats"] == ledger(binding, SESSIONS)
        entries = adb("shell", "run-as", PACKAGE, "ls", "-a", "app_books").decode()
        assert sha256(URL.encode()).hexdigest() not in entries
        verify_cloud(dav, binding, stats)
        removed = [
            unquote(path) for method, path, status in dav.calls if method == "DELETE" and status == 204
        ]
        assert len(removed) == 1 and removed[0].startswith(BASE + "Books/"), removed
        print(
            "PASS",
            sender,
            "-> peers, original, shelf, positions, marks, book title and 185s retained",
            flush=True,
        )
        if sender == "android":
            # The all-time ranking reads the ledger, not a lookup in the
            # (now empty) shelf. Short recent windows can exclude old books.
            adb("shell", "am", "force-stop", PACKAGE)
            launch()
            cards(absent=(NAME,))
            tap("我的")
            tap("阅读统计")
            tap("阅读排行")
            tap("全部")
            control(NAME)
            control("3 分钟")
            if args.evidence:
                time.sleep(0.4)
                (args.evidence / "android-ranking.png").write_bytes(adb("exec-out", "screencap", "-p"))
            tap("返回我的")
            tap("书架")
            print("PASS Android all-time ranking after restart still shows title and duration")
        author.run(f"cat > {author.root}/inbox/books/{NAME}.txt", RAW)
        assert author.require("import_local_books", inbox=author.root + "/inbox")["added"] == 1
        author.sync()
        assert author.require("publish_webdav_books", config=author.config)["uploaded"] == 1
        assert phone(dav, "sync").get("name") == NAME
        view = author.require("shelf_view")
        assert len(view["groups"]) == 1
        assert len(view["books"]) == 1 and not view["books"][0]["groupMask"]
        assert not view["books"][0]["pinned"]
        assert binding not in json.loads(dav.files[BASE + "Covers/changes.json"])
        fresh = phone(dav, "open")
        assert not fresh.get("marks") and not fresh.get("position", {}).get("offset")
        assert not books(dav, ANNOTATIONS).get(binding, {}).get("marks")
        assert dav.files[STATS] == stats
        print("PASS explicit new import, download, no old progress or annotation", flush=True)


def delete_editions(args, sender):
    """Both sources have independent anchors and notes for one visible book."""
    import android_switch_replay as online
    from android_webdav_guest import RULES

    online.initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(online.server(nutstore=True))
        online.configure(dav)
        stack.enter_context(online.reverse(dav.server_port))
        kindle = [stack.enter_context(online.device(port, args.key, args.worker, dav)) for port in args.ports]
        first, second, _, _, group = online.seed(dav)
        assert online.switch(dav, first, second)["id"] == second.mobile
        online.phone(dav, "sync", id=second.mobile)
        second.read_phone(dav, 5)
        online.edit(dav, second, 5, online.SECOND_NOTE)
        online.editions(dav, first, second, 1, first, second)
        paths = []
        for peer in kindle:
            peer.sync()
            row = online.kindle_shelf(peer, group, first, second, first, second)
            for version, chapter, note in ((first, 1, online.FIRST_NOTE), (second, 5, online.SECOND_NOTE)):
                online.kindle_state(peer, version, chapter, chapter, note)
                paths.append((peer, peer.progress_file, peer.marks_file))
        prior_sources = json.loads(dav.files[RULES])
        ids = {first.key, second.key}
        for path in (LIBRARY, PROGRESS, ANNOTATIONS):
            assert ids.issubset(books(dav, path)), path
        if sender == "android":
            adb("shell", "am", "force-stop", PACKAGE)
            launch()
            press(online.GROUP)
            press(online.BOOK, hold=True)
            tap("删除书籍")
            if args.evidence:
                time.sleep(0.4)
                (args.evidence / "android-editions.png").write_bytes(adb("exec-out", "screencap", "-p"))
            tap("确认删除")
            cards(absent=(online.BOOK,))
            until = time.monotonic() + 18
            while time.monotonic() < until and ids.intersection(books(dav, LIBRARY)):
                time.sleep(0.3)
        else:
            peer = kindle[-1]
            result = peer.require("delete_book", config=peer.config, progress=peer.progress, **ref(row))
            assert result["deleted"]
            if result["pending"]:
                peer.sync()
        assert ids.issubset(books(dav, DELETED))
        for _ in range(2):
            for peer in kindle:
                peer.sync()
                assert not peer.require("shelf")
            online.phone(dav, "sync")
            for path in (LIBRARY, PROGRESS, ANNOTATIONS):
                assert not ids.intersection(books(dav, path)), path
            assert not ids.intersection(json.loads(dav.files[online.EDITIONS]))
            assert json.loads(dav.files[RULES]) == prior_sources
            state = online.phone(dav, "folders")
            assert not {first.mobile, second.mobile}.intersection(state["visible"])
            folder, = state["groups"]
            assert folder["id"] == group and not folder["members"]
        for device_, position, notes in paths:
            device_.run(f"test ! -e {position} && test ! -e {notes}")
        entries = adb("shell", "run-as", PACKAGE, "ls", "-a", "app_books").decode()
        for book in (first, second):
            assert sha256(book.mobile.encode()).hexdigest() not in entries
        assert not dav.leaks
        print(f"PASS {sender} deleted both online editions and notes, preserved group and sources, two syncs")


def reimport_on_phone(args):
    """A deliberate Android reimport while offline must supersede the removal,
    without republishing any of the old progress or notes from sleeping peers.
    """
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        peers = [stack.enter_context(device(port, args.key, args.worker, dav)) for port in args.ports]
        author = peers[0]
        binding = author.seed()["bindingId"]
        author.run(f"cat >{author.root}/state/reading-time-v2", native(binding, SESSIONS))
        author.sync()
        for peer in peers[1:]:
            peer.receive()
            assert len(peer.marks()) == 2
        phone(dav, "connect", auto=False, groups=False, sources=False)
        assert phone(dav, "sync").get("name") == NAME
        assert len(phone(dav, "open")["marks"]) == 2
        phone(dav, "keep")
        stats = dav.files[STATS]
        before = dict(dav.files)
        dav.offline = True
        try:
            phone_delete(dav, None)
            imported = phone(dav, "import", raw=RAW.decode("utf-8"), expect=False)
            assert imported.get("name") == "星港样书"
            assert before == dav.files
        finally:
            dav.offline = False
        adb("shell", "am", "force-stop", PACKAGE)
        fresh = phone(dav, "sync")
        assert fresh.get("name") == "星港样书", fresh.get("name")
        assert not fresh["marks"] and not fresh.get("position", {}).get("offset")
        for peer in peers:
            peer.sync()
            row, = peer.require("shelf")
            assert row["bindingId"] == binding
            peer.run(f"test ! -e {peer.progress_file} && test ! -e {peer.marks_file}")
        assert binding in books(dav, LIBRARY) and binding in books(dav, DELETED)
        assert not books(dav, ANNOTATIONS).get(binding, {}).get("marks")
        assert binding not in books(dav, PROGRESS)
        assert stats == dav.files[STATS], "history changed after reimport"
        # With manual sync, Android exchanges metadata but does not publish
        # local originals. Verify both policies without changing user settings.
        assert RAW not in dav.files.values()
        phone(dav, "connect", auto=True, groups=False, sources=False)
        phone(dav, "sync")
        assert RAW in dav.files.values()
        assert sha256(RAW).hexdigest() in books(dav, RESOURCES)
        for peer in peers:
            peer.sync()
            row, = peer.require("shelf")
            assert row["bindingId"] == binding and row.get("remoteFile")
            result = peer.require("transfer_webdav_book", config=peer.config, progress=peer.progress,
                                  id=row["id"], binding=binding, upload=False)
            assert result["status"] == "downloaded", result
            peer.inspect(peer.require("toc", source="local-book", url=URL))
            assert not peer.marks()
        assert stats == dav.files[STATS]
        print("PASS Android reimported offline, three peers skipped deletion and downloaded clean book")


if __name__ == "__main__":
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--worker", required=True, type=Path)
    ap.add_argument("--key", required=True, type=Path)
    ap.add_argument("--ports", nargs=3, type=int, required=True)
    ap.add_argument("--sender", default="all",
                    choices=["android", "kindle", "kindle-author", "kindle-peer",
                             "both", "retry", "online", "reimport", "all"])
    ap.add_argument("--evidence", type=Path)
    args = ap.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    normal = ("kindle", "android")
    retries = ("android-offline", "android-changed")
    for sender in {
        "both": normal,
        "retry": retries,
        "online": (),
        "reimport": (),
        "all": normal + ("kindle-author", "kindle-peer") + retries,
    }.get(args.sender, (args.sender,)):
        run(args, sender)
    if args.sender in ("online", "all"):
        for sender in ("android", "kindle"):
            delete_editions(args, sender)
    if args.sender in ("reimport", "all"):
        reimport_on_phone(args)
