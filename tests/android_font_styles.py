"""Check font pairing on the disposable Android lab using only an open local face.

Usage: python3 tests/android_font_styles.py --font <SourceHanSansSC-Normal.otf>
Run on the 840 x 1640, 345 dpi LegadoLab profile. The test subset and both
chapter pages exist only on the loopback server.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
import argparse
import json
import time

from fontTools import subset
from fontTools.ttLib import TTFont
from PIL import Image, ImageChops

from android_groups_ui import adb, cards, control, press, tap
from android_illustrated_replay import add
from android_online_replay import Sites, initialize, reverse, server
from android_reader_find_ui import text, wait_for
from android_reader_reviews import menu
from android_reader_marks_ui import enter, visible
from android_passage_marks import select
from android_sources_replay import phone
from source_replay import BOOK, CHAPTERS, make_sources

OUT = Path(".build/lifecycle-evidence/android-font-styles")
LINE = "清晨的海风吹过山谷。"
LATER = "远处的灯塔亮了。\n窗边有一幅海图，桌上有一封信。"


def fixture(path, unmatched=False):
    # A made-up webfont with mixed ordinary and private characters. The
    # unmatched variant adds one punctuation form outside our supported cuts.
    outline = TTFont(path)
    samples = "晨海风山谷" + ("。" if unmatched else "")
    parts = subset.Subsetter()
    parts.populate(text=samples)
    parts.subset(outline)
    original = outline.getBestCmap().copy()
    slots = {ord(c): 0xe500+i for i, c in enumerate(samples)}
    for table in outline["cmap"].tables:
        if table.isUnicode():
            table.cmap = {slot: original[ch] for ch, slot in slots.items()}
    data = BytesIO()
    outline.save(data)
    return data.getvalue(), LINE.translate(slots)


class Web(Sites):
    def do_GET(self):
        dav = self.server
        if self.path not in ("/face.otf", "/html/chapter-1", "/html/chapter-2") and not self.path.startswith("/counts/"):
            return super().do_GET()
        dav.visits.append(self.path)
        if self.headers.get("Cookie") or self.headers.get("Authorization"):
            dav.leaks.append(self.path)
        if self.path == "/face.otf":
            return self.reply(200, dav.face, **{"Content-Type": "font/otf"})
        if self.path.startswith("/counts/"):
            data = {"0": 2} if not self.path.endswith("/0") else [{"text": "这段写的是清晨。"}]
            return self.reply(200, json.dumps(dict(data=data)).encode(), **{"Content-Type": "application/json"})
        special = self.path.endswith("-1")
        lines = dav.lines[int(not special)]
        style = '<style>@font-face{src:url("/face.otf");font-weight:400}</style>' if special else ""
        html = style + "<article><p>" + lines.replace("\n", "</p><p>") + "</p></article>"
        return self.reply(200, html.encode(), **{"Content-Type": "text/html; charset=utf-8"})


def prepare(dav, font, missing, *, preview=False):
    dav.RequestHandlerClass = Web
    dav.visits, dav.leaks, dav.site_down = [], [], False
    dav.face, first = fixture(font, missing)
    plain = LINE + "\n" + LATER
    dav.lines = (first + "\n" + (plain if preview else LATER), plain)
    origin = f"http://127.0.0.1:{dav.server_port}"
    rule = make_sources(origin)[0]
    rule["ruleContent"] = {"content": "@css:article p@text", "webFont": dict(auto=True, faces=[
        dict(url=origin + "/face.otf", sha256=sha256(dav.face).hexdigest())])}
    rule["ruleReview"] = dict(summaryMap=True, indexBase=0, reviewSummaryUrl="/counts/{{chapterId}}",
                              summaryListRule="$.data", reviewDetailUrl="/counts/{{chapterId}}/{{paraIndex}}",
                              detailListRule="$.data[*]", detailContentRule="$.text")
    book = add(dav, rule, dav.lines)
    for i, expected in enumerate(dav.lines):
        result = phone(dav, "online", action="read", id=book.mobile, chapter=i, verifyWebFont=not i)["result"]
        assert result["text"] == expected
        if not i:
            check = result["glyphs"]
            assert check["sourceHan"] is missing, check
            assert check["alternates"] == (0 if missing else 5), check
            assert check["differences"] == 0 and check["missing"] == 0, check
            print("PASS independent font comparison", check)
    assert dav.visits.count("/face.otf") == 1 and not dav.leaks


def snap(name):
    time.sleep(.6)
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(raw)
    image = Image.open(BytesIO(raw)).convert("RGB")
    return image.crop((0, 230, image.width, image.height-136))


def entry(label, name):
    menu()
    tap("阅读排版")
    wait_for(label, lambda tree: label in text(tree) and "应用" in text(tree))
    snap(name)


class PendingSync(Web):
    def do_GET(self):
        if not self.server.proceed.is_set() and not self.path.startswith("/counts/"):
            self.server.waiting.set()
            self.server.proceed.wait(5)
        super().do_GET()


def check_preview(dav):
    # Hold the sync reply so an incorrect first frame cannot be hidden by
    # the reader replacing it with an already laid out page. The first two
    # lines are one sentence in two encodings on this 840 x 1640 profile.
    phone(dav, "connect", auto=True, sources=True)
    phone(dav, "sync")
    _, point = cards(BOOK)[BOOK]
    dav.proceed, dav.waiting = Event(), Event()
    dav.RequestHandlerClass = PendingSync
    try:
        adb("shell", "input", "tap", *point)
        assert dav.waiting.wait(.6), "no pending WebDAV check"
        time.sleep(.35)
        raw = adb("exec-out", "screencap", "-p")
        (OUT / "cached-preview.png").write_bytes(raw)
    finally:
        dav.proceed.set()
    control(CHAPTERS[0][0])
    snap("cached-preview-ready")
    image = Image.open(BytesIO(raw)).convert("RGB")
    def ink(y):
        line = image.crop((40, y, 600, y+59))
        box = line.convert("L").point(lambda v: 255 if v < 108 else 0).getbbox()
        assert box and box[2]-box[0] > 300 and box[3]-box[1] > 24, box
        return line.crop((0, box[1], line.width, box[3]))
    a, b = ink(373), ink(432)
    assert a.size == b.size and ImageChops.difference(a, b).getbbox() is None
    assert dav.visits.count("/face.otf") == 1 and not dav.leaks
    print("PASS mixed and ordinary cached preview lines agree while sync is pending")


def check_note(dav, before):
    # Press the first of two consecutive private glyphs. The platform's
    # default word selection used to move to the preceding ordinary word.
    assert before.size == (840, 1274), before.size
    select(267, 257)
    snap("mark-selected")
    tap("写笔记")
    visible("选中的文字", "输入你的想法", dav.lines[0][3])
    snap("mark-composer")
    enter("输入你的想法", "Test")
    tap("保存")
    control(CHAPTERS[0][0])
    after = snap("mark-saved")
    bounds = ImageChops.difference(before, after).getbbox()
    assert bounds and bounds[0] >= 245 and bounds[2] <= 294 and bounds[3] <= 75, bounds
    assert sum(after.getpixel((x, y)) == (255, 234, 199)
               for x in range(249, 289) for y in range(7, 68)) > 300
    assert any(sum(after.getpixel((x, y))[0] < 95 for x in range(250, 288)) > 34
               for y in range(45, 65))
    adb("shell", "input", "tap", "261", "257")
    visible("笔记详情", "Test", dav.lines[0][3])
    snap("mark-detail")
    tap("关闭")
    control(CHAPTERS[0][0])
    print("PASS glyph selection, note excerpt offsets, highlight, underline and reopening")


def exercise(dav, missing):
    press(BOOK)
    control(CHAPTERS[0][0])
    if missing:
        entry("本章使用思源黑体", "fallback-panel")
        tap("取消")
        control(CHAPTERS[0][0])
        snap("fallback")
    else:
        first = snap("web")
        assert dav.visits.count("/counts/chapter-1") == 1, dav.visits
        menu()
        tap("评论")
        tap("查看第 1 段评论")
        control("这段写的是清晨。")
        snap("comment")
        tap("关闭")
        control(CHAPTERS[0][0])
        assert ImageChops.difference(first, snap("back")).getbbox() is None
        check_note(dav, first)
    adb("shell", "input", "tap", "750", "830")
    control(CHAPTERS[1][0])
    plain = snap("ordinary")
    if not missing:
        delta = ImageChops.difference(first, plain)
        print("Comparison bounds", delta.getbbox())
        assert delta.getbbox() is None
    entry("霞鹜文楷", "ordinary-panel")
    tap("取消")
    assert dav.visits.count("/face.otf") == 1 and not dav.leaks
    print("PASS", "whole-chapter fallback restored" if missing else "ordinary and styled pages, badge position and comment return")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    for missing in (False, True):
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            prepare(dav, args.font, missing)
            exercise(dav, missing)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        prepare(dav, args.font, False, preview=True)
        check_preview(dav)
