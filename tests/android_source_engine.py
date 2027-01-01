"""Replay shared selector/JS fixtures. No public sites or physical devices.

Pass --host for a fast Kindle-worker check. The integration path uses an
isolated Android lab, a synthetic DAV, and disposable PW2, KPW3 and KV guests.
"""
import argparse
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from android_groups_replay import PACKAGE, adb, reverse
from android_online_replay import Edition, HTML, JSON, Sites, discover
from android_sources_faults import restart
from android_sources_replay import (
    check_rules, device, initialize, kindle_rules, manifest, phone, server,
    source, sources,
)
from post_request_replay import post
from source_replay import AUTHOR, BOOK, CHAPTERS, KEYWORD, make_sources, request

# A third page makes an implementation that only reads the first URL fail.
PAGED = tuple(text.replace("，", "，\n", 1) for text in JSON)


def fixtures(base):
    html, api = make_sources(base)
    html["jsLib"] = "function rowTitle(row, selector){ return row.select(selector).text(); }"
    api["jsLib"] = json.dumps({"text": "function cleanText(s) { return s.replace('【删】',''); }"},
                              ensure_ascii=False)
    html["ruleSearch"].update(
        bookList="@css:.result@js:result.toArray().filter(r=>r.select('a.name').size())",
        name="@js:rowTitle(result,'a.name')",
        author=".author@text##^作者：##@js:result.trim()",
        bookUrl="@js:java.getString('a.name@href', true)",
    )
    html["ruleBookInfo"].update(
        init="@css:section<js>result.replace('书名：','')</js>",
        name="h1@text@js:result.trim()",
        tocUrl="@js:java.getString('a.toc@href', null, true)",
    )
    html["ruleToc"].update(
        chapterList=".chapter@js:result.toArray().reverse()",
        chapterName="@js:rowTitle(result,'a.title')",
        chapterUrl=".title@href@js:result.trim()",
    )
    html["ruleContent"]["content"] = (
        "<js>result.replace('提示文字','')</js>@css:article@html"
        "<js>result.replace('【删】','')</js>"
    )
    api["ruleSearch"].update(
        bookList="$.items[*]<js>result.filter(r=>r.keep)</js>",
        name="@js:result.title.trim()",
        author="@js:JSON.parse(result).writer",
        bookUrl=("@js:if (result.get('missing') !== null || result.containsKey('constructor')"
                 " || result.get('meta').get('id') !== 'book' || result.get('meta') !== result.meta"
                 " || result.meta.get('active') !== false || result.get('meta').get('tags').get(0) !== 0)"
                 " throw new Error('JSON row reads'); result.get('url')"),
    )
    api["ruleBookInfo"].update(
        name="$.title##^书名：##<js>result.trim()</js>{{result}}",
        author="@js:java.getString('$.writer')",
        tocUrl="@js:result.toc",
    )
    api["ruleToc"].update(
        chapterList="$.items[*]@js:result.toArray().reverse()",
        chapterName="$.title<js>result.trim()</js>{{result}}",
        chapterUrl="@js:result.url",
        nextTocUrl="@js:JSON.parse(result).more || null",
    )
    api["ruleContent"].update(
        content=("$.payload<js>JSON.parse(result)</js>$.body"
                 "@js:if (result==='坏页') throw new Error('test'); cleanText(result)"),
        nextContentUrl=("$.next[*]@js:"
                        "if (result.length && !nextChapterUrl.endsWith(result[1])) throw new Error('boundary');"
                        "result.join('\\n')"),
    )
    return html, api


class ScriptPages(Sites):
    routes = dict(Sites.routes)
    routes["/html/search"] = (
        '<div class="result">跳过</div>' +
        routes["/html/search"].replace(AUTHOR, "作者：" + AUTHOR)
    )
    routes["/html/book"] = (
        "<h1>错误的书名</h1><section>" +
        routes["/html/book"].replace(BOOK, "书名：" + BOOK) + "</section>"
    )
    routes["/html/toc"] = "".join(
        f'<div class="chapter"><a class="title" href="chapter-{i}">{title}</a></div>'
        for i, (title, _) in reversed(list(enumerate(CHAPTERS, 1)))
    )
    routes["/json/search"] = {"items": [
        {"title": "跳过", "url": "unwanted"},
        {"title": BOOK, "writer": AUTHOR, "url": "book", "keep": True,
         "meta": {"id": "book", "active": False, "tags": [0]}},
    ]}
    routes["/json/book"] = {"title": "书名：" + BOOK, "writer": AUTHOR, "toc": "toc"}
    routes["/json/toc-more"] = {"items": routes["/json/toc"]["items"][1:]}
    routes["/json/toc"] = {
        "items": routes["/json/toc"]["items"][:1],
        "more": [post("toc", '{"cursor":"page#2"}')],
    }
    for n, prose in enumerate(HTML, 1):
        routes[f"/html/chapter-{n}"] = (
            "<article>提示文字【删】" + prose.replace("\n", "<br>") + "</article>"
        )
    for n, prose in enumerate(PAGED, 1):
        left, center, right = prose.split("\n")
        routes[f"/json/chapter-{n}"] = {
            "payload": json.dumps({"body": "【删】" + left}, ensure_ascii=False),
            "next": [f"part-{n}", f"chapter-{3-n}", f"part-{n}#again", f"end-{n}"],
        }
        routes[f"/json/part-{n}"] = {
            "payload": json.dumps({"body": center}, ensure_ascii=False),
        }
        routes[f"/json/end-{n}"] = {
            "payload": json.dumps({"body": right}, ensure_ascii=False),
        }

    def do_POST(self):
        # The next page uses the same endpoint. Give the test recorder a
        # different internal route only after checking the actual request.
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path != "/json/toc" or body != b'{"cursor":"page#2"}':
            return self.send_error(400, "unexpected page")
        self.path = "/json/toc-more"
        super().do_GET()

    def do_GET(self):
        if self.path == "/json/toc-more":
            return self.send_error(405, "requires POST")
        if getattr(self.server, "bad_last", False):
            self.routes = {**type(self).routes,
                           "/json/end-1": {"payload": json.dumps({"body": "坏页"})}}
        super().do_GET()


def chapter_request(edition, index):
    # Match native/book.c. The last chapter wraps to the first URL so the
    # parser can distinguish a continuation from an unrelated chapter.
    return dict(source=edition.source, url=edition.url(index), toc_url=edition.binding["tocUrl"],
                next=edition.url((index + 1) % len(edition.texts)), book_url=edition.binding["bookUrl"])


def kindle_read(require, edition, offline=False):
    file, entry = edition.source, edition.binding
    if not offline:
        hits = require("search", source=file, key=KEYWORD, page=1)
        assert len(hits) == 1, hits
        hit, = hits
        assert (hit["name"], hit["author"], hit["bookUrl"]) == (BOOK, AUTHOR, entry["bookUrl"]), hit
        info = require("detail", source=file, url=entry["bookUrl"])
        assert (info["name"], info["author"], info["tocUrl"]) == (BOOK, AUTHOR, entry["tocUrl"]), info
        edition.check_toc(require("toc", source=file, url=entry["tocUrl"], book_url=entry["bookUrl"]))
    for i, expected in enumerate(edition.texts):
        body = require("content", **chapter_request(edition, i), cached_read=offline)["body"]
        assert body == expected, (edition.origin, i, body, expected)


def host(worker, rules, dav):
    with TemporaryDirectory() as tmp:
        def require(op, **fields):
            result = request([worker, tmp], op, **fields)
            assert result["ok"], (op, result)
            return result["result"]

        files = require("import", sources=rules)["files"]
        editions = [Edition(rule["bookSourceUrl"], file, prose)
                    for rule, file, prose in zip(rules, files, (HTML, PAGED), strict=True)]
        assert not dav.visits
        for edition in editions:
            kindle_read(require, edition)
        for path in ("/json/toc-more", "/json/part-1", "/json/end-1", "/json/chapter-2"):
            assert dav.visits.count(path) == 1, dav.visits
        assert not dav.leaks
        dav.bad_last = True
        failed = request([worker, tmp], "content", **chapter_request(editions[-1], 0), refresh=True)
        assert failed.get("errorCode") == "SOURCE_SCRIPT_FAILED", failed
        before = dav.visits.copy()
        dav.site_down = True
        for edition in editions:
            kindle_read(require, edition, True)
        assert dav.visits == before
        print("PASS host shared sources, all four stages, page links and exact offline text")


def roundtrip(guests, dav, rules):
    expected = {r["bookSourceUrl"]: r for r in rules}
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=rules)
    phone(dav, "sync")
    rows = sources(dav)
    check_rules(rows, expected)
    check_rules(manifest(dav)["sources"], expected)
    files = {key: row["kindleSourceFile"] for key, row in rows.items()}
    for guest in guests:
        guest.sync()
        check_rules(kindle_rules(guest, files), expected)
    assert not dav.visits, "source management must not run the site rules"
    print("PASS exact script rules on DAV and all four devices, no site traffic on import or sync")
    editions = []
    for rule, prose in zip(rules, (HTML, PAGED), strict=True):
        origin = rule["bookSourceUrl"]
        edition = Edition(origin, files[origin], prose)
        info, toc = discover(dav, edition)
        added = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
        assert added["id"] == edition.mobile
        if prose is PAGED:
            start = len(dav.visits)
            dav.bad_last = True
            failed = phone(dav, "online", action="read", id=edition.mobile, chapter=0, expect=False)
            assert "脚本" in failed["status"] and "坏页" not in failed["status"], failed
            assert dav.visits[start:] == ["/json/chapter-1", "/json/part-1", "/json/end-1"]
            dav.bad_last = False
            restart()
            print("PASS Android rejected a failed final page, retry after process restart")
        for i in range(2):
            edition.read_phone(dav, i)
        editions.append(edition)
    print("PASS Android selected rows, metadata, ordered TOC, four chapters and continuation links")
    adb("shell", "am", "force-stop", PACKAGE)
    for model, guest in zip(("PW2", "KPW3", "KV"), guests, strict=True):
        assert not adb("shell", f"pidof {PACKAGE} || true").strip()
        for edition in editions:
            kindle_read(guest.require, edition)
        print("PASS", model, "independent search, details, TOC and exact chapter text with lab app stopped")
    assert not adb("shell", f"pidof {PACKAGE} || true").strip()
    for path in ("/json/toc-more", "/json/part-1", "/json/end-1", "/json/part-2",
                 "/json/end-2", "/json/chapter-1", "/json/chapter-2"):
        expected = 5 if path in ("/json/chapter-1", "/json/part-1", "/json/end-1") else 4
        assert dav.visits.count(path) == expected, (path, dav.visits)
    print("PASS GET/POST at one TOC URL, three-page chapters, duplicates and next chapter boundaries on all four readers")
    dav.bad_last = True
    for guest in guests:
        start = len(dav.visits)
        failed = guest.reply("content", **chapter_request(editions[-1], 0), refresh=True)
        assert failed.get("errorCode") == "SOURCE_SCRIPT_FAILED", failed
        assert dav.visits[start:] == ["/json/chapter-1", "/json/part-1", "/json/end-1"]
    print("PASS all three Kindles rejected bad final pages during cache refresh")
    assert not dav.leaks
    before = dav.visits.copy()
    dav.site_down = True
    for guest in guests:
        for edition in editions:
            kindle_read(guest.require, edition, True)
    restart()
    for edition in editions:
        for i in range(2):
            edition.read_phone(dav, i)
    assert dav.visits == before, dav.visits[len(before):]
    print("PASS 16 offline reopens, no site requests or DAV credentials sent to test sites")


def run(args):
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        dav.RequestHandlerClass = ScriptPages
        dav.site_down, dav.leaks, dav.visits = False, [], []
        rules = fixtures(f"http://127.0.0.1:{dav.server_port}")
        if args.host:
            return host(args.worker, rules, dav)
        assert args.key and len(set(args.ports)) == 3
        initialize()
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(port, args.key, args.worker, dav)) for port in args.ports]
        roundtrip(guests, dav, rules)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--key", type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--host", action="store_true")
    modes.add_argument("--ports", type=int, nargs=3, metavar=("PW2", "KPW3", "KV"))
    run(parser.parse_args())
