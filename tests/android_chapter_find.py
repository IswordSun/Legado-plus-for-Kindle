"""Real Android chapter search on disposable TXT and shared-spine MOBI fixtures."""
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

import android_formats_guest as formats
from continued_epub import continued_epub
from android_companion_replay import reverse
from android_find_resume import open_find
from android_reader_find_formats import add
from android_groups_ui import cards
from android_resume_checkpoint import restart
from android_reader_find_ui import (
    IMPORTED, OUT, QUERY, adb, bounds, choose, enter, initialize, phone, press, server,
    snap, tap, text, wait_for,
)


def scope(chapter, count, wide=False):
    label = "本章查找" if chapter else "全书查找"
    status = f"第 {chapter} 章 · 找到 {count} 处" if chapter else f"找到 {count} 处 · 已查"
    def ready(ui):
        return (status in text(ui) and (max(bounds(n)[2] for n, _ in ui) > 840) == wide
                and any(n.get("text") == label and n.get("selected") == "true" for n, _ in ui))
    return wait_for(status, ready)


def long_chapter():
    # Cross the 24k character rendering window within one 96 KiB TXT catalog entry.
    raw = ("第一章 海港\n起点 Harbour。\n" + "海上微风吹动白帆。\n" * 3000 +
           "终点 Harbour。\n第二章 远航\n别章 Harbour。\n")
    initialize()
    with server() as dav:
        phone(dav, "import", id="local://" + sha256(raw.encode()).hexdigest(), raw=raw, local=True)
        press(IMPORTED)
        wait_for("first window", lambda ui: "起点" in text(ui) and "终点" not in text(ui))
        open_find()
        tap("本章查找")
        enter("输入要查找的内容", QUERY)
        tap("查找")
        rows = scope(1, 2)
        assert "终点" in text(rows) and "别章" not in text(rows)
        snap("chapter-only")
        try:
            adb("shell", "wm", "size", "1430x690")
            scope(1, 2, wide=True)
            snap("chapter-wide")
        finally:
            adb("shell", "wm", "size", "840x1640")
        scope(1, 2)
        tap("全书查找")
        assert "别章" in text(scope(None, 3))
        tap("本章查找")
        choose(scope(1, 2), "终点")
        wait_for("last window", lambda ui: "终点" in text(ui) and "返回原处" in text(ui))
        snap("chapter-tail")
        tap("返回原处")
        wait_for("original window", lambda ui: "起点" in text(ui) and "返回原处" not in text(ui))
        assert not dav.calls
        print("PASS TXT searched beyond one rendering window, rotated, switched scope and returned")


def combined_epub(inline=False):
    # A single XHTML with independent TOC labels. No visible heading can
    # accidentally satisfy the header assertions. Exercise a non-BMP offset.
    out = BytesIO()
    with ZipFile(BytesIO(formats.make_book("epub"))) as source, ZipFile(out, "w") as target:
        for item in source.infolist():
            path = item.filename
            data = source.read(item)
            if path in ("c1.xhtml", "c2.xhtml"):
                continue
            if path == "book.opf":
                for i in (1, 2):
                    data = data.replace(f'<itemref idref="c{i}"/>'.encode(), b'')
                    data = data.replace(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>'.encode(), b'')
            if path == "nav.xhtml":
                for i in range(3):
                    data = data.replace(f'c{i}.xhtml"'.encode(), f'c0.xhtml#stop{i}"'.encode())
            if path == "c0.xhtml":
                tag = "span" if inline else "p"
                body = "".join(f'<{tag} id="stop{i}">{lead}海潮</{tag}>' for i, lead in enumerate(formats.LEADS))
                if inline:
                    body = "<p>" + body + "</p>"
                data = data.split(b"<body>")[0] + ("<body>" + body + "</body></html>").encode()
            target.writestr(item, data)
    return out.getvalue()


def header(chapter, preview=False, wide=False):
    def ready(ui):
        return (f"{chapter} / 3 章" in text(ui) and ("返回原处" in text(ui)) == preview
                and (max(bounds(n)[2] for n, _ in ui) > 840) == wide
                and any(n.get("text") == formats.HEADINGS[chapter-1] and bounds(n)[1] < 120 for n,_ in ui))
    wait_for(f"header and footer at chapter {chapter}", ready)


def shared_spine(fmt="mobi"):
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        with patch.object(formats, "LEADS", tuple(s + QUERY for s in formats.LEADS)):
            key = add(dav, fmt, combined_epub() if fmt == "epub" else formats.make_book(fmt), 1)
        if fmt == "epub":
            body = phone(dav, "probe", id=key, index=0)["page"]["text"]
            join = "海潮\n背着"
            assert join in body, body
            assert phone(dav, "find", id=key, query=join)["result"]["total"] == 0
        press(formats.NAMES[fmt])
        header(1)
        calls = len(dav.calls)
        open_find()
        enter("输入要查找的内容", QUERY)
        tap("查找")
        rows = scope(None, 3)
        assert "已查 3 / 3 章" in text(rows), text(rows)
        assert [n.get("text") for n,_ in rows if n.get("text") in formats.HEADINGS] == list(formats.HEADINGS)
        snap("headings-" + fmt)
        choose(rows, "小女孩")
        header(2, preview=True)
        snap("header-" + fmt)
        if fmt == "epub":
            try:
                adb("shell", "wm", "size", "1430x690")
                header(2, preview=True, wide=True)
            finally:
                adb("shell", "wm", "size", "840x1640")
            header(2, preview=True)
            tap("下一处")
            header(3, preview=True)
            tap("上一处")
            header(2, preview=True)
        tap("查找结果")
        tap("本章查找")
        rows = scope(2, 1)
        assert "第 1 节" not in text(rows)
        assert "小女孩" in text(rows) and "岸边" not in text(rows) and "海鸥" not in text(rows)
        snap("chapter-" + fmt)
        choose(rows, "小女孩")
        tap("返回原处")
        header(1)
        assert len(dav.calls) == calls
        print("PASS", fmt, "one spine, three TOC headers, one match, original chapter restored")


def continued():
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        key = add(dav, "epub", continued_epub(), 4)
        for index, offset in ((0, 0), (0, 18), (1, 0), (2, 0), (3, 0)):
            result = phone(dav, "find", id=key, query=QUERY, section=index, offset=offset)["result"]
            expected = [index] if index == 3 or index == offset == 0 else [0, 1, 2]
            assert [h["chapter"] for h in result["hits"]] == expected, result
            assert result["scanned"] == result["total"] == len(expected) and not result["skipped"], result
        phone(dav, "edit", id=key, index=1, quote="续页")
        calls = len(dav.calls)
        dav.offline = True
        press("潮汐与灯塔")
        wait_for("continuation", lambda t: "续页" in text(t) and "2 / 3 章" in text(t))
        open_find()
        tap("本章查找")
        enter("输入要查找的内容", QUERY)
        tap("查找")
        rows = scope(2, 3)
        assert "前章" not in text(rows) and "后章" not in text(rows)
        assert text(rows).index("开头") < text(rows).index("续页") < text(rows).index("末段")
        snap("chapter-continuation")
        choose(rows, "末段")
        wait_for("last file", lambda t: "末段" in text(t) and "返回原处" in text(t))
        tap("查找结果")
        choose(scope(2, 3), "开头")
        wait_for("shared file", lambda t: "开头" in text(t) and "返回原处" in text(t))
        tap("查找结果")
        scope(2, 3)
        tap("全书查找")
        assert "已查 3 / 3 章" in text(scope(None, 5))
        tap("本章查找")
        choose(scope(2, 3), "末段")
        tap("返回原处")
        wait_for("original continuation", lambda t: "续页" in text(t) and "返回原处" not in text(t))
        assert len(dav.calls) == calls
        print("PASS vertical EPUB local search follows TOC across three files and returns to the original")


def resume_shared():
    initialize()
    title = formats.NAMES["epub"]
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        with patch.object(formats, "LEADS", tuple(s + QUERY for s in formats.LEADS)):
            key = add(dav, "epub", combined_epub(), 1)
        body = phone(dav, "probe", id=key, index=0)["page"]["text"]
        second = body.index(QUERY, body.index("小女孩"))
        calls = len(dav.calls)
        press(title)
        header(1)
        open_find()
        enter("输入要查找的内容", QUERY)
        tap("查找")
        choose(scope(None, 3), "小女孩")
        header(2, preview=True)
        tap("结束查找")
        header(2)
        restart(title)
        header(2)
        snap("header-restart")
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        cards(title)
        pos = phone(dav, "snapshot", id=key)["position"]
        assert pos["offset"] == len(body[:second].encode()), pos
        assert len(dav.calls) == calls
        print("PASS exact UTF-8 offset after process restart", pos["offset"])


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    long_chapter()
    shared_spine()
    shared_spine("epub")
    continued()
    resume_shared()
