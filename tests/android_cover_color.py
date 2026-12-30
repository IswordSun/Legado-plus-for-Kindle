"""Check migration of cached grayscale shelf covers on the isolated Android lab."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import time

from PIL import Image

from android_covers_replay import COVERS, Edition, sample, thumbnail
from android_webdav_guest import V1
from android_groups_replay import PACKAGE, adb, initialize, phone, reverse, server
from android_groups_ui import cards, launch
from source_replay import BOOK
from webdav_edits_replay import Local, ref, sync
from webdav_replay import binding_id

OUT = Path(".build/lifecycle-evidence/webdav-v2/cover-rgb")


def shelf(expect_color, name):
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    cards(BOOK)
    time.sleep(.8)
    screen = adb("exec-out", "screencap", "-p")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (name + ".png")).write_bytes(screen)
    image = Image.open(BytesIO(screen)).convert("RGB")
    count = sum(n for n, (r, g, b) in image.getcolors(image.width * image.height)
                if abs(r - 220) < 8 and g < 8 and abs(b - 100) < 8)
    assert (count > 1000) == expect_color, count
    print(name, count, "cover-color pixels")


def seed(owner, dav):
    raw = sample(220)
    key = sha256(raw).hexdigest()
    (owner.books / "fixture.epub").write_bytes(raw)
    assert owner.require("import_local_books", inbox=str(owner.inbox))["added"] == 1
    assert sync(owner)["covers"]["published"] == 1
    assert owner.require("publish_webdav_books", config=str(owner.config))["uploaded"] == 1
    old_index = V1 + "shelf_covers_v1.json"
    backup = dav.files[old_index]
    old = json.loads(backup)[key]
    row, = owner.require("shelf")
    phone(dav, "connect", auto=False)
    assert dav.files[old_index] == backup and json.loads(dav.files[COVERS])[key] == old
    assert thumbnail(dav, old)[25] == 0
    return Edition("local://" + key, binding_id(row), old, row["coverFile"])


def photo(owner, dav, book):
    # Incompressible RGB would otherwise be nearly three times the wire limit.
    data = BytesIO()
    Image.frombytes("RGB", (360, 540), Random(42).randbytes(360*540*3)).save(data, "PNG")
    owner.write(owner.inbox / "covers/photo.png", data.getvalue())
    row, = owner.require("shelf")
    owner.require("set_shelf_cover", inbox=str(owner.inbox), edit=dict(action="choose", name="photo.png"), **ref(row))
    assert not sync(owner).get("coversFailed")
    first = book.edit(dav)["value"]
    phone(dav, "sync", id=book.url)
    assert book.android(dav)["hash"] == first
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample-cover", data=data.getvalue())
    second = phone(
        dav, "cover", id=book.url, action="choose")["cover"]["hash"]
    phone(dav, "sync", id=book.url)
    for digest in (first, second):
        raw = thumbnail(dav, digest)
        image = Image.open(BytesIO(raw))
        assert image.size == (216, 324) and image.mode == "RGB", (image.size, image.mode)
        assert max(image.getpixel((3, 2))) != min(image.getpixel((3, 2)))
        print("PASS high-entropy RGB", image.size, len(raw), "bytes")


def run(worker, legacy):
    initialize()
    with TemporaryDirectory() as td, server() as dav, reverse(dav.server_port):
        owner = Local(Path(td) / "kindle", legacy, dav)
        book = seed(owner, dav)
        start = len(dav.calls)
        phone(dav, "sync", id=book.url)
        book.verify_android(dav)
        shelf(False, "android-gray")

        owner.worker[0] = str(worker)
        dav.stale_once(COVERS)
        result = sync(owner)
        assert result["covers"]["published"] == 1, result
        assert ("PUT", COVERS, 412) in dav.calls[start:]
        new = json.loads(dav.files[COVERS])[book.url.removeprefix("local://")]
        assert book.original != new
        assert Image.open(BytesIO(thumbnail(dav, new))).getpixel((40, 40)) == (220, 0, 100)
        phone(dav, "sync", id=book.url)
        assert book.android(dav)["hash"] == new
        shelf(True, "android-color")
        assert sync(owner)["covers"]["published"] == 0
        assert not any(m == "GET" and "/books/" in path.lower() for m, path, _ in dav.calls[start:])
        print("PASS Kindle migration, stale ETag retry, cached Android refresh without book GET")

        pending = book.android(dav, "choose", 55)
        phone(dav, "sync", id=book.url)
        change = book.edit(dav)
        assert change["value"] == pending["hash"]
        uploaded = thumbnail(dav, change["value"])
        assert Image.open(BytesIO(uploaded)).convert("RGB").getpixel((40, 40)) == (55, 0, 100)
        assert not sync(owner).get("coversFailed")
        assert (owner.state / "covers" / (book.key + ".img")).read_bytes() == uploaded
        print("PASS Android custom RGB cover received by Kindle")
        photo(owner, dav, book)

    initialize()
    with TemporaryDirectory() as td, server() as dav, reverse(dav.server_port):
        book = seed(Local(Path(td) / "kindle", legacy, dav), dav)
        phone(dav, "sync", id=book.url)
        book.verify_android(dav)
        phone(dav, "open", id=book.url)
        assert not phone(dav, "keep", id=book.url)["temporary"]
        shelf(True, "android-downloaded")
        phone(dav, "sync", id=book.url)
        new = json.loads(dav.files[COVERS])[book.url.removeprefix("local://")]
        assert Image.open(BytesIO(thumbnail(dav, new))).convert("RGB").getpixel((40, 40)) == (220, 0, 100)
        print("PASS downloaded Android book repairs old gray preview with embedded original")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", required=True, type=Path)
    parser.add_argument("--legacy", required=True, type=Path)
    args = parser.parse_args()
    run(args.worker.resolve(strict=True), args.legacy.resolve(strict=True))
