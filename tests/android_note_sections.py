"""Notes in a shared document, using only generated books on LegadoLab."""
import re
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

import android_formats_guest as formats
from android_chapter_find import combined_epub, header
from android_companion_replay import reverse
from android_reader_find_formats import add
from android_reader_find_ui import adb, initialize, phone, press, server, tap
from android_reader_marks_edges import notes
from android_reader_marks_ui import OUT, snap, visible


def headings(text):
    return re.findall(r"^## (.*)$", text, re.M)


def mobi(dav):
    key = add(dav, "mobi", formats.make_book("mobi"), 1)
    entries = [dict(index=0, quote=q, note="Note" + str(i)) for i,q in enumerate(formats.QUOTES)]
    entries += [dict(index=0, quote="背着书包", bookmark=True), dict(index=0, quote="小女孩")]
    start = len(dav.calls)
    _, rows, md = notes(dav, key, 5, action="seed", items=list(reversed(entries)))
    first, second, third = formats.HEADINGS
    assert headings(md) == [first, second, third], headings(md)
    assert [row["title"] for row in rows] == [first, second, second, second, third], rows
    assert [row["kind"] for row in rows] == ["笔记", "书签", "划线", "笔记", "笔记"]
    before = phone(dav, "snapshot", id=key)
    _, selected, txt = notes(dav, key, 3, query="钟楼", markdown=False)
    assert selected == rows[1:4] and txt.count(second) == 1 and "Note1" in txt, txt
    assert first not in txt and third not in txt and "Note0" not in txt and "Note2" not in txt
    assert notes(dav, key, 1, query="钟楼", kind="书签")[1] == [rows[1]]
    after = phone(dav, "snapshot", id=key)
    for field in ("marks", "position", "readingState", "stats"):
        assert before[field] == after[field], field
    assert len(dav.calls) == start
    print("PASS MOBI chapter titles, filtered TXT, Markdown, exact revisions and unchanged position")


def epub(dav):
    # Distinct entries with the same name must not merge into one heading.
    names = ("夜航", "钟楼", "钟楼")
    with patch.object(formats, "HEADINGS", names):
        key = add(dav, "epub", combined_epub(), 1)
    entries = [dict(index=0, quote=q, note="Tide" + str(i))
               for i,q in enumerate(("岸边", "背着书包", "海鸥"))]
    start = len(dav.calls)
    _, rows, md = notes(dav, key, 3, action="seed", items=entries)
    assert headings(md) == list(names), md
    _, filtered, txt = notes(dav, key, 2, query="钟楼", markdown=False)
    assert filtered == rows[1:] and txt.splitlines().count("钟楼") == 2, txt
    assert len(dav.calls) == start
    print("PASS EPUB boundary positions, same-name sections exported separately")


def with_preface():
    stream = BytesIO()
    with ZipFile(BytesIO(combined_epub())) as src, ZipFile(stream, "w") as dst:
        for entry in src.infolist():
            data = src.read(entry)
            if entry.filename == "book.opf":
                data = data.replace(b"<manifest>", b'<manifest><item id="pre" href="pre.xhtml" media-type="application/xhtml+xml"/>')
                data = data.replace(b"<spine>", b'<spine><itemref idref="pre"/>')
            if entry.filename == "nav.xhtml":
                data = data.replace(b"<ol>", '<ol><li><a href="pre.xhtml">序言</a></li>'.encode())
            dst.writestr(entry, data)
        dst.writestr("pre.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>序言</title></head>'
                     '<body><p>出发前，我们在这里相遇。</p></body></html>'.encode())
    return stream.getvalue()


def unvisited(dav):
    key = add(dav, "epub", with_preface(), 2)
    entries = [dict(index=1, quote="小女孩", note="Clock"), dict(index=1, quote="海鸥", bookmark=True)]
    notes(dav, key, 2, action="seed", items=entries)
    start = len(dav.calls)
    dav.offline = True
    press(formats.NAMES["epub"])
    visible("出发前", "1 / 4 章")
    adb("shell", "input", "tap", "420", "820")
    tap("书签与笔记")
    visible("笔记 · " + formats.HEADINGS[1], "书签 · " + formats.HEADINGS[2], "Clock")
    snap("unvisited")
    tap("Clock")
    tap("跳转原文")
    visible(formats.HEADINGS[1], "3 / 4 章", "小女孩")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    visible("出发前", "1 / 4 章")
    assert len(dav.calls) == start
    print("PASS notes and bookmarks in another spine while reading the preface offline")


def interface(dav):
    key = add(dav, "mobi", formats.make_book("mobi"), 1)
    entries = [dict(index=0, quote=q, note="Note" + str(i)) for i,q in enumerate(formats.QUOTES)]
    notes(dav, key, 3, action="seed", items=entries)
    start = len(dav.calls)
    dav.offline = True
    press(formats.NAMES["mobi"])
    header(1)
    adb("shell", "input", "tap", "420", "820")
    tap("书签与笔记")
    visible("阅读笔记", "3 条", *("笔记 · " + name for name in formats.HEADINGS))
    snap("shared-after")
    tap("Note1")
    visible("笔记详情", formats.HEADINGS[1], "雨后的石阶", "跳转原文")
    snap("shared-detail")
    tap("跳转原文")
    header(2)
    snap("shared-jump")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    header(1)
    assert len(dav.calls) == start
    print("PASS offline MOBI list, note details, passage navigation and return")


def run(case):
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        case(dav)


if __name__ == "__main__":
    for case in (mobi, epub, unvisited, interface):
        run(case)
