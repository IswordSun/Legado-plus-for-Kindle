"""Check long chapters in the offline Android reader, using only LegadoLab."""
import re
import time
from unittest.mock import patch

import android_formats_guest as formats
from android_chapter_find import combined_epub, header
from android_companion_replay import reverse
from android_groups_replay import initialize
from android_groups_ui import adb, cards, control, press, tap
from android_page_turn_ui import OUT, snap, touch
from android_progress_choice import positions
from android_reader_find_formats import add
from android_reader_find_ui import text, wait_for
from android_resume_checkpoint import restart
from android_webdav_replay import phone, server
from continued_epub import continued_epub

NAME = formats.NAMES["epub"]
LONG = "".join(f"{i:04} 灯塔外的海浪打湿了岸边的石阶。" for i in range(1300))[:24012]
LEADS = ("</p><p>".join(f"{i:02} 岸边的月光🌙。" for i in range(22)),
         "背着书包🎒。" + LONG, "第三处锚点")


def fixture(dav):
    phone(dav, "connect", auto=False)
    with patch.object(formats, "LEADS", LEADS):
        key = add(dav, "epub", combined_epub(), 1)
    raw = phone(dav, "probe", id=key, index=0)["page"]["text"]
    assert raw.index(LEADS[2]) - raw.index("背着") > 24000
    return key, raw


def saved(dav, key):
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(NAME)
    anchor = phone(dav, "snapshot", id=key)["position"]
    assert anchor["chapter"] == key + "/0", anchor
    assert not phone(dav, "sync", id=key)["conflicts"]
    assert list(positions(dav).values()) == [anchor]
    return anchor["offset"]


def scroll():
    initialize()
    with server() as dav, reverse(dav.server_port):
        key, raw = fixture(dav)
        press(NAME)
        header(1)
        touch()
        tap("设备")
        tap("左右翻页")
        tap("完成")
        control("1 / 3 章")
        adb("shell", "input", "swipe", "410", "1360", "410", "205", "160")
        time.sleep(1.7)
        snap("section-scroll-end")
        header(1)
        restart(NAME)
        header(1)
        offset = saved(dav, key)
        assert 0 < offset < raw.encode().index("背着".encode()), offset
        print("PASS scroll to section bottom, restart and saved byte offset")


def pages(chapter=2, total=3):
    pattern = re.compile(rf"{chapter} / {total} 章  ·  (\d+) / (\d+) 页")
    ui = wait_for("chapter pages", lambda t: pattern.search(text(t)))
    match = pattern.search(text(ui))
    return match[0], int(match[1]), int(match[2])


def paged():
    initialize()
    with server() as dav, reverse(dav.server_port):
        key, raw = fixture(dav)
        press(NAME)
        _, _, first = pages(1)
        touch()
        tap("目录")
        tap(formats.HEADINGS[1])
        header(2)
        before = len(dav.calls)
        snap("section-start")
        label, page, total = pages()
        assert page == 1 and total > 20, label
        touch()
        tap("目录")
        tap(formats.HEADINGS[2])
        header(3)
        touch(90)
        label, page, count = pages()
        assert 1 < page == total == count, (label, total)
        snap("section-tail")
        touch(90)
        assert pages()[1:] == (page - 1, total)
        touch(735)
        assert pages()[1:] == (page, total)
        tap(label)
        whole = f"{page+first} / {total+first+1} 页"
        ui = wait_for("whole pages", lambda t: whole+"  ·  " in text(t))
        tap(next(n.get("text") for n,_ in ui if whole in n.get("text","")))
        assert pages()[1:] == (page, total)
        assert len(dav.calls) == before, dav.calls[before:]
        restart(NAME)
        assert pages()[1:] == (page, total)
        offset = saved(dav, key)
        at = raw.encode().index("背着".encode())
        # The first window ends at UTF-16 unit 24000, including the backpack.
        chapter = raw[raw.index("背着"):]
        first_window = chapter.encode("utf-16-le")[:48000].decode("utf-16-le")
        assert offset == at + len(first_window.encode()), offset
        print("PASS per-chapter vs whole pages, adjacent turns and offline restart", label, whole)


def reflow():
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        raw = "第一章 长夜\n" + LONG + "\n第二章 港湾\n船靠岸了。\n"
        add(dav, "txt", raw.encode(), 2)
        dav.offline = True
        before = len(dav.calls)
        press("sample")
        label, current, total = pages(1, 2)
        assert current == 1 and total > 20, label
        touch()
        tap("阅读排版")
        tap("大字")
        tap("应用")
        label, current, enlarged = pages(1, 2)
        assert enlarged > total and current == 1, (label, total)
        tap(label)
        whole = f"1 / {enlarged+1} 页"
        ui = wait_for("long TXT", lambda t: whole+"  ·  " in text(t))
        tap(next(n.get("text") for n,_ in ui if whole in n.get("text","")))
        assert pages(1, 2)[1:] == (1, enlarged)
        assert len(dav.calls) == before, dav.calls[before:]
        snap("section-reflow")
        print("PASS offline long TXT before and after reflow", total, enlarged)


def inline():
    # The three anchors share one paragraph. Jumping to the second must
    # keep that sheet intact, while numbering it as the first in chapter 2.
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        with patch.object(formats, "LEADS", ("潮"*1600, "星"*810, "山"*2100)):
            key = add(dav, "epub", combined_epub(inline=True), 1)
        raw = phone(dav, "probe", id=key, index=0)["page"]["text"]
        assert "海潮星" in raw and "海潮山" in raw
        press(NAME)
        _, _, first = pages(1)
        touch()
        tap("目录")
        tap(formats.HEADINGS[1])
        header(2)
        label, page, count = pages()
        assert 1 == page < count < first, (label, first)
        tap(label)
        ui = wait_for("inline whole", lambda t: re.search(r"\d+ / \d+ 页  ·  \d+%", text(t)))
        number, total = map(int, re.search(r"(\d+) / (\d+) 页  ·  \d+%", text(ui)).groups())
        assert number == first and total > first + count, (number, first, count, total)
        print("PASS inline TOC chapters share an unbroken page", label, number, total)


def continued():
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        key = add(dav, "epub", continued_epub(), 4)
        phone(dav, "edit", id=key, index=0, quote="开头")
        dav.offline = True
        calls = len(dav.calls)
        press("潮汐与灯塔")
        for page, quote in enumerate(("开头", "续页", "末段"), 1):
            wait_for(quote, lambda t: quote in text(t))
            label, current, count = pages()
            assert (current, count) == (page, 3), label
            snap(f"continued-{page}")
            touch(740, 800)
        wait_for("following section", lambda t: "后章" in text(t))
        assert pages(3)[1:] == (1, 1)
        touch(70, 800)
        assert pages()[1:] == (3, 3)
        touch(70, 800)
        assert pages()[1:] == (2, 3)
        restart("潮汐与灯塔")
        assert pages()[1:] == (2, 3)
        assert len(dav.calls) == calls
        print("PASS shared EPUB chapter spans three files, forward, reverse and offline restart")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    continued()
    scroll()
    paged()
    reflow()
    inline()
