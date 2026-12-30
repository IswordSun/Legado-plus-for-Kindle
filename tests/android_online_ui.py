"""Exercise online discovery, adding and reading on the disposable LegadoLab AVD.

Only the DAV account and source rules are seeded via the lab bridge. Search,
retry, selection, adding and reading all go through the actual Android UI.
"""
import json
from pathlib import Path
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from android_webdav_guest import PROGRESS
from android_groups_ui import PACKAGE, adb, cards, control, tap
from android_online_replay import Edition, HTML, Sites
from android_sources_replay import initialize, phone, reverse, server, source, sources
from android_sources_ui import enter
from android_webdav_replay import ANNOTATIONS, LIBRARY
from source_replay import BOOK, CHAPTERS, KEYWORD, make_sources

OUT = Path(".build/lifecycle-evidence/android-online")
INTRO = "海风吹过港口，守塔人收到一封没有署名的信。"
SECOND = "远航日记"


class UiSites(Sites):
    routes = dict(Sites.routes)
    routes["/html/book"] += f'<p class="intro">{INTRO}</p>'

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ("/html/search", "/json/search"):
            # adb input text only types ASCII. Check the actual request first,
            # then use the shared Chinese fixture's expected query.
            args = parse_qs(url.query)
            if args == {"q": ["beacon"], "page": ["2"]} and url.path == "/html/search":
                page = self.routes[url.path].replace(BOOK, SECOND).replace('href="book"', 'href="other"')
                self.routes = {**self.routes, url.path: page}
            elif args != {"q": ["beacon"], "page": ["1"]}:
                return self.send_error(400, "unexpected search request")
            elif url.path == "/json/search" and self.server.json_down:
                self.routes = self.routes.copy()
                del self.routes[url.path]
            self.path = url.path + "?" + urlencode({"q": KEYWORD, "page": "1"})
        super().do_GET()


def snap(name):
    time.sleep(.4)
    (OUT / f"ui-{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def wait_cloud(dav, edition, *, read=False):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        with dav.lock:
            books = json.loads(dav.files[LIBRARY])["books"] if LIBRARY in dav.files else {}
            anchors = json.loads(dav.files[PROGRESS])["books"] if PROGRESS in dav.files else {}
            marks = json.loads(dav.files[ANNOTATIONS])["books"] if ANNOTATIONS in dav.files else {}
        if edition.key in books:
            row = books[edition.key]
            assert row["binding"] == edition.binding and row["name"] == BOOK, row
            positions = anchors.get(edition.key, {})
            if not read:
                assert not positions, "adding a book should not set its position"
                return
            if positions and edition.key in marks:
                pos, = positions.values()
                assert (pos["chapter"], pos["document"]) == edition.chapter(1), pos
                bookmark, = marks[edition.key]["marks"].values()
                assert (bookmark["chapter"], bookmark["document"]) == edition.chapter(1), bookmark
                assert bookmark["start"] == bookmark["end"] == 0, bookmark
                return
        time.sleep(.2)
    raise AssertionError((books, dav.calls[-8:]))


def exercise(dav):
    phone(dav, "connect", auto=True, sources=True)
    tap("发现")
    tap("在线搜书")
    control("还没有启用的书源")
    snap("empty")
    tap("书源管理")
    control("还没有书源")
    tap("返回在线搜书")
    control("还没有启用的书源")
    tap("返回发现")
    tap("书架")

    base = f"http://127.0.0.1:{dav.server_port}"
    html, api = make_sources(base)
    html["bookSourceName"] = "海风书屋"
    # Exercise scripts through the reader UI as well as the loopback RPC lab.
    html["jsLib"] = "function cleanName(s){return s.trim()}"
    html["ruleSearch"]["name"] += "@js:cleanName(result)"
    html["ruleContent"]["content"] += "@js:result.trim()"
    html["ruleBookInfo"]["intro"] = "@css:.intro@text"
    api["bookSourceName"] = "远山文库"
    disabled = dict(html, bookSourceUrl=base + "/disabled", bookSourceName="停用书源",
                    searchUrl=base + "/html/disabled?q={{key}}", enabled=False)
    source(dav, "import", rules=[html, api, disabled])
    origin = html["bookSourceUrl"]
    edition = Edition(origin, sources(dav)[origin]["kindleSourceFile"], HTML)
    tap("发现")
    tap("在线搜书")
    control("2 个可用书源")
    enter("书名或作者", "beacon")
    # Keep the JSON site unavailable until retry, independent of completion
    # order. A retry must not issue another request to the successful site.
    dav.json_down = True
    tap("搜索")
    control("重试")
    control(BOOK)
    snap("partial")
    assert sorted(dav.visits) == ["/html/search", "/json/search"], dav.visits
    dav.json_down = False
    tap("重试")
    control("找到 2 本")
    snap("results")
    assert dav.visits[2:] == ["/json/search"], dav.visits
    print("PASS empty-state source management, enabled sites, partial failure and targeted retry")

    tap("全部书源")
    tap("海风书屋")
    control("仅搜此书源")
    tap("搜索")
    control("找到 1 本")
    tap("下一页")
    control(SECOND)
    assert dav.visits[3:] == ["/html/search", "/html/search"], dav.visits
    tap(BOOK)
    control("共 2 章")
    control(INTRO)
    snap("detail")
    try:
        for size, name in (("690x1430", "compact"), ("1430x690", "landscape")):
            adb("shell", "wm", "size", size)
            control("开始阅读")
            snap(name)
    finally:
        adb("shell", "wm", "size", "840x1640")
    control("共 2 章")
    assert dav.visits[5:] == ["/html/book", "/html/toc"], dav.visits
    assert LIBRARY not in dav.files or edition.key not in json.loads(dav.files[LIBRARY])["books"]
    print("PASS single source, pagination, intro, chapter list and rotation without re-fetching")

    tap("加入书架")
    control("继续阅读")
    wait_cloud(dav, edition)
    assert not any("/chapter-" in path for path in dav.visits), dav.visits
    tap(CHAPTERS[1][0])
    control(CHAPTERS[1][0])
    # Paginated reading exposes the final chapter and page in the footer.
    # The "读完" navigation button belongs to scrolling mode.
    control("2 / 2 章  ·  1 / 1 页")
    snap("reader")
    adb("shell", "input", "tap", "420", "820")
    tap("添加书签")
    control("移除书签")
    snap("bookmark")
    assert dav.visits[7:] == ["/html/chapter-2"], dav.visits
    tap("书架")
    control("继续阅读")
    wait_cloud(dav, edition, read=True)
    tap("返回搜索结果")
    control("找到 2 本")
    tap("返回发现")
    tap("书架")
    cards(BOOK)
    snap("shelf")
    assert not dav.leaks, dav.leaks
    print("PASS add without body download, selected chapter only, automatic DAV position and bookmark, return to shelf")


if __name__ == "__main__":
    initialize()
    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        dav.visits, dav.leaks, dav.site_down = [], [], False
        dav.RequestHandlerClass = UiSites
        try:
            exercise(dav)
        finally:
            adb("shell", "am", "force-stop", PACKAGE)
