"""Fresh title search, direct work URL and offset-based discussion using loopback data."""
import argparse
import json
from pathlib import Path
import re
import time
from urllib.parse import parse_qs, urlsplit

from android_groups_ui import PACKAGE, adb, control, nodes, press, tap
from android_online_replay import Edition, JSON, Sites, discover, initialize, reverse, server
from android_reader_reviews import menu
from android_source_engine import kindle_read
from android_sources_replay import phone, source, sources
from android_webdav_guest import device
from source_replay import AUTHOR, BOOK, CHAPTERS, KEYWORD, make_sources


WORK = "9007199254740993"
PARTS = ["9007199254740995", "9007199254740997"]
TALK = f"/json/discuss/{WORK}/{PARTS[0]}"
COMMENTS = ("甲板上有水。", "听见了汽笛。", "灯亮了。", "是回信吗？")


class Work(Edition):
    @property
    def binding(self):
        return {**super().binding, "bookUrl": self.origin + "/work/" + WORK}

    def url(self, index):
        return self.origin + "/reader/" + PARTS[index]


def fixture(root):
    _, rule = make_sources(root)
    base = rule["bookSourceUrl"]
    rule["bookUrlPattern"] = re.escape(base) + r"/work/[0-9]+"
    rule["searchUrl"] = ("@js:var site=" + json.dumps(base) + ";"
                         "/^[0-9]+$/.test(key)?site+'/work/'+key:"
                         "site+'/lookup?q='+java.encodeURIComponent(key)+'&offset='+((page-1)*10)")
    rule["ruleSearch"] = dict(
        bookList="@js:JSON.stringify(JSON.parse(result).matches.filter(row=>row.text))",
        name="$.title", author="$.writer", bookUrl=base+"/work/{{$.id}}")
    rule["ruleBookInfo"] = dict(name="@css:h1@text", author="@css:b@text", tocUrl="@css:a@href")
    endpoint = base + "/discuss/{{bookId}}/{{chapterId}}"
    rule["ruleReview"] = dict(
        summaryMap=True, indexBase=0, reviewSummaryUrl=endpoint+"/stats", summaryListRule="$.data",
        reviewDetailUrl=endpoint+"?paragraph={{paraIndex}}&offset={{offset}}",
        pageSize=2, detailListRule="$.data.rows[*]", detailContentRule="$.text",
        detailTotalRule="$.data.total", detailHasMoreRule="$.data.has_more")
    return rule


class Pages(Sites):
    routes = {
        "/json/work/"+WORK: f'<h1>{BOOK}</h1><b>{AUTHOR}</b><a href="/json/toc">目录</a>',
        "/json/toc": dict(items=[dict(title=t[0], url="/json/reader/"+part)
                                for t, part in zip(CHAPTERS, PARTS)]),
        **{"/json/reader/"+part: dict(body=body) for part, body in zip(PARTS, JSON)},
    }

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path != "/json/lookup" and not parts.path.startswith("/json/discuss/"):
            return super().do_GET()
        if self.headers.get("Cookie") or self.headers.get("Authorization"):
            self.server.leaks.append(parts.path)
            return self.send_error(403)
        self.server.visits.append(self.path)
        if parts.path == "/json/lookup":
            params = parse_qs(parts.query)
            if params == dict(q=[KEYWORD], offset=["0"]):
                data = dict(matches=[dict(title=BOOK, text=False, id="7"),
                                     dict(title=BOOK, writer=AUTHOR, text=True, id=WORK)])
            elif params == dict(q=[KEYWORD], offset=["10"]):
                data = dict(matches=[])
            else:
                return self.send_error(400)
        elif self.path == TALK + "/stats":
            data = dict(ok=True, data={"0": 4, "1": 1, "10000": 99})
        elif self.path in (TALK+"?paragraph=0&offset=0", TALK+"?paragraph=0&offset=2"):
            start = int(parse_qs(parts.query)["offset"][0])
            data = dict(ok=True, data=dict(total="4", has_more=start == 0,
                                          rows=[dict(text=v) for v in COMMENTS[start:start+2]]))
        elif self.path == TALK+"?paragraph=1&offset=0":
            data = dict(ok=False, data=dict(total=0, has_more=False, rows=[]))
        else:
            return self.send_error(400)
        self.reply(200, json.dumps(data).encode(), **{"Content-Type": "application/json"})


def android(site, rule):
    initialize()
    with reverse(site.server_port):
        phone(site, "connect", auto=False, sources=True)
        source(site, "import", rules=[rule])
        url = rule["bookSourceUrl"]
        book = Work(url, sources(site)[url]["kindleSourceFile"], JSON)
        info, toc = discover(site, book)

        def search(key, page):
            return phone(site, "online", action="search", url=url, keyword=key, page=page)["result"]

        assert not search(KEYWORD, 2)["items"]
        direct = search(WORK, 1)
        assert not direct["hasMore"] and direct["items"][0]["bookUrl"] == info["bookUrl"]
        added = phone(site, "online", action="add", info=info, chapters=toc)["result"]
        assert added["id"] == book.mobile
        book.read_phone(site, 0)
        assert not any(TALK in path for path in site.visits)
        press(BOOK)
        control(CHAPTERS[0][0])
        for _ in range(50):
            if TALK+"/stats" in site.visits:
                break
            time.sleep(.1)
        assert [path for path in site.visits if TALK in path] == [TALK+"/stats"]
        menu()
        tap("评论")
        control("正文显示段评气泡")
        tap("查看第 1 段评论")
        control(COMMENTS[1])
        tap("下一页")
        control(COMMENTS[3])
        assert not any(n.get("text") == "下一页" for n, _ in nodes())
        tap("上一页")
        control(COMMENTS[0])
        assert site.visits.count(TALK+"?paragraph=0&offset=0") == 1
        tap("返回")
        tap("查看第 2 段评论")
        control("重试")
        assert site.visits.count(TALK+"?paragraph=1&offset=0") == 1
        assert site.visits.count(TALK+"/stats") == 1
        adb("shell", "am", "force-stop", PACKAGE)
    print("PASS Android fresh title, empty page, direct work, automatic counts, on-demand comments, last page, back and service error")


def kindle(site, rule, worker, key, port):
    with device(port, key, worker, site) as guest:
        file, = guest.require("import", sources=[rule])["files"]
        book = Work(rule["bookSourceUrl"], file, JSON)
        kindle_read(guest.require, book)
        assert not guest.require("search", source=file, key=KEYWORD, page=2)
        direct, = guest.require("search", source=file, key=WORK, page=1)
        assert direct["bookUrl"] == book.binding["bookUrl"] and direct["name"] == BOOK
        fields = dict(source=file, url=book.url(0), book_url=book.binding["bookUrl"])
        assert not any(TALK in path for path in site.visits)
        marks = guest.require("review_marks", **fields)["marks"]
        assert [(m["id"], m["count"]) for m in marks] == [(1, 4), (2, 1)], marks
        for page in (1, 2):
            result = guest.require("reviews", **fields, paragraph=1, page=page)
            assert result["more"] == (page == 1) and result["total"] == 4
            assert tuple(item["body"] for item in result["items"]) == COMMENTS[page*2-2:page*2]
        assert not guest.reply("reviews", **fields, paragraph=2, page=1)["ok"]
        assert site.visits.count(TALK+"?paragraph=1&offset=0") == 1
    print("PASS Kindle", port, "fresh title, empty page, direct work, paragraph indices, final page and service error")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--ports", nargs="+", type=int)
    parser.add_argument("--android", action="store_true")
    args = parser.parse_args()
    assert __debug__ and (args.ports or args.android)
    with server(nutstore=True) as site:
        site.RequestHandlerClass = Pages
        site.site_down, site.visits, site.leaks = False, [], []
        rule = fixture(f"http://127.0.0.1:{site.server_port}")
        if args.android:
            android(site, rule)
        for port in args.ports or []:
            site.visits.clear()
            kindle(site, rule, args.worker, args.key, port)
        assert not site.leaks
