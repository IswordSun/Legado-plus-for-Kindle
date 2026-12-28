"""LegadoLab-only UI checks for stale decisions and missing online chapters."""

from hashlib import sha256
import json

from android_progress_choice import OUT, back, encoded, select, snap
from android_groups_ui import PACKAGE, adb, cards, nodes, press, tap
from android_illustrated_ui import displayed
from android_open_recovery_dav import BOOK, MARKER, prepare
from android_online_replay import CHAPTERS, HTML
from android_sources_faults import replace
from android_sources_replay import initialize, phone, reverse, server
from android_webdav_replay import LIBRARY


def competing(dav, book, *, missing):
    path, document = book.chapter(1)
    if missing:
        path += "?signature=fixture-private"
    anchor = dict(
        chapter=path, document=document, offset=book.offset(1), context=MARKER
    )
    with dav.lock:
        library = json.loads(dav.files[LIBRARY])
        entry = library["books"][book.key]
        (current,) = [
            a for a in entry["positions"].values() if a["chapter"] == book.url(0)
        ]
        entry["positions"] = {
            sha256(encoded(a)).hexdigest(): a for a in (current, anchor)
        }
        replace(dav, LIBRARY, encoded(library))
    result = phone(dav, "sync", id=book.mobile)
    assert result["conflicts"] == 1, result
    return dav.files[LIBRARY]


def guards(dav):
    book = prepare(dav)
    phone(dav, "connect", auto=False, sources=True)
    missing = competing(dav, book, missing=True)
    press(BOOK)
    displayed("选择阅读进度", "本机", CHAPTERS[0][0])
    enabled = [
        n.get("text", "")
        for n, _ in nodes()
        if n.get("class") == "android.widget.RadioButton"
    ]
    assert len(enabled) == 1 and CHAPTERS[0][0] in enabled[0], enabled
    snap("missing-chapter")
    tap("取消")
    assert not dav.visits and dav.files[LIBRARY] == missing
    print("PASS a stale chapter link cannot be selected and no site request was made")
    prior = competing(dav, book, missing=False)
    press(BOOK)
    displayed("选择阅读进度", CHAPTERS[1][0], MARKER)
    select(MARKER)
    # The bridge delivers a new local reading position via onNewIntent while the
    # old sheet is on screen. The failed sync must leave the edit pending.
    dav.offline = True
    edit = phone(dav, "edit", id=book.mobile, index=0, quote="汽笛", expect=False)
    assert edit["position"]["offset"] == HTML[0].encode().index("汽笛".encode())
    dav.offline = False
    start = len(dav.calls)
    tap("保留并阅读")
    cards(BOOK)
    assert dav.files[LIBRARY] == prior and not any(
        p == LIBRARY for _, p, _ in dav.calls[start:]
    )
    press(BOOK)
    displayed("本机有新进度")
    snap("local-edit")
    tap("先读本机")
    displayed(CHAPTERS[0][0], "汽笛")
    back()
    cards(BOOK)
    reply = phone(dav, "sync", id=book.mobile)
    assert reply["position"] == edit["position"] and reply["conflicts"] == 1, reply
    current = json.loads(dav.files[LIBRARY])["books"][book.key]["positions"]
    assert len(current) == 2 and edit["position"] in current.values()
    assert any(a["chapter"] == book.url(1) for a in current.values())
    assert not dav.visits and not dav.leaks
    print(
        "PASS stale dialog could not discard offline progress; local read and later sync retained both positions"
    )


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            guards(dav)
    except Exception:
        snap("guards-failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
