"""Round trip Android and three real Kindle workers over an isolated in-memory DAV."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import time

from android_webdav_replay import (
    ENTRY, LIBRARY, NOTE, OTHER, OTHER_URL, PACKAGE, URL, adb, check_position, device,
    phone, server, verify_emulator,
)
from android_companion_replay import reverse
from source_replay import make_sources
from webdav_edits_replay import ref
from webdav_groups_replay import edit
from webdav_replay import ONLINE, binding_id

SHELF = LIBRARY.replace("library_v1", "shelf_data_v1")
ALT = OTHER.replace("邮船", "小船")
ALT_URL = "local://" + sha256(ALT.encode()).hexdigest()
ALL = {URL, OTHER_URL, ALT_URL}


def initialize():
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("Requires assertions and an isolated lab app")
    verify_emulator()
    adb("shell", "run-as", PACKAGE, "id")
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    time.sleep(.8)


def organize(dav, action, **values):
    return phone(dav, "organize", action=action, **values)


def android(dav, groups, pins=()):
    result = phone(dav, "folders")
    assert not result["groupError"]
    actual = {g["id"]: (g["name"], set(g["members"]), g["pinned"]) for g in result["groups"]}
    assert actual == groups, (groups, actual)
    assert set(result["pinned"]) == set(pins), result


def kindle(guest, groups, pins=()):
    view = guest.require("shelf_view")
    books = view["books"]
    assert {b["bookUrl"] for b in books} == ALL, books
    actual = {g["id"]: (g["name"], {b["bookUrl"] for b in books if b["groupMask"] & (1 << i)}, g["pinned"])
              for i, g in enumerate(view["groups"])}
    assert actual == groups, (groups, actual)
    assert {b["bookUrl"] for b in books if b["pinned"]} == set(pins), books
    return {b["bookUrl"]: ref(b) for b in books}


def check_all(guests, dav, groups, pins=()):
    for guest in guests:
        guest.sync()
        kindle(guest, groups, pins)
    phone(dav, "sync")
    android(dav, groups, pins)


def roundtrip(guests, dav):
    pw2, pw3, kv = guests
    phone(dav, "connect", auto=False, groups=True)
    source = make_sources("https://example.test")[0]
    source_file, = pw2.require("import", sources=[source])["files"]
    pw2.seed()
    for guest in (pw3, kv):
        guest.receive()
    assert phone(dav, "sync")["cloud"]
    for raw, url in ((OTHER, OTHER_URL), (ALT, ALT_URL)):
        assert phone(dav, "import", id=url, raw=raw)["name"] == "星港样书"
    before = json.loads(dav.files[SHELF])["sources"]
    assert list(before) == [source["bookSourceUrl"]]
    dav.stale_once(SHELF)
    start = len(dav.calls)
    first = organize(dav, "create", books=[URL, OTHER_URL], name=" 行旅 📚 ")["movedTo"]
    calls = [(m, s) for m, p, s in dav.calls[start:] if p == SHELF]
    assert calls == [("GET", 200), ("PUT", 412), ("GET", 200), ("PUT", 204)], calls
    assert json.loads(dav.files[SHELF])["sources"] == before
    organize(dav, "set_group_pinned", group=first, enabled=True)
    organize(dav, "set_pinned", books=[ALT_URL], enabled=True)
    initial = {first: ("行旅 📚", {URL, OTHER_URL}, True)}
    check_all(guests, dav, initial, [ALT_URL])
    assert phone(dav, "folders")["cloud"]
    print("PASS Android -> three Kindles: two same-title editions, cloud-only book, atomic create, pins, 412, sources")
    # Concurrent changes touch different keys. One phone operation is intentionally offline.
    edit(pw3, "rename", group=first, name="随笔")
    edit(pw3, "set_group_pinned", group=first, pinned=False)
    pw3.sync()
    dav.offline = True
    try:
        second = organize(dav, "create", name="纪实", books=[OTHER_URL], expect=False)["movedTo"]
        android(dav, {first: ("行旅 📚", {URL}, True), second: ("纪实", {OTHER_URL}, False)}, [ALT_URL])
    finally:
        dav.offline = False
    phone(dav, "sync")
    two = {first: ("随笔", {URL}, False), second: ("纪实", {OTHER_URL}, False)}
    check_all(guests, dav, two, [ALT_URL])
    print("PASS KPW3 rename and group unpin merged with Android offline move")
    # Existing membership in two groups survives an unrelated change.
    kv_books = kindle(kv, two, [ALT_URL])
    edit(kv, "set_membership", group=second, present=True, books=[kv_books[URL]])
    edit(kv, "set_pinned", pinned=False, books=[kv_books[ALT_URL]])
    kv.sync()
    both = {first: ("随笔", {URL}, False), second: ("纪实", {URL, OTHER_URL}, False)}
    check_all(guests, dav, both)
    # Enable the automatic open-time pull for the newly downloaded copy.
    # Other checks deliberately use manual mode to control when peers race.
    phone(dav, "connect", auto=True, groups=True)
    result = phone(dav, "open")
    check_position(result, 0)
    assert len(result["marks"]) == 2 and any(row["note"] == NOTE for row in result["marks"])
    phone(dav, "keep")
    phone(dav, "connect", auto=False, groups=True)
    android(dav, both)
    organize(dav, "set_membership", group=second, enabled=False, books=[URL])
    check_all(guests, dav, two)
    print("PASS KV -> Android: multi-membership retained after download, remove from only this folder")
    # An active folder and an independent pin can be edited on separate devices.
    organize(dav, "rename", group=second, name="散文")
    edit(pw3, "set_group_pinned", group=first, pinned=True)
    pw3.sync()
    organize(dav, "move_to_group", group=first, books=[ALT_URL, OTHER_URL])
    combined = {first: ("随笔", ALL, True), second: ("散文", set(), False)}
    check_all(guests, dav, combined)
    organize(dav, "move_to_group", books=[OTHER_URL, ALT_URL])
    organize(dav, "delete", group=second)
    left = {first: ("随笔", {URL}, True)}
    check_all(guests, dav, left)
    edit(pw2, "delete", group=first)
    pw2.sync()
    check_all(guests, dav, {})
    saved = json.loads(dav.files[SHELF])
    assert saved["sources"] == before
    assert all(v["value"] is None for v in saved["organization"]["groups"].values())
    assert set(saved["organization"]["members"][first]) == {
        binding_id({"source":"local-book", "bookUrl":u}) for u in ALL}
    start = len(dav.calls)
    check_all(guests, dav, {})
    assert not any(m == "PUT" and p == SHELF for m,p,s in dav.calls[start:])
    for guest in guests:
        guest.assert_position(0)
        assert len(guest.marks()) == 2 and any(row["note"] == NOTE for row in guest.marks())
    current = phone(dav, "state")
    check_position(current, 0)
    assert len(current["marks"]) == 2 and any(row["bookmark"] for row in current["marks"])
    print("PASS two-way delete, batch return, progress, annotations, sources, no repeated writes")

    # A network book's shelf key is the source+URL binding, not a hash of the
    # phone's local cloud:// handle. Never request content from the fake source.
    online = dict(ONLINE, source=source_file)
    pw2.require("add_book",book=online)
    net, = [b for b in pw2.require("shelf") if b["bookUrl"]==online["bookUrl"]]
    assert net["bindingId"]==binding_id(online)
    group=edit(pw2,"create",name="连载",books=[ref(net)])["movedTo"]
    pw2.sync()
    phone(dav,"sync")
    handle="cloud://"+net["bindingId"]
    android(dav,{group:("连载",{handle},False)})
    organize(dav,"set_pinned",books=[handle],enabled=True)
    organize(dav,"rename",group=group,name="连载选读")
    for guest in guests:
        guest.sync()
        view=guest.require("shelf_view")
        only,=view["groups"]
        assert only["id"]==group and only["name"]=="连载选读"
        item,=[b for b in view["books"] if b["groupMask"] or b["pinned"]]
        assert item["bindingId"]==net["bindingId"] and item["groupMask"]==1 and item["pinned"]
    print("PASS online book identity, Kindle -> Android group and Android -> Kindle pin")


def run(args):
    assert len(set(args.ports)) == 3
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        roundtrip(guests, dav)
        print("PASS", len(dav.calls), "loopback DAV operations")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    run(parser.parse_args())
