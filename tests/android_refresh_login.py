"""On-device sign-in while refreshing shelf and reader catalogues in LegadoLab."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from android_groups_ui import PACKAGE, adb, cards, control, launch, press, tap
from android_illustrated_ui import displayed
from android_login_recreate import confirm, prompt
from android_phone_source_login import LoginSite, TOKEN, fixture
from android_sources_replay import initialize, phone, reverse, server, source
from source_replay import BOOK, CHAPTERS, KEYWORD, ReplayHandler

OUT = Path(".build/lifecycle-evidence/android-refresh-login")


def snap(name):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (name+".png")).write_bytes(adb("exec-out", "screencap", "-p"))


class Catalogs(LoginSite):
    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith(("/html/", "/json/")):
            return super().do_GET()
        dav = self.server
        dav.requests[path] += 1
        if self.headers.get("Authorization") or (path.startswith("/json/") and self.headers.get("Cookie")):
            dav.leaks.append(path)
        self.routes = dict(dav.pages)
        if path == "/html/new":
            if dav.signed < 2 or TOKEN not in self.headers.get("Cookie", ""):
                return self.reply(401)
            self.routes[path] = "<article>新航线绕过了海岬。</article>"
        if dav.refresh and "/toc" in path:
            if path.startswith("/html/"):
                if TOKEN not in self.headers.get("Cookie", "") or dav.refuse:
                    return self.reply(401)
                self.routes[path] += '<div class="chapter"><a class="title" href="new">第三章 新航线</a></div>'
            elif dav.fail_public:
                return self.reply(401)
            else:
                self.routes[path] = {"items": self.routes[path]["items"]+[dict(title="第三章 归途", url="new")]}
        ReplayHandler.do_GET(self)


def catalog(dav, name, second=False):
    html, api = fixture(dav)
    dav.RequestHandlerClass = Catalogs
    dav.requests = Counter()
    dav.refresh = dav.refuse = dav.fail_public = False
    html["bookSourceName"] = name
    del api["loginUrl"]
    dav.pages = dict(ReplayHandler.routes)
    if second:
        dav.pages["/html/search"] += dav.pages["/html/search"].replace('href="book"', 'href="book2"').replace(BOOK, "海港记事")
        dav.pages["/html/book2"] = dav.pages["/html/book"].replace('href="toc"', 'href="toc2"').replace(BOOK, "海港记事")
        dav.pages["/html/toc2"] = dav.pages["/html/toc"].replace("chapter-", "other-")
    return html, api


def seed(dav, rules):
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=rules)

    def online(action, **args):
        return phone(dav, "online", action=action, **args)["result"]

    for rule in rules:
        hits = online("search", url=rule["bookSourceUrl"], keyword=KEYWORD, page=1)["items"]
        for hit in hits:
            info = online("info", hit=hit)
            chapters = online("toc", info=info)
            online("add", info=info, chapters=chapters)
    adb("shell", "am", "force-stop", PACKAGE)
    launch()


def login(label, caller="HomeActivity"):
    if adb("shell", "settings", "get", "global", "always_finish_activities").strip() == b"1":
        prompt(label, caller)
    else:
        tap(label)
        control("完成")


def batch(dav, other):
    a, public = catalog(dav, "甲站", second=True)
    b, _ = catalog(other, "乙站")
    seed(dav, [a, b, public])
    for site in (dav, other):
        site.requests.clear()
        site.refresh = True
    tap("刷新书架目录")
    displayed("已检查 4 / 4 本", "1 本有变化", "3 本待登录", "甲站", "乙站")
    snap("grouped")
    original = Counter({"/html/toc": 1, "/html/toc2": 1, "/json/toc": 1})
    assert dav.requests == original and other.requests == {"/html/toc": 1}
    tap("选择书源登录")
    login("甲站 · 2 本")
    tap("取消")
    displayed("3 本待登录", "选择书源登录")
    assert dav.requests == original and other.requests == {"/html/toc": 1}
    tap("选择书源登录")
    login("甲站 · 2 本")
    confirm(dav)
    displayed("3 本有变化", "1 本待登录", "乙站")
    snap("remaining")
    original.update(["/html/toc", "/html/toc2"])
    assert dav.requests == original and other.requests == {"/html/toc": 1}
    other.refuse = True
    login("登录后继续")
    confirm(other)
    displayed("3 本有变化", "1 本待登录", "登录后继续")
    assert other.opened == 1 and other.requests == {"/html/toc": 2}
    other.refuse = False
    login("登录后继续")
    confirm(other)
    displayed("已检查 4 / 4 本", "4 本有变化", "关闭")
    tap("关闭")
    assert dav.requests == original and other.requests == {"/html/toc": 3}
    assert not dav.leaks and not other.leaks
    assert "1 章更新" in cards("海港记事")["海港记事"][0]
    print("PASS grouped source retries, cancellation, repeated refusal and no duplicate fetch", dav.requests, other.requests)


def single(dav):
    a, public = catalog(dav, "甲站")
    for path in ("/json/search", "/json/book"):
        record = dav.pages[path] = deepcopy(dav.pages[path])
        if path.endswith("/search"):
            record = record["items"][0]
        record["title"] = "海岛手记"
    seed(dav, [a, public])
    dav.requests.clear()
    dav.refresh = dav.fail_public = True
    press(BOOK, hold=True)
    tap("图书详情")
    tap("参与整架刷新")
    tap("关闭")
    tap("刷新书架目录")
    text = displayed("已检查 1 / 1 本", "1 本失败", "海岛手记")
    assert "登录后继续" not in text and dav.requests == {"/json/toc": 1}, text
    tap("关闭")
    press(BOOK, hold=True)
    tap("图书详情")
    tap("刷新目录")
    displayed("需要登录书源", BOOK, "甲站")
    snap("detail")
    login("登录后继续")
    confirm(dav)
    assert "1 章更新" in cards(BOOK)[BOOK][0]
    assert dav.requests == {"/json/toc": 1, "/html/toc": 2} and not dav.leaks, dav.requests
    print("PASS skip preference, no sign-in for unconfigured source, manual detail refresh", dav.requests)


def reader(dav):
    a, _ = catalog(dav, "甲站")
    seed(dav, [a])
    press(BOOK)
    control(CHAPTERS[0][0])
    adb("shell", "input", "tap", "420", "820")
    tap("目录")
    dav.requests.clear()
    dav.refresh = True
    tap("刷新目录")
    login("登录后继续", "BookActivity")
    tap("取消")
    control("登录后继续")
    assert dav.requests == {"/html/toc": 1}, dav.requests
    login("登录后继续", "BookActivity")
    confirm(dav)
    displayed("第三章 新航线", "1 章更新", "已存 1 / 3 章")
    snap("reader")
    assert dav.requests == {"/html/toc": 2} and not dav.leaks, dav.requests
    print("PASS reader catalogue resumed on original chapter, no body request")
    tap("只看新章")
    tap("下载新章")
    login("登录续传", "BookActivity")
    tap("取消")
    text = displayed("第三章 新航线", "登录续传")
    assert CHAPTERS[1][0] not in text and dav.requests == {"/html/toc": 2, "/html/new": 1}, dav.requests
    snap("retry")
    login("登录续传", "BookActivity")
    confirm(dav)
    text = displayed("已存 2 / 3 章", "1 章更新", "第三章 新航线")
    assert CHAPTERS[1][0] not in text, text
    snap("saved")
    tap("关闭")
    control("1 / 3 章  ·  1 / 1 页")
    assert dav.requests == {"/html/toc": 2, "/html/new": 2} and not dav.leaks, dav.requests
    print("PASS login resumes unread download without moving or marking the chapter read", dav.requests)


if __name__ == "__main__":
    initialize()
    with server() as dav, reverse(dav.server_port), server() as other, reverse(other.server_port):
        batch(dav, other)
    initialize()
    with server() as dav, reverse(dav.server_port):
        reader(dav)
    initialize()
    with server() as dav, reverse(dav.server_port):
        single(dav)
