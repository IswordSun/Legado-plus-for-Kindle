"""Magnification and transformed SVG links on the isolated Android emulator."""
import time
from io import BytesIO
from PIL import Image, ImageChops
from android_companion_replay import PACKAGE
from android_groups_ui import adb, cards, control, press, tap
from android_layout_guest import make_book
from android_layout_replay import capture, linked_book, NAMES, OUT
from android_reader_find_formats import add
from android_page_turn_ui import touch
from android_reader_find_ui import wait_for, text
from android_sources_replay import initialize, phone, reverse, server


def rotate(direction):
    adb("shell", "wm", "user-rotation", "lock", str(direction))
    time.sleep(1.3)


def twice(x, y):
    # Stay between Android's minimum and maximum double-tap intervals.
    adb("shell", f"input tap {x} {y}; sleep 0.09; input tap {x} {y}")
    time.sleep(.6)


def raster_sizes():
    paths = adb("shell", "run-as", PACKAGE, "find", "app_books", "-name", "'fxl-v3-0-*-1.png'")
    return {Image.open(BytesIO(adb("exec-out", "run-as", PACKAGE, "cat", path))).size
            for path in paths.decode().splitlines()}


def box(image):
    # Only the book's link is solid black inside the landscape reading area.
    w, h = image.size
    mask = image.convert("L").point(lambda p: 255 if p < 8 else 0)
    rect = mask.crop((10, 90, w-10, h-110)).getbbox()
    assert rect, "missing link"
    x, y, r, b = rect
    return ((x+r)//2+10, (y+b)//2+90, r-x, b-y)


def run():
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    before = adb("shell", "wm", "user-rotation").decode().split()
    try:
        with server() as dav, reverse(dav.server_port):
            phone(dav, "connect", auto=False)
            key = add(dav, "epub", linked_book(), 5)
            dav.offline = True
            calls = len(dav.calls)
            rotate(0)
            press(NAMES["mixed"])
            control("1 / 5")
            rotate(1)
            control("1–2 / 5")
            base = capture("zoom-fit")
            initial = raster_sizes()
            x, y, w, h = box(base)
            print("fit", x, y, w, h)
            touch(820, 420)
            control("放大")
            capture("zoom-menu")
            tap("放大")
            control("1–2 / 5")
            # Move the right-hand link to the left half. A fling here must
            # pan without changing the chapter or choosing the wrong leaf.
            adb("shell", "input", "swipe", "1260", "270", "740", "565", "340")
            control("1–2 / 5")
            enlarged = capture("zoom-pan")
            a, b, c, d = box(enlarged)
            print("enlarged", a, b, c, d)
            extra = raster_sizes() - initial
            assert len(extra) == 1, (initial, extra)
            dw, dh = next(iter(extra))
            assert base.width < dw <= 4096 and dw * dh <= 18 * 1024**2 // 8
            print("PASS higher resolution spread", initial, extra)
            assert a < base.width//2 < x and abs(c-2*w) < 5 and abs(d-2*h) < 5
            touch(a, b)
            wait_for("target", lambda ui: "3 / 5 章" in text(ui))
            adb("shell", "input", "keyevent", "BACK")
            control("1–2 / 5")
            returned = capture("zoom-return")
            crop = (10, 85, base.width-10, base.height-105)
            assert not ImageChops.difference(enlarged, returned).crop(crop).getbbox()
            print("PASS transformed link and pixel-identical return")
            touch(820, 420)
            tap("添加书签")
            tap("右页 · 第 2 页　添加书签")
            control("移除书签")
            tap("还原")
            control("1–2 / 5")
            assert not ImageChops.difference(base, capture("zoom-reset")).crop(crop).getbbox()
            twice(1100, 480)
            control("2 / 5")
            twice(820, 420)
            control("1–2 / 5")
            touch(820, 420)
            tap("放大")
            control("1–2 / 5")
            twice(820, 420)
            control("1–2 / 5")
            assert not ImageChops.difference(base, capture("zoom-double-reset")).crop(crop).getbbox()
            print("PASS double-tap switches layout at 1x and resets when enlarged")
            touch(820, 420)
            tap("放大")
            control("1–2 / 5")
            touch(820, 420)
            tap("下一页")
            wait_for("flow page", lambda ui: "3 / 5 章" in text(ui))
            touch(820, 420)
            control("阅读排版")
            tap("书架")
            cards(NAMES["mixed"])
            record = phone(dav, "snapshot", id=key)
            assert record["position"]["chapter"] == key+"/2", record
            assert [mark["index"] for mark in record["marks"]] == [1], record
            assert len(dav.calls) == calls
            print("PASS reset, explicit turn to prose, offline anchor, no network")
    finally:
        adb("shell", "wm", "user-rotation", *before)


def rtl():
    initialize()
    before = adb("shell", "wm", "user-rotation").decode().split()
    try:
        with server() as dav, reverse(dav.server_port):
            phone(dav, "connect", auto=False)
            add(dav, "epub", make_book("rtl"), 5)
            dav.offline = True
            calls = len(dav.calls)
            rotate(0)
            press(NAMES["rtl"])
            control("1 / 5")
            touch()
            tap("放大")
            control("1 / 5")
            rotate(1)
            control("1–2 / 5")
            touch(820, 420)
            tap("放大")
            control("1–2 / 5")
            adb("shell", "input", "swipe", "450", "420", "1210", "420", "190")
            control("1–2 / 5")
            touch(110, 405)
            tap("还原")
            control("1–2 / 5")
            adb("shell", "input", "swipe", "450", "420", "1210", "420", "190")
            control("3 / 5")
            adb("shell", "input", "swipe", "1210", "420", "450", "420", "190")
            control("1–2 / 5")
            assert len(dav.calls) == calls
            print("PASS single page, rotation, RTL pan, edge tap and both swipe directions")
    finally:
        adb("shell", "wm", "user-rotation", *before)


if __name__ == "__main__":
    run()
    rtl()
