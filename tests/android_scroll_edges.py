"""Deliberate boundary gestures on the isolated Android reader."""
import re
import time

from android_chapter_pages import NAME, fixture, saved
from android_chapter_find import header
from android_formats_guest import HEADINGS
from android_groups_replay import initialize
from android_groups_ui import adb, control, press, tap
from android_online_ui import UiSites
from android_page_turn_ui import OUT, same, snap, touch
from android_reader_find_ui import text, wait_for
from android_resume_checkpoint import restart
from android_sources_replay import phone, reverse, server, source
from source_replay import BOOK, make_sources


def scrolling(name, total):
    press(name)
    wait_for("reader ready", lambda t: f"1 / {total} 章" in text(t))
    touch()
    tap("设备")
    tap("左右翻页")
    tap("完成")
    control(f"1 / {total} 章")


def drag(up=True):
    start, end = ("1360", "205") if up else ("205", "1360")
    adb("shell", "input", "swipe", "410", start, "410", end, "160")


def shared():
    initialize()
    with server() as dav, reverse(dav.server_port):
        key, raw = fixture(dav)
        scrolling(NAME, 3)
        drag()
        time.sleep(1.7)
        header(1)
        first_end = snap("scroll-first-end")
        drag()
        header(2)
        snap("scroll-next")
        drag(False)
        header(1)
        same(first_end, snap("scroll-return"))
        drag()
        header(2)
        touch()
        tap("目录")
        tap(HEADINGS[2])
        header(3)
        drag(False)
        header(2)
        wait_for("last slice", lambda t: "海潮" in text(t) and "背着" not in text(t))
        last = snap("scroll-last-slice")
        drag(False)
        header(2)
        snap("scroll-previous-slice")
        drag()
        header(2)
        same(last, snap("scroll-repeat-slice"))
        drag()
        header(3)
        drag()
        header(3)
        restart(NAME)
        header(3)
        offset = saved(dav, key)
        assert offset == raw.encode().index("第三处锚点".encode()), offset
        print("PASS shared spine, long windows, reverse tail, restart and WebDAV anchor")


def online():
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        dav.visits, dav.leaks, dav.site_down = [], [], False
        dav.RequestHandlerClass = UiSites
        base = f"http://127.0.0.1:{dav.server_port}"
        rule, _ = make_sources(base)
        rule["bookUrlPattern"] = re.escape(base + "/html/book")
        phone(dav, "connect", auto=False, sources=True)
        source(dav, "import", rules=[rule])
        phone(dav, "online", action="link", text=base + "/html/book", confirm=True)
        scrolling(BOOK, 2)
        before = dav.visits.copy()
        assert "/html/chapter-2" not in before
        drag(False)
        adb("shell", "input", "swipe", "410", "810", "410", "774", "120")
        adb("shell", "input", "swipe", "140", "810", "700", "550", "180")
        control("1 / 2 章")
        assert dav.visits == before, dav.visits
        drag()
        control("2 / 2 章")
        dav.site_down = True
        drag(False)
        control("1 / 2 章")
        drag()
        control("2 / 2 章")
        assert dav.visits == before + ["/html/chapter-2"] and not dav.leaks, dav.visits
        print("PASS short chapters, direction and distance guards, one fetch, cached return")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    shared()
    online()
