"""Android reader login regression. No pairing, real accounts or third-party requests."""
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from android_online_replay import Sites, Edition, HTML, discover
from android_sources_replay import initialize, phone, reverse, server, source, sources
from android_sources_faults import restart
from android_groups_ui import adb, control, tap
from android_sources_ui import enter
from source_replay import BOOK, KEYWORD, ReplayHandler, make_sources

TOKEN = "reader=fixture-only"


class LoginSite(Sites):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/login":
            self.server.opened += 1
            self.reply(200, b'<!DOCTYPE html><meta name="viewport" content="width=device-width">'
                       b'<form action="/signed" method="post"><button style="width:100%;height:240px">'
                       b'Sign in as test reader</button></form>', **{"Content-Type": "text/html"})
        elif path.startswith("/html/"):
            present = TOKEN in self.headers.get("Cookie", "")
            self.server.visits.append((path, present))
            if not present:
                return self.reply(401)
            if path == "/html/search" and parse_qs(urlsplit(self.path).query) == {"q": ["beacon"], "page": ["1"]}:
                self.path = path+"?"+urlencode({"q": KEYWORD, "page": "1"})
            ReplayHandler.do_GET(self)
        elif path == "/favicon.ico":
            self.reply(404)
        else:
            if self.headers.get("Cookie"):
                self.server.leaks.append(path)
            super().do_GET()

    def do_POST(self):
        if self.path != "/signed":
            return self.reply(400)
        self.server.signed += 1
        self.reply(200, b'<html><body>Ready</body></html>',
                   **{"Content-Type": "text/html", "Set-Cookie": TOKEN + "; Max-Age=300; Path=/; HttpOnly"})


def fixture(dav):
    dav.RequestHandlerClass = LoginSite
    dav.visits, dav.leaks, dav.site_down = [], [], False
    dav.signed = dav.opened = 0
    base = f"http://127.0.0.1:{dav.server_port}"
    rule, other = make_sources(base)
    rule.update(bookSourceName="Beacon", loginUrl="/login")
    other.update(bookSourceName="Harbor", loginUrl="/login")
    return rule, other


def login(dav):
    tap("发现")
    tap("书源管理")
    tap("登录 Beacon")
    control("完成")
    assert dav.opened == 1
    adb("shell", "input", "tap", "420", "400")
    time.sleep(1)
    assert dav.signed == 1
    tap("完成")
    control("管理登录 Beacon")


def standalone(dav):
    rule, _ = fixture(dav)
    source(dav, "import", rules=[rule])
    login(dav)
    tap("返回发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    tap(BOOK)
    control("共 2 章")
    tap("加入书架")
    tap("离线下载")
    tap("整本书")
    tap("开始下载")
    deadline = time.monotonic()+12
    while not all(("/html/chapter-"+str(i), True) in dav.visits for i in (1, 2)):
        assert time.monotonic()<deadline, dav.visits
        time.sleep(.15)
    assert not dav.files
    print("PASS reader UI without a paired Kindle or configured WebDAV account")


def exercise(dav):
    rule, other = fixture(dav)
    origin = rule["bookSourceUrl"]
    phone(dav, "connect", sources=True, auto=False)
    source(dav, "import", rules=[rule, other])
    book = Edition(origin, sources(dav)[origin]["kindleSourceFile"], HTML)
    phone(dav, "online", action="search", url=origin, keyword=KEYWORD, expect=False)
    assert dav.visits.pop() == ("/html/search", False)
    login(dav)
    restart()
    info, toc = discover(dav, book)
    phone(dav, "online", action="add", info=info, chapters=toc)
    book.read_phone(dav, 0)
    phone(dav, "online", action="download", command="enqueue", id=book.mobile, first=0, last=1)
    until = time.monotonic()+18
    while True:
        tasks = phone(dav, "online", action="download", command="list")["result"]["tasks"]
        if tasks and tasks[0]["state"] == "done" and tasks[0]["done"] == 2:
            break
        assert time.monotonic() < until, tasks
        time.sleep(.25)
    assert set(dav.visits) == {("/html/"+s, True) for s in ("search", "book", "toc", "chapter-1", "chapter-2")}, dav.visits
    print("PASS local web login, process restart, search, book, TOC, online reading and offline download")
    phone(dav, "online", action="search", url=other["bookSourceUrl"], keyword=KEYWORD)
    phone(dav, "sync", id=book.mobile)
    assert not dav.leaks and not any(TOKEN.encode() in value for value in dav.files.values())
    tap("发现")
    tap("书源管理")
    tap("管理登录 Beacon")
    tap("清除本机登录")
    control("登录 Beacon")
    phone(dav, "online", action="search", url=origin, keyword=KEYWORD, expect=False)
    assert dav.visits[-1] == ("/html/search", False)
    before = len(dav.visits)
    book.read_phone(dav, 1)
    assert len(dav.visits) == before
    print("PASS same-host second source isolation, DAV, local sign-out and preserved offline book")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        standalone(dav)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
