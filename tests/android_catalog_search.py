"""Exercise the actual Android book format picker against a synthetic local form."""
from urllib.parse import parse_qs, unquote, urlsplit

from android_catalog_queue import Store
from android_companion_replay import reader_reverse
from android_discover_books import OUT, download, snap
from android_formats_guest import NAMES
from android_groups_replay import initialize
from android_groups_ui import cards, control, tap
from android_reader_find_ui import wait_for, text
from android_sources_ui import enter
from android_webdav_guest import server


class Library(Store):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            body = '<form><select multiple name="extensions[]"><option>epub</option></select></form>Room'
        elif url.path.startswith("/s/"):
            params = parse_qs(url.query)
            self.server.queries.append((unquote(url.path[3:]), params))
            exts = ",".join(params.get("extensions[]", [])) or "all"
            page = params.get("page", ["1"])[0]
            body = (f"<p>Results {exts} p{page}</p>"
                    '<a href="?page=2">Next page</a>'
                    '<a href="/detail">Details</a>'
                    '<a href="/book.epub">Book</a>')
        elif url.path == "/detail":
            body = "<p>Detail view</p>"
        else:
            return super().do_GET()
        html = ('<meta name="viewport" content="width=device-width">'
                '<style>a{display:block;padding:18px}</style>'+body)
        self.respond(html.encode(), **{"Content-Type": "text/html"})


def visible(label):
    return wait_for(label, lambda t: label in text(t), timeout=18)


def run(site):
    site.RequestHandlerClass = Library
    site.queries, site.requests = [], []
    site.page = b'<meta name="viewport" content="width=device-width"><p>Series</p>'
    tap("发现")
    tap("Z-Library")
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    visible("Room")
    tap("图书格式，全部格式")
    control("图书格式")
    snap("format-picker")
    tap("Kindle（AZW3、MOBI）")
    assert not site.queries
    term = "sea/boat&ink"
    enter("输入书名或作者", term)
    tap("搜索")
    visible("Results azw3,mobi p1")
    kindle = {"extensions[]": ["azw3", "mobi"]}
    assert site.queries == [(term, kindle)], site.queries
    tap("Next page")
    visible("Results azw3,mobi p2")
    assert site.queries[-1] == (term, dict(kindle, page=["2"]))
    tap("Details")
    visible("Detail view")
    tap("返回")
    visible("Results azw3,mobi p2")
    control("图书格式，Kindle（AZW3、MOBI）")
    control(term)
    print("PASS detected form, encoded keyword, combined Kindle filter, pagination and detail return")
    tap("图书格式，Kindle（AZW3、MOBI）")
    tap("PDF")
    visible("Results pdf p1")
    assert site.queries[-1] == (term, {"extensions[]": ["pdf"]})
    tap("返回")
    visible("Results azw3,mobi p2")
    tap("图书格式，Kindle（AZW3、MOBI）")
    tap("全部格式")
    visible("Results all p1")
    assert site.queries[-1] == (term, {})
    print("PASS new format resets pagination, browser Back restores previous format, clear omits filters")
    tap("图书格式，全部格式")
    tap("EPUB")
    visible("Results epub p1")
    assert site.queries[-1] == (term, {"extensions[]": ["epub"]})
    download("Book")
    cards(NAMES["epub"])
    assert site.requests.count("/book.epub") == site.requests.count("/files/book?id=1") == 1
    tap("发现")
    tap("Kmoe 漫画")
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    visible("Room")
    control("选卷")
    enter("输入漫画名", "sea")
    tap("搜索")
    visible("Series")
    assert site.queries[-1] == (term, {"extensions[]": ["epub"]})
    print("PASS filtered EPUB download and unfiltered comic search")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        try:
            run(fixture)
        finally:
            print("Synthetic searches", fixture.queries)
