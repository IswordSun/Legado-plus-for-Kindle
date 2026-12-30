"""Check rendered ink, including short final lines, on the isolated Android reader."""
from io import BytesIO
from pathlib import Path
import sys
import time

from PIL import Image
from android_reader_spacing import setup, adb, bounds, wait_for, text, TITLE

OUT = Path(".build/lifecycle-evidence/webdav-v2")
FIRST = ("夜幕下的码头只剩下最后一班渡船，船舱里已经坐满了乘客。"
         "年轻的船长和往常一样走到栏杆旁边，向岸上的人挥了挥手，他说：“明天再见。”"
         "汽笛声刚刚响起，船就驶进了港湾。")
SECOND = ("从港口到灯塔要走多远？沿着海湾向东走，经过一座桥和几间浅色小屋，再向北拐。"
          "地图上标着灯塔的名字（North Light），落款是 1973 年。旧航线上的小岛清晰可见，"
          "快到山顶时，海面上泛起一层薄雾，返航的帆船收起白帆，停泊在礁石背面。")
THIRD = "山坡上的野花开了，几只海鸥从空中掠过，在空旷的山谷里留下回声。" * 34
BOOK = TITLE + "\n" + FIRST + "\n" + SECOND + "\n" + THIRD + "\n第二章 远方\n归来。\n"


def check_alignment(lines):
    # Estimate one ideograph from the requested two-character first-line indent.
    # Exclude any full-width divider detected at the bottom of the TextView.
    ink = [pair for pair in lines if pair != (0, 0)]
    assert len(ink) >= 16, ink
    em = ink[0][0] / 2
    assert em >= 16, ink
    starts = [i for i, (left, _) in enumerate(ink) if left > em]
    assert len(starts) == 3 and starts[0] == 0, ink
    ends = {i-1 for i in starts[1:]}
    assert all(ink[i][1] > 2*em for i in ends), ink
    wrapped = [right for i, (_, right) in enumerate(ink) if i not in ends]
    # A full-width comma has whitespace on the right; do not stretch punctuation.
    assert max(wrapped) < .8*em, ink
    assert sum(distance < .24*em for distance in wrapped) >= .7*len(wrapped), ink


def measure(prefix):
    setup(BOOK)
    tree = wait_for("horizontal text", lambda ui: FIRST[:8] in text(ui) and TITLE in text(ui))
    boxes = [bounds(n) for n, _ in tree if FIRST[:8] in n.get("text", "")]
    left, top, right, bottom = boxes[0]
    time.sleep(.5)
    shot = adb("exec-out", "screencap", "-p")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (prefix + ".png")).write_bytes(shot)
    page = Image.open(BytesIO(shot))
    print("size", page.size, "body bounds", boxes)
    ink = page.convert("L").crop((left, top, right, bottom)).point(lambda v: 255 if v < 130 else 0)
    rows = []
    for y in range(ink.height):
        if ink.crop((0, y, ink.width, y+1)).getbbox():
            if not rows or y - rows[-1][-1] > 6:
                rows.append([])
            rows[-1].append(y)
    lines = []
    for row in rows:
        if len(row) < 8:
            continue
        x, _, xe, _ = ink.crop((0, row[0], ink.width, row[-1]+1)).getbbox()
        lines.append((x, ink.width-xe))
    print("left/right inset px", lines, flush=True)
    check_alignment(lines)
    return lines


if __name__ == "__main__":
    measure(sys.argv[1] if len(sys.argv) > 1 else "android-justified")
