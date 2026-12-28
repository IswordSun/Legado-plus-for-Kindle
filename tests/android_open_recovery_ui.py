"""Exercise online opening failures on the disposable LegadoLab emulator.

Use the real shelf and reader after seeding a loopback-only book. Only the
synthetic second chapter and catalogue in the lab package are moved/damaged.
"""
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from subprocess import CalledProcessError
from time import monotonic, sleep
from urllib.parse import urlsplit
from xml.etree import ElementTree

from android_downloads_replay import local
from android_downloads_ui import CHAPTER, SERIAL, Library
from android_groups_ui import PACKAGE, adb, cards, launch, press, tap
from android_illustrated_ui import displayed
from android_offline_ui import prepare
from android_sources_replay import initialize, reverse, server


OUT = Path(".build/lifecycle-evidence/android-open-recovery")
TOC = "/html/days"
WAIT = 90
OPEN_ACTIONS = ("重试", "查看已存章节", "返回书架")


class Recovery(Library):
    def do_GET(self):
        site = self.server
        path = urlsplit(self.path).path
        if path == CHAPTER + "3" and site.throttle:
            if self.headers.get("Cookie") or self.headers.get("Authorization"):
                site.leaks.append(path)
                return self.reply(403)
            site.attempts.append(3)
            site.visits.append(path)
            site.limited_at = monotonic()
            return self.reply(429, **{"Retry-After": str(WAIT)})
        if path == TOC:
            # A renamed chapter invalidates the old mapping. A newly appended
            # chapter should still allow an exact recovery of the old prefix.
            changed = self.routes[TOC]
            if site.different:
                changed = changed.replace("航行第 12 天", "航行最后一天")
            else:
                changed += '<div class="chapter"><a class="title" href="day-13">航行第 13 天</a></div>'
            assert changed != self.routes[TOC]
            self.routes = {**self.routes, TOC: changed}
        super().do_GET()


def snap(name):
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def stop():
    adb("shell", "am", "force-stop", PACKAGE)


def chapter(number, *extra):
    return displayed(f"航行第 {number} 天", f"{number} / 12", f"海风第 {number} 次吹过船舷。", *extra)


def saved_second(toc):
    """Wait for SharedPreferences.apply() to reach disk before killing the app."""
    deadline = monotonic() + 5
    while monotonic() < deadline:
        try:
            xml = ElementTree.fromstring(local("cat", "shared_prefs/books-v1.xml"))
            for item in xml.findall("string"):
                if sha256(item.get("name").encode()).hexdigest() + ".online" != toc.parent.name:
                    continue
                row = json.loads(item.text)
                assert row["title"] == SERIAL and row["catalog"] == toc.stem
                if row.get("chapter") == 1:
                    return row["percent"]
        except (CalledProcessError, ElementTree.ParseError):
            # A preferences write can briefly replace the file between reads.
            pass
        sleep(.12)
    raise AssertionError("chapter 2 was not persisted")


def open_failure(site, toc, second):
    press(SERIAL)
    chapter(1)
    tap("下一章")
    chapter(2)
    progress = saved_second(toc)
    assert not site.attempts, site.attempts
    stop()

    original = local("cat", second)
    assert original.endswith("海风第 2 次吹过船舷。".encode())
    backup = second + ".held"
    local("mv", second, backup)
    try:
        site.site_down = True
        launch()
        press(SERIAL)
        displayed(*OPEN_ACTIONS)
        snap("missing-chapter")
        assert site.attempts == [2], site.attempts
        tap("查看已存章节")
        text = displayed("只看已存", "航行第 1 天", "航行第 5 天", "航行第 7 天")
        for day in (2, 3, 4, 6):
            assert f"航行第 {day} 天" not in text, text
        snap("available-only")
        tap("关闭")
        displayed(*OPEN_ACTIONS)
        tap("返回书架")
        cards(SERIAL)
        assert site.attempts == [2], site.attempts
        assert saved_second(toc) == progress
        press(SERIAL)
        displayed(*OPEN_ACTIONS)
        assert site.attempts == [2, 2], site.attempts
        tap("查看已存章节")
        tap("航行第 5 天")
        chapter(5)
        snap("preview-stored")
        tap("返回")
        cards(SERIAL)
        assert saved_second(toc) == progress
        assert site.attempts == [2, 2], site.attempts
        press(SERIAL)
        displayed(*OPEN_ACTIONS)
        assert site.attempts == [2, 2, 2], site.attempts
        site.site_down = False
        tap("重试")
        chapter(2)
        assert site.attempts == [2, 2, 2, 2], site.attempts
        assert local("cat", second) == original
        snap("retry-in-place")
        print("PASS filtered saved chapters, retained chapter 2 and retried in place", flush=True)
    finally:
        site.site_down = False
        local("mv", backup, second)


def recover_catalog(site, toc, original):
    stop()
    site.visits.clear()
    site.attempts.clear()
    broken = b"damaged catalogue"
    assert local("tee", str(toc), data=broken) == broken
    try:
        launch()
        press(SERIAL)
        displayed("本机目录已损坏", "重试")
        assert not site.visits, site.visits
        snap("damaged-catalog")
        site.different = True
        tap("重试")
        displayed("书源目录已变化", "重试")
        assert site.visits == [TOC], site.visits
        assert local("cat", str(toc)) == broken
        assert not site.attempts, site.attempts
        snap("changed-catalog-rejected")
        site.different = False
        tap("重试")
        chapter(2)
        assert site.visits == [TOC, TOC], site.visits
        assert local("cat", str(toc)) == original
        saved_second(toc)
        snap("catalog-restored")
        print("PASS refused renamed chapter and restored exact original prefix after a new chapter", flush=True)
    finally:
        site.different = False
        if local("cat", str(toc)) != original:
            local("tee", str(toc), data=original)


def rate_limit(site, toc):
    # Last case so that the active backoff cannot affect the catalogue test.
    site.throttle = True
    site.visits.clear()
    tap("下一章")
    chapter(2, "收起")
    assert site.attempts == [3], site.attempts
    snap("limited-next")
    saved_second(toc)
    tap("收起")
    chapter(2)
    tap("下一章")
    chapter(2, "收起")
    assert site.attempts == [3], site.attempts
    snap("limited-again")
    tap("收起")
    tap("上一章")
    chapter(1)
    tap("下一章")
    chapter(2)
    saved_second(toc)
    snap("cached-while-limited")
    stop()
    launch()
    press(SERIAL)
    chapter(2)
    tap("下一章")
    chapter(2, "收起")
    assert site.attempts == [3], site.attempts
    assert monotonic() - site.limited_at < WAIT, "test exceeded the Retry-After window"
    assert site.visits == [CHAPTER + "3"], site.visits
    snap("limited-after-restart")
    print("PASS one 429 across restart, no repeated request, previous chapter and cached return remained readable")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as site, reverse(site.server_port):
            prepare(site)
            site.different = site.throttle = False
            site.RequestHandlerClass = Recovery
            toc = PurePosixPath(site.serial_toc)
            original = local("cat", str(toc))
            assert toc.parent.parent == PurePosixPath("app_books")
            assert sha256(original).hexdigest() + ".toc" == toc.name
            link = json.loads(original)[1]["url"]
            assert link == f"http://127.0.0.1:{site.server_port}{CHAPTER}2", link
            second = str(toc.parent / (sha256(link.encode()).hexdigest() + ".txt"))
            open_failure(site, toc, second)
            recover_catalog(site, toc, original)
            rate_limit(site, toc)
            assert not site.leaks and not site.timeout
    except Exception:
        snap("failure")
        raise
    finally:
        stop()
