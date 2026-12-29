"""Preview and confirm PDF search results offline, then resume on Kindle guests."""
import argparse
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import time

from PIL import Image
from android_companion_replay import reverse
from android_folio_replay import COLORS, local, pdf, Sheets
from android_groups_replay import initialize
from android_groups_ui import adb, control, press, tap
from android_page_turn_ui import touch
from android_page_zoom import rotate
from android_reader_find_ui import wait_for, text, enter
from android_webdav_guest import server, device
from android_webdav_replay import phone

OUT = Path(".build/lifecycle-evidence/android-pdf-find")


def screen(name, page=None, marked=False):
    time.sleep(.6)
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(raw)
    if page is None:
        return
    image = Image.open(BytesIO(raw)).convert("RGB")
    # At fit width in landscape the highlight can cover the center pixel.
    colors = image.getcolors(image.width*image.height)
    assert any(n > 100000 and max(abs(a-b) for a,b in zip(rgb, COLORS[page])) <= 4
               for n,rgb in colors), name
    count = sum(n for n, (r,g,b) in colors
                if r > 235 and 180 < g < 245 and b < 185)
    assert (count > 500 if marked else count == 0), (name, count)


def search(reuse=False):
    touch()
    tap("全书查找")
    if not reuse:
        enter("输入要查找的内容", "harbour")
        tap("查找")
    wait_for("PDF hits", lambda tree: all(x in text(tree) for x in
             ("找到 2 处", "已查 3 / 3 页", "1 页无文字", "Harbour 2")))
    screen("results")
    tap("Harbour 2")
    control("返回原处")


def run(args):
    initialize()
    OUT.mkdir(exist_ok=True, parents=True)
    before = adb("shell", "wm", "user-rotation").decode().split()
    with ExitStack() as stack:
        stack.callback(adb, "shell", "wm", "user-rotation", *before)
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        phone(dav, "connect", auto=True)
        raw = pdf()
        uid, _ = local(dav, "pdf", raw)
        phone(dav, "connect", auto=False)
        dav.offline = True
        calls = len(dav.calls)
        rotate(0)
        press("Harbour Test")
        control("1 / 3")
        touch(760,800)
        control("2 / 3")
        touch(760,800)
        control("3 / 3")
        search()
        screen("second", 1, True)
        tap("上一处")
        control("结果 1/2")
        screen("first", 0, True)
        tap("返回原处")
        control("3 / 3")
        screen("returned", 2)
        print("PASS preview, previous and return to image-only page")
        touch()
        tap("页面")
        tap("裁剪白边")
        tap("适合宽度")
        tap("应用")
        control("3 / 3")
        search(reuse=True)
        screen("crop", 1, True)
        rotate(1)
        control("返回原处")
        screen("rotated", 1, True)
        tap("结束查找")
        control("2 / 3")
        screen("accepted", 1)
        rotate(0)
        control("2 / 3")
        touch()
        tap("书架")
        control("开源阅读plus")
        saved = phone(dav, "snapshot", id=uid)["position"]
        assert saved["offset"] == 0 and saved["chapter"] == uid+"/1", saved
        assert len(dav.calls) == calls
        print("PASS crop, rotation, offline confirmation and zero text offset")
        dav.offline = False
        phone(dav, "connect", auto=True)
        phone(dav, "sync", id=uid)
        for port in args.ports:
            guest = stack.enter_context(device(port, args.key, args.worker, dav))
            book = Sheets(guest, "pdf", raw, "Harbour Test", args.worker.parent/"kindle-pages")
            book.receive()
            book.assert_position(1)
            print("PASS resume PDF page 2", port)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    run(parser.parse_args())
