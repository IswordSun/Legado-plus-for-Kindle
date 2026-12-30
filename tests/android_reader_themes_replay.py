"""Apply a local theme while reading at a Kindle bookmark, with the website down."""
import json
import sys

from android_webdav_guest import PROGRESS
from android_online_replay import (
    ANNOTATIONS, HTML, KV_NOTE, PHONE_NOTE, QUOTES, Edition, Sites,
    discover, phone, source, sources,
)
from android_groups_ui import adb, cards, press, tap
from android_reader_find_ui import text, wait_for
from android_reader_themes_ui import OUT, panel, snap
from android_reader_paper import PAPER, adjusted, near
from android_switch_replay import main
from source_replay import BOOK, make_sources

# The target paragraph must be far enough from both edges to actually scroll.
BODY = ("第一班渡船离港时，🌊海面还带着薄雾。\n" * 21 + HTML[1] +
        "\n回航的人看见了港口岸边的老钟楼。" * 30)


class Harbour(Sites):
    routes = dict(Sites.routes)
    routes["/html/chapter-2"] = "<article>" + BODY.replace("\n", "<br>") + "</article>"


def note_pixels(frame, warm):
    pixels = frame.load()
    color = (255, 234, 199)
    if warm:
        color = adjusted(color)
    # The hardware layer rounds a few antialiased edges by one RGB step.
    candidates = {rgb for _,rgb in frame.getcolors(frame.width*frame.height)
                  if (near(rgb,color) if warm else rgb==color)}
    return tuple((x, y) for y in range(frame.height) for x in range(frame.width)
                 if pixels[x, y] in candidates)


def roundtrip(dav, guests):
    OUT.mkdir(parents=True, exist_ok=True)
    dav.RequestHandlerClass = Harbour
    html, _ = make_sources(f"http://127.0.0.1:{dav.server_port}")
    url = html["bookSourceUrl"]
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html])
    book = Edition(url, sources(dav)[url]["kindleSourceFile"], (HTML[0], BODY))
    info, toc = discover(dav, book)
    phone(dav, "online", action="add", info=info, chapters=toc)
    book.read_phone(dav, 0)
    book.read_phone(dav, 1)
    phone(dav, "edit", id=book.mobile, index=0, quote=QUOTES[0], note=PHONE_NOTE)
    for guest in guests:
        guest.sync()
        book.read_guest(guest)
        book.check_guest(guest, 0, {0: PHONE_NOTE})
    if guests:
        book.edit_guest(guests[2], 1, KV_NOTE)
    else:
        phone(dav, "edit", id=book.mobile, index=1, quote=QUOTES[1], note=KV_NOTE)
    expected = {0: PHONE_NOTE, 1: KV_NOTE}
    dav.site_down = True
    dav.visits.clear()
    phone(dav, "sync", id=book.mobile)

    def history():
        def row(path):
            return json.loads(dav.files[path])["books"][book.key]
        return row(PROGRESS), row(ANNOTATIONS)["marks"]

    def chapter(name, warm=False):
        wait_for("reader at bookmark", lambda ui: "2 / 2 章" in text(ui) and QUOTES[1] in text(ui))
        # Off-screen text is also exposed to accessibility. Verify visible ink.
        frame = snap(name)
        assert near(frame.getpixel((16, 355)), adjusted(PAPER) if warm else PAPER), name
        # Compare the entire highlight, not only the accessible chapter title.
        highlight = note_pixels(frame, warm)
        assert len(highlight) > 500, name
        return highlight

    original = history()
    book.check_cloud(dav, 1)
    dav.offline = True
    press(BOOK)
    original_ink = chapter("synced-original")
    start = len(dav.calls)
    adb("shell", "input", "tap", "420", "820")
    tap("设备")
    tap("护眼模式")
    tap("完成")
    filtered = chapter("synced-warm", warm=True)
    assert set(original_ink).issubset(filtered)
    assert len(filtered) <= 1.02*len(original_ink)
    print("PASS adjusting white balance kept the synced note at the same position")
    for name, size in (("大字", 26), ("紧凑", 16)):
        adb("shell", "input", "tap", "420", "820")
        tap("阅读排版")
        tap(name)
        panel(name, size)
        tap("应用")
        chapter("synced-" + str(size), warm=True)
    assert not dav.visits and len(dav.calls) == start, (dav.visits, dav.calls[start:])
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    state = phone(dav, "snapshot", id=book.mobile)
    book.check_phone(state, 1, expected)
    print("PASS anchor at byte", book.offset(1), "retained after offline reflows with no HTTP requests")
    dav.offline = False
    book.check_phone(phone(dav, "sync", id=book.mobile), 1, expected)
    for guest in guests:
        guest.sync()
        book.check_guest(guest, 1, expected)
    assert history() == original and not dav.visits and not dav.leaks, dav.visits
    assert all(key not in data for data in dav.files.values()
               for key in (b"reader-typography", b"skipBlank", b"reader-device", b'"warm"', b'"warmth"'))
    print("PASS unchanged DAV positions and annotations after sync,", len(guests), "Kindle guests")


if __name__ == "__main__":
    if sys.argv[1:] == ["--android-only"]:
        from android_switch_replay import configure, initialize, reverse, server
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            configure(dav, ambiguous=True)
            roundtrip(dav, [])
    else:
        main(__doc__, roundtrip)
