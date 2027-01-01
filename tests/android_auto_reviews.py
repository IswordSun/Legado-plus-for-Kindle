"""Automatic paragraph counts, cancellation and opt-out on isolated LegadoLab."""
import json
from threading import Event
import time

from android_groups_ui import PACKAGE, adb, control, launch, nodes, press, tap
from android_illustrated_replay import add
from android_online_replay import HTML, Sites, initialize, reverse, server
from android_reader_reviews import OUT, menu, open_badge, snap
from source_replay import BOOK, CHAPTERS, make_sources


TOGGLE = "正文显示段评气泡"
FIRST, SECOND = "/marks/chapter-1", "/marks/chapter-2"


class SlowCounts(Sites):
    def do_GET(self):
        if not self.path.startswith("/marks/"):
            return super().do_GET()
        dav = self.server
        dav.stats.append(self.path)
        if any(self.headers.get(k) for k in ("Authorization", "Cookie", "X-Reader")):
            dav.leaks.append(self.path)
        if self.path == FIRST and dav.stats.count(FIRST) == 1:
            dav.started.set()
            if not dav.release.wait(18):
                dav.leaks.append("body blocked on summary")
        elif self.path == SECOND:
            dav.second.set()
        if self.path == SECOND+"/0":
            data = [dict(text="第二章的讨论。")]
        else:
            data = {"1": 5} if self.path == FIRST else {"0": 2}
        try:
            self.reply(200, json.dumps(dict(data=data)).encode(), **{"Content-Type": "application/json"})
        except (BrokenPipeError, ConnectionResetError):
            pass  # Leaving a chapter cancels that connection.


def switch(checked):
    menu()
    tap("评论")
    control("查看第 1 段评论")
    assert [n.get("checked") for n, _ in nodes() if n.get("text") == TOGGLE] == [str(checked).lower()]
    tap(TOGGLE)
    tap("关闭")
    control(CHAPTERS[1][0])


def reopen():
    adb("shell", "input", "keyevent", "BACK")
    control("发现")
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(BOOK)
    control(CHAPTERS[1][0])


def exercise(dav):
    dav.RequestHandlerClass = SlowCounts
    dav.visits, dav.leaks, dav.stats, dav.site_down = [], [], [], False
    dav.started, dav.release, dav.second = Event(), Event(), Event()
    rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[0]
    rule["ruleReview"] = dict(summaryMap=True, indexBase=0,
        reviewSummaryUrl="/marks/{{chapterId}}", summaryListRule="$.data",
        reviewDetailUrl="/marks/{{chapterId}}/{{paraIndex}}",
        detailListRule="$.data[*]", detailContentRule="$.text")
    add(dav, rule, HTML)
    assert not dav.stats
    press(BOOK)
    try:
        control(CHAPTERS[0][0])
        assert dav.started.wait(4), dav.stats
        adb("shell", "input", "tap", "750", "830")
        control(CHAPTERS[1][0])
        assert dav.second.wait(4), dav.stats
    finally:
        dav.release.set()
    marked = snap("auto-new-chapter")
    assert dav.stats == [FIRST, SECOND], dav.stats
    switch(True)
    plain = snap("auto-disabled")
    assert plain != marked and dav.stats == [FIRST, SECOND]
    reopen()
    assert snap("auto-reopen-disabled") == plain
    assert dav.stats == [FIRST, SECOND], dav.stats
    switch(False)  # Opening the list manually fetches counts even with badges off.
    assert snap("auto-restored") == marked
    assert dav.stats == [FIRST, SECOND, SECOND], dav.stats
    reopen()
    assert snap("auto-reopen") == marked
    assert dav.stats == [FIRST, SECOND, SECOND, SECOND] and not dav.leaks, (dav.stats, dav.leaks)
    open_badge(OUT/"auto-disabled.png", OUT/"auto-reopen.png")
    control("第 1 段")
    control("第二章的讨论。")
    assert dav.stats == [FIRST, SECOND, SECOND, SECOND, SECOND+"/0"] and not dav.leaks, dav.stats
    print("PASS automatic counts, delayed result discarded, explicit opt-out and opt-in across restarts")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
