"""Apply a local theme while reading at a Kindle bookmark, with the website down."""
import json

from android_online_replay import (
    ANNOTATIONS, HTML, KV_NOTE, LIBRARY, PHONE_NOTE, QUOTES, Edition, Sites,
    discover, phone, source, sources,
)
from android_groups_ui import press, tap
from android_reader_find_ui import text, wait_for
from android_reader_themes_ui import OUT, panel, snap
from android_switch_replay import main
from source_replay import BOOK, make_sources

# The target paragraph must be far enough from both edges to actually scroll.
BODY = ("第一班渡船离港时，🌊海面还带着薄雾。\n" * 21 + HTML[1] +
        "\n回航的人看见了港口岸边的老钟楼。" * 30)


class Harbour(Sites):
    routes = dict(Sites.routes)
    routes["/html/chapter-2"] = "<article>" + BODY.replace("\n", "<br>") + "</article>"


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
    book.edit_guest(guests[2], 1, KV_NOTE)
    expected = {0: PHONE_NOTE, 1: KV_NOTE}
    dav.site_down = True
    dav.visits.clear()
    phone(dav, "sync", id=book.mobile)

    def history():
        def row(path):
            return json.loads(dav.files[path])["books"][book.key]
        return row(LIBRARY)["positions"], row(ANNOTATIONS)["marks"]

    def chapter():
        wait_for("reader at KV bookmark", lambda ui: "2 / 2" in text(ui) and QUOTES[1] in text(ui)
                 and "已标" in text(ui) and "排版" in text(ui))

    original = history()
    book.check_cloud(dav, 1)
    dav.offline = True
    press(BOOK)
    chapter()
    start = len(dav.calls)
    snap("synced-original")
    for name, size in (("大字", 26), ("紧凑", 16)):
        tap("阅读排版")
        tap(name)
        panel(name, size)
        tap("应用")
        chapter()
        snap("synced-" + str(size))
    assert not dav.visits and len(dav.calls) == start, (dav.visits, dav.calls[start:])
    tap("返回")
    state = phone(dav, "snapshot", id=book.mobile)
    book.check_phone(state, 1, expected)
    print("PASS KV anchor at byte", book.offset(1), "retained after offline reflows with no HTTP requests")
    dav.offline = False
    book.check_phone(phone(dav, "sync", id=book.mobile), 1, expected)
    for guest in guests:
        guest.sync()
        book.check_guest(guest, 1, expected)
    assert history() == original and not dav.visits and not dav.leaks, dav.visits
    assert all(b"reader-typography" not in data and b"skipBlank" not in data for data in dav.files.values())
    print("PASS unchanged DAV positions and annotations on PW2, KPW3, KV and PW6 after sync")


if __name__ == "__main__":
    main(__doc__, roundtrip)
