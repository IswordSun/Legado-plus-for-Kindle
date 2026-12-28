"""Transfer a synthetic offline serial through LegadoBox on a disposable emulator.

Use KL_PLUS_LAB=1, one of pw2/pw3/kv, and the local simulator PIN on stdin.
The guest starts with an empty scratch shelf and a real import worker.
"""
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
import socketserver
import sys
import threading
import time

from android_box_notes_ui import Link, PORTS, pair, visible
from android_downloads_replay import local
from android_export_edges import serial
from android_groups_ui import IMPORTED, OTHER, OTHER_URL, PACKAGE, adb, launch, tap, verify_emulator
from android_online_replay import PHONE_NOTE, QUOTES
from android_reader_find_ui import text, wait_for
from android_sources_replay import phone, reverse, server

OUT = Path(".build/lifecycle-evidence/android-box-export")
TITLE = "灯塔来信"


def snap(model, name):
    time.sleep(.25)
    (OUT / f"{model}-{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def clean():
    assert not local("ls", "-1", "cache/offline-export").strip()


def open_sender(model):
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("Kindle")
    visible("Lab " + model.upper())
    tap("传书到 Kindle")


def rotate_preview(model):
    try:
        adb("shell", "wm", "size", "1430x690")
        visible("发送到 Kindle", "取消", "已整理 1 / 2 章", "Lab " + model.upper(), "收件箱同名文件会被替换")
        snap(model, "landscape")
    finally:
        adb("shell", "wm", "size", "840x1640")


def visibility(model, dav, site):
    book = serial(dav, site, TITLE)
    phone(dav, "import", id=OTHER_URL, raw=OTHER)
    open_sender(model)
    visible(IMPORTED, "TXT", absent=(TITLE, "整理连载"))
    tap(IMPORTED)
    visible("发送到 Lab " + model.upper(), IMPORTED + ".txt")
    tap("取消")
    adb("shell", "am", "force-stop", PACKAGE)
    phone(dav, "online", action="illustrations", id=book.mobile, index=0, repair=True)
    phone(dav, "remove", id=OTHER_URL)
    open_sender(model)
    visible(TITLE, "整理连载", absent=(IMPORTED,))
    tap(TITLE)
    tap("整理章节")
    visible("发送到 Kindle", "插图 4 处 · 缺图 1 处")
    snap(model, "portrait")
    rotate_preview(model)
    tap("取消")
    visible("整理连载", absent=("发送到 Kindle",))
    clean()
    adb("shell", "am", "force-stop", PACKAGE)
    phone(dav, "remove", id=book.mobile)
    open_sender(model)
    visible("手机上暂无可发送的书", absent=(TITLE, IMPORTED))
    print("PASS original file confirmation, uncached serial, removed local and online books")


def transfer(model, dav, site, offline, full_disk):
    book = serial(dav, site, TITLE)
    phone(dav, "online", action="illustrations", id=book.mobile, index=0, repair=True)
    before = phone(dav, "edit", id=book.mobile, index=0, quote=QUOTES[0], note=PHONE_NOTE)
    site.site_down = True
    calls, visits = len(dav.calls), len(site.visits)
    for fmt in ("epub", "txt"):
        item = phone(dav, "online", action="export", id=book.mobile, format=fmt)["result"]
        print("EXPECTED", fmt, sha256(b64decode(item["data"], validate=True)).hexdigest())
    open_sender(model)
    visible(TITLE, "整理连载")
    snap(model, "list")

    def preview(fmt="epub"):
        tap(TITLE)
        if fmt == "txt":
            tap("TXT")
        tap("整理章节")
        visible("已整理 1 / 2 章", "已跳过 1 章", "Lab " + model.upper(),
                "部分缓存）." + fmt, "发送到 Kindle", absent=("选择保存位置",))
        if fmt == "epub":
            visible("插图 4 处 · 缺图 1 处")
        snap(model, fmt)

    if full_disk:
        preview()
        tap("发送到 Kindle")
        visible("Kindle 可用空间不足", "完成", absent=("已导入",))
        snap(model, "full-disk")
        tap("完成")
        clean()
        assert not dav.calls[calls:] and not site.visits[visits:]
        print("PASS full disk, specific receipt, stage removed")
        return

    if model == "pw2":
        preview()
        rotate_preview(model)
        tap("取消")
        visible("整理连载")
        clean()
        preview()
        offline.set()
        try:
            tap("发送到 Kindle")
            visible("未能连接", "完成")
            snap(model, "offline")
            tap("完成")
            clean()
        finally:
            offline.clear()
        print("PASS preview cancellation and disconnected target")

    for i, fmt in enumerate(("epub", "txt", "epub")):
        preview(fmt)
        tap("发送到 Kindle")
        result = wait_for("import receipt", lambda tree: "完成" in text(tree), timeout=65)
        snap(model, "receipt-" + str(i))
        assert ("已导入" if i < 2 else "已在 Kindle 书架中") in text(result), text(result)
        tap("完成")
        clean()
        print("PASS", model, fmt, "imported" if i < 2 else "deduplicated")
    assert not dav.calls[calls:] and not site.visits[visits:]
    adb("shell", "am", "force-stop", PACKAGE)
    snap_after = phone(dav, "snapshot", id=book.mobile)
    assert snap_after["position"] == before["position"] and snap_after["marks"] == before["marks"]
    print("PASS offline only, no DAV writes, unchanged position and annotations")


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("requires KL_PLUS_LAB=1 and assertions")
    model, *options = sys.argv[1:]
    assert options in ([], ["--full-disk"], ["--visibility"])
    pin = sys.stdin.read().strip()
    verify_emulator()
    OUT.mkdir(parents=True, exist_ok=True)
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Link) as relay:
        relay.daemon_threads = True
        relay.port = PORTS[model]
        relay.offline = threading.Event()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        try:
            with reverse(relay.server_address[1]), server(nutstore=True) as dav, server() as site, \
                    reverse(dav.server_port), reverse(site.server_port):
                pair(model, pin, relay.server_address[1])
                if "--visibility" in options:
                    visibility(model, dav, site)
                else:
                    transfer(model, dav, site, relay.offline, "--full-disk" in options)
        finally:
            relay.shutdown()
