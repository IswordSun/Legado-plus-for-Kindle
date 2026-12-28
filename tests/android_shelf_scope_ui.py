"""Exercise compact shelf actions, rotation and per-account filtering in LegadoLab."""
import re
import time

from android_groups_ui import adb, cards, control, nodes, press, tap
from android_shelf_view_ui import BOOK, LOCAL, OUT, SECOND, ShelfSite, capture, prepare, restart
from android_sources_replay import initialize, phone, reverse, server


def resize():
    original = re.search(r"Override size: (\d+x\d+)", adb("shell", "wm", "size").decode())
    try:
        adb("shell", "wm", "size", "690x1430")
        time.sleep(.8)
        cards(BOOK, SECOND, absent=(LOCAL,))
        displayed = {n.get("content-desc") or n.get("text") for n, _ in nodes()}
        assert {"管理", "筛选书架", "列表视图", "书架排序"} <= displayed, displayed
        capture("compact")
        press(BOOK, hold=True)
        tap("图书详情")
        for mode, name in (("690x1430", "compact"), ("1430x690", "landscape")):
            adb("shell", "wm", "size", mode)
            time.sleep(.8)
            control("图书详情")
            control("阅读")
            control("离线阅读")
            capture("details-" + name)
        tap("关闭")
    finally:
        adb("shell", "wm", "size", original.group(1) if original else "reset")
    print("PASS compact shelf controls and rotated detail actions")


def exercise(dav):
    prepare(dav)
    tap("筛选书架")
    tap("类型在线")
    tap("应用")
    cards(BOOK, SECOND, absent=(LOCAL,))
    resize()
    assert not dav.visits
    dav.site_down = False
    summary = "沿着旧航线，寻找海岛上的灯塔。"
    ShelfSite.routes["/html/book"] += f'<p class="intro">{summary}</p>'
    press(BOOK, hold=True)
    tap("图书详情")
    tap("从书源获取")
    control(summary)
    capture("fetched")
    tap("关闭")
    assert dav.visits == ["/html/book"], dav.visits
    print("PASS explicitly requested only the book description, no catalogue or chapter download")
    with server(nutstore=True) as other, reverse(other.server_port):
        phone(other, "connect", auto=False, library=False, groups=False, sources=False)
        restart()
        control("我的书架")
        cards(LOCAL)
    phone(dav, "connect", auto=False, sources=True, groups=True)
    restart()
    cards(BOOK, SECOND, absent=(LOCAL,))
    control("清除筛选")
    print("PASS second account had unfiltered shelf, first account restored its own selection")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as site, reverse(site.server_port):
        exercise(site)
