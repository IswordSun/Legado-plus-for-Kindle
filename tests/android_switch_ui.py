"""Drive Android's real edition chooser against the disposable switch fixtures."""
from pathlib import Path
import time

from android_groups_ui import PACKAGE, adb, cards, control, launch, nodes, press, tap
from android_illustrated_ui import displayed
from android_sources_replay import initialize, phone, reverse, server
from android_switch_edges import move
from android_switch_replay import BOOK, GROUP, configure, seed, shelf


OUT = Path(".build/lifecycle-evidence/android-source-switch")


def snap(label):
    time.sleep(.32)
    (OUT / f"{label}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def open_panel():
    press(BOOK, hold=True)
    tap("更换书源")
    control("按书名搜索其他版本")


def test(dav):
    first, second, _, _, group = seed(dav)
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(GROUP)
    cards(BOOK)
    open_panel()
    snap("sources")
    tap("third")
    tap("版本 1")
    control("未能唯一匹配，请手选章节")
    snap("ambiguous")
    tap("手选章节")
    tap("另一封信")
    displayed("已选章节", "2 / 2", "从章首开始")
    snap("manual")
    tap("取消")
    assert "/third/chapter-2" not in dav.visits
    print("PASS manual preview cancelled before requesting a chapter")

    open_panel()
    tap("second")
    tap("版本 1")
    displayed("尝试续读原段落", "5 / 7")
    snap("confirm")
    try:
        for size, tag in [("690x1430", "compact"), ("1430x690", "landscape")]:
            adb("shell", "wm", "size", size)
            time.sleep(.7)
            control("确认更换")
            control("手选章节")
            if tag == "landscape":
                displayed("当前章节", "匹配章节", "5 / 7", "2 / 4")
            snap(tag)
    finally:
        adb("shell", "wm", "size", "840x1640")
        time.sleep(.7)
    assert "/second/chapter-5" not in dav.visits
    dav.blocked = "/second/chapter-5"
    tap("确认更换")
    control("重试")
    snap("failed-fetch")
    assert dav.blocked in dav.visits
    dav.blocked = ""
    tap("重试")
    displayed("5 / 7", "备用源补录了章首", "灯塔")
    snap("reading-second")
    print("PASS resized review retained its choice, a failed fetch retried into B5")

    dav.site_down = True
    visits = dav.visits.copy()
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    open_panel()
    control("本机版本")
    snap("offline")
    tap("first")
    displayed("2 / 4", "本机版本")
    tap("确认更换")
    displayed("2 / 4", "灯塔")
    snap("reading-first")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    shelf(dav, first, group)
    assert dav.visits == visits and not dav.leaks and second.mobile != first.mobile
    print("PASS returned to the cached edition with no requests and the same folder and pin")

    dav.site_down = False
    phone(dav, "sync")
    move(dav, second, 5)
    phone(dav, "sync")
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(GROUP)
    open_panel()
    tap("second")  # First occurrence is the local edition.
    shown = displayed("云端新进度", "6 / 7", "打开云端进度")
    assert "手选章节" not in shown
    snap("cloud")
    visits = len(dav.visits)
    tap("打开云端进度")
    displayed("6 / 7", "海风", "远处")
    snap("reading-cloud")
    assert dav.visits[visits:] == ["/second/chapter-6"] and not dav.leaks
    print("PASS explicitly confirmed and fetched the missing peer chapter through the shelf UI")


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
