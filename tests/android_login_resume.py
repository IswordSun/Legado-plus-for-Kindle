"""Replay expired book-site sessions on the isolated reader, without WebDAV or pairing."""
from collections import Counter
import time
from urllib.parse import urlencode, urlsplit

from android_groups_ui import adb, control, tap
from android_phone_source_login import LoginSite, fixture, initialize, phone, reverse, server, source
from android_sources_ui import enter
from source_replay import BOOK, CHAPTERS, KEYWORD


class Expiring(LoginSite):
    routes = dict(LoginSite.routes)
    routes["/json/search"] = {"items": [{"title": "海港手记", "writer": "甲", "url": "book"}]}

    def do_GET(self):
        path = urlsplit(self.path).path
        self.server.hits[path] += 1
        if path == "/json/search":
            self.path = path+"?"+urlencode({"q": KEYWORD, "page": "1"})
        if self.server.signed < self.server.required.get(path, 0):
            if path == "/html/toc":
                return self.reply(302, Location="/login?from=toc")
            return self.reply(401)
        super().do_GET()


def sign_in(dav, label):
    count = dav.signed
    tap(label)
    control("完成")
    adb("shell", "input", "tap", "420", "400")
    time.sleep(1)
    assert dav.signed == count+1
    tap("完成")


def exercise(dav):
    rules = fixture(dav)
    dav.RequestHandlerClass = Expiring
    dav.hits = Counter()
    dav.required = {"/html/search": 1, "/html/toc": 2, "/html/chapter-1": 3, "/html/chapter-2": 4}
    source(dav, "import", rules=list(rules))
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    control("海港手记")
    tap("登录后重试")
    tap("取消")
    control("登录后重试")
    assert not dav.signed and dav.hits["/html/search"] == 1
    sign_in(dav, "登录后重试")
    control("找到 2 本")
    assert dav.hits["/json/search"] == 1 and dav.hits["/html/search"] == 2
    print("PASS cancel, retain successful results and retry only the challenged source")
    tap(BOOK)
    control("登录后继续")
    assert dav.opened == 2
    sign_in(dav, "登录后继续")
    control("共 2 章")
    assert dav.hits["/html/book"] == 1 and dav.hits["/html/toc"] == 2
    print("PASS redirect to configured login page and resume TOC without reloading details")
    tap("加入书架")
    tap(CHAPTERS[0][0])
    sign_in(dav, "登录后继续")
    control(CHAPTERS[0][0])
    assert dav.hits["/html/chapter-1"] == 2
    adb("shell", "input", "keyevent", "BACK")
    tap("离线下载")
    tap("整本书")
    tap("开始下载")
    sign_in(dav, BOOK+"，登录续传")
    control(BOOK+"，清除记录")
    control("已完成")
    assert dav.hits["/html/chapter-1"] == dav.hits["/html/chapter-2"] == 2, dav.hits
    assert not dav.files and not dav.leaks
    print("PASS opening chapter, download continuation and cache reuse", dav.hits)


class Refusing(LoginSite):
    def do_GET(self):
        if self.path.startswith("/dav/"):
            return super().do_GET()
        if self.headers.get("Cookie"):
            self.server.leaks.append(self.path)
        if self.server.redirect:
            return self.reply(302, Location=self.server.redirect)
        return self.reply(self.server.status)


def refusals():
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port), \
            server(nutstore=True) as other, reverse(other.server_port):
        rule, _ = fixture(dav)
        fixture(other)
        for site in (dav, other):
            site.RequestHandlerClass = Refusing
            site.status, site.redirect = 401, ""
        phone(dav, "connect", sources=True, auto=False)
        source(dav, "import", rules=[rule])

        def denied():
            return phone(dav, "online", action="search", url=rule["bookSourceUrl"],
                         keyword=KEYWORD, expect=False)["status"]

        assert "LoginRequired" in denied()
        dav.status = 403
        assert "拒绝访问" in denied()
        dav.redirect = f"http://127.0.0.1:{other.server_port}/login"
        assert "拒绝访问" in denied()
        assert other.calls[-1] == ("GET", "/login", 401)
        assert not dav.leaks and not other.leaks
        dav.redirect, dav.status = "", 429
        assert "LoginRequired" not in denied()
        assert dav.calls[-1][-1] == 429
        print("PASS no login prompt for forbidden, cross-origin or rate-limited requests")


if __name__ == "__main__":
    refusals()
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
