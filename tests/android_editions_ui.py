"""A clean LegadoLab install can switch to its other cloud edition without searching."""
from pathlib import Path
import time

from android_groups_ui import PACKAGE, adb, cards, launch, nodes, press, tap
from android_illustrated_ui import displayed
from android_sources_replay import initialize, phone, reverse, server
from android_switch_replay import BOOK, GROUP, configure, editions, seed, shelf, switch

OUT = Path(".build/lifecycle-evidence/android-editions")


def snap(label):
    time.sleep(.4)
    (OUT / f"{label}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def test(dav):
    a, b, _, _, group = seed(dav)
    assert switch(dav, a, b)["id"] == b.mobile
    phone(dav, "sync")
    editions(dav, a, b, 1, a, b)
    initialize()
    start = len(dav.visits)
    phone(dav, "connect", auto=False, groups=True, sources=True)
    phone(dav, "sync", id=b.mobile)
    shelf(dav, b, group)
    assert len(dav.visits) == start
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(GROUP)
    cards(BOOK)
    snap("restored")
    press(BOOK)
    displayed("5 / 7", "备用源补录了章首", "灯塔")
    snap("restored-reading")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    press(BOOK, hold=True)
    tap("更换书源")
    displayed("已关联版本", "云端 · 联网读取目录", "按书名搜索其他版本")
    snap("linked")
    start = len(dav.visits)
    tap("first")
    displayed("云端新进度", "2 / 4", "打开云端进度")
    snap("confirm")
    assert dav.visits[start:] == ["/shared/toc"], dav.visits[start:]
    print("PASS joined the previously linked editions on a clean install and requested only the catalogue")
    tap("打开云端进度")
    displayed("2 / 4", "灯塔")
    snap("reading")
    assert dav.visits[start:] == ["/shared/toc", "/first/chapter-2"], dav.visits[start:]
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    shelf(dav, a, group)
    phone(dav, "sync")
    editions(dav, a, a, 2, a, b)
    assert not dav.leaks
    print("PASS explicit confirmation fetched one chapter and published one choice, group and pin unchanged")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        configure(dav)
        try:
            test(dav)
        except Exception:
            snap("failed")
            print([n.get("text") for n, _ in nodes() if n.get("text")])
            raise
