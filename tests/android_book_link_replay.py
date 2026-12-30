"""Preview and confirm links on LegadoLab and four loopback Kindle workers."""
import re

from android_webdav_guest import catalog_with_positions, PROGRESS
from android_online_replay import (
    ANNOTATIONS, HTML, JSON, KV_NOTE, LIBRARY, PHONE_NOTE, PW6_NOTE, QUOTES,
    Edition, Sites, phone, source, sources,
)
from android_switch_replay import main
from source_replay import AUTHOR, BOOK, CHAPTERS, make_sources


def verify(result, edition, owned):
    for field, value in dict(edition.binding, name=BOOK, author=AUTHOR,
                             chapters=len(CHAPTERS), onShelf=owned).items():
        assert result[field] == value, (field, result)


def roundtrip(dav, guests):
    dav.RequestHandlerClass = Sites
    dav.visits, dav.leaks, dav.site_down = [], [], False
    base = f"http://127.0.0.1:{dav.server_port}"
    html, api = make_sources(base)
    for entry in (html, api):
        entry["bookUrlPattern"] = re.escape(entry["bookSourceUrl"] + "/book")
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html, api])
    rules = sources(dav)
    first, second = (Edition(url, rules[url]["kindleSourceFile"], texts)
                     for url, texts in ((base + "/html", HTML), (base + "/json", JSON)))
    share = f"分享《{BOOK}》\n链接：{first.origin}/book#catalog"
    preview = phone(dav, "online", action="link", text=share)["result"]
    verify(preview, first, False)
    assert dav.visits == ["/html/book", "/html/toc"], dav.visits
    assert first.mobile not in phone(dav, "folders")["visible"]
    assert LIBRARY not in dav.files or not catalog_with_positions(dav)
    saved = phone(dav, "online", action="link", text=share, confirm=True)["result"]
    assert saved["added"] and saved["id"] == first.mobile, saved
    assert dav.visits == ["/html/book", "/html/toc"] * 2, dav.visits
    phone(dav, "sync", id=first.mobile)
    assert not catalog_with_positions(dav)[first.key]["positions"]
    print("PASS Android HTML link preview read detail and TOC only, explicit add synced without reading progress")

    first.read_phone(dav, 1)
    edited = phone(dav, "edit", id=first.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    first.check_phone(edited, 1, {1: PHONE_NOTE})
    first.check_cloud(dav, 1)
    for guest in guests:
        guest.sync()
        result = guest.require("preview_book_link", text=share)
        verify(result, first, True)
        first.read_guest(guest)
        first.check_guest(guest, 1, {1: PHONE_NOTE})
    print("PASS PW2, KPW3, KV and PW6 matched the same binding and read both chapters with Android marks")

    first.edit_guest(guests[2], 0, KV_NOTE)
    phone(dav, "connect", auto=True, sources=True)
    notes = {0: KV_NOTE, 1: PHONE_NOTE}
    first.check_phone(phone(dav, "open", id=first.mobile), 0, notes)
    before = [dav.files[path] for path in (LIBRARY, PROGRESS, ANNOTATIONS)]
    duplicate = phone(dav, "online", action="link", text=first.origin + "/book#other", confirm=True)["result"]
    verify(duplicate, first, True)
    assert not duplicate["added"] and before == [dav.files[path] for path in (LIBRARY, PROGRESS, ANNOTATIONS)]
    first.check_phone(phone(dav, "snapshot", id=first.mobile), 0, notes)
    print("PASS duplicate after KV edit kept both devices' annotations, position and DAV documents")

    phone(dav, "connect", auto=False, sources=True)
    pw6 = guests[3]
    share = second.origin + "/book"
    match = pw6.require("preview_book_link", text=share)
    verify(match, second, False)
    pw6.require("add_book", book={k: match[k] for k in ("source", "bookUrl", "tocUrl", "name", "author")})
    second.read_guest(pw6)
    second.edit_guest(pw6, 0, PW6_NOTE)
    # The phone has a new rule for this same URL and has not yet seen the
    # new Kindle shelf entry. Inject the real DAV exchange before confirmation.
    mirror = dict(api, bookSourceName="A 镜像", bookSourceUrl=base + "/mirror")
    source(dav, "import", rules=[mirror], sync=False)
    initial = phone(dav, "online", action="link", text=share)["result"]
    assert not initial["onShelf"] and initial["sourceName"] == mirror["bookSourceName"], initial
    stale = phone(dav, "online", action="link", text=share, syncAfterPreview=True, confirm=True, expect=False)
    assert "书架已更改" in stale["status"], stale
    assert initial["id"] not in phone(dav, "folders")["visible"]
    assert phone(dav, "snapshot", id=second.mobile)["cloud"]
    print("PASS PW6 book received during preview blocked a duplicate through another source")
    duplicate = phone(dav, "online", action="link", text=share, confirm=True)["result"]
    verify(duplicate, second, True)
    assert not duplicate["added"] and phone(dav, "snapshot", id=second.mobile)["cloud"]
    second.check_phone(phone(dav, "open", id=second.mobile), 0, {0: PW6_NOTE})
    first.check_phone(phone(dav, "snapshot", id=first.mobile), 0, notes)
    assert set(catalog_with_positions(dav)) == {first.key, second.key}
    assert not dav.leaks and not any("/books/" in p.lower() for _, p, _ in dav.calls)
    print("PASS same-title JSON link added on PW6 remained cloud-only until opened, with separate marks")


if __name__ == "__main__":
    main(__doc__, roundtrip)
