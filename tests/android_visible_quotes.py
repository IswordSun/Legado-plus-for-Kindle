"""Real EPUB note bodies must not become part of Android excerpts."""
from base64 import b64decode
import json
from unittest.mock import patch

import android_formats_guest as formats
from android_chapter_find import combined_epub, header
from android_groups_ui import adb, cards, control, press, tap
from android_page_turn_ui import OUT, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import bounds
from android_reader_marks_ui import enter, visible
from android_sources_replay import initialize, phone, reverse, server
from android_webdav_replay import ANNOTATIONS

NAME = formats.NAMES["epub"]
FIRST, SECOND, HIDDEN = "Beacon 灯塔🌙", "Harbour 码头", "隐藏的脚注正文"


def book(dav):
    original = formats.section

    def section(fmt, i):
        if i:
            return original(fmt, i)
        return (f'<p>{FIRST}<a href="#f" epub:type="noteref" id="r">[1]</a></p>'
                f'<aside epub:type="footnote" id="f"><p>{HIDDEN}<a href="#r">↩</a></p></aside>'
                f'<p>{SECOND}</p><p><img src="map.png" alt="航线图"/></p>'
                f'<p>{"小船慢慢驶向港湾。" * 90}</p>')

    with patch.object(formats, "section", section):
        key = add(dav, "epub", formats.make_book("epub"), 3)
    page = phone(dav, "probe", id=key, index=0)["page"]
    raw = page["text"]
    assert raw.startswith(FIRST) and HIDDEN in raw and all(page[k] for k in ("notes", "hidden", "images")), raw[:90]
    return key, raw


def fixture(dav):
    phone(dav, "connect", auto=False)
    key, raw = book(dav)
    dav.offline = True
    press(NAME)
    visible(FIRST, SECOND, absent=(HIDDEN,))
    return key, raw


def bookmark(dav, key):
    touch()
    tap("添加书签")
    control("移除书签")
    tap("书架")
    cards(NAME)
    item, = phone(dav, "snapshot", id=key)["marks"]
    assert item["bookmark"] and item["start"] == 0 and item["quote"] == FIRST, item
    print("PASS bookmark ends before footnote")
    row, = phone(dav, "notes", id=key, kind="书签")["result"]["rows"]
    return row["revision"]


def extend(action):
    tree = visible(FIRST, SECOND, "1 / 3 章", absent=(HIDDEN,))
    node, = [n for n, _ in tree if FIRST in n.get("text", "")]
    left, top, _, _ = bounds(node)
    x, y = str(left + 134), str(top + 24)
    adb("shell", "input", "swipe", x, y, x, y, "800")
    tap("选至下页")
    tap(action)
    visible("选择摘录", FIRST, SECOND, absent=(HIDDEN, "航线图", "[1]"))


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as dav, reverse(dav.server_port):
        key, raw = fixture(dav)
        before = len(dav.calls)
        revision = bookmark(dav, key)
        press(NAME)
        extend("划线")
        snap("visible-quote-picker")
        tap("取消")
        visible("1 / 3 章", absent=("选择摘录",))
        touch(90)
        extend("划线")
        tap(FIRST)
        visible("1 / 3 章", absent=("选择摘录",))
        touch(90)
        extend("写笔记")
        tap(SECOND)
        visible("选中的文字", SECOND, "输入你的想法", absent=(HIDDEN, FIRST))
        enter("输入你的想法", "Tide")
        tap("保存")
        visible("1 / 3 章", absent=("保存",))
        adb("shell", "input", "keyevent", "BACK")
        cards(NAME)
        entries = phone(dav, "snapshot", id=key)["marks"]
        assert len(entries) == 3 and sum(m["bookmark"] for m in entries) == 1, entries
        for markdown in (False, True):
            result = phone(dav, "notes", id=key, markdown=markdown)["result"]
            assert [r["revision"] for r in result["rows"] if r["kind"] == "书签"] == [revision]
            body = b64decode(result["data"]).decode()
            assert body.count(FIRST) == 2 and SECOND in body and "Tide" in body, body
            assert all(s not in body for s in (HIDDEN, "航线图", "[1]", "↩")), body
        assert len(dav.calls) == before
        dav.offline = False
        phone(dav, "sync", id=key)
        book, = json.loads(dav.files[ANNOTATIONS])["books"].values()
        actual = {(m["quote"], m["note"], m["start"], m["end"]) for m in book["marks"].values()}
        start = raw.encode().index(SECOND.encode())
        assert actual == {(FIRST, "", 0, 0), (FIRST, "", 0, len(FIRST.encode())),
                          (SECOND, "Tide", start, start+len(SECOND.encode()))}, actual
        print("PASS selection, cancel, note, TXT/Markdown, matching WebDAV byte ranges")


def inline_bookmarks():
    # Three very short chapters share a single line and page. The first
    # bookmark must neither swallow the next chapter nor shadow its button.
    initialize()
    leads = ("白帆🌙", "码头", "灯塔")
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        with patch.object(formats, "LEADS", leads):
            key = add(dav, "epub", combined_epub(inline=True), 1)
        raw = phone(dav, "probe", id=key, index=0)["page"]["text"]
        assert raw == "".join(s+"海潮" for s in leads), raw
        dav.offline = True
        press(NAME)
        header(1)
        touch()
        tap("添加书签")
        control("移除书签")
        tap("目录")
        tap(formats.HEADINGS[1])
        header(2)
        touch()
        tap("添加书签")
        control("移除书签")
        tap("书架")
        cards(NAME)
        marks = phone(dav, "snapshot", id=key)["marks"]
        assert len(marks) == 2 and all(m["bookmark"] for m in marks), marks
        assert {(m["start"], m["quote"]) for m in marks} == {
            (raw.encode().index(s.encode()), s+"海潮") for s in leads[:2]}, marks
        print("PASS separate inline chapter bookmarks and exact UTF-8 offsets")


if __name__ == "__main__":
    run()
    inline_bookmarks()
