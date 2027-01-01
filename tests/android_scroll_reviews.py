"""Anchor one of many identical paragraphs in a scrolling online chapter."""
import json
import time

from android_groups_ui import adb, control, press, tap
from android_illustrated_replay import add
from android_online_replay import HTML, Sites, initialize, reverse, server
from android_reader_reviews import OUT, RULE, menu, open_badge, snap
from source_replay import BOOK, CHAPTERS, make_sources

LINES = ["灯塔下的🌊浪花。"] * 28
DETAIL = "/talk/detail/27/last"


class Scrolling(Sites):
    routes = dict(Sites.routes)
    routes["/html/chapter-1"] = "<article>" + "<br>".join(LINES) + "</article>"

    def do_GET(self):
        if not self.path.startswith("/talk/"):
            return super().do_GET()
        self.server.talk.append(self.path)
        if self.path == "/talk/index":
            data = dict(texts=LINES, marks=[dict(n=27, count=112, key="last")])
            return self.reply(200, json.dumps(data).encode(), **{"Content-Type": "application/json"})
        if self.path == DETAIL:
            text = "<article><p>最后一段的讨论。</p></article>"
            return self.reply(200, text.encode(), **{"Content-Type": "text/html; charset=utf-8"})
        self.reply(404)


def exercise(dav):
    dav.visits, dav.leaks, dav.talk, dav.site_down = [], [], [], False
    dav.RequestHandlerClass = Scrolling
    rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[0]
    rule["ruleReview"] = dict(RULE)
    del rule["ruleReview"]["chapterReviewUrl"]
    add(dav, rule, ("\n".join(LINES), HTML[1]))
    press(BOOK)
    control(CHAPTERS[0][0])
    menu()
    tap("设备")
    tap("左右翻页")
    tap("完成")
    control(CHAPTERS[0][0])
    # A second swipe at the bottom advances to the next chapter.
    adb("shell", "input", "swipe", "435", "1290", "435", "360", "350")
    time.sleep(.8)
    control(CHAPTERS[0][0])
    marked = snap("scroll-marked")
    assert dav.talk == ["/talk/index"], dav.talk
    menu()
    tap("评论")
    tap("正文显示段评气泡")
    tap("关闭")
    control(CHAPTERS[0][0])
    before = snap("scroll-before")
    menu()
    tap("评论")
    tap("正文显示段评气泡")
    tap("关闭")
    control(CHAPTERS[0][0])
    assert marked == snap("scroll-restored")
    assert dav.talk == ["/talk/index"]
    open_badge(OUT/"scroll-before.png", OUT/"scroll-marked.png")
    control("第 28 段")
    control("最后一段的讨论。")
    tap("关闭")
    control(CHAPTERS[0][0])
    assert marked == snap("scroll-return")
    menu()
    tap("评论")
    tap("正文显示段评气泡")
    tap("关闭")
    control(CHAPTERS[0][0])
    assert before == snap("scroll-hidden")
    assert dav.talk == ["/talk/index", DETAIL], dav.talk
    print("PASS scroll badge, repeated text, count >99, no position shift, one summary and one detail request")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
