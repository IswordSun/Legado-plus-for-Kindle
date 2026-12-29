"""Reopen the exact online edition from Android search with the book site offline."""
from pathlib import Path
import time
from urllib.parse import urlsplit

from android_groups_ui import adb, control, nodes, tap
from android_online_replay import (Edition, HTML, PHONE_NOTE, QUOTES, Sites, discover,
                                   initialize, phone, reverse, server, source, sources)
from android_online_ui import INTRO, UiSites
from android_open_recovery_dav import prepare
from android_progress_guards import competing
from android_sources_ui import enter
from android_webdav_replay import LIBRARY
from source_replay import BOOK, CHAPTERS, make_sources

OUT = Path(".build/lifecycle-evidence/android-search-shelf")


class OfflineDetails(UiSites):
    routes = dict(UiSites.routes)
    # Same name, author and site. Only the complete link distinguishes these.
    routes["/html/search"] += routes["/html/search"].replace('href="book"', 'href="book?edition=2"')

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith(("/html/", "/json/")) and not path.endswith("/search"):
            self.server.unexpected.append(self.path)
            return self.reply(503)
        super().do_GET()


def snap(name):
    time.sleep(.3)
    (OUT / (name+".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def search():
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")


def exercise(dav):
    dav.visits, dav.leaks, dav.unexpected = [], [], []
    dav.json_down = dav.site_down = False
    dav.RequestHandlerClass = Sites
    phone(dav, "connect", sources=True, auto=False)
    html, api = make_sources(f"http://127.0.0.1:{dav.server_port}")
    html.update(bookSourceName="海风书屋")
    html["ruleBookInfo"]["intro"] = "@css:.intro@text"
    api.update(bookSourceName="远山文库")
    source(dav, "import", rules=[html, api])
    origin = html["bookSourceUrl"]
    edition = Edition(origin, sources(dav)[origin]["kindleSourceFile"], HTML)
    info, rows = discover(dav, edition)
    info["intro"] = INTRO
    phone(dav, "online", action="add", info=info, chapters=rows)
    edition.read_phone(dav, 1)
    before = phone(dav, "edit", id=edition.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    phone(dav, "online", action="download", command="enqueue", id=edition.mobile, first=1, last=1)
    deadline = time.monotonic()+15
    while True:
        jobs = phone(dav, "online", action="download", command="list")["result"]["tasks"]
        if len(jobs)==1 and jobs[0]["state"]=="done":
            break
        assert time.monotonic()<deadline, jobs
        time.sleep(.2)

    dav.RequestHandlerClass = OfflineDetails
    search()
    control("找到 3 本")
    control("已在书架")
    labels = [n.get("text") for n, _ in nodes()]
    assert labels.count(BOOK)==3 and labels.count("已在书架")==1, labels
    snap("editions")
    tap("已在书架")
    control("共 2 章")
    control(INTRO)
    snap("saved")
    tap("离线下载")
    control(BOOK+"，清除记录")
    adb("shell", "input", "keyevent", "BACK")
    tap("继续阅读")
    control(CHAPTERS[1][0])
    snap("resumed")
    adb("shell", "input", "keyevent", "BACK")
    tap("返回搜索结果")
    tap("已在书架")
    control("继续阅读")
    assert not dav.unexpected and not dav.leaks, dav.unexpected
    after = phone(dav, "snapshot", id=edition.mobile)
    assert before["marks"] == after["marks"] and before["marks"]
    assert before["position"]["chapter"] == after["position"]["chapter"] == edition.url(1)
    assert phone(dav, "online", action="download", command="list")["result"]["tasks"] == jobs
    print("PASS full URL and source match, cached intro/TOC/chapter, retained note, progress and download task")
    phone(dav, "remove", id=edition.mobile)
    tap("继续阅读")
    control("书架已变化，请返回搜索结果重新打开")
    tap("返回搜索结果")
    control("找到 3 本")
    assert not any(n.get("text")=="已在书架" for n, _ in nodes())
    assert not dav.unexpected, dav.unexpected
    print("PASS stale detail did not restore a removed edition")


def conflict(dav):
    book = prepare(dav)
    phone(dav, "connect", auto=False, sources=True)
    original = competing(dav, book, missing=False)
    dav.site_down, dav.unexpected = False, []
    dav.RequestHandlerClass = OfflineDetails
    search()
    tap("已在书架")
    control("选择进度")
    # Even an explicit tap on a chapter must not silently decide a conflict.
    tap(CHAPTERS[1][0])
    control("选择阅读进度")
    snap("conflict")
    tap("先读本机")
    control(CHAPTERS[0][0])
    adb("shell", "input", "keyevent", "BACK")
    control("返回搜索结果")
    assert dav.files[LIBRARY] == original and not dav.unexpected
    print("PASS explicit chapter guarded by unresolved progress, local reading kept both choices")


def cloud(dav):
    dav.visits, dav.leaks, dav.site_down = [], [], False
    dav.RequestHandlerClass = Sites
    phone(dav, "connect", auto=False, sources=True)
    rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[0]
    source(dav, "import", rules=[rule])
    origin = rule["bookSourceUrl"]
    book = Edition(origin, sources(dav)[origin]["kindleSourceFile"], HTML)
    info, rows = discover(dav, book)
    phone(dav, "online", action="add", info=info, chapters=rows)
    phone(dav, "sync", id=book.mobile)
    initialize()
    phone(dav, "connect", auto=False, sources=True)
    assert phone(dav, "snapshot", id=book.mobile)["cloud"]
    dav.visits.clear()
    dav.RequestHandlerClass = UiSites
    search()
    tap("已在书架")
    control("共 2 章")
    assert dav.visits == ["/html/search", "/html/toc"], dav.visits
    assert phone(dav, "snapshot", id=book.mobile)["cloud"]
    tap("继续阅读")
    control(CHAPTERS[0][0])
    assert dav.visits == ["/html/search", "/html/toc", "/html/chapter-1"], dav.visits
    print("PASS shared catalogue address, no duplicate detail fetch, first chapter only on demand")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for case in (exercise, cloud, conflict):
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            case(dav)
