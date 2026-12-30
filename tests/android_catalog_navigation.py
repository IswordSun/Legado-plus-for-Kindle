"""Retry only explicit searches and home visits. Use the disposable offline lab."""
import argparse
from threading import Event
from urllib.parse import urlsplit, parse_qs
from android_catalog_queue import Store, pick
from android_companion_replay import reader_reverse
from android_groups_replay import initialize
from android_groups_ui import tap, control, nodes
from android_reader_find_ui import text, wait_for
from android_sources_ui import enter
from android_webdav_guest import server


class Unsteady(Store):
    def html(self, body):
        page = ('<meta name="viewport" content="width=device-width">'
                '<style>a {display:block;padding:14px}</style>'+body)
        self.respond(page.encode(), **{"Content-Type": "text/html"})

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            self.server.home += 1
            if self.server.home == 1:
                return self.send_error(503)
            return self.html('<input type="checkbox" name="extensions[]">Home'
                             '<a href="/book.epub">Book</a>')
        if url.path.startswith("/s/"):
            self.server.searches.append(self.path)
            if url.path == "/s/boat" and len(self.server.searches) == 1:
                return self.send_error(502)
            if url.path == "/s/slow":
                self.server.slow.set()
                self.server.release.wait(45)
                return self.send_error(503)
            if url.path == "/s/busy":
                return self.send_error(429)
            return self.html('<p>Results '+url.path[3:]+'</p><img src="/missing.png">')
        if url.path == "/missing.png":
            self.server.image.set()
            return self.send_error(503)
        return super().do_GET()


class SlowComic(Store):
    def do_GET(self):
        if self.path != "/list.php?s=sea":
            return super().do_GET()
        self.server.queries += 1
        if self.server.queries == 1:
            self.server.release.wait(50)
            return
        self.respond(b'<meta name="viewport" content="width=device-width">'
                     b'<form action="/submit" method="post"><button>Post once</button></form>',
                     **{"Content-Type": "text/html"})

    def do_POST(self):
        assert self.path == "/submit"
        self.server.posts += 1
        self.send_error(503)


def run_comic(site):
    site.RequestHandlerClass = SlowComic
    site.requests, site.release = [], Event()
    site.queries = site.posts = 0
    tap("发现")
    tap("Kmoe 漫画")
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    control("Reading room")
    enter("输入漫画名", "sea")
    tap("搜索")
    wait_for("slow comic site", lambda t: "停止等待" in text(t), timeout=16)
    tap("停止等待")
    control("已停止等待")
    assert site.queries == 1
    site.release.set()
    tap("重试搜索")
    tap("Post once")
    tree = wait_for("failed form", lambda t: "Error code: 503" in text(t))
    assert "重试" not in text(tree)
    tap("站点首页")
    control("Reading room")
    assert site.queries == 2 and site.posts == 1
    print("PASS stopped a slow comic search, retried once, no form replay")


def run(site):
    site.RequestHandlerClass = Unsteady
    site.home, site.requests, site.searches = 0, [], []
    site.image, site.slow, site.release = Event(), Event(), Event()
    tap("发现")
    tap("Z-Library")
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    wait_for("home 503", lambda t: "站点返回 503" in text(t), timeout=16)
    assert site.home == 1
    tap("重试首页")
    pick("Book")
    control("待下载 · 1")
    assert site.home == 2 and "/book.epub" not in site.requests
    tap("图书格式，全部格式")
    tap("EPUB")
    enter("输入书名或作者", "boat")
    tap("搜索")
    wait_for("filtered search 502", lambda t: "站点返回 502" in text(t), timeout=16)
    assert len(site.searches) == 1
    tap("重试搜索")
    wait_for("retry success", lambda t: "Results boat" in text(t))
    control("待下载 · 1")
    assert site.image.wait(3)
    assert len(site.searches) == 2 and site.searches[0] == site.searches[1], site.searches
    assert parse_qs(urlsplit(site.searches[1]).query) == {"extensions[]": ["epub"]}
    assert "重试搜索" not in text(list(nodes()))
    print("PASS manual home and filtered search retries preserve queue, ignore image 503")

    enter("boat", "slow", old="boat")
    tap("搜索")
    assert site.slow.wait(4)
    tap("搜索")
    wait_for("slow feedback", lambda t: "搜索较慢" in text(t), timeout=13)
    assert len(site.searches) == 3
    enter("slow", "island", old="slow")
    tap("搜索")
    wait_for("new search", lambda t: "Results island" in text(t))
    site.release.set()
    control("待下载 · 1")
    assert "重试搜索" not in text(list(nodes()))
    print("PASS slow feedback, repeated tap coalesced, new query replaces stale response")
    enter("island", "busy", old="island")
    tap("搜索")
    control("请求过于频繁，请稍后再试")
    assert "重试搜索" not in text(list(nodes()))
    assert len(site.searches) == 5 and "/book.epub" not in site.requests
    print("PASS rate limit never auto-replayed and zero file requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--comic", action="store_true")
    args = parser.parse_args()
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        try:
            (run_comic if args.comic else run)(fixture)
        except Exception:
            print("Navigation", fixture.requests, text(list(nodes()))[:360])
            raise
        finally:
            if hasattr(fixture, "release"):
                fixture.release.set()
