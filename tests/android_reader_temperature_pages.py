"""Verify the reader-wide filter on PDF and CBZ without modifying originals."""
from android_companion_replay import reverse
from android_folio_replay import COLORS, comic, local, pdf
from android_groups_replay import initialize
from android_groups_ui import adb, control, press, tap, PACKAGE
from android_page_turn_ui import touch
from android_reader_paper import OUT, adjusted, device, near, snap, toggle
from android_webdav_guest import server
from android_webdav_replay import phone


def inspect(label, index, warm):
    control(f"{index+1} / 3")
    frame = snap(label)
    expected = adjusted(COLORS[index]) if warm else COLORS[index]
    color = frame.getpixel((frame.width//2,frame.height//2))
    assert near(color, expected), (label, color, expected)
    print(label, color)


def run():
    initialize()
    OUT.mkdir(exist_ok=True, parents=True)
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        originals = {"pdf": pdf(), "cbz": comic()}
        for fmt, raw in originals.items():
            local(dav, fmt, raw)
        dav.offline = True
        before = len(dav.calls)
        press("Harbour Test")
        inspect("pdf-original", 0, False)
        device()
        toggle(True)
        tap("完成")
        inspect("pdf-warm", 0, True)
        touch(760,800)
        inspect("pdf-page2", 1, True)
        touch()
        tap("书架")
        press("sample")
        inspect("comic-warm", 0, True)
        device()
        toggle(False)
        tap("完成")
        inspect("comic-original", 0, False)
        for fmt, raw in originals.items():
            path, = adb("shell", "run-as", PACKAGE, "find", "app_books", "-name",
                        "original."+fmt).decode().splitlines()
            assert adb("exec-out", "run-as", PACKAGE, "cat", path) == raw
        assert len(dav.calls) == before
        print("PASS fixed pages, turn, reader preference, original file bytes, offline")


if __name__ == "__main__":
    run()
