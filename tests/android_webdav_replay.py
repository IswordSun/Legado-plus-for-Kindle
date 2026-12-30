"""Run against disposable LegadoLab and three local Kindle emulator SSH forwards only.

Build the Android --plus-lab target and install it on emulator-5576 first.
All DAV data are in memory and generated here. No external credentials or URLs.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import time

os.environ["KL_PLUS_LAB"] = "1"
from android_companion_replay import adb, verify_emulator, PACKAGE, ENTRY, control
from android_webdav_guest import NAME, NOTE, URL, QUOTES, OFFSETS, BASE, LIBRARY, PROGRESS, ANNOTATIONS, device, server
from webdav_edits_replay import png

EVIDENCE = Path(".build/lifecycle-evidence/webdav-v2")
PHONE_NOTE = "手机记下的地址"
OTHER = "第一章 晨雾\n\n从星港出发的邮船驶向远方。\n第二章 归来\n\n收到了灯塔的来信。\n"
OTHER_URL = "local://" + hashlib.sha256(OTHER.encode()).hexdigest()


def snap(name):
    time.sleep(.5)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def menu():
    # The paged reader hides both bars by default, including after closing Notes.
    from android_groups_ui import nodes
    if not any(n.get("content-desc") == "书签与笔记" for n, _ in nodes()):
        adb("shell", "input", "tap", "420", "815")
    control("书签与笔记")


def phone(http, op, id=URL, expect=True, **params):
    token = secrets.token_hex(8)
    request = dict(token=token, port=http.server_port, op=op, id=id, **params)
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/dav-request", data=json.dumps(request).encode())
    adb("shell", "am", "start", "-W", "--activity-single-top", "-n", f"{PACKAGE}/{ENTRY}")
    until = time.monotonic() + 24
    while time.monotonic() < until:
        data = adb("shell", "run-as", PACKAGE, "sh", "-c", "'test ! -s files/dav-result || cat files/dav-result'")
        if data:
            reply = json.loads(data)
            if reply.get("token") == token:
                print(f"Android {op} {reply['status']}", flush=True)
                assert reply["ok"] == expect, (op, reply['status'], http.calls[-8:], http.events.copy())
                return reply
        time.sleep(.16)
    raise AssertionError((op, "no response", http.calls[-10:], http.events.copy()))


def check_position(reply, i):
    a = reply["position"]
    assert a["chapter"] == f"{URL}/{i}" and a["offset"] == OFFSETS[i], reply


def cover_and_removal(kindle, dav):
    other, = [b for b in kindle.require("shelf") if b["bookUrl"] == OTHER_URL]
    ref = dict(id=other["id"], binding=other["bindingId"])
    path = kindle.root + "/inbox"
    kindle.run(f"mkdir -p {path}/covers && cat >{path}/covers/lab.png", png(105))
    result = kindle.require("set_shelf_cover", inbox=path, edit=dict(action="choose", name="lab.png"), **ref)
    assert result["status"] == "saved", result
    kindle.sync()
    cover_id = json.loads(dav.files[BASE + "Covers/changes.json"])[ref["binding"]]["value"]
    before = len(dav.calls)
    phone(dav, "sync")
    thumbnail = ("GET", BASE + "Covers/" + cover_id + ".png", 200)
    until = time.monotonic()+8
    while thumbnail not in dav.calls[before:] and time.monotonic()<until:
        time.sleep(.1)
    assert thumbnail in dav.calls[before:], dav.calls[before:]
    assert all("/books/" not in p.lower() for m,p,_ in dav.calls[before:] if m=="GET")
    kindle.require("remove_book", **ref)
    kindle.sync()
    assert "name" not in phone(dav, "sync", id=OTHER_URL)
    print("KV -> Android: cover thumbnail without original download, explicit removal", flush=True)


def run(args):
    verify_emulator()
    # This package exists only on the isolated lab emulator.
    assert PACKAGE == "org.legado.plus.lab"
    adb("shell", "run-as", PACKAGE, "id")
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    time.sleep(.8)
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        port = f"tcp:{dav.server_port}"
        adb("reverse", "--no-rebind", port, port)
        stack.callback(adb, "reverse", "--remove", port)
        pw2, pw3, kv = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        phone(dav, "connect")
        assert any(code == 409 for _, _, code in dav.calls)
        pw2.seed()
        if args.ui:
            adb("shell", "am", "force-stop", PACKAGE)
            adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
            control("云端")
        shelf = phone(dav, "state" if args.ui else "sync")
        assert shelf["name"] == NAME and shelf["cloud"], shelf
        snap("android-cloud")
        first = phone(dav, "open")
        assert first["temporary"] and not first["cloud"], first
        check_position(first, 0)
        assert len(first["marks"]) == 2 and any(m["note"] == NOTE for m in first["marks"]), first
        assert any(m["bookmark"] for m in first["marks"])
        print("PW2 -> Android: cloud shelf, UTF-8 position, bookmark and note", flush=True)
        if args.ui:
            control(NAME, tap=True)
            control("第一章 夜航")
            menu()
            control("下载到本机")
            snap("android-online")
            control("书签与笔记", tap=True)
            snap("android-note")
            control("关闭", tap=True)
            menu()
            control("下载到本机", tap=True)
            control("已下载")
            control("书架", tap=True)
            time.sleep(1)
        assert not phone(dav, "state" if args.ui else "keep")["temporary"]
        dav.stale_once(PROGRESS)
        dav.stale_once(ANNOTATIONS)
        second = phone(dav, "edit", index=1, quote=QUOTES[1], note=PHONE_NOTE)
        check_position(second, 1)
        assert len(second["marks"]) == 4
        for path in (PROGRESS, ANNOTATIONS):
            assert ("PUT", path, 412) in dav.calls
        for kindle in (pw3, kv):
            kindle.receive()
        pw2.sync()
        for kindle in (pw2, pw3, kv):
            kindle.assert_position(1)
            assert len(kindle.marks()) == 4 and any(m["note"] == PHONE_NOTE for m in kindle.marks())
        print("Android -> PW2/KPW3/KV: CAS retries, UTF-8 position and both annotation types", flush=True)
        kv.set_position(2)
        kv.delete_mark(next(m for m in kv.marks() if m["note"] == NOTE))
        kv.sync()
        third = phone(dav, "open")
        check_position(third, 2)
        assert len(third["marks"]) == 3, third
        assert len(phone(dav, "delete", note=PHONE_NOTE)["marks"]) == 2
        for kindle in (pw2, pw3, kv):
            kindle.sync()
            kindle.assert_position(2)
            assert len(kindle.marks()) == 2 and all(not m["note"] for m in kindle.marks())
        print("KV -> Android: resume on open, deletion in both directions", flush=True)
        dav.offline = True
        phone(dav, "edit", expect=False, index=0, quote=QUOTES[0])
        dav.offline = False
        pw3.set_position(1)
        pw3.sync()
        assert phone(dav, "sync")["conflicts"] == 1
        chosen = phone(dav, "resolve", index=0)
        assert not chosen["conflicts"]
        check_position(chosen, 0)
        for kindle in (pw2, pw3, kv):
            kindle.sync()
            kindle.assert_position(0)
        print("KPW3 + Android: divergent offline positions retained and resolved", flush=True)
        phone(dav, "import", id=OTHER_URL, raw=OTHER)
        assert OTHER.encode() in dav.files.values()
        for kindle in (pw2, pw3, kv):
            kindle.sync()
            row, = [b for b in kindle.require("shelf") if b["bookUrl"] == OTHER_URL]
            assert row.get("remoteFile"), row
            received = kindle.require("transfer_webdav_book", config=kindle.config, progress=kindle.progress,
                                      id=row["id"], binding=row["bindingId"], upload=False)
            assert received["status"] == "downloaded", received
            assert "邮船" in kindle.require("content", source="local-book", url=OTHER_URL+"/0")["body"]
        assert "name" not in phone(dav, "remove", id=OTHER_URL)
        for kindle in (pw2, pw3, kv):
            kindle.sync()
            assert not any(b["bookUrl"] == OTHER_URL for b in kindle.require("shelf"))
        assert phone(dav, "restore", id=OTHER_URL)["name"] == "星港样书"
        for kindle in (pw2, pw3, kv):
            kindle.sync()
            assert any(b["bookUrl"] == OTHER_URL for b in kindle.require("shelf"))
        before = dict(dav.files)
        assert len(phone(dav, "sync")["marks"]) == 2
        assert len(phone(dav, "sync")["marks"]) == 2
        assert before == dav.files, set(k for k in dav.files if before.get(k) != dav.files[k])
        print("Android -> Kindle: TXT download, removal, restore, no duplicate writes", flush=True)
        cover_and_removal(kv, dav)
        good = dav.files[LIBRARY]
        bad = good + b" unexpected trailer"
        try:
            dav.files[LIBRARY] = bad
            still_local = phone(dav, "sync", expect=False)
            assert dav.files[LIBRARY] == bad
            check_position(still_local, 0)
        finally:
            dav.files[LIBRARY] = good
        print("Corrupt library rejected, remote bytes and local position retained", flush=True)
        phone(dav, "sync")
        if args.ui:
            control("我的", tap=True)
            control("WebDAV", tap=True)
            snap("android-webdav")
            control("测试连接", tap=True)
            control("WebDAV 连接正常，未更改云端内容")
            control("返回", tap=True)
            control("书架", tap=True)
            snap("android-shelf")
            control(NAME, tap=True)
            menu()
            snap("android-reader")
            control("书签与笔记", tap=True)
            snap("android-marks")
            control("关闭", tap=True)
            # The closing dialog can still consume taps. Wait for the reading
            # surface before sending exactly one edge tap per single-page chapter.
            control("第一章 夜航")
            before = len(dav.calls)
            for chapter in ("第二章 钟楼", "第三章 归帆"):
                adb("shell", "input", "tap", "732", "805")
                control(chapter)
            menu()
            control("添加书签", tap=True)
            control("移除书签")
            control("书架", tap=True)
            until = time.monotonic()+12
            while time.monotonic()<until:
                if all(any(m=="PUT" and p==path and s<300 for m,p,s in dav.calls[before:])
                       for path in (PROGRESS, ANNOTATIONS)):
                    break
                time.sleep(.2)
            else:
                raise AssertionError(dav.calls[before:])
            for kindle in (pw2, pw3, kv):
                kindle.sync()
                assert kindle.position()["chapter"] == URL+"/2"
                assert len(kindle.marks()) == 3
            print("Automatic cold start, pin, UI bookmark, chapter change and shelf return passed", flush=True)
        print("PASS", len(dav.calls), "loopback DAV operations", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True, metavar=("PW2","KPW3","KV"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--ui", action="store_true")
    run(parser.parse_args())
