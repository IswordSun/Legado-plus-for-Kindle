"""Render an illustrated online chapter on LegadoLab, then read it without a server.

Only the fake DAV account and source rule are seeded through the replay
bridge. Open the book, inspect the illustration and tap the note in the UI.
With --retry the first PNG response is damaged. Only a tap should refetch it.
"""
import argparse
from io import BytesIO
from pathlib import Path
import re
from threading import Event
import time
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from android_artwork_ui import similar
from android_groups_ui import PACKAGE, adb, cards, control, launch, nodes, press, tap
from android_online_ui import UiSites
from android_sources_replay import initialize, phone, reverse, server, source
from android_sources_ui import enter
from source_replay import BOOK, make_sources

OUT = Path(".build/lifecycle-evidence/android-illustrated")
IMAGE = "/html/sun.png"
FIRST = "风过海峡"
LAST = "灯塔下，渔船正驶向港湾。"
NOTE = "两岸之间的狭窄水道。"
SKY, SEA, SUN = (106, 46, 164), (16, 86, 180), (255, 216, 85)
SOFT, INK, GREEN = (232, 240, 233), (25, 47, 41), (19, 91, 76)


def sunset():
    # A wide, asymmetric test image. Its landmarks must remain in their
    # original positions, even if the reader samples the PNG before drawing.
    frame = Image.new("RGB", (960, 540), SKY)
    draw = ImageDraw.Draw(frame)
    draw.rectangle((0, 169, 960, 236), fill="#ad4a96")
    draw.rectangle((0, 237, 960, 320), fill="#f18c71")
    draw.ellipse((142, 118, 318, 294), fill=SUN)
    draw.polygon([(0, 268), (82, 293), (123, 314), (365, 299),
                  (503, 261), (718, 298), (960, 230), (960, 340), (0, 340)], fill="#453579")
    draw.rectangle((0, 317, 960, 540), fill=SEA)
    draw.polygon([(498, 357), (597, 321), (694, 300), (960, 292), (960, 389)], fill="#1b214d")
    draw.polygon([(696, 144), (740, 144), (757, 318), (679, 318)], fill="white")
    draw.rectangle((695, 119, 741, 153), fill=SUN)
    draw.rectangle((686, 149, 750, 161), fill="#1b214d")
    draw.polygon([(682, 121), (718, 94), (754, 121)], fill="#1b214d")
    draw.polygon([(691, 188), (744, 188), (747, 214), (688, 214)], fill="#ee5550")
    draw.rectangle((708, 280, 728, 317), fill="#1b214d")
    for i in range(7):
        y = 339 + i*23
        draw.line((162+i*7, y, 298-i*7, y), fill=SUN, width=6)
    draw.polygon([(365, 411), (480, 411), (459, 432), (387, 432)], fill="#1b214d")
    draw.polygon([(426, 326), (426, 404), (377, 404)], fill="white")
    result = BytesIO()
    frame.save(result, "PNG")
    return result.getvalue()


class Site(UiSites):
    png = sunset()
    routes = dict(UiSites.routes)
    routes["/html/chapter-1"] = (
        f'<article><p>{FIRST}<a role="doc-noteref" href="#n1">1</a>。</p>'
        f'<img src="./sun.png"><p>{LAST}</p></article>'
        f'<aside role="doc-footnote" id="n1">{NOTE}</aside>')

    def do_GET(self):
        if urlsplit(self.path).path != IMAGE:
            return super().do_GET()
        self.server.visits.append(IMAGE)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            self.server.leaks.append(IMAGE)
            return self.reply(403)
        broken = self.server.retry and self.server.visits.count(IMAGE) == 1
        # Let the initial text layout finish before the bitmap arrives.
        time.sleep(.65)
        self.reply(200, self.png[:8] if broken else self.png, **{"Content-Type": "image/png"})
        if broken:
            self.server.sent_bad.set()


def illustration(frame):
    pixels = frame.load()
    stride = 4
    points = [(x, y) for y in range(0, frame.height, stride) for x in range(0, frame.width, stride)
              if similar(pixels[x, y], SKY) or similar(pixels[x, y], SEA)]
    if not points:
        return None
    xs, ys = zip(*points)
    left, top = min(xs), min(ys)
    w, h = max(xs)-left+stride, max(ys)-top+stride
    if w < frame.width*.65 or abs(w/h - 16/9) > .045 or len(points)*stride**2 < w*h*.45:
        return None
    for x, y, color in ((80, 72, SKY), (837, 486, SEA), (230, 206, SUN), (718, 245, (255, 255, 255))):
        if not similar(pixels[left + round(w*x/960), top + round(h*y/540)], color):
            return None
    return left, top, w, h


def retry_box(frame):
    # The canvas label isn't an accessibility node. Find its pale horizontal
    # band and distinguish the long retry text from the short loading text.
    pixels = frame.load()
    width = frame.width
    rows = [y for y in range(frame.height//6, 3*frame.height//4)
            if similar(pixels[width//6, y], SOFT) and similar(pixels[5*width//6, y], SOFT)]
    if not width//20 <= len(rows) <= width//6 or rows[-1]-rows[0]+1 != len(rows):
        return None
    h = len(rows)
    xs = [x for x in range(width) if similar(pixels[x, rows[0]+h//8], SOFT)]
    if not xs or xs[-1]-xs[0] < width*.7:
        return None
    ink = [x for y in rows for x in range(width//4, 3*width//4, 2) if similar(pixels[x, y], GREEN)]
    if not ink or max(ink)-min(ink) < h*3.4:
        return None
    return xs[0], rows[0], xs[-1]-xs[0]+1, h


def paragraph_gap(frame, box):
    pixels = frame.load()
    left, top, width, height = box
    bottom = top+height
    for y in range(bottom, min(bottom+180, frame.height)):
        if sum(similar(pixels[x, y], INK) for x in range(left, left+width*2//3, 2)) >= 5:
            return y-bottom
    raise AssertionError("no visible paragraph under the illustration")


def marker(frame, top):
    # The numeric note has a green rounded border. Locate its horizontal
    # strokes immediately above the picture, excluding the chapter header.
    pixels = frame.load()
    w = frame.width
    length = w//42
    corners = [(x, y) for y in range(max(0, top-w//5), top) for x in range(w//7, w//2)
               if all(similar(pixels[x+d, y], GREEN) for d in range(length))]
    assert corners, "missing inline note marker"
    bottom = max(y for _, y in corners)
    xs, ys = zip(*[(x, y) for x, y in corners if y > bottom-w//14])
    assert max(ys)-min(ys) > length, "note marker has no vertical extent"
    return (min(xs)+max(xs)+length)//2, (min(ys)+max(ys))//2


def displayed(*expected):
    # Android 15 occasionally terminates the dump helper before a complete
    # tree is available. A retry here is read-only and never repeats the tap.
    deadline = time.monotonic() + 9
    while time.monotonic() < deadline:
        text = "\n".join(node.get("text", "") for node, _ in nodes())
        if all(part in text for part in expected):
            return text
        time.sleep(.2)
    raise AssertionError(("missing chapter or popup text", expected))


def read(label, *, missing=False):
    control("1 / 2")
    # No gestures, chapter changes or reopens to trigger an incidental repaint.
    locate = retry_box if missing else illustration
    expected = "插图未加载 · 点击重试" if missing else "16:9 color illustration"
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        raw = adb("exec-out", "screencap", "-p")
        with Image.open(BytesIO(raw)) as frame:
            box = locate(frame)
            if box:
                (OUT / f"ui-{label}.png").write_bytes(raw)
                x, y = marker(frame, box[1])
                gap = paragraph_gap(frame, box)
                assert 8 <= gap <= 84, (label, "unexpected spacing below image", gap, box)
                break
        time.sleep(.25)
    else:
        (OUT / f"ui-{label}-failed.png").write_bytes(raw)
        raise AssertionError((label, "missing or distorted", expected))
    body = displayed(FIRST, LAST)
    assert body.index(FIRST) < body.index(LAST)
    assert NOTE not in body, "footnote leaked into prose"
    adb("shell", "input", "tap", str(x), str(y))
    displayed("注释", NOTE)
    (OUT / f"ui-{label}-note.png").write_bytes(adb("exec-out", "screencap", "-p"))
    tap("关闭")
    control("1 / 2")
    print("PASS", label, "chapter text, note popup and", expected, box, "gap", gap, "px", flush=True)
    return box


def browse(dav, retry):
    phone(dav, "connect", auto=True, sources=True)
    html, _ = make_sources(f"http://127.0.0.1:{dav.server_port}")
    html["bookSourceName"] = "海风书屋"
    html["ruleContent"]["content"] = "@css:article@html"
    source(dav, "import", rules=[html])
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    control("找到 1 本")
    tap(BOOK)
    control("共 2 章")
    assert IMAGE not in dav.visits and "/html/chapter-1" not in dav.visits
    tap("开始阅读")
    if retry:
        assert dav.sent_bad.wait(18), dav.visits
        left, top, width, height = read("retry-missing", missing=True)
        assert dav.visits.count(IMAGE) == 1, ("unexpected automatic retry", dav.visits)
        adb("shell", "input", "tap", str(left+width//2), str(top+height//2))
    read("retry-loaded" if retry else "first")
    assert dav.visits.count(IMAGE) == (2 if retry else 1), dav.visits
    assert dav.visits.count("/html/chapter-1") == 1, dav.visits
    print("PASS", "retry" if retry else "first", "source requests", dav.visits, flush=True)
    assert not dav.leaks, dav.leaks
    tap("返回")
    control("继续阅读")
    tap("返回搜索结果")
    tap("返回发现")
    tap("书架")
    cards(BOOK)


def upgrade(dav):
    """Retain just the old reader's .txt and exercise the visible repair control."""
    assert PACKAGE == "org.legado.plus.lab"

    def local(*args):
        return adb("shell", "-T", "run-as", PACKAGE, *args)

    folder, = [s for s in local("ls", "-1", "app_books").decode().splitlines()
               if re.fullmatch(r"[0-9a-f]{64}\.online", s)]
    folder = "app_books/" + folder
    for name in local("ls", "-1", folder).decode().splitlines():
        if re.fullmatch(r"[0-9a-f]{64}\.(visual|pic|pic\.sha256)", name):
            local("rm", folder + "/" + name)
    start = len(dav.visits)
    launch()
    press(BOOK)
    control("补图")
    displayed(FIRST, LAST)
    assert not dav.visits[start:], dav.visits[start:]
    (OUT / "ui-upgrade-before.png").write_bytes(adb("exec-out", "screencap", "-p"))
    tap("补图")
    read("upgrade-after")
    assert dav.visits[start:] == ["/html/chapter-1", IMAGE], dav.visits[start:]
    assert not dav.leaks
    print("PASS cached prose shown without network, 补图 restored image and note", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retry", action="store_true", help="return one bad PNG and tap the retry placeholder")
    parser.add_argument("--upgrade", action="store_true", help="reopen the book with a legacy .txt cache")
    args = parser.parse_args()
    initialize()
    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            dav.visits, dav.leaks, dav.site_down = [], [], False
            dav.retry, dav.sent_bad = args.retry, Event()
            dav.RequestHandlerClass = Site
            browse(dav, args.retry)
            adb("shell", "am", "force-stop", PACKAGE)
            if args.upgrade:
                upgrade(dav)
                adb("shell", "am", "force-stop", PACKAGE)
        # No live fixture or reverse forwarding, and no in-memory reader cache.
        launch()
        press(BOOK)
        read("retry-offline" if args.retry else "offline")
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
