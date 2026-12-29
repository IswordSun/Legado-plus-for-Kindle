"""Kill the disposable reader without onPause and reopen the last visible page."""
from hashlib import sha256
import time

from android_formats_edges import fixed
from android_groups_replay import initialize
from android_groups_ui import IMPORTED, PACKAGE, adb, control, launch, press, tap
from android_page_turn_ui import OUT, TXT, ink_rows, same, snap, touch
from android_reader_find_formats import add
from android_sources_replay import phone, reverse, server


def restart(title):
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(title)


def numbers(frame):
    # A partial first line may be fully visible after restoring the line anchor.
    rows = ink_rows(frame, 125, 195, 105, 880)
    return [frame.crop((115, a, 185, a+35)).tobytes() for a, b in rows if b-a >= 30]


def run():
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    with server() as dav:
        phone(dav, "import", id="local://" + sha256(TXT.encode()).hexdigest(), raw=TXT, local=True)
        press(IMPORTED)
        control("1 / 3 章  ·  1 / 3 页")
        touch(735)
        control("1 / 3 章  ·  2 / 3 页")
        page = snap("checkpoint-page")
        restart(IMPORTED)
        control("1 / 3 章  ·  2 / 3 页")
        same(page, snap("checkpoint-page-restored"))
        print("PASS same chapter after force-stop")
        touch()
        tap("设备")
        tap("左右翻页")
        tap("完成")
        control("1 / 3 章")
        initial = numbers(snap("checkpoint-start"))
        adb("shell", "input", "swipe", "412", "1240", "412", "720", "550")
        time.sleep(1.8)
        moved = numbers(snap("checkpoint-scroll"))
        assert len(moved) >= 5 and moved[:4] != initial[:4]
        restart(IMPORTED)
        control("1 / 3 章")
        restored = numbers(snap("checkpoint-scroll-restored"))
        assert moved[:4] in (restored[:4], restored[1:5])
        assert not dav.calls
        print("PASS continuous reading after force-stop without network")

    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        add(dav, "epub", fixed(), 3)
        press("群岛画册")
        control("1 / 3")
        count = len(dav.calls)
        touch(744)
        control("2 / 3")
        page = snap("checkpoint-fixed")
        restart("群岛画册")
        control("2 / 3")
        same(page, snap("checkpoint-fixed-restored"))
        assert len(dav.calls) == count, dav.calls[count:]
        print("PASS fixed-layout EPUB after force-stop without network")


if __name__ == "__main__":
    run()
