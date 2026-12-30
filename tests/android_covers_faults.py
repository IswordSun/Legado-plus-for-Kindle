"""Cover recovery and account isolation on the disposable, loopback-only Android AVD."""
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import json
from threading import Event
import time

from PIL import Image, ImageOps

from android_covers_replay import EDITS, COVERS, THUMBNAILS, Edition, thumbnail
from android_groups_replay import ALT, ALT_URL, initialize, reverse
from android_groups_ui import BOOK, ENTRY, OTHER, OTHER_URL, PACKAGE, adb, phone
from android_sources_faults import Faults, replace, restart
from android_webdav_guest import LIBRARY, server
from webdav_replay import binding_id


def connect(dav, library=True):
    return phone(dav, "connect", auto=False, library=library, stats=not library,
                 annotations=False, groups=False)


def cover_calls(dav):
    return [(m, p, s) for m, p, s in dav.calls
            if p in (EDITS, COVERS) or (p.startswith(THUMBNAILS) and p.endswith(".png"))]


def blob(state):
    return THUMBNAILS + state["hash"] + ".png"


class Slow(Faults):
    # Hold one acknowledgement after the server has already stored the edit.
    def reply(self, status, body=b"", **headers):
        if self.command == "PUT" and self.path == EDITS and status in (201, 204):
            self.server.arrived.set()
            assert self.server.release.wait(12)
        super().reply(status, body, **headers)


def run(a, b):
    first = Edition(OTHER_URL, BOOK, "", "")
    second = Edition(ALT_URL, binding_id(dict(source="local-book", bookUrl=ALT_URL)), "", "")
    phone(a, "import", id=first.url, raw=OTHER, local=True)
    offline = first.android(a, "choose", 12)
    assert offline["pending"] and offline["revision"] == 1 and not a.calls
    restart()
    assert first.android(a) == offline
    b.offline = True
    phone(b, "connect", auto=False, expect=False)
    b.offline = False
    assert not b.files
    connect(a, False)
    assert first.android(a) == offline and not cover_calls(a)
    phone(a, "sync")
    assert not cover_calls(a)
    print("PASS offline choice survives restart and is private while library sync is off")

    a.RequestHandlerClass = Faults
    a.busy, a.race, a.drop = False, None, blob(offline)
    connect(a)
    assert a.drop is None and ("GET", blob(offline), 200) in a.calls
    first.verify_android(a, offline["hash"], 1)
    thumbnail(a, offline["hash"])
    connect(b)
    first.verify_android(b)
    assert EDITS not in b.files and not any((p.startswith(THUMBNAILS) and p.endswith(".png")) for _, p, _ in b.calls)
    connect(a)
    first.verify_android(a, offline["hash"], 1)
    print("PASS lost image PUT acknowledged by read-back, two servers stay isolated")

    phone(a, "import", id=second.url, raw=ALT)
    conflict = first.android(a, "choose", 52)
    other = second.android(a, "choose", 123)
    with a.lock:
        replace(a, blob(conflict), b'"AA=="')
    assert "封面待重试" in phone(a, "sync")["status"]
    assert first.android(a) == conflict and first.edit(a)["revision"] == 1
    second.verify_android(a, other["hash"], 1)
    with a.lock:
        del a.files[blob(conflict)], a.etags[blob(conflict)]
    a.drop = EDITS
    phone(a, "sync")
    assert a.drop is None and first.edit(a)["revision"] == 2
    first.verify_android(a, conflict["hash"], 2)
    print("PASS corrupted blob cannot be published, other book completes, lost edit PUT is idempotent")

    rows = json.loads(a.files[EDITS])
    rows[BOOK] = dict(revision=3, value="a" * 64)
    rows[second.key] = dict(revision=2, value=None)
    with a.lock:
        replace(a, EDITS, json.dumps(rows).encode())
    assert "封面待重试" in phone(a, "sync")["status"]
    first.verify_android(a, conflict["hash"], 2)
    second.verify_android(a, revision=2)
    local = first.android(a, "choose", 184)
    rows[BOOK] = dict(revision=3, value=other["hash"])
    with a.lock:
        replace(a, EDITS, json.dumps(rows).encode())
    phone(a, "sync")
    winner = max(local["hash"], other["hash"])
    assert first.edit(a) == dict(revision=3, value=winner)
    first.verify_android(a, winner, 3)
    reset = first.android(a, "reset")
    rows[BOOK] = dict(revision=4, value=offline["hash"])
    with a.lock:
        replace(a, EDITS, json.dumps(rows).encode())
    assert reset["revision"] == 4
    phone(a, "sync")
    first.verify_android(a, offline["hash"], 4)
    print("PASS invalid remote image preserves previous cover, same-revision byte order and image over reset")

    old = first.android(a, "choose", 99)
    a.RequestHandlerClass = Slow
    a.arrived, a.release = Event(), Event()
    request = dict(port=a.server_port, op="sync", token="first-selection", id=first.url)
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/dav-request", data=json.dumps(request).encode())
    adb("shell", "am", "start", "-W", "--activity-single-top", "-n", f"{PACKAGE}/{ENTRY}")
    try:
        assert a.arrived.wait(10)
        latest = first.android(a, "choose", 243)
        assert latest["revision"] > old["revision"]
    finally:
        a.release.set()
    until = time.monotonic() + 8
    while time.monotonic() < until:
        result = json.loads(adb("shell", "run-as", PACKAGE, "cat", "files/dav-result"))
        if result["token"] == request["token"]:
            assert result["ok"]
            break
        time.sleep(.15)
    else:
        raise AssertionError("missing first sync response")
    assert first.android(a) == latest and latest["pending"]
    phone(a, "sync")
    first.verify_android(a, latest["hash"], 6)
    assert first.edit(a)["value"] == latest["hash"]
    print("PASS delayed acknowledgement cannot clear a newer selection")

    rows = json.loads(a.files[EDITS])
    rows[BOOK] = dict(revision=4, value=offline["hash"])
    with a.lock:
        replace(a, EDITS, json.dumps(rows).encode())
    phone(a, "sync")
    assert first.edit(a) == dict(revision=6, value=latest["hash"])
    first.verify_android(a, latest["hash"], 6)
    start = len(a.calls)
    phone(a, "sync")
    assert not any(m == "PUT" or (p.startswith(THUMBNAILS) and p.endswith(".png"))
                   for m, p, s in a.calls[start:] if p in (COVERS, EDITS) or (p.startswith(THUMBNAILS) and p.endswith(".png")))
    print("PASS older server snapshot repaired, unchanged shelf does not transfer thumbnails")
    correct = a.files[EDITS]
    broken = json.dumps({BOOK: dict(revision=7, value=False)}).encode()
    with a.lock:
        replace(a, EDITS, broken)
    pending = first.android(a, "reset")
    assert "封面待重试" in phone(a, "sync")["status"]
    assert a.files[EDITS] == broken and first.android(a) == pending
    with a.lock:
        replace(a, EDITS, correct)
    phone(a, "sync")
    first.verify_android(a, revision=7)
    print("PASS malformed server ledger preserved, reset retried without a revision bump")

    chosen = first.android(a, "choose", 202)
    phone(a, "sync")
    with a.lock:
        del a.files[blob(chosen)], a.etags[blob(chosen)]
    repaired = first.android(a, "choose", 202)
    assert repaired["hash"] == chosen["hash"] and repaired["pending"]
    phone(a, "sync")
    thumbnail(a, chosen["hash"])
    first.verify_android(a, chosen["hash"], 9)
    print("PASS explicitly reselecting an unchanged picture repairs a missing remote object")


def batches(dav):
    # More absent objects than a full transfer batch. None should permanently
    # block later books, including after the app is restarted.
    doc = json.loads(dav.files[LIBRARY])
    previews = {}
    for i in range(1, 36):
        digest = f"{i:064x}"
        url = "local://" + digest
        binding = dict(source="local-book", bookUrl=url, tocUrl=url)
        doc["books"][binding_id(binding)] = dict(binding=binding, name=f"测试 {i}", author="")
        previews[digest] = f"{i + 256:064x}"
    with dav.lock:
        replace(dav, LIBRARY, json.dumps(doc).encode())
        replace(dav, COVERS, json.dumps(previews).encode())
    seen = set()
    for step in range(3):
        start = len(dav.calls)
        assert "封面待重试" in phone(dav, "sync")["status"]
        paths = {p for m, p, status in dav.calls[start:] if m == "GET" and (p.startswith(THUMBNAILS) and p.endswith(".png"))}
        assert 0 < len(paths) <= 16
        seen.update(paths)
        if step < 2:
            restart()
    assert seen == {THUMBNAILS + digest + ".png" for digest in previews.values()}, len(seen)
    print("PASS all 35 missing objects attempted across three bounded batches and two restarts")

    with dav.lock:
        for shade, key in enumerate(previews):
            raw = BytesIO()
            Image.new("L", (36, 54), shade).save(raw, "PNG")
            data = raw.getvalue()
            previews[key] = sha256(data).hexdigest()
            replace(dav, THUMBNAILS + previews[key] + ".png",
                    data)
        replace(dav, COVERS, json.dumps(previews).encode())
    for count in (16, 16, 3, 0):
        start = len(dav.calls)
        status = phone(dav, "sync")["status"]
        assert ("剩余封面" in status) == (count == 16) and "待重试" not in status, status
        assert sum(m == "GET" and (p.startswith(THUMBNAILS) and p.endswith(".png")) for m, p, s in dav.calls[start:]) == count
    print("PASS valid previews recovered in 16/16/3 batches with accurate completion status, then zero fetches")


def image_formats(dav):
    def submit(data):
        adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample-cover", data=data)
        choice = phone(dav, "cover", id=OTHER_URL, action="choose")["cover"]
        phone(dav, "sync")
        with Image.open(BytesIO(thumbnail(dav, choice["hash"]))) as im:
            assert im.mode == "RGB" and not im.getexif()
            return im.copy()

    sample = Image.new("L", (64, 32))
    for n, shade in enumerate((12, 81, 150, 229)):
        x, y = n % 2 * 32, n // 2 * 16
        sample.paste(shade, (x, y, x+32, y+16))
    for orientation in range(1, 9):
        exif = Image.Exif()
        exif[274] = orientation
        output = BytesIO()
        sample.save(output, format="JPEG", quality=98, exif=exif)
        data = output.getvalue()
        with Image.open(BytesIO(data)) as original:
            expected = ImageOps.exif_transpose(original).convert("RGB")
        actual = submit(data)
        assert actual.size == expected.size, (orientation, actual.size, expected.size)
        assert max(abs(x-y) for x, y in zip(actual.tobytes(), expected.tobytes())) <= 3, orientation
    rgba = Image.new("RGBA", (80, 24), (0, 0, 0, 0))
    rgba.paste((0, 0, 0, 128), (40, 0, 80, 24))
    output = BytesIO()
    rgba.save(output, format="WEBP", lossless=True)
    actual = submit(output.getvalue())
    assert actual.getpixel((20, 12)) == (255, 255, 255)
    assert all(abs(channel-127) <= 1 for channel in actual.getpixel((60, 12)))
    print("PASS native Android JPEG EXIF transforms 1-8 and transparent WebP on white without metadata")


if __name__ == "__main__":
    initialize()
    with ExitStack() as stack:
        servers = [stack.enter_context(server(nutstore=True)) for _ in range(2)]
        for dav in servers:
            stack.enter_context(reverse(dav.server_port))
        run(*servers)
        batches(servers[0])
        image_formats(servers[0])
