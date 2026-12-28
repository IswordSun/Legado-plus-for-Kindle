"""Exercise cover editing through LegadoLab and the real Android document picker.

Use only the isolated AVD, synthetic DAV account and generated TXT book.
The replay bridge sets up the account and book but performs no cover edits.
"""
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
import secrets
import time

from PIL import Image

from android_covers_replay import EDITS, thumbnail
from android_groups_replay import initialize
from android_groups_ui import (BOOK, IMPORTED, OTHER, OTHER_URL, PACKAGE, SAMPLE, adb,
                               cards, control, launch, nodes, phone, press, reverse, server, tap)
from android_sources_file import picker_buttons

OUT = Path(".build/lifecycle-evidence/android-covers")
ART = Path(__file__).resolve().parents[1] / "device/assets/document-cover-v3.png"


def pick(name):
    # Image grids can expose only a "Preview the file …" action. Switch the
    # Downloads root to list mode and tap only the exact generated title.
    steps = [
        ("Show roots", "显示根目录", "Show navigation drawer", "显示导航抽屉"),
        ("Downloads", "下载内容", "下载"),
        ("List view", "列表视图", "列表显示"),
    ]
    step = 0
    end = time.monotonic() + 30
    while time.monotonic() < end:
        choices = picker_buttons()
        if step != 1 and name in choices:
            adb("shell", "input", "tap", *choices[name])
            return
        if step < len(steps):
            point = next((choices[k] for k in steps[step] if k in choices), None)
            if point:
                adb("shell", "input", "tap", *point)
                step += 1
                time.sleep(.65)
                continue
        time.sleep(.25)
    raise AssertionError(("Generated picture missing from picker", step))


@contextmanager
def picture(raw):
    name = "LP" + secrets.token_hex(3) + ".png"
    path = "/sdcard/Download/" + name

    def scan():
        adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
            "-d", "file://" + path)

    adb("shell", "-T", f"set -C; cat >{path}", data=raw)
    try:
        assert adb("exec-out", "cat", path) == raw
        scan()
        yield name
    finally:
        # Only remove our own generated picker item. This also verifies the
        # editor did not overwrite or alter the selected source file.
        assert adb("exec-out", "cat", path) == raw
        adb("shell", "rm", path)
        scan()


def snap(name):
    time.sleep(.5)
    frame = adb("exec-out", "screencap", "-p")
    (OUT / f"ui-{name}.png").write_bytes(frame)
    return frame


def tile(name):
    # Sample the interior of the actual clickable tile, not a fixed shelf
    # position. An editor that only updates its preview must fail this check.
    x, y = map(int, cards(IMPORTED)[IMPORTED][1])
    with Image.open(BytesIO(snap(name))) as im:
        return [im.getpixel((x+dx, y+dy))[:3] for dy in range(-24, 25, 8) for dx in range(-24, 25, 8)]


def edit():
    press(IMPORTED, hold=True)
    tap("更换封面")
    control("当前封面")


def remote(dav):
    with dav.lock:
        changes = json.loads(dav.files.get(EDITS, b"{}"))
    assert set(changes) <= {BOOK}, changes
    return changes.get(BOOK)


def wait(dav, after=0):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        row = remote(dav)
        if row and row["revision"] > after:
            return row
        time.sleep(.2)
    raise AssertionError((row, dav.calls[-8:]))


def exercise(dav):
    phone(dav, "connect", auto=True, library=True)
    phone(dav, "import", id=OTHER_URL, raw=OTHER)
    original = tile("original")
    press(SAMPLE, hold=True)
    control("移出书架")
    assert "更换封面" not in {node.get("text") for node, _ in nodes()}
    tap("取消")
    press(IMPORTED, hold=True)
    control("置顶书籍")
    control("移入分组")
    control("移出书架")
    snap("menu")
    tap("更换封面")
    control("选择图片")
    snap("editor")
    tiny = BytesIO()
    Image.new("RGB", (1, 1)).save(tiny, "PNG")
    with picture(tiny.getvalue()) as name:
        tap("选择图片")
        pick(name)
        control("封面的宽和高至少需要 2 像素")
        snap("invalid")
    with picture(ART.read_bytes()) as name:
        tap("选择图片")
        pick(name)
        control("新封面")
        tap("取消")
        assert tile("cancelled") == original
        assert remote(dav) is None
        print("PASS sample excluded, existing actions retained, invalid image and preview cancellation")

        edit()
        tap("选择图片")
        pick(name)
        control("重新选择")
        control("保存封面")
        snap("preview")
        try:
            for size, label in (("690x1430", "compact"), ("1430x690", "landscape")):
                adb("shell", "wm", "size", size)
                control("新封面")
                control("保存封面")
                snap(label)
        finally:
            adb("shell", "wm", "size", "840x1640")
        control("新封面")
        assert remote(dav) is None
        tap("保存封面")
        change = wait(dav)
        raw = thumbnail(dav, change["value"])
        with Image.open(BytesIO(raw)) as im:
            assert im.mode == "L" and im.height == 540 and im.width < im.height
        custom = tile("saved")
        assert custom != original
    print("PASS rotated preview and confirmed shelf change, automatic WebDAV grayscale thumbnail")

    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    assert tile("relaunch") == custom
    edit()
    tap("恢复原封面")
    control("确认恢复")
    snap("reset")
    tap("取消")
    assert tile("keep") == custom
    assert remote(dav) == change
    edit()
    tap("恢复原封面")
    tap("确认恢复")
    assert wait(dav, change["revision"])["value"] is None
    assert tile("restored") == original
    print("PASS restart without the picker file, cancelled reset, confirmed reset and DAV revision")


if __name__ == "__main__":
    initialize()
    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        try:
            exercise(dav)
        finally:
            adb("shell", "am", "force-stop", PACKAGE)
