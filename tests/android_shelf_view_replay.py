"""Verify shelf filters against two editions on LegadoLab and four loopback Kindles."""
import re

from android_webdav_guest import catalog_with_positions
from android_online_replay import (
    HTML, JSON, PHONE_NOTE, PW6_NOTE, QUOTES, Edition, phone, source, sources,
)
from android_online_ui import INTRO
from android_shelf_detail_ui import DetailsSite, OTHER_INTRO
from android_switch_replay import main
from source_replay import make_sources


FINAL_TEXT = (JSON[0], JSON[1].replace("海鸥", "船只"))


class Editions(DetailsSite):
    routes = dict(DetailsSite.routes)
    routes["/json/chapter-2"] = {"body": FINAL_TEXT[1]}


def roundtrip(dav, guests):
    dav.RequestHandlerClass = Editions
    dav.visits, dav.leaks = [], []
    dav.site_down = dav.json_down = dav.updated = False
    base = f"http://127.0.0.1:{dav.server_port}"
    html, api = make_sources(base)
    html["ruleBookInfo"]["intro"] = "@css:.intro@text"
    api["ruleBookInfo"]["intro"] = "$.intro"
    for entry in (html, api):
        entry["bookUrlPattern"] = re.escape(entry["bookSourceUrl"] + "/book")
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html, api])
    rules = sources(dav)
    first, second = (Edition(url, rules[url]["kindleSourceFile"], texts)
                     for url, texts in ((base + "/html", HTML), (base + "/json", FINAL_TEXT)))

    def check(book, kind, state, enabled=True):
        snap = phone(dav, "snapshot", id=book.mobile)
        assert (snap["shelfType"], snap["readingState"], snap["refreshEnabled"]) == (kind, state, enabled), snap
        return snap

    phone(dav, "online", action="link", text=first.origin + "/book", confirm=True)
    phone(dav, "sync", id=first.mobile)
    assert check(first, "在线", "未读")["intro"] == INTRO
    phone(dav, "online", action="participate", id=first.mobile, enabled=False)
    assert not catalog_with_positions(dav)[first.key]["positions"]
    first.read_phone(dav, 1)
    phone(dav, "edit", id=first.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    first.check_phone(check(first, "在线", "在读", False), 1, {1: PHONE_NOTE})
    for guest in guests:
        guest.sync()
        first.read_guest(guest)
        first.check_guest(guest, 1, {1: PHONE_NOTE})
    print("PASS PW2, KPW3, KV and PW6 received Android marks and position after local refresh opt-out")

    pw6 = guests[3]
    match = pw6.require("preview_book_link", text=second.origin + "/book")
    pw6.require("add_book", book={k: match[k] for k in ("source", "bookUrl", "tocUrl", "name", "author")})
    second.read_guest(pw6)
    second.edit_guest(pw6, 1, PW6_NOTE)
    dav.visits.clear()
    phone(dav, "sync", id=first.mobile)
    check(second, "云端", "在读")
    assert not dav.visits, dav.visits
    kv = guests[2]
    kv.sync()
    second.read_guest(kv)
    dav.visits.clear()
    position = pw6.position()
    pw6.write(pw6.progress_file, dict(position, finishedChapter=position["chapter"]))
    pw6.sync()
    phone(dav, "sync", id=first.mobile)
    check(second, "云端", "读完")
    assert not dav.visits, dav.visits
    print("PASS cloud-only entry followed PW6 from reading to finished without fetching chapters")

    before = phone(dav, "open", id=second.mobile)
    second.check_phone(before, 1, {1: PW6_NOTE})
    assert not check(second, "在线", "读完")["intro"]
    dav.visits.clear()
    old = Editions.routes["/json/book"]
    try:
        for invalid in (dict(old, writer="另一位作者"), dict(old, title="")):
            Editions.routes["/json/book"] = invalid
            phone(dav, "online", action="introduction", id=second.mobile, expect=False)
            assert not check(second, "在线", "读完")["intro"]
    finally:
        Editions.routes["/json/book"] = old
    phone(dav, "online", action="introduction", id=second.mobile)
    after = check(second, "在线", "读完")
    assert after["intro"] == OTHER_INTRO, after["intro"]
    assert (after["position"], after["marks"]) == (before["position"], before["marks"])
    assert dav.visits == ["/json/book"] * 3, dav.visits
    first.check_phone(check(first, "在线", "在读", False), 1, {1: PHONE_NOTE})
    assert all(b"refreshEnabled" not in file and b"serial-refresh-" not in file for file in dav.files.values())
    assert not dav.leaks
    print("PASS independent introductions, refresh preferences, notes and positions for same-name editions")

    # KV has not seen the remote completion. Its concurrent edit should keep
    # the finished local copy in the reading group until a user resolves it.
    second.bind_guest(kv)
    chapter, document = second.chapter(0)
    kv.write(kv.progress_file, dict(version=1, source=second.source, toc=second.binding["tocUrl"],
                                    chapter=chapter, document=document, offset=0,
                                    context=second.texts[0], px=42))
    # The convenience guest.sync() deliberately fails on any conflict.
    sent = kv.require("sync_webdav", config=kv.config, progress=kv.progress, shelf_data=True)
    assert sent["status"] == "synced" and sent["conflicts"] == 1, sent
    conflict = phone(dav, "sync", id=second.mobile)
    assert conflict["conflicts"] == 1, conflict
    check(second, "在线", "在读")
    first.check_phone(check(first, "在线", "在读", False), 1, {1: PHONE_NOTE})
    print("PASS simultaneous KV progress and PW6 completion stay in reading until resolved")


if __name__ == "__main__":
    main(__doc__, roundtrip)
