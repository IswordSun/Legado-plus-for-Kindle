"""Operate the real shelf, offline panel and Android document picker in LegadoLab."""
from base64 import b64decode
from pathlib import Path
import time

from android_downloads_replay import local
from android_export_edges import serial
from android_groups_ui import adb, cards, control, launch, nodes, press, tap, PACKAGE
from android_sources_file import picker_buttons
from android_sources_replay import initialize, phone, reverse, server
from source_replay import BOOK

OUT = Path(".build/lifecycle-evidence/android-offline-export")


def snap(name):
    time.sleep(.35)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def picker(name, cancel=False):
    end = time.monotonic() + 18
    while time.monotonic() < end:
        options = picker_buttons()
        save = next((pt for key, pt in options.items() if key.lower() in ("save", "保存")), None)
        if save and name in options:
            if cancel:
                adb("shell", "input", "keyevent", "KEYCODE_BACK")
                time.sleep(.6)
                if name in picker_buttons():  # First press can just hide the IME.
                    adb("shell", "input", "keyevent", "KEYCODE_BACK")
            else:
                assert any(k in options for k in ("Downloads", "下载", "下载内容")), options
                adb("shell", "input", "tap", *save)
            return
        time.sleep(.2)
    raise AssertionError((name, options))


def test(dav, site):
    # Keep previous exports intact when running several times on the same AVD.
    title = BOOK + "·" + str(site.server_port)
    book = serial(dav, site, title)
    phone(dav, "online", action="illustrations", id=book.mobile, index=0, repair=True)
    site.site_down = True
    calls, visits = len(dav.calls), len(site.visits)
    expected = {fmt: phone(dav, "online", action="export", id=book.mobile, format=fmt)["result"]
                for fmt in ("epub", "txt")}
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    cards(title)
    press(title, hold=True)
    control("导出书籍")
    snap("menu")
    tap("导出书籍")
    control("开始导出")
    snap("formats")
    tap("开始导出")
    control("已整理 1 / 2 章")
    control("插图 4 处 · 缺图 1 处")
    snap("preview")
    try:
        for size, tag in [("690x1430", "compact"), ("1430x690", "landscape")]:
            adb("shell", "wm", "size", size)
            control("已整理 1 / 2 章")
            shown = {n.get("text") for n, _ in nodes()}
            assert {"选择保存位置", "取消"} <= shown, shown
            snap(tag)
    finally:
        adb("shell", "wm", "size", "840x1640")
    tap("选择保存位置")
    picker(expected["epub"]["name"], cancel=True)
    control("已取消保存")
    assert not local("ls", "-1", "cache/offline-export").strip()
    snap("cancelled")
    print("PASS shelf, compact/landscape preview and cancellation released the stage")
    for fmt in ("epub", "txt"):
        if fmt == "txt":
            press(title, hold=True)
            tap("离线阅读")
            control("导出书籍")
            snap("offline")
            tap("导出书籍")
            tap("TXT")
        tap("开始导出")
        control("已整理 1 / 2 章")
        data = expected[fmt]
        name = data["name"]
        assert name == title + "（部分缓存）." + fmt, name
        directory = "/sdcard/Download/"
        assert name not in adb("shell", "ls", "-1", directory).decode().splitlines()
        snap("ready-" + fmt)
        tap("选择保存位置")
        picker(name)
        control("已保存")
        snap("saved-" + fmt)
        tap("完成")
        assert adb("exec-out", "cat", directory+name) == b64decode(data["data"])
        assert not local("ls", "-1", "cache/offline-export").strip()
        print("PASS", fmt, "system picker saved the exact offline export")
    assert len(dav.calls) == calls and len(site.visits) == visits and not site.leaks
    print("PASS no source requests or WebDAV writes, both previews matched files in Downloads")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        try:
            test(dav, site)
        except Exception:
            snap("failed")
            print([n.get("text") for n, _ in nodes() if n.get("text")])
            raise
