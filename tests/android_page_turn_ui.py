"""Exercise the actual reader on LegadoLab at 840 x 1640 with a synthetic local book."""

from hashlib import sha256
from io import BytesIO
import time

from PIL import Image, ImageChops
from pathlib import Path

from android_groups_replay import initialize, phone
from android_groups_ui import IMPORTED, adb, control, nodes, press, server, tap

OUT = Path(".build/lifecycle-evidence/android-page-turn")
TXT = (
    "第一章 晨霧中的海港\n"
    + "".join(f"{i:02} 港灣的小船，沿著海岸出發。\n" for i in range(1, 46))
    + "第二章 遠航\n天色渐暗，船上的渔火依次亮了起来。\n第三章 歸來\n小船又回到了寧靜的港灣。"
)


def snap(name):
    time.sleep(0.55)
    data = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(data)
    return Image.open(BytesIO(data)).convert("RGB")


def touch(x=420, y=820):
    adb("shell", "input", "tap", str(x), str(y))


def swipe(start, end):
    adb("shell", "input", "swipe", str(start), "820", str(end), "820", "175")


def same(left, right):
    assert not ImageChops.difference(left, right).crop((0, 95, 840, 1530)).getbbox()


def ink_rows(image, x0, x1, y0, y1):
    pixels = image.load()
    rows = [y for y in range(y0, y1) if any(pixels[x, y][1] < 120 for x in range(x0, x1))]
    ranges = []
    for y in rows:
        if not ranges or ranges[-1][1] + 4 < y:
            ranges.append([y, y])
        ranges[-1][1] = y
    return ranges


def check_menu(page, menu, closed):
    assert page.size == (840, 1640)
    diff = ImageChops.difference(page, menu)
    print("overlay body delta", diff.crop((0, 235, 840, 1360)).getbbox())
    print("restored delta", ImageChops.difference(page, closed).crop((0, 95, 840, 1530)).getbbox())
    # The emulator can re-rasterize a composited text layer with up to
    # three levels of edge antialiasing. A shifted glyph changes by > 100.
    middle = diff.crop((0, 235, 840, 1360))
    assert max(high for _, high in middle.getextrema()) <= 3, middle.getbbox()
    assert not ImageChops.difference(page, closed).crop((0, 95, 840, 1530)).getbbox()
    assert diff.crop((110, 1390, 720, 1450)).getbbox()
    band = [y for y in range(1370, 1590) if menu.getpixel((65, y)) == (232, 240, 233)]
    for x in (127, 322, 518, 713):
        split = band[0] + int(len(band) * 0.55)
        icon = ink_rows(menu, x - 57, x + 57, band[0], split)
        label = ink_rows(menu, x - 57, x + 57, split, band[-1] + 1)
        top, gap, base = icon[0][0] - band[0], label[0][0] - icon[-1][1] - 1, band[-1] - label[-1][1]
        print("dock", x, "padding, gap, base", top, gap, base)
        assert top >= 31 and base >= 26 and 1 <= gap <= 19 and abs(top - base) <= 15


def whole_book(second):
    chapter = "1 / 3 章  ·  2 / 3 页"
    whole = "2 / 5 页  ·  40%"
    tap(chapter)
    control(whole)
    same(second, snap("whole"))
    touch()
    tap("书架")
    press(IMPORTED)
    control(whole)
    same(second, snap("whole-reopened"))
    touch()
    tap("设备")
    control("音量键翻页")
    assert any(n.get("checked") == "false" and n.get("text") == "音量键翻页" for n, _ in nodes())
    tap("音量键翻页")
    snap("volume-keys")
    tap("完成")
    # A held key should advance by exactly one page.
    adb("shell", "input", "keyevent", "--longpress", "KEYCODE_VOLUME_DOWN")
    control("3 / 5 页  ·  60%")
    for expected in ("4 / 5 页  ·  80%", "5 / 5 页  ·  100%"):
        adb("shell", "input", "keyevent", "KEYCODE_VOLUME_DOWN")
        control(expected)
    snap("whole-end")
    for expected in ("4 / 5 页  ·  80%", "3 / 5 页  ·  60%", whole):
        adb("shell", "input", "keyevent", "KEYCODE_VOLUME_UP")
        control(expected)
    tap(whole)
    control(chapter)
    same(second, snap("whole-back"))
    print("PASS whole book, resume, both volume keys, long press and chapter boundaries")


def exercise():
    first = snap("one")
    touch(735)
    second = snap("two")
    touch()
    opened = snap("menu")
    labels = {node.get("content-desc") for node, _ in nodes()}
    assert {
        "目录",
        "全书查找",
        "阅读排版",
        "设备",
        "添加书签",
        "书签与笔记",
        "转为简体",
        "已下载",
    } <= labels, labels
    touch()
    check_menu(second, opened, snap("closed"))
    swipe(140, 710)
    same(first, snap("back"))
    swipe(710, 140)
    same(second, snap("forward"))
    touch(735)
    third = snap("three")
    # Count the actually painted rows, ignoring the running header, clock and footer.
    # The two status-bar heights shift the first row. Keep only full-size
    # paragraph text, excluding the smaller header and the larger chapter title.
    rows = [[(a,b) for a,b in ink_rows(frame,115,710,88,1540) if 31 <= b-a <= 39]
            for frame in (first, second, third)]
    counts = [len(group) for group in rows]
    assert counts in ([19, 20, 6], [20, 21, 4]), counts
    # Check the digit pattern across both page breaks, not just row counts.
    numbers = [(frame.crop((121, y0, 141, y0+36)).tobytes(),
                frame.crop((141, y0, 162, y0+36)).tobytes())
               for frame, group in zip((first, second, third), rows) for y0, _ in group]
    assert len(set(numbers)) == 45
    for i,(tens,units) in enumerate(numbers,1):
        assert tens == numbers[max(0, i//10*10-1)][0] and units == numbers[(i-1)%10][1], i
    touch(735)
    control("第二章 遠航")
    snap("next-chapter")
    touch(100)
    control("1 / 3 章  ·  3 / 3 页")
    same(third, snap("return-to-tail"))
    touch(100)
    same(second, snap("return-to-middle"))
    print("PASS edge taps, swipes, overlay, 45 rows and chapter boundary")
    touch()
    tap("添加书签")
    control("移除书签")
    tap("书架")
    press(IMPORTED)
    control("1 / 3 章  ·  2 / 3 页")
    same(second, snap("reopened"))
    touch()
    tap("移除书签")
    control("添加书签")
    tap("转为简体")
    snap("simplified")
    assert any("港湾" in n.get("text", "") for n, _ in nodes())
    touch()
    tap("显示原文")
    same(second, snap("original"))
    print("PASS resume, bookmark and conversion")
    whole_book(second)
    touch()
    tap("设备")
    control("左右翻页")
    snap("device")
    tap("音量键翻页")
    tap("左右翻页")
    assert all(n.get("text") != "音量键翻页" for n, _ in nodes())  # nodes() omits disabled controls
    tap("完成")
    control("1 / 3 章")
    frame = snap("scroll")
    # Switching modes must preserve the first numbered paragraph. Ignore the
    # few pixels of extra margin reserved by the paginated header.
    def first_number(screen):
        y = next(a for a, b in ink_rows(screen, 125, 195, 88, 410) if b-a >= 30)
        return screen.crop((115, y, 185, y+35)).tobytes()

    assert first_number(frame) == first_number(second)
    adb("shell", "input", "swipe", "412", "1240", "412", "720", "550")
    time.sleep(0.85)
    moved = snap("scrolled")
    assert ImageChops.difference(frame, moved).crop((70, 260, 750, 1250)).getbbox()
    touch()
    tap("设备")
    tap("左右翻页")
    tap("完成")
    control("1 / 3 章  ·  2 / 3 页")
    same(second, snap("repaginated"))
    print("PASS device menu and scroll/page switching")


def run():
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    with server() as dav:
        phone(dav, "import", id="local://" + sha256(TXT.encode()).hexdigest(), raw=TXT, local=True)
        press(IMPORTED)
        control("1 / 3 章  ·  1 / 3 页")
        exercise()
        assert not dav.calls


if __name__ == "__main__":
    run()
