"""Select one of two identically named sources without a Kindle or a DAV account."""
from pathlib import Path
import time
from urllib.parse import urlsplit

from android_groups_ui import adb, control, tap
from android_phone_source_login import LoginSite, fixture, initialize, reverse, server, source
from android_sources_ui import enter
from source_replay import BOOK

OUT = Path(".build/lifecycle-evidence/android-search-scope")
FILTER = "搜索名称、网址或分组"


class Site(LoginSite):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.endswith("/search"):
            self.server.searches.append(self.path)
        super().do_GET()


def snap(name):
    time.sleep(.35)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def exercise(dav):
    primary, other = fixture(dav)
    primary.update(bookSourceGroup="Lighthouse")
    other.update(bookSourceName="Beacon", bookSourceGroup="Harbor")
    disabled = dict(primary, bookSourceName="Closed", bookSourceUrl=primary["bookSourceUrl"]+"-old", enabled=False)
    dav.RequestHandlerClass = Site
    dav.searches = []
    source(dav, "import", rules=[primary, other, disabled])
    tap("发现")
    tap("书源管理")
    enter(FILTER, "lighthouse")
    tap("Beacon")
    tap("在本机登录")
    control("完成")
    adb("shell", "input", "tap", "420", "400")
    time.sleep(1)
    assert dav.signed == 1
    tap("完成")
    control("管理本机登录")
    snap("detail")
    tap("仅搜此书源")
    control("仅搜此书源")
    enter("书名或作者", "beacon")
    tap("Beacon")
    control("2 个可用书源")
    control("已保存登录")
    snap("chooser")
    tap("仅看已保存登录")
    control("1 个可用书源")
    enter(FILTER, "harbor")
    control("没有符合条件的书源")
    tap("清空筛选词")
    enter(FILTER, "HTML")
    control("1 个可用书源")
    try:
        adb("shell", "wm", "size", "690x1430")
        control("HTML")
        control("1 个可用书源")
        snap("narrow")
    finally:
        adb("shell", "wm", "size", "840x1640")
    tap("返回在线搜书")
    control("仅搜此书源")
    control("beacon")
    assert not dav.searches
    tap("搜索")
    control(BOOK)
    expected = ["/html/search?q=beacon&page=1"]
    assert dav.searches == expected and dav.visits == [("/html/search", True)]
    print("PASS login, direct single-source search, duplicate names, filters, resize, cancel")
    tap("Beacon")
    tap("返回在线搜书")
    control(BOOK)
    tap("书源管理")
    tap("返回在线搜书")
    control("仅搜此书源")
    control("beacon")
    tap("搜索")
    control(BOOK)
    assert dav.searches == expected*2
    tap("书源管理")
    tap("管理登录 Beacon")
    tap("清除本机登录")
    enter(FILTER, "lighthouse")
    tap("停用Beacon")
    control("启用Beacon")
    tap("返回在线搜书")
    control("请重新选择")
    control("beacon")
    snap("disabled")
    tap("搜索")
    control("1 个可用书源")
    tap("仅看已保存登录")
    control("暂无已保存登录的可用书源")
    tap("返回在线搜书")
    tap("书源管理")
    tap("返回在线搜书")
    control("请重新选择")
    assert dav.searches == expected*2 and not dav.files and not dav.leaks
    print("PASS scope and keyword retained, login cleared, disabled source never falls back to all")


def replaced(dav):
    primary, other = fixture(dav)
    dav.RequestHandlerClass = Site
    dav.searches = []
    source(dav, "import", rules=[primary, other])
    tap("发现")
    tap("在线搜书")
    tap("全部书源")
    tap("Beacon")
    enter("书名或作者", "private")
    # Replace the active rule while the user is composing the query.
    source(dav, "import", rules=[dict(primary, bookSourceName="Changed", searchUrl=other["searchUrl"])])
    tap("搜索")
    control("请重新选择")
    control("private")
    tap("选择书源")
    control("Changed")
    tap("Changed")
    control("仅搜此书源")
    tap("书源管理")
    source(dav, "delete", urls=[primary["bookSourceUrl"]])
    tap("返回在线搜书")
    control("请重新选择")
    control("private")
    tap("搜索")
    control("1 个可用书源")
    tap("全部书源")
    control("private")
    assert not dav.searches and not dav.leaks and not dav.files, dav.searches
    print("PASS replacement before submit, deletion during management, explicit return to all without sending")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        replaced(dav)
