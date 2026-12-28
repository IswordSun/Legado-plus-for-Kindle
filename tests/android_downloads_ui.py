"""Drive offline tasks on LegadoLab with two fake serials and a loopback DAV.

Only import the source and configure the account through the lab bridge.
Select chapters, control both downloads and reopen the books through the UI.
"""
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from threading import Event
import time
from urllib.parse import urlsplit

from PIL import Image

from android_groups_ui import PACKAGE, adb, cards, control, launch, press, tap
from android_illustrated_ui import FIRST, IMAGE, LAST, NOTE, Site, displayed, illustration, marker
from android_sources_replay import initialize, phone, reverse, server, source
from android_sources_ui import enter
from source_replay import BOOK, make_sources


OUT = Path(".build/lifecycle-evidence/android-downloads")
SERIAL = "星港航海日记"
CHAPTER = "/html/day-"


class Library(Site):
    routes = dict(Site.routes)
    routes["/html/search"] += (
        f'<div class="result"><a class="name" href="serial">{SERIAL}</a>'
        '<span class="author">青禾</span></div>')
    routes["/html/serial"] = (
        f'<h1>{SERIAL}</h1><span class="author">青禾</span>'
        '<a class="toc" href="days">目录</a>')
    routes["/html/days"] = "".join(
        f'<div class="chapter"><a class="title" href="day-{i}">航行第 {i} 天</a></div>'
        for i in range(1, 13))
    for day in range(1, 13):
        routes[CHAPTER+str(day)] = f"<article><p>海风第 {day} 次吹过船舷。</p></article>"

    def do_GET(self):
        site = self.server
        path = urlsplit(self.path).path
        try:
            if path.startswith(CHAPTER):
                if self.headers.get("Cookie") or self.headers.get("Authorization"):
                    site.leaks.append(path)
                    return self.reply(403)
                number = int(path[len(CHAPTER):])
                site.attempts.append(number)
                waiting = site.waiting
                if waiting and number == waiting[0]:
                    site.waiting = None
                    waiting[1].set()
                    if not waiting[2].wait(20):
                        site.timeout = True
                        return self.reply(503)
                if number == 6 and site.fail_six:
                    return self.reply(503)
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            # Pausing and cancelling close the in-flight connection.
            pass


@contextmanager
def hold(site, day):
    entered, release = Event(), Event()
    site.waiting = day, entered, release
    try:
        yield entered
    finally:
        site.waiting = None
        release.set()


def snap(name):
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def add(title):
    tap(title)
    tap("加入书架")
    control("继续阅读")
    tap("离线下载")


def start(site):
    phone(site, "connect", auto=False, sources=True)
    html, _ = make_sources(f"http://127.0.0.1:{site.server_port}")
    html["bookSourceName"] = "海风书屋"
    html["ruleContent"]["content"] = "@css:article@html"
    source(site, "import", rules=[html])
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    control("找到 2 本")
    add(SERIAL)
    control("从当前章起 10 章")
    tap("整本书")
    displayed("共 12 章", "第 1–12 章")
    snap("range")
    with hold(site, 2) as gate:
        tap("开始下载")
        assert gate.wait(9), site.attempts
        tap(SERIAL+"，暂停")
        # adb returns once it injects the touch, before the UI thread handles it.
        displayed("已暂停", "海风书屋", "1 / 12 章", "8%")
    snap("paused")
    assert site.attempts == [1, 2], site.attempts
    tap("关闭")
    tap("返回搜索结果")
    print("PASS whole-book range, progress and pause through the detail page", flush=True)


def repair(site):
    add(BOOK)
    tap("整本书")
    tap("开始下载")
    displayed(BOOK, SERIAL, "已暂停", "待补图", "缺 1 处插图", "2 / 2 章", "正文可离线阅读")
    snap("two-books")
    assert site.visits.count(IMAGE) == 1 and site.attempts == [1, 2]
    start = len(site.visits)
    tap(BOOK+"，补图")
    displayed("已完成", "已暂停")
    assert site.visits[start:] == [IMAGE], site.visits[start:]
    tap(BOOK+"，清除记录")
    control(SERIAL+"，继续")
    tap("关闭")
    tap("返回搜索结果")
    tap("返回发现")
    print("PASS independent tasks, missing illustration reported and only that image fetched again", flush=True)


def resume(site):
    tap("下载任务")
    with hold(site, 4) as gate:
        tap(SERIAL+"，继续")
        assert gate.wait(9), site.attempts
        tap(SERIAL+"，取消下载")
        control("已取消")
    snap("cancelled")
    assert 3 in site.attempts and 5 not in site.attempts, site.attempts
    tap(SERIAL+"，继续下载")
    displayed("未完成", "1 章失败", "11 / 12 章")
    snap("failed")
    assert site.attempts.count(1) == 1 and site.attempts[-1] == 12
    tap(SERIAL+"，更换范围")
    control("指定范围")
    tap("下载任务")
    displayed("未完成", "1 章失败", "11 / 12 章")
    site.fail_six = False
    before = len(site.attempts)
    tap(SERIAL+"，重试")
    displayed("已完成", "12 / 12 章", "100%")
    assert site.attempts[before:] == [6], site.attempts
    snap("completed")
    tap(SERIAL+"，清除记录")
    displayed("还没有下载任务")
    tap("关闭")
    print("PASS discovery task list, resume, cancel, retry of just the failed chapter and record removal", flush=True)


def custom(site):
    before = len(site.visits)
    tap("书架")
    cards(SERIAL, BOOK)
    press(SERIAL)
    control("1 / 12")
    tap("下一章")
    displayed("2 / 12", "海风第 2 次吹过船舷。")
    tap("离线下载")
    tap("从当前章到末章")
    displayed("第 2–12 章")
    tap("从当前章起 10 章")
    displayed("第 2–11 章")
    tap("指定范围")
    enter("起始章", "3", old="2")
    enter("结束章", "5", old="12")
    if b"mInputShown=true" in adb("shell", "dumpsys", "input_method"):
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
    control("开始下载")
    snap("custom")
    tap("开始下载")
    displayed("已完成", "第 3–5 章", "3 / 3 章")
    tap("关闭")
    displayed("2 / 12", "海风第 2 次吹过船舷。")
    assert site.visits[before:] == [], site.visits[before:]
    assert not site.timeout and not site.leaks, (site.timeout, site.leaks)
    print("PASS reader range presets, custom cache-only task and unchanged current chapter", flush=True)


def offline():
    launch()
    press(BOOK)
    displayed(FIRST, LAST, "1 / 2")
    until = time.monotonic()+10
    while time.monotonic()<until:
        raw = adb("exec-out", "screencap", "-p")
        with Image.open(BytesIO(raw)) as frame:
            box = illustration(frame)
            if box:
                x, y = marker(frame, box[1])
                break
        time.sleep(.2)
    else:
        raise AssertionError("clearing a task lost its downloaded artwork")
    (OUT / "offline.png").write_bytes(raw)
    adb("shell", "input", "tap", str(x), str(y))
    displayed("注释", NOTE)
    tap("关闭")
    tap("下一章")
    control("2 / 2")
    print("PASS both chapters, picture and note available after clearing the record and restarting offline")


if __name__ == "__main__":
    initialize()
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            dav.visits, dav.leaks, dav.site_down = [], [], False
            dav.retry, dav.sent_bad, dav.fail_six = True, Event(), True
            dav.attempts, dav.timeout, dav.waiting = [], False, None
            dav.RequestHandlerClass = Library
            start(dav)
            repair(dav)
            resume(dav)
            custom(dav)
            adb("shell", "am", "force-stop", PACKAGE)
        offline()
    except Exception:
        snap("failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
