"""Cross-device custom covers on LegadoLab and four disposable Kindle guests.

PW2 imports two same-title EPUBs, then Android imports a third. Each book
stays cloud-only on the other devices. The only service is a loopback DAV.
"""
import argparse
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from struct import unpack
from zipfile import ZipFile

from android_groups_replay import PACKAGE, adb, device, initialize, phone, reverse, server
from android_formats_guest import epub
from android_sources_faults import restart
from source_replay import BOOK
from webdav_edits_replay import png, ref
from android_webdav_guest import BASE
from webdav_replay import binding_id

THUMBNAILS = BASE + "Covers/"
COVERS = THUMBNAILS + "index.json"
EDITS = THUMBNAILS + "changes.json"


def sample(shade):
    # Assign the fixture's illustration as its embedded cover.
    data = BytesIO()
    with ZipFile(BytesIO(epub(BOOK))) as old, ZipFile(data, "w") as new:
        for entry in old.infolist():
            raw = old.read(entry.filename)
            if entry.filename == "map.png":
                raw = png(shade)
            elif entry.filename == "book.opf":
                raw = raw.replace(b'id="map"', b'id="map" properties="cover-image"')
            new.writestr(entry, raw)
    return data.getvalue()


def thumbnail(dav, digest):
    assert re.fullmatch("[0-9a-f]{64}", digest)
    raw = dav.files[THUMBNAILS + digest + ".png"]
    assert sha256(raw).hexdigest() == digest
    assert raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) <= 208 * 1024
    width, height = unpack(">II", raw[16:24])
    assert 2 <= width <= 360 and 2 <= height <= 540
    return raw


@dataclass(frozen=True)
class Edition:
    url: str
    key: str
    original: str
    embedded: str

    def row(self, guest):
        row, = [b for b in guest.require("shelf") if b["bookUrl"] == self.url]
        assert row["name"] == BOOK and row["bindingId"] == self.key, row
        return row

    def edit(self, dav):
        return json.loads(dav.files[EDITS])[self.key]

    def kindle(self, guest, shade=None):
        inbox = guest.root + "/inbox"
        edit = dict(action="reset")
        if shade is not None:
            guest.run(f"mkdir -p {inbox}/covers && cat > {inbox}/covers/input.png", png(shade))
            edit = dict(action="choose", name="input.png")
        reply = guest.require("set_shelf_cover", inbox=inbox, edit=edit, **ref(self.row(guest)))
        assert reply["status"] == ("reset" if shade is None else "saved"), reply
        assert not guest.sync().get("coversFailed")

    def check(self, guest, owner, custom=None):
        row = self.row(guest)
        if guest is owner:
            assert not row.get("cloudOnly"), row
        else:
            assert row["cloudOnly"] and row["remoteFile"], row
        name = row["coverFile"]
        if custom is None:
            assert name == (self.embedded if guest is owner else self.original[:32] + ".png"), row
            return
        assert name == self.key + ".img", row
        assert guest.run(f"cat {guest.root}/state/covers/{name}") == custom, name

    def android(self, dav, action="state", shade=None):
        if action == "choose":
            adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample-cover", data=png(shade))
        return phone(dav, "cover", id=self.url, action=action)["cover"]

    def verify_android(self, dav, digest=None, revision=0):
        state = self.android(dav)
        assert state["hash"] == (digest or self.original) and state["custom"] == bool(digest), state
        assert state["revision"] == revision and not state["pending"], state


def seed(guest, dav):
    books = [sample(20), sample(220)]
    for i, raw in enumerate(books):
        guest.run(f"cat > {guest.root}/inbox/books/{i}.epub", raw)
    assert guest.require("import_local_books", inbox=guest.root + "/inbox")["added"] == 2
    assert guest.sync()["covers"]["published"] == 2
    assert guest.require("publish_webdav_books", config=guest.config)["uploaded"] == 2
    index = json.loads(dav.files[COVERS])
    assert len(set(index.values())) == 2
    rows = {b["bookUrl"]: b for b in guest.require("shelf")}
    for raw in books:
        assert raw in dav.files.values()
        digest = sha256(raw).hexdigest()
        row = rows["local://" + digest]
        assert thumbnail(dav, index[digest])[25] == 2  # Embedded RGB must survive Kindle upload.
        yield Edition(row["bookUrl"], binding_id(row), index[digest], row["coverFile"])


def roundtrip(dav, guests):
    pw2, pw3, kv, pw6 = guests
    phone(dav, "connect", auto=False)
    first, second = seed(pw2, dav)
    start = len(dav.calls)
    originals = dav.files[COVERS]
    for guest in guests[1:]:
        assert guest.sync()["covers"]["received"] == 2
    phone(dav, "sync", id=first.url)
    for edition in (first, second):
        edition.verify_android(dav)
        for guest in guests:
            edition.check(guest, pw2)
    print("PASS both same-title EPUBs retain distinct original covers on all five devices")

    pending = first.android(dav, "choose", 88)
    assert pending["custom"] and pending["pending"] and pending["hash"] not in (
        first.original, second.original
    ), pending
    restart()
    assert first.android(dav) == pending
    assert not any(method == "PUT" and path == EDITS for method, path, _ in dav.calls[start:])
    # KPW3 has edited the other book while Android has an unsent change.
    second.kindle(pw3, 152)
    other = second.edit(dav)
    other_png = thumbnail(dav, other["value"])
    dav.stale_once(EDITS)
    attempt = len(dav.calls)
    phone(dav, "sync", id=first.url)
    assert ("PUT", EDITS, 412) in dav.calls[attempt:], dav.calls[attempt:]
    change = first.edit(dav)
    assert change["value"] == pending["hash"] and change["revision"] > 0
    assert second.edit(dav) == other and other["value"] != change["value"]
    uploaded = thumbnail(dav, change["value"])
    assert uploaded[25] == other_png[25] == 2  # Both sides chose RGB images.
    first.verify_android(dav, change["value"], change["revision"])
    second.verify_android(dav, other["value"], other["revision"])
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        first.check(guest, pw2, uploaded)
        second.check(guest, pw2, png(152) if guest is pw3 else other_png)
    print("PASS durable Android selection and KPW3 edit merged after HTTP 412, all Kindle thumbnail bytes match")

    first.kindle(kv, 245)
    reverse_edit = first.edit(dav)
    assert reverse_edit["revision"] > change["revision"] and reverse_edit["value"] != change["value"]
    thumbnail(dav, reverse_edit["value"])
    phone(dav, "sync", id=first.url)
    first.verify_android(dav, reverse_edit["value"], reverse_edit["revision"])
    second.verify_android(dav, other["value"], other["revision"])
    print("PASS KV replacement reached Android without changing the second edition")

    pending = first.android(dav, "reset")
    assert pending["pending"] and not pending["custom"], pending
    assert first.edit(dav) == reverse_edit
    phone(dav, "sync", id=first.url)
    reset = first.edit(dav)
    assert reset["value"] is None and reset["revision"] > reverse_edit["revision"]
    first.verify_android(dav, revision=reset["revision"])
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        first.check(guest, pw2)
        second.check(guest, pw2, png(152) if guest is pw3 else other_png)
    print("PASS Android reset restored the original cover, preserving the other book's custom cover")

    second.kindle(pw6)
    restored = second.edit(dav)
    assert restored["value"] is None and restored["revision"] > other["revision"]
    phone(dav, "sync", id=second.url)
    restart()
    for edition, value in ((first, reset), (second, restored)):
        edition.verify_android(dav, revision=value["revision"])
        snapshot = phone(dav, "snapshot", id=edition.url)
        assert snapshot["cloud"] and snapshot["name"] == BOOK, snapshot
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        first.check(guest, pw2)
        second.check(guest, pw2)
    assert dav.files[COVERS] == originals
    assert not any("/books/" in path.lower() for _, path, _ in dav.calls[start:])
    print("PASS PW6 reset restored both originals after Android restart, no original book transfers")


def android_original(dav, guests):
    # Reuse the same library. The third edition has the same title and a
    # different embedded PNG. Import is the only source of its first cover.
    pw2, _, kv, _ = guests
    before = json.loads(dav.files[COVERS])
    old_edits = json.loads(dav.files[EDITS])
    raw = sample(128)
    digest = sha256(raw).hexdigest()
    url = "local://" + digest
    start = len(dav.calls)
    phone(dav, "connect", auto=True)
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample.epub", data=raw)
    local = phone(dav, "file", id=url, format="epub")
    assert local["name"] == BOOK and not local["cloud"] and not local["temporary"], local
    assert raw in dav.files.values()
    index = json.loads(dav.files[COVERS])
    original = index[digest]
    assert original not in before.values() and index == {**before, digest: original}
    assert json.loads(dav.files[EDITS]) == old_edits
    image = thumbnail(dav, original)
    assert image[25] == 2
    edition = Edition(url, binding_id(dict(source="local-book", bookUrl=url)), original, "")
    edition.verify_android(dav)

    def check_original(guest):
        edition.check(guest, owner=None)
        path = f"{guest.root}/state/reader/cache/covers/{original[:32]}.png"
        assert guest.run(f"cat {path}") == image

    for guest in guests:
        assert not guest.sync().get("coversFailed")
        check_original(guest)
    print("PASS Android import published its embedded EPUB cover, identical preview bytes on all four Kindles")

    edition.kindle(kv, 45)
    changed = edition.edit(dav)
    assert changed["value"] != original
    custom = thumbnail(dav, changed["value"])
    phone(dav, "sync", id=url)
    edition.verify_android(dav, changed["value"], changed["revision"])
    assert not pw2.sync().get("coversFailed")
    edition.check(pw2, owner=None, custom=custom)
    edition.kindle(pw2)
    reset = edition.edit(dav)
    assert reset["revision"] > changed["revision"] and reset["value"] is None
    phone(dav, "sync", id=url)
    edition.verify_android(dav, revision=reset["revision"])
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        check_original(guest)
    assert json.loads(dav.files[COVERS]) == index
    assert json.loads(dav.files[EDITS]) == {**old_edits, edition.key: reset}
    assert not any(m == "GET" and "/books/" in path.lower() for m, path, _ in dav.calls[start:])
    print("PASS KV override and PW2 reset restored Android's original preview without any EPUB download")


def run(args):
    assert len(set(args.ports)) == 4
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(port, args.key, args.soft if i < 3 else args.hard, dav))
                  for i, port in enumerate(args.ports)]
        roundtrip(dav, guests)
        android_original(dav, guests)
        print("PASS", len(dav.calls), "loopback DAV requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=4, required=True, metavar=("PW2", "KPW3", "KV", "PW6"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--soft", type=Path, required=True)
    parser.add_argument("--hard", type=Path, required=True)
    run(parser.parse_args())
