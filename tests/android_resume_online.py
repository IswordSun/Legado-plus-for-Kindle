"""LegadoLab only. Simulate an online chapter being evicted with details on screen."""

import time

from android_downloads_replay import cache, local
from android_groups_ui import PACKAGE, adb, cards, press, tap
from android_illustrated_ui import displayed
from android_online_replay import CHAPTERS, QUOTES
from android_open_recovery_dav import BOOK, MARKER, NOTES, TARGET, prepare, publish
from android_progress_choice import scroll_to
from android_resume_trail import OUT, snap
from android_sources_replay import initialize, phone, reverse, server


def show_details():
    cards(BOOK)
    press(BOOK, hold=True)
    tap("图书详情")
    displayed("上次同步", MARKER)


def run(dav):
    book = prepare(dav)
    publish(dav, book)
    dav.site_down = False
    book.check_phone(phone(dav, "open", id=book.mobile), 1, NOTES)
    assert dav.visits == [TARGET]
    phone(dav, "connect", auto=False, sources=True)
    dav.site_down = dav.offline = True
    dav.visits.clear()
    start = len(dav.calls)
    before = dav.files.copy()
    show_details()
    # The page initially had a valid target. Evict it before the tap.
    path = cache(book, 0)
    original = local("cat", path)
    try:
        local("tee", path, data=b"evicted")
        scroll_to("回到本机位置")
        screen = displayed("原章节已变更或未缓存", MARKER)
        assert "回到本机位置" not in screen
        snap("online-evicted")
        tap("关闭")
        book.check_phone(phone(dav, "snapshot", id=book.mobile), 1, NOTES)
    finally:
        local("tee", path, data=original)
    assert not dav.visits and not dav.leaks and len(dav.calls) == start and dav.files == before
    print("PASS evicted return target leaves the new chapter and marks intact")
    dav.offline = False
    phone(dav, "connect", auto=True, sources=True)
    dav.offline = True
    before = dav.files.copy()
    show_details()
    prior = adb("shell", "wm", "user-rotation").decode().split()
    try:
        for rotation in (1, 0):
            adb("shell", "wm", "user-rotation", "lock", str(rotation))
            time.sleep(1.2)
            displayed("图书详情", "关闭")
        displayed("上次同步", MARKER)
    finally:
        adb("shell", "wm", "user-rotation", *prior)
    scroll_to("回到本机位置")
    displayed("已回到本机", "附近划线  ·  " + QUOTES[0])
    snap("online-back")
    start = len(dav.calls)
    tap("继续阅读")
    displayed(CHAPTERS[0][0], "汽笛")
    snap("online-reading")
    assert not dav.calls[start:], dav.calls[start:]
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    book.check_phone(phone(dav, "snapshot", id=book.mobile), 0, NOTES)
    assert not dav.visits and not dav.leaks and dav.files == before
    print("PASS online open, rotation, offline cached passage and actual reading with no DAV or site access")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            run(dav)
    except Exception:
        snap("online-failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
