"""Verify PDF navigation, local page settings and CBZ gestures on disposable LegadoLab."""
from io import BytesIO
import time
from PIL import Image

from android_folio_replay import OUT, check_pixels, comic, local, pdf
from android_groups_replay import initialize
from android_groups_ui import adb, control, press, tap, PACKAGE
from android_page_turn_ui import touch
from android_page_zoom import rotate
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server
from android_companion_replay import reverse, ENTRY
from android_webdav_replay import phone


def screen(tag):
    time.sleep(.7)
    png = adb("exec-out", "screencap", "-p")
    (OUT / (tag+".png")).write_bytes(png)
    return Image.open(BytesIO(png)).convert("RGB")


def width(frame):
    # Non-white page row through the flat middle of each synthetic plate.
    row = [x for x in range(frame.width) if max(frame.getpixel((x, frame.height//2))) < 190]
    return max(row)-min(row)+1 if row else 0


def run():
    initialize()
    OUT.mkdir(exist_ok=True, parents=True)
    before = adb("shell", "wm", "user-rotation").decode().split()
    try:
        with server() as dav, reverse(dav.server_port):
            phone(dav, "connect", auto=False)
            original = set(adb("shell", "run-as", PACKAGE, "ls", "-A", "app_books").splitlines())
            for fmt, raw in [("pdf", b"%PDF-1.4\n"), ("cbz", b"bad zip"), ("pdf", comic()), ("cbz", pdf())]:
                local(dav, fmt, raw, ok=False)
            assert original == set(adb("shell", "run-as", PACKAGE, "ls", "-A", "app_books").splitlines())
            print("PASS damaged and mislabeled originals")
            local(dav, "cbz", comic())
            uid, _ = local(dav, "pdf", pdf())
            dav.offline = True
            calls = len(dav.calls)
            rotate(0)
            press("Harbour Test")
            control("1 / 3")
            first = screen("original")
            check_pixels(first, 0)
            touch()
            tap("目录")
            tap("展开Harbour")
            control("Scanned plate")
            screen("outline")
            tap("Scanned plate")
            control("3 / 3")
            check_pixels(screen("scan"), 2)
            touch()
            tap("页面")
            control("裁剪白边")
            screen("panel")
            tap("裁剪白边")
            tap("页码")
            adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", "KEYCODE_DEL", "KEYCODE_2")
            tap("应用")
            control("2 / 3")
            crop = screen("crop")
            check_pixels(crop, 1)
            assert width(crop) > width(first) + 100, (width(crop), width(first))
            rotate(1)
            control("2 / 3")
            landscape = screen("landscape")
            touch(820,420)
            tap("页面")
            tap("适合宽度")
            tap("应用")
            control("2 / 3")
            full = screen("fitted")
            assert width(full)>width(landscape)*1.6, (width(full),width(landscape))
            touch(1500,410)
            control("3 / 3")
            touch(820,420)
            tap("书架")
            rotate(0)
            press("sample")
            control("1 / 3")
            check_pixels(screen("comic"), 0)
            touch()
            tap("页面")
            tree=wait_for("defaults",lambda ui: "裁剪白边" in text(ui))
            states=[n.get("checked") for n,_ in tree if n.get("class")=="android.widget.Switch"]
            assert states==["false","false"], states
            tap("取消")
            control("1 / 3")
            touch(760,800)
            control("2 / 3")
            check_pixels(screen("comic-second"),1)
            touch()
            tap("放大")
            control("2 / 3")
            touch()
            tap("还原")
            control("2 / 3")
            touch()
            tap("书架")
            adb("shell", "am", "force-stop", PACKAGE)
            adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
            press("Harbour Test")
            control("3 / 3")
            touch()
            tap("页面")
            tree=wait_for("saved",lambda ui: "裁剪白边" in text(ui))
            states=[n.get("checked") for n,_ in tree if n.get("class")=="android.widget.Switch"]
            assert states==["true","true"], states
            assert len(dav.calls)==calls, dav.calls[calls:]
            print("PASS PDF outline, jump, crop, fit, rotate, CBZ zoom, local preferences, offline restart", uid)
    finally:
        adb("shell", "wm", "user-rotation", *before)


if __name__ == "__main__":
    run()
