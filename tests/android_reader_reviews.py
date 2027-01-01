"""Read-only chapter and paragraph reviews, on isolated LegadoLab and loopback."""
import json
from io import BytesIO
from pathlib import Path
import time
from PIL import Image, ImageChops
from android_groups_ui import adb, control, nodes, press, tap
from android_online_replay import HTML, Sites, initialize, reverse, server
from android_illustrated_replay import add
from source_replay import BOOK, CHAPTERS, make_sources

OUT = Path(".build/lifecycle-evidence/android-reader-reviews")
LONG = "第一次读到这里，以为守塔人在等一艘船。再读一遍才发现，他等的是一个答案。" * 8 + "（完）"
RULE = dict(chapterReviewUrl="/talk/{{chapterId}}/{{page}}", pageSize=2,
            reviewList="$.items", contentRule="$.text", authorRule="$.name",
            reviewIdRule="$.id", replyCountRule="$.count", reviewQuoteUrl="/talk/replies/{{commentId}}",
            replyListRule="$.children", replyContentRule="$.text",
            reviewSummaryUrl="/talk/index", summaryListRule="$.marks",
            summaryParagraphsRule="$.texts", summaryParagraphIndexRule="$.n",
            summaryParagraphDataRule="$.key", summaryCountRule="$.count", indexBase=0,
            reviewDetailUrl="/talk/detail/{{paraIndex}}/{{paraData}}",
            detailListRule="@css:article", detailContentRule="@css:p@text",
            detailNameRule="@css:b@text")


class Reviews(Sites):
    def do_GET(self):
        if not self.path.startswith("/talk/"):
            return super().do_GET()
        if any(self.headers.get(k) for k in ("Authorization", "Cookie", "X-Reader")):
            self.server.leaks.append(self.path)
        calls = self.server.talk
        calls.append(self.path)
        if self.path == "/talk/chapter-1/1":
            data = dict(items=[dict(name="小舟", text="原来汽笛声是前文的伏笔。",
                                    children=[dict(text="第二遍才注意到。")]),
                               dict(name="青禾", text="喜欢这座灯塔。", id="A/B", count=1)])
        elif self.path == "/talk/chapter-1/2":
            data = dict(items=[dict(name="阿远", text=LONG)])
        elif self.path == "/talk/replies/A%2FB":
            data = dict(children=[dict(text="我也喜欢。")])
        elif self.path == "/talk/index":
            if calls.count(self.path) == 1:
                return self.reply(503)
            data = dict(texts=HTML[0].splitlines(), marks=[dict(n=1, count=1, key="灯/1")])
        elif self.path == "/talk/detail/1/%E7%81%AF%2F1":
            html = "<article><b>岸边</b><p>灯还亮着。<br>船要回来了。</p></article>"
            return self.reply(200, html.encode(), **{"Content-Type": "text/html; charset=utf-8"})
        elif self.path == "/talk/chapter-2/1":
            data = dict(items=[])
        else:
            return self.reply(404)
        self.reply(200, json.dumps(data).encode(), **{"Content-Type": "application/json"})


def snap(name):
    time.sleep(.5)
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(raw)
    image = Image.open(BytesIO(raw)).convert("RGB")
    # Include the page indicator but exclude the two clocks.
    return (image.crop((0, 105, 840, 1510)).tobytes(),
            image.crop((215, 1510, 840, 1605)).tobytes())


def menu():
    adb("shell", "input", "tap", "420", "820")
    control("目录")


def open_badge(original, marked):
    with Image.open(original) as a, Image.open(marked) as b:
        region = (0,105,840,1510)
        plain = a.convert("RGB").crop(region)
        overlay = b.convert("RGB").crop(region)
        box = ImageChops.difference(plain,overlay).getbbox()
        assert box, "missing paragraph badge"
        left,top,right,bottom = box
        assert 12 <= right-left <= 80 and 12 <= bottom-top <= 45, box
        assert len(plain.crop(box).getcolors()) == 1, "badge obscured text"
        print("badge", box)
        adb("shell","input","tap",str((left+right)//2),str(105+(top+bottom)//2))


def exercise(dav, enabled):
    dav.visits, dav.leaks, dav.talk, dav.site_down = [], [], [], False
    dav.RequestHandlerClass = Reviews
    rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[0]
    rule["header"] = '{"X-Reader":"lab"}'
    if enabled:
        rule["ruleReview"] = RULE
    add(dav, rule, HTML)
    press(BOOK)
    control(CHAPTERS[0][0])
    before = snap("before" if enabled else "ordinary")
    menu()
    if not enabled:
        assert not dav.talk
        assert not any(n.get("content-desc") == "评论" for n, _ in nodes())
        return
    snap("menu")
    assert dav.talk == ["/talk/index"], dav.talk
    tap("评论")
    control("喜欢这座灯塔。")
    snap("chapter")
    tap("查看 1 条回复")
    control("第二遍才注意到。")
    tap("返回")
    assert dav.talk == ["/talk/index", "/talk/chapter-1/1"], dav.talk
    points = [xy for n, xy in nodes() if n.get("text") == "查看 1 条回复"]
    assert len(points) == 2, points
    adb("shell", "input", "tap", *points[-1])
    control("我也喜欢。")
    tap("返回")
    tap("下一页")
    control(LONG)
    adb("shell", "input", "swipe", "415", "1360", "415", "490", "350")
    snap("long")
    tap("上一页")
    tap("段评")
    tap("重试")
    control(HTML[0].splitlines()[1])
    snap("summary")
    tap("查看第 2 段评论")
    control("灯还亮着。\n船要回来了。")
    snap("paragraph")
    tap("返回")
    calls = len(dav.talk)
    assert any(n.get("text") == "正文显示段评气泡" and n.get("checked") == "true" for n, _ in nodes())
    tap("关闭")
    control(CHAPTERS[0][0])
    marked = snap("marked")
    assert len(dav.talk) == calls
    open_badge(OUT / "before.png", OUT / "marked.png")
    control("灯还亮着。\n船要回来了。")
    assert dav.talk[calls:] == ["/talk/detail/1/%E7%81%AF%2F1"], dav.talk
    tap("关闭")
    control(CHAPTERS[0][0])
    assert marked == snap("marked-return")
    menu()
    tap("评论")
    tap("正文显示段评气泡")
    tap("关闭")
    control(CHAPTERS[0][0])
    assert len(dav.talk) == calls+1
    assert before == snap("after"), "reading viewport moved"
    adb("shell", "input", "tap", "750", "830")
    control(CHAPTERS[1][0])
    menu()
    tap("评论")
    control("暂无评论")
    tap("关闭")
    assert dav.talk.count("/talk/index") == 2, dav.talk
    assert not dav.leaks, dav.leaks
    print("PASS", dav.talk)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for enabled in (True, False):
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            exercise(dav, enabled)
    print("PASS ordinary online books hide reviews")
