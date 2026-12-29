"""Progress UI with several TOC chapters in one document. Isolated LegadoLab only."""
from hashlib import sha256

import android_formats_guest as formats
from android_chapter_find import combined_epub
from android_companion_replay import reverse
from android_groups_replay import initialize
from android_groups_ui import launch, press, tap
from android_progress_choice import OUT, encoded, install, positions, scroll_to, select, snap
from android_reader_find_formats import add
from android_reader_find_ui import text, wait_for
from android_webdav_replay import PACKAGE, adb, phone, server


def peer(local, body, phrase):
    anchor = dict(next(iter(local.values())))
    data = body.encode()
    at = data.index(phrase.encode())
    anchor.update(offset=at, context=data[at:at + 96].decode(errors="ignore"))
    return {sha256(encoded(anchor)).hexdigest(): anchor}


def reopen(fmt, details=False):
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(formats.NAMES[fmt], hold=details)
    if details:
        tap("图书详情")


def exercise(fmt, same=False, trail=False):
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        raw = combined_epub() if fmt == "epub" else formats.make_book(fmt)
        key = add(dav, fmt, raw, 1)
        body = phone(dav, "probe", id=key, index=0)["page"]["text"]
        first, second = ("水面", "小女孩") if fmt == "epub" else formats.QUOTES[:2]
        phone(dav, "edit", id=key, index=0, quote=first, note="第一章划线")
        keep = positions(dav)
        assert len(keep) == 1
        later = "邮船刚刚" if same else second
        remote = peer(keep, body, later)
        with dav.lock:
            install(dav, remote if trail else keep | remote)
        assert phone(dav, "sync", id=key)["conflicts"] == (0 if trail else 1)
        if trail:
            dav.offline = True
            start = len(dav.calls)
            reopen(fmt, True)
            ui = wait_for("received", lambda t: "同步前的本机位置" in text(t))
            snap("shared-return")
            assert "第 2 章 · 共 3 章" in " ".join(text(ui).split()), text(ui)
            assert all(h in text(ui) for h in formats.HEADINGS[:2]), text(ui)
            assert "附近划线" not in text(ui), text(ui)
            scroll_to("回到本机位置")
            ui = wait_for("restored", lambda t: "已回到本机" in text(t))
            assert "第 1 章 · 共 3 章" in " ".join(text(ui).split()), text(ui)
            snap("shared-restored")
            assert "附近划线  ·  " + first in text(ui), text(ui)
            assert len(dav.calls) == start and positions(dav) == remote
            assert phone(dav, "snapshot", id=key)["position"] in keep.values()
            print("PASS offline return to actual chapter, nearby marks stay in chapter")
            return
        reopen(fmt)
        ui = wait_for("choices", lambda t: "云端 · " in text(t))
        rows = [n.get("text") for n, _ in ui if n.get("class") == "android.widget.RadioButton"]
        snap("shared-" + ("same" if same else fmt))
        assert len(rows) == 2 and first in rows[0] and later in rows[1], rows
        assert formats.HEADINGS[0] in rows[0] and second not in rows[0], rows
        assert formats.HEADINGS[0 if same else 1] in rows[1], rows
        if same:
            assert "同章靠前" in rows[0] and "同章靠后" in rows[1], rows
        else:
            assert "同章靠" not in text(ui), rows
        assert positions(dav) == keep | remote
        assert later in select("云端 · ")
        tap("保留并阅读")
        wait_for("reader", lambda t: "选择阅读进度" not in text(t) and later in text(t))
        assert positions(dav) == remote
        print("PASS", fmt, "same" if same else "different", "chapters, kept exact chosen revision")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        exercise("epub", trail=True)
        exercise("mobi", same=True)
        exercise("epub")
        exercise("mobi")
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
