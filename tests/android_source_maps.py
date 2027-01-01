"""Native imported-source replay. Only synthetic JSON, loopback and disposable emulators."""
import argparse
import json
from pathlib import Path

from android_groups_ui import PACKAGE, adb, control, press, tap
from android_sources_replay import phone, source, sources
from android_online_replay import Edition, JSON, Sites, discover, initialize, reverse, server
from android_reader_reviews import menu
from android_source_engine import kindle_read
from android_webdav_guest import device
from source_replay import AUTHOR, BOOK, CHAPTERS, make_sources


SUFFIX = "@js:result=decorate(result)"


class Decorated(Edition):
    @property
    def binding(self):
        return {**super().binding, "bookUrl": self.origin + "/book" + SUFFIX}


def fixture(base):
    _, rule = make_sources(base)
    # Legacy request pacing exceeds the Android CPU step but should not
    # busy-spin or lose the original keyword on either platform.
    rule["searchUrl"] = (
        "@js:var started=Date.now(); while(Date.now()-started<650){}; "
        "'" + base + "/json/search?q='+java.encodeURIComponent(key)+'&page='+page")
    rule["ruleSearch"] = dict(
        bookList="$.search_tabs[?(@.tab_type==3)].data[*].book_data[*]||$.data.search_book_data_list[*]",
        name="$.book_name", author="$.author", bookUrl=f'<js>"{base}/json/"+result.get("book_id")+"{SUFFIX}"</js>')
    rule["ruleBookInfo"] = dict(init="$.data.book_info", name="book_name", author="author",
                                tocUrl="$.toc")
    rule["ruleToc"] = dict(chapterList="$.data.item_data_list[*]", chapterName="$..title",
                           chapterUrl=base + "/json/chapter-{{$..item_id}}")
    rule["jsLib"] = ("function issue(){return '接口错误 code=undefined {}';}"
                     "function decorate(link){return link+'?via=script';}"
                     "function token(row){return row.key;}")
    rule["ruleContent"] = dict(content=(
        "@js:var payload=JSON.parse(result); if (!chapter.url.endsWith('/chapter-1') && !chapter.url.endsWith('/chapter-2')"
        " || !book.bookUrl.includes('/book')) throw new Error('wrong reading context');"
        "payload.data.text==='bad' ? issue() : JSON.parse(java.ajax(chapter.url+'-body'))"))
    rule["ruleReview"] = dict(
        reviewSummaryUrl="<js>baseUrl.indexOf('chapter-')>=0?'/json/counts':''</js>", indexBase=0,
        summaryListRule="<js>var map=JSON.parse(src).data.data;"
                        "Object.keys(map).map(k=>Object.assign({_k:k},map[k]))</js>",
        summaryParagraphIndexRule="@js:parseInt(src._k)", summaryCountRule="@js:String(src.count||0)",
        summaryParagraphDataRule="@js:token(src)",
        reviewDetailUrl=("@js:'/json/comments/'+paraIndex+'/'+encodeURIComponent(paraData)+','+"
                         "JSON.stringify({method:'POST',body:JSON.stringify({id:paraData,page:page})})"),
        detailListRule="$.data.data_list[*]", detailContentRule=(
            "<js>var c=src.get('comment').get('common').get('content');"
            "JSON.stringify({text:c.get('text'),likeCount:1})</js>"),
        detailNameRule="$.comment.common.user_info.base_info.user_name")
    return rule


COMMENT = "这一段写的是敲门声。"


class Pages(Sites):
    def do_POST(self):
        if self.path != "/json/comments/1/p2":
            return super().do_POST()
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if (self.headers.get("Cookie") or self.headers.get("Authorization")
                or self.headers.get_content_type() != "application/json"
                or json.loads(body) != {"id": "p2", "page": 1}):
            self.send_error(400)
            return
        self.server.visits.append(self.path)
        result = dict(code=0, data=json.dumps(self.routes[self.path]["data"]))
        self.reply(200, json.dumps(result).encode(), **{"Content-Type": "application/json"})

    def do_GET(self):
        if self.path.startswith("/json/comments/"):
            self.send_error(405)
            return
        if self.path.startswith("/json/book") and self.path != "/json/book?via=script":
            self.send_error(400)
            return
        super().do_GET()

    book = dict(book_id="book", book_name=BOOK, author=AUTHOR, toc="toc")
    info = dict(user_info=dict(base_info=dict(user_name="小舟")), content=dict(text=COMMENT))
    routes = {
        "/json/bad/chapter-1": dict(data=dict(text="bad")),
        "/json/search": dict(search_tabs=[dict(tab_type=1, data=[]),
                                         dict(tab_type=3, data=[dict(book_data=[book])])]),
        "/json/book": dict(data=dict(book_info=book)),
        "/json/toc": dict(data=dict(item_data_list=[dict(title=x[0], item_id=str(i))
                                                    for i, x in enumerate(CHAPTERS, 1)])),
        "/json/counts": dict(data=dict(data={"0": {"count": 0}, "1": {"key": "p2", "count": "1"}})),
        "/json/comments/1/p2": dict(data=dict(data_list=[dict(comment=dict(common=info))])),
        **{f"/json/chapter-{i}": dict(data=dict(id=i)) for i in range(1, len(JSON)+1)},
        **{f"/json/chapter-{i}-body": dict(code=0, data=dict(
            chapterData=dict(itemId=f"chapter-{i}", isChapterLock=False, needPay=0, content=text),
            fmReadEnable=True
        ) if i == 1 else {
            "other": dict(content="不应串入相邻章节"), f"chapter-{i}": dict(code=0, content=text)
        }) for i, text in enumerate(JSON, 1)}
    }


def embedded_metadata(rule):
    """Fields that depend on the original attribute order and serialized rows."""
    rule["jsLib"] += """
var Optional = Packages.java.util.Arrays;
var label = CryptoJS.enc.Utf8.parse('书名🌊');
if (label.sigBytes !== 10 || label.toString(CryptoJS.enc.Utf8) !== '书名🌊') throw Error('bad UTF-8');
function rawRecord(document) {
    if (typeof Optional !== 'undefined') throw Error('unexpected class');
    var start = "<script id='data' type='application/json'>";
    var bounds = String(document).split(start);
    if (bounds.length !== 2) throw Error('missing metadata');
    return JSON.parse(bounds[1].split('</script>')[0]);
}
"""
    def markup(obj):
        return "<script id='data' type='application/json'>" + json.dumps(obj, ensure_ascii=False) + "</script>"

    Pages.routes["/json/search"] = markup([Pages.book])
    Pages.routes["/json/book"] = markup(Pages.book)
    Pages.routes["/json/toc"] = markup(Pages.routes["/json/toc"]["data"]["item_data_list"])
    rule["ruleSearch"]["bookList"] = "@js:rawRecord(src).map(r=>JSON.stringify(r))"
    rule["ruleBookInfo"] = dict(name="@js:rawRecord(src).book_name", author="@js:rawRecord(src).author",
                                tocUrl="@js:rawRecord(src).toc")
    rule["ruleToc"]["chapterList"] = "@js:rawRecord(src).map(r=>JSON.stringify(r))"


def android(site, rule):
    initialize()
    with reverse(site.server_port):
        phone(site, "connect", auto=False, sources=True)
        source(site, "import", rules=[rule])
        url = rule["bookSourceUrl"]
        book = Decorated(url, sources(site)[url]["kindleSourceFile"], JSON)
        info, toc = discover(site, book)
        added = phone(site, "online", action="add", info=info, chapters=toc)["result"]
        assert added["id"] == book.mobile, added
        book.read_phone(site, 0)
        press(BOOK)
        control(CHAPTERS[0][0])
        menu()
        tap("评论")
        control(JSON[0].splitlines()[1])
        tap("查看第 2 段评论")
        control(COMMENT)
        assert "/json/comments/1/p2" in site.visits
        adb("shell", "am", "force-stop", PACKAGE)
    print("PASS Android search, decorated detail, TOC, nested reader and batch body by ID, public JSON POST paragraph 2 comment")


def kindle(site, rule, worker, key, port):
    with device(port, key, worker, site) as guest:
        name, = guest.require("import", sources=[rule])["files"]
        book = Decorated(rule["bookSourceUrl"], name, JSON)
        kindle_read(guest.require, book)
        bad = guest.reply("content", source=name, url=rule["bookSourceUrl"]+"/bad/chapter-1",
                          book_url=book.binding["bookUrl"])
        assert not bad["ok"] and "undefined" not in str(bad), bad
        fields = dict(source=name, url=book.url(0), book_url=book.binding["bookUrl"])
        mark, = guest.require("review_marks", **fields)["marks"]
        assert (mark["id"], mark["count"]) == (2, 1), mark
        item, = guest.require("reviews", **fields, paragraph=2, page=1)["items"]
        assert (item["author"], item["body"]) == ("小舟", COMMENT), item
    print("PASS Kindle", port, "search, decorated detail, TOC, nested reader and batch body by ID, public JSON POST paragraph 2 comment")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--ports", nargs="+", type=int)
    parser.add_argument("--android", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--embedded", action="store_true", help="HTML scripts and serialized object rows")
    mode.add_argument("--fields", action="store_true",
                        help="Carry per-book variables into details and catalogue URLs")
    args = parser.parse_args()
    assert __debug__ and (args.ports or args.android)
    with server(nutstore=True) as site:
        site.RequestHandlerClass = Pages
        site.site_down, site.visits, site.leaks = False, [], []
        rule = fixture(f"http://127.0.0.1:{site.server_port}")
        if args.embedded:
            embedded_metadata(rule)
        if args.fields:
            Pages.book["prefix"] = "chapter-"
            rule["ruleSearch"].update(
                name="$.book_name@put:{link:$.toc,stem:$.prefix}",
                bookUrl=f"<js>'{rule['bookSourceUrl']}/{{{{$.book_id}}}}{SUFFIX}'</js>")
            rule["ruleBookInfo"]["tocUrl"] = "@get:{link}"
            rule["ruleToc"]["chapterUrl"] = "<js>'@get:{stem}{{$.item_id}}'</js>"
        if args.android:
            android(site, rule)
        for port in args.ports or []:
            kindle(site, rule, args.worker, args.key, port)
        assert not site.leaks
