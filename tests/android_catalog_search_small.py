"""Small-screen search, standalone formats and an explicit site paging filter."""
from urllib.parse import parse_qs, urlsplit

from android_catalog_queue import Store
from android_catalog_search import visible
from android_companion_replay import reader_reverse
from android_discover_books import OUT, snap
from android_groups_replay import initialize
from android_groups_ui import control, tap
from android_sources_ui import enter
from android_webdav_guest import server


class ShortForm(Store):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            body = '<input type="checkbox" name="e[]" value="mobi">Library home'
        elif url.path == "/s/sail":
            params = parse_qs(url.query)
            self.server.searches.append(params)
            result = ",".join(params.get("e[]", []))
            body = (f"<p>Search {result}</p>"
                    '<a href="?page=2&amp;e%5B%5D=pdf">PDF results</a>')
        else:
            return self.send_error(404)
        page = '<meta name="viewport" content="width=device-width"><style>a{display:block;padding:16px}</style>'
        self.respond((page+body).encode(), **{"Content-Type": "text/html"})


def run(site):
    site.RequestHandlerClass = ShortForm
    site.searches = []
    tap("发现")
    tap("Z-Library")
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    visible("Library home")
    tap("图书格式，全部格式")
    control("MOBI")
    snap("format-picker-small")
    tap("AZW3")
    enter("输入书名或作者", "sail")
    tap("搜索")
    visible("Search azw3")
    tap("图书格式，AZW3")
    tap("取消")
    control("图书格式，AZW3")
    assert site.searches == [{"e[]": ["azw3"]}]
    tap("图书格式，AZW3")
    tap("MOBI")
    visible("Search mobi")
    tap("PDF results")
    visible("Search pdf")
    control("图书格式，PDF")
    assert site.searches == [{"e[]": ["azw3"]}, {"e[]": ["mobi"]}, {"page": ["2"], "e[]": ["pdf"]}]
    print("PASS AZW3 and MOBI, cancel without resubmit and explicit site pagination preserved")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        run(fixture)
