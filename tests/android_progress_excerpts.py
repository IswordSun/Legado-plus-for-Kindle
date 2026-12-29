"""Compare visible previews with the untouched WebDAV anchors on LegadoLab."""
from android_groups_ui import adb, cards, tap
from android_progress_choice import OUT, install, positions, scroll_to, select, snap
from android_progress_sections import peer, reopen
from android_reader_find_ui import text, wait_for
from android_sources_replay import initialize, phone, reverse, server
from android_visible_quotes import HIDDEN, NAME, SECOND, book


def clean(value):
    assert all(s not in value for s in (HIDDEN, "[1]", "↩", "航线图", "小船慢慢")), value


def exercise(trail=False):
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        key, body = book(dav)
        # An older client saved a highlight inside a footnote.
        phone(dav, "edit", id=key, index=0, quote=HIDDEN, note="旧版批注")
        phone(dav, "edit", id=key, index=0, quote="灯塔🌙")
        local = positions(dav)
        assert len(local) == 1 and HIDDEN in next(iter(local.values()))["context"]
        remote = peer(local, body, HIDDEN if trail else SECOND)
        versions = remote if trail else local | remote
        with dav.lock:
            install(dav, versions)
        assert phone(dav, "sync", id=key)["conflicts"] == int(not trail)
        old = phone(dav, "notes", id=key)["result"]["rows"]
        dav.offline = True
        calls = len(dav.calls)
        reopen("epub", trail)
        if trail:
            ui = wait_for("received", lambda t: "同步前的本机位置" in text(t))
            snap("excerpt-return")
            clean(text(ui))
            assert "灯塔🌙" in text(ui) and SECOND in text(ui) and "附近划线" not in text(ui), text(ui)
            scroll_to("回到本机位置")
            ui = wait_for("restored", lambda t: "已回到本机" in text(t))
            clean(text(ui))
            assert "灯塔🌙" in text(ui) and SECOND in text(ui)
            assert phone(dav, "snapshot", id=key)["position"] in local.values()
        else:
            ui = wait_for("choices", lambda t: "云端 · " in text(t))
            rows = [n.get("text") for n, _ in ui if n.get("class") == "android.widget.RadioButton"]
            snap("excerpt-choice")
            clean(str(rows))
            assert len(rows) == 2 and "灯塔🌙" in rows[0] and SECOND not in rows[0] and SECOND in rows[1], rows
        assert len(dav.calls) == calls and positions(dav) == versions
        if not trail:
            dav.offline = False
            assert SECOND in select("云端 · ")
            tap("保留并阅读")
            wait_for("reader", lambda t: "选择阅读进度" not in text(t) and SECOND in text(t))
            assert positions(dav) == remote
            # The lab bridge handles inspection requests on the shelf activity.
            adb("shell", "input", "keyevent", "BACK")
            cards(NAME)
        assert phone(dav, "notes", id=key)["result"]["rows"] == old and len(old) == 2
        print("PASS", "restore" if trail else "choose", "visible preview, exact positions and original revisions")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    exercise()
    exercise(trail=True)
