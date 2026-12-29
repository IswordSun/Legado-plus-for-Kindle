"""Measure ink on real Android pages. Import only a generated TXT on LegadoLab."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import time
from PIL import Image
from android_groups_ui import adb, nodes, tap, press, IMPORTED
from android_reader_themes_ui import initialize, server, phone, wait_for, text, bounds, value

OUT = Path(".build/lifecycle-evidence/android-spacing")
TITLE = "第一章 湖面"
RAW = TITLE + "\n" + ("湖" * 28 + "\n") * 3 + "第二章 海岸\n归来。\n"
KEY = "local://" + sha256(RAW.encode()).hexdigest()


def setup(raw=RAW):
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav:
        phone(dav, "import", id="local://" + sha256(raw.encode()).hexdigest(), raw=raw, local=True)
    press(IMPORTED)


def readpage(name):
    tree = wait_for(name, lambda ui: "湖湖" in text(ui) and TITLE in text(ui))
    body, = [n for n, _ in tree if "湖湖" in n.get("text", "")]
    left, top, right, bottom = bounds(body)
    time.sleep(.35)
    data = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(data)
    ink = Image.open(BytesIO(data)).convert("L").crop((left, top, right, bottom))
    lines = []
    for y in range(ink.height):
        if ink.crop((0, y, ink.width, y+1)).getextrema()[0] > 135:
            continue
        if not lines or y - lines[-1][-1] > 6:
            lines.append([])
        lines[-1].append(y)
    starts = [row[0] for row in lines if len(row) >= 8]
    print(name, left, starts, flush=True)
    return left, starts


def settings():
    if not any(n.get("content-desc") == "阅读排版" for n, _ in nodes()):
        adb("shell", "input", "tap", "420", "815")
    tap("阅读排版")


def change(name, expected):
    settings()
    tap("增大" + name)
    wait_for(name, lambda ui: value(ui, name) == str(expected))
    tap("应用")


def exercise(line="行间距", paragraph="段间距", side="侧边距", prefix=""):
    setup()
    x, a = readpage(prefix+"initial")
    change(line, 6)
    _, b = readpage(prefix+"line")
    change(paragraph, 7)
    _, c = readpage(prefix+"paragraph")
    change(side, 23)
    margin, d = readpage(prefix+"margin")
    assert len(a) == len(b) == len(c) == len(d) == 6
    assert [y-x for x,y in zip(a,b)] == [0,2,2,4,4,6]
    assert [y-x for x,y in zip(b,c)] == [0,0,2,2,4,4]
    assert margin-x == 2 and c == d
    print("PASS 2x density, one dp per step for line, paragraph and side spacing")


def top_margin(prefix="", initial=0):
    setup()

    def measure(name):
        tree = wait_for("header and body", lambda ui: TITLE in text(ui) and "湖湖" in text(ui))
        heading = sorted(bounds(n) for n, _ in tree if n.get("text") == TITLE)
        header, title = sorted(heading, key=lambda b: b[1])
        body, = [bounds(n) for n, _ in tree if "湖湖" in n.get("text", "")]
        assert header[3] <= title[1] < body[1]
        (OUT / (prefix+name+".png")).write_bytes(adb("exec-out", "screencap", "-p"))
        print(name, header, title, body, flush=True)
        return header, title[1], body[1]

    def adjust(delta):
        settings()
        adb("shell", "input", "swipe", "114", "1290", "114", "663", "460")
        wait_for("top", lambda ui: value(ui, "上边距") == str(initial + (delta < 0)))
        tap(("增大" if delta > 0 else "减小") + "上边距")
        wait_for("adjusted top", lambda ui: value(ui, "上边距") == str(initial + (delta > 0)))
        tap("应用")

    header, title, body = measure("top-start")
    adjust(1)
    moved = measure("top-increased")
    assert moved == (header, title+2, body+2), moved
    adjust(-1)
    assert measure("top-reset") == (header, title, body)
    print("PASS one dp moves chapter title and body by two pixels with fixed header")


def top_pages():
    """Compare the viewport and whole-book index after a large top inset."""
    setup(TITLE + "\n" + "湖" * 3800 + "\n第二章 回家\n归来。")
    def page(number):
        pattern = rf"1 / 2 章  ·  {number} / (\d+) 页"
        tree = wait_for(pattern, lambda ui: re.search(pattern, text(ui)))
        match = re.search(pattern, text(tree))
        return match.group(0), int(match.group(1))

    _, old = page(1)
    settings()
    adb("shell", "input", "swipe", "114", "1290", "114", "663", "460")
    tree = wait_for("top slider", lambda ui: value(ui, "上边距") == "0")
    _, y, right, bottom = next(bounds(n) for n, _ in tree if n.get("content-desc") == "上边距滑杆")
    adb("shell", "input", "tap", str(right - 3), str((y+bottom)//2))
    wait_for("maximum gap", lambda ui: value(ui, "上边距") == "60")
    tap("应用")
    _, current = page(1)
    assert current > old, (old, current)
    adb("shell", "input", "tap", "740", "810")
    label, count = page(2)
    assert count == current
    tap(label)
    expected = f"2 / {count+1} 页  ·  {200//(count+1)}%"
    tree = wait_for(expected, lambda ui: expected in text(ui))
    header_bottom = min(bounds(n)[3] for n, _ in tree if n.get("text") == TITLE)
    path = OUT / "top-second-page.png"
    path.write_bytes(adb("exec-out", "screencap", "-p"))
    with Image.open(path) as image:
        # The OS can change its safe inset when returning from landscape.
        ink = image.convert("L")
        start = header_bottom + 120
        assert ink.crop((0, header_bottom, 840, start)).getextrema()[0] > 135
        assert ink.crop((0, start, 840, start+56)).getextrema()[0] < 135
    print("PASS 60 dp on second page, chapter count", old, "to", current, "whole book", expected)


def footer(prefix=""):
    setup(TITLE + "\n" + "湖" * 1200 + "\n第二章 回家\n归来。")
    _, full = readpage(prefix+"full")
    tree = list(nodes())
    body_top, = [bounds(n)[1] for n, _ in tree if "湖湖" in n.get("text", "")]
    footer_top, = [bounds(n)[1] for n, _ in tree if "1 / 2 章" in n.get("text", "")]
    def adjust(gap):
        settings()
        adb("shell", "input", "swipe", "114", "1290", "114", "663", "460")
        ui = wait_for("bottom", lambda tree: value(tree, "下边距") is not None)
        x,y,r,b = next(bounds(n) for n,_ in ui if n.get("content-desc") == "下边距滑杆")
        adb("shell", "input", "tap", str(r-3 if gap else x+3), str((y+b)//2))
        wait_for("bottom margin", lambda tree: value(tree, "下边距") == str(gap))
        tap("应用")
    adjust(60)
    _, large = readpage(prefix+"bottom-max")
    adjust(0)
    _, lines = readpage(prefix+"bottom-zero")
    # Last row is the footer. At this density 8 dp may or may not free one
    # whole line, depending on the system inset. 60 dp must always free one.
    assert lines[-1] == full[-1] == large[-1]
    assert len(lines) - len(large) in (1, 2)
    assert len(lines) - len(full) in (0, 1)
    pitch = lines[1] - lines[0]
    assert full[:-1] == lines[:len(full)-1] and large[:-1] == lines[:len(large)-1]
    for rows, gap in ((lines, 0), (full, 16), (large, 120)):
        available = footer_top - body_top - gap
        # The default 5 dp leading is between lines, never below the last line.
        used = (len(rows)-1) * pitch - 5*2
        assert used <= available < used + pitch, (used, available, pitch)
    print("PASS maximum, default and zero bottom margins fill complete lines with a fixed footer")


if __name__ == "__main__":
    exercise()
    top_margin()
    top_pages()
    footer()
