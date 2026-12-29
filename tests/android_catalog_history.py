"""Revisit a synthetic series on the dedicated offline LegadoLab device."""
from collections import Counter
from android_catalog_once import Once
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, download, snap, wait_result
from android_groups_replay import ENTRY, PACKAGE, initialize
from android_groups_ui import adb, cards, control, press, tap
from android_reader_find_ui import wait_for, text
from android_sources_ui import enter
from android_webdav_guest import server


class Repeat(Once):
    def do_GET(self):
        if self.path == "/series/1":
            return self.respond("""<meta charset="UTF-8"><meta name="viewport" content="width=device-width">
                <style>a{display:block;padding:14px}</style>
                <a href="/attachment?id=1" download="Volume.cbz">第一卷</a>
                <a href="/attachment?id=2" download="Volume.cbz">第二卷</a>""".encode(),
                **{"Content-Type": "text/html"})
        super().do_GET()


def reopen():
    tap("发现")
    tap("Kmoe 漫画")
    wait_for("site home", lambda t: "Reading room" in text(t), timeout=15)
    enter("输入漫画名", "sea")
    tap("搜索")
    wait_result("Series")
    tap("Series")
    control("第一卷")


def run(site):
    site.RequestHandlerClass = Repeat
    site.requests, site.hits, site.paths = [], Counter(), []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    download("第一卷")
    cards("灯塔 第1卷")
    assert site.hits == {1: 1}
    adb("shell", "am", "force-stop", PACKAGE)
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    cards("灯塔 第1卷")
    reopen()
    tap("第一卷")
    control("本机已下载")
    control("重新下载")
    tap("取消")
    tap("选卷")
    control("已下载 · 第一卷 · Volume.cbz")
    control("第二卷 · Volume.cbz")
    tap("只选未下载")
    control("已选 1 / 2 卷")
    snap("missing-only")
    tap("加入待下载")
    control("待下载 · 1")
    assert site.hits == {1: 1}
    tap("全部下载")
    cards("灯塔 第1卷", "灯塔 第2卷")
    assert site.hits == {1: 1, 2: 1}
    print("PASS process restart, explicit redownload option, equal names and distinct links, missing only")
    reopen()
    tap("选卷")
    control("全选重下")
    tap("取消")
    tap("返回")
    tap("返回")
    tap("返回")
    tap("书架")
    press("灯塔 第1卷", hold=True)
    tap("移出书架")
    tap("移出书架")
    cards("灯塔 第2卷", absent=("灯塔 第1卷",))
    reopen()
    tap("选卷")
    tap("只选未下载")
    tree = wait_for("removed volume selectable", lambda t: "已选 1 / 2 卷" in text(t))
    checked = [n.get("text") for n, _ in tree if n.get("checked") == "true"]
    assert checked == ["第一卷 · Volume.cbz"], checked
    tap("取消")
    tap("第一卷")
    control("下载到书架")
    tap("取消")
    print("PASS all downloaded, removed book becomes selectable without a request")
    tap("站点设置")
    tap("清除地址和登录状态")
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    wait_for("site home", lambda t: "Reading room" in text(t), timeout=15)
    enter("输入漫画名", "sea")
    tap("搜索")
    tap("Series")
    control("第二卷")
    tap("选卷")
    control("全选")
    tap("取消")
    tap("第二卷")
    control("下载到书架")
    assert site.hits == {1: 1, 2: 1}, site.hits
    print("PASS clearing site reset receipts; no preflight requests")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, reader_reverse(site.server_port):
        run(site)
