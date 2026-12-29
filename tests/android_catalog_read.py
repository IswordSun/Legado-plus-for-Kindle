"""An imported attachment is readable without spending another download ticket."""
from collections import Counter

from android_catalog_history import Repeat, reopen
from android_catalog_queue import pick
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, download, snap
from android_groups_replay import initialize
from android_groups_ui import adb, cards, control, press, tap
from android_page_turn_ui import touch
from android_reader_find_ui import text, wait_for
from android_webdav_guest import server


def run(site):
    site.RequestHandlerClass = Repeat
    site.requests, site.hits, site.paths = [], Counter(), []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    download("第一卷")
    cards("灯塔 第1卷")
    reopen()
    tap("第一卷")
    control("重新下载")
    control("继续阅读")
    wait_for("distinguishable volume", lambda tree: "灯塔 第1卷" in text(tree) and "Volume.cbz" in text(tree))
    snap("read-local")
    tap("继续阅读")
    control("1 / 3")
    touch(760, 800)
    control("2 / 3")
    touch()
    tap("返回")
    control("第一卷")
    pick("第二卷")
    control("待下载 · 1")
    tap("第一卷")
    control("加入待下载")
    tap("继续阅读")
    control("2 / 3")
    snap("read-resume")
    adb("shell", "input", "keyevent", "BACK")
    control("第一卷")
    control("待下载 · 1")
    assert site.hits == {1: 1}, site.hits
    print("PASS continue CBZ at page two, both ways back retain series, no second GET or HEAD")
    tap("全部下载")
    cards("灯塔 第1卷", "灯塔 第2卷")
    assert site.hits == {1: 1, 2: 1}, site.hits
    press("灯塔 第1卷")
    control("2 / 3")
    touch()
    tap("书架")
    cards("灯塔 第1卷", "灯塔 第2卷")
    print("PASS second volume retained in queue and shelf shares position and menu destination")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, reader_reverse(site.server_port):
        run(site)
