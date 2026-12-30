"""Edit and export a Kindle note on Android without fetching its chapter again."""
from base64 import b64decode
import json

from android_webdav_guest import PROGRESS
from android_online_replay import (
    ANNOTATIONS, HTML, KV_NOTE, PHONE_NOTE, QUOTES, Edition, Sites, discover,
    phone, source, sources,
)
from android_switch_replay import main
from source_replay import CHAPTERS, make_sources

EDITED = "Harbour 夜归🌙\n第二行"


def roundtrip(dav, guests):
    dav.RequestHandlerClass = Sites
    html, _ = make_sources(f"http://127.0.0.1:{dav.server_port}")
    url = html["bookSourceUrl"]
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html])
    book = Edition(url, sources(dav)[url]["kindleSourceFile"], HTML)
    info, toc = discover(dav, book)
    phone(dav, "online", action="add", info=info, chapters=toc)
    # Read only the second chapter on Android. First-chapter notes will
    # arrive with an anchor and excerpt but no cached body on the phone.
    book.read_phone(dav, 1)
    phone(dav, "edit", id=book.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    for guest in guests:
        guest.sync()
        book.read_guest(guest)
        book.check_guest(guest, 1, {1: PHONE_NOTE})
    kv = guests[2]
    book.edit_guest(kv, 0, KV_NOTE)
    dav.visits.clear()
    dav.site_down = True
    phone(dav, "sync", id=book.mobile)

    def notes(**kwargs):
        return phone(dav, "notes", id=book.mobile, **kwargs)["result"]

    def body(result):
        return b64decode(result["data"]).decode()

    def ledger():
        return json.loads(dav.files[ANNOTATIONS])["books"][book.key]["marks"]

    def position():
        return json.loads(dav.files[PROGRESS])["books"][book.key]

    original = position()
    start = len(dav.calls)
    snapshot = notes()
    assert [r["chapter"] for r in snapshot["rows"]] == [0, 0, 1, 1], snapshot
    assert KV_NOTE in body(snapshot) and PHONE_NOTE in body(snapshot)
    assert not any(word in body(snapshot) for word in (url, "syncNonce", "://", "document"))
    assert notes(kind="划线")["count"] == 0
    assert notes(kind="书签", query=CHAPTERS[0][0])["count"] == 1
    selected = notes(kind="笔记", query=QUOTES[0])
    old, = selected["rows"]
    assert old["chapter"] == 0 and KV_NOTE in body(selected) and PHONE_NOTE not in body(selected)
    assert len(dav.calls) == start and not dav.visits
    print("PASS Android sorted and exported KV annotations from an uncached chapter without source or DAV I/O")

    def exchange(removed, updated, expected_note):
        phone(dav, "sync", id=book.mobile)
        state = ledger()
        assert state[removed] is None and state[updated]["note"] == expected_note, state
        assert position() == original and not dav.visits, dav.visits
        for guest in guests:
            guest.sync()
            book.check_guest(guest, 0, {0: expected_note, 1: PHONE_NOTE})
        assert position() == original

    edited = notes(action="edit", revision=old["revision"], note=EDITED,
                   checkStale=True, kind="笔记", query="HARBOUR", markdown=False)
    current, = edited["rows"]
    assert EDITED in body(edited) and KV_NOTE not in body(edited)
    assert current["revision"] != old["revision"]
    dav.stale_once(ANNOTATIONS)
    exchange(old["revision"], current["revision"], EDITED)
    assert ("PUT", ANNOTATIONS, 412) in dav.calls[start:]
    assert notes(action="edit", revision=current["revision"], note=EDITED, query="harbour")["rows"] == [current]
    print("PASS edit retained UTF-8 position, rejected stale changes, and survived HTTP 412 on all four Kindles")
    cleared = notes(action="edit", revision=current["revision"], note="", kind="划线")
    line, = cleared["rows"]
    assert QUOTES[0] in body(cleared) and EDITED not in body(cleared)
    exchange(current["revision"], line["revision"], "")
    assert notes(kind="笔记")["count"] == 1
    print("PASS clearing just the note preserved the underline, bookmark and unrelated note on all devices")

    assert notes(action="delete", revision=line["revision"])["count"] == 3
    phone(dav, "sync", id=book.mobile)
    for guest in guests:
        guest.sync()
        rows = guest.marks()
        assert len(rows) == 3 and sum(r["start"] == r["end"] for r in rows) == 2, rows
        assert [r["note"] for r in rows if r["start"] < r["end"]] == [PHONE_NOTE]
    final = phone(dav, "sync", id=book.mobile)
    assert len(final["marks"]) == 3 and ledger()[line["revision"]] is None
    assert position() == original and not dav.visits and not dav.leaks
    print("PASS deleted range stayed deleted after all peers synced; both bookmarks and reading position survived")


if __name__ == "__main__":
    main(__doc__, roundtrip)
