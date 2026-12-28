"""Exercise combined filters, author search and bulk selection on LegadoLab."""
from pathlib import Path
import re
import time

from android_groups_replay import organize
from android_groups_ui import PACKAGE, adb, cards, control, launch, press, tap
from android_illustrated_ui import displayed
from android_online_replay import Sites
from android_sources_replay import initialize, phone, reverse, server, source
from android_sources_ui import enter
from android_webdav_replay import OTHER, OTHER_URL
from source_replay import AUTHOR, BOOK, make_sources

SECOND, GROUP, LOCAL = "远航日记", "海上故事", "星港样书"
OUT = Path(".build/lifecycle-evidence/android-shelf-view")


class ShelfSite(Sites):
    routes = dict(Sites.routes)
    routes["/html/book"] = routes["/html/book"].replace(AUTHOR, "Nora North")
    routes["/json/book"] = dict(routes["/json/book"], title=SECOND, writer="Sam South")


def capture(name):
    time.sleep(.4)
    (OUT / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def restart():
    adb("shell", "am", "force-stop", PACKAGE)
    launch()


def prepare(dav):
    dav.visits, dav.leaks, dav.site_down = [], [], False
    dav.RequestHandlerClass = ShelfSite
    phone(dav, "connect", auto=False, sources=True, groups=True)
    html, api = make_sources(f"http://127.0.0.1:{dav.server_port}")
    html["ruleBookInfo"]["intro"] = "@css:.intro@text"
    for spec in (html, api):
        spec["bookUrlPattern"] = re.escape(spec["bookSourceUrl"] + "/book")
    source(dav, "import", rules=[html, api])
    first, second = [phone(dav, "online", action="link", text=entry["bookSourceUrl"] + "/book",
                           confirm=True)["result"]["id"] for entry in (html, api)]
    assert phone(dav, "import", id=OTHER_URL, raw=OTHER)["name"] == LOCAL
    group = organize(dav, "create", books=[first], name=GROUP)["movedTo"]
    organize(dav, "set_group_pinned", group=group, enabled=True)
    for book in (first, second):
        snap = phone(dav, "snapshot", id=book)
        assert (snap["shelfType"], snap["readingState"]) == ("在线", "未读"), snap
    dav.visits.clear()
    dav.site_down = True
    restart()


def exercise(dav):
    cards(GROUP, SECOND, absent=(BOOK,))
    tap("筛选书架")
    tap("类型在线")
    tap("状态未读")
    capture("filters")
    tap("应用")
    cards(BOOK, SECOND, absent=(GROUP, LOCAL))
    tap("列表视图")
    control("封面视图")
    restart()
    cards(BOOK, SECOND, absent=(GROUP, LOCAL))
    control("封面视图")
    capture("filtered")
    tap("管理")
    tap("全选")
    control("已选 2 本")
    tap("取消")
    print("PASS persisted unread serials and list view, grouped item shown directly, bulk limited to 2 hits")

    tap("搜索书架")
    enter("输入书名或作者", "nOrA")
    control("在书架显示（1）")
    displayed(BOOK, "Nora North")
    capture("search")
    tap("在书架显示（1）")
    cards(BOOK, absent=(SECOND, GROUP, LOCAL))
    tap("管理")
    tap("全选")
    control("已选 1 本")
    tap("取消")
    tap("清除筛选")
    cards(GROUP, SECOND, absent=(BOOK,))
    print("PASS case-insensitive author lookup across groups, selected the single hit and restored folders")

    press(GROUP)
    tap("筛选书架")
    tap("类型云端")
    tap("应用")
    control("没有符合条件的书")
    tap("清除筛选")
    cards(BOOK, absent=(SECOND, LOCAL))
    tap("返回书架")
    tap("筛选书架")
    tap("类型本地")
    tap("应用")
    cards(LOCAL, absent=(SECOND, BOOK, GROUP))
    tap("筛选书架")
    tap("重置")
    cards(GROUP, SECOND, absent=(BOOK,))
    assert not dav.visits and not dav.leaks, (dav.visits, dav.leaks)
    print("PASS group scope, empty results, local-only and reset without any source request")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as site, reverse(site.server_port):
        prepare(site)
        exercise(site)
