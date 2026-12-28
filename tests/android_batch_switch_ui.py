"""Exercise shelf batch actions on the disposable LegadoLab Android emulator."""
from pathlib import Path
import re
from threading import Event
import time

from android_batch_switch_replay import BatchSite, GROUP, TITLES, seed_batch
from android_groups_ui import PACKAGE, adb, cards, control, launch, nodes, press, tap
from android_illustrated_ui import displayed
from android_sources_replay import initialize, phone, reverse, server


OUT = Path(".build/lifecycle-evidence/android-batch-switch")


def snap(name):
    time.sleep(.3)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def check(dav):
    cases, group = seed_batch(dav, ("read", "failed", "fresh", "same"))
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(GROUP)
    cards(TITLES["read"])
    tap("管理")
    tap("全选")
    control("批量换源")
    snap("selection")
    tap("批量换源")
    tap("搜索书源或分组")
    adb("shell", "input", "text", "seco")
    adb("shell", "input", "keyevent", "KEYCODE_ENTER")
    shown = displayed("second", "已选 4 本")
    assert "first" not in shown, shown
    snap("sources")
    tap("second")
    tap("取消")
    control("全不选")
    assert not dav.visits
    print("PASS search and cancellation keep selection without fetching a book")

    tap("批量换源")
    tap("second")
    try:
        for size, tag in [("690x1430", "compact"), ("1430x690", "landscape")]:
            adb("shell", "wm", "size", size)
            time.sleep(.7)
            control("开始换源")
            displayed("目标书源", "second", "确认换源")
            width = int(size.split("x")[0])
            # A matching text node can still have its right half off the screen.
            bounds = {node.get("text"): list(map(int, re.findall(r"-?\d+", node.get("bounds"))))
                      for node, _ in nodes()}
            for label in ("取消", "开始换源"):
                left, _, right, _ = bounds[label]
                assert 0 < left < right < width, (size, label, bounds[label])
            snap(tag)
    finally:
        adb("shell", "wm", "size", "840x1640")
        time.sleep(.7)
    control("开始换源")
    snap("confirm")
    assert not dav.visits
    pending, release = Event(), Event()

    class SlowBook(BatchSite):
        def do_GET(self):
            if self.path == "/second/read/chapter-5":
                pending.set()
                release.wait(15)
            super().do_GET()

    dav.RequestHandlerClass = SlowBook
    try:
        tap("开始换源")
        assert pending.wait(8), dav.visits
        control("本书后停止")
        snap("progress")
        tap("本书后停止")
    finally:
        release.set()
    displayed("换源结果", "已更换 1", "未处理 3")
    assert dav.queries == [("second", TITLES["read"])], dav.queries
    snap("stopped")
    tap("重试未完成")
    displayed("换源结果", "已更换 2", "失败 1", "跳过 1", "保留未读状态")
    snap("failure")
    assert ("GET", dav.blocked, 503) in dav.calls
    assert sorted(dav.queries) == sorted(("second", TITLES[k]) for k in ("read", "fresh", "failed"))
    print("PASS compact and landscape bounds, stop after one, resume only pending books")

    dav.blocked = ""
    dav.queries.clear()
    tap("重试失败项")
    shown = displayed("换源结果", "已更换 3", "失败 0", "跳过 1")
    assert "重试" not in shown
    assert dav.queries == [("second", TITLES["failed"])], dav.queries
    snap("result")
    tap("完成")
    control("管理")
    cards(TITLES["read"])
    snap("group")
    row = phone(dav, "folders")
    folder, = row["groups"]
    assert folder["id"] == group and folder["pinned"] and row["pinned"] == [cases["read"][1].mobile]
    assert sorted(folder["members"]) == sorted(b.mobile for a, b in cases.values())
    assert not dav.leaks
    print("PASS only the HTTP 503 book retried, returned to the original pinned group")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        try:
            check(dav)
        except Exception:
            snap("failed")
            print([n.get("text") for n, _ in nodes() if n.get("text")])
            raise
