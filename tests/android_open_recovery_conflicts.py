"""Resolve an uncached online position, then inspect a divergent chapter safely.

Use the disposable LegadoLab AVD and its loopback DAV. The lab bridge chooses
the revision, while opening and inspecting the chapter use the real reader.
"""
from dataclasses import replace as edition
from hashlib import sha256
from io import BytesIO
import json
import time

from PIL import Image

from android_downloads_isolation import assert_unpublished
from android_downloads_replay import cache, local
from android_groups_ui import PACKAGE, adb, cards, press, tap
from android_illustrated_ui import displayed, illustration
from android_open_recovery_dav import (
    BEFORE, MARKER, NOTES, OUT, TARGET, TEXT, encoded, prepare, publish, unchanged, visible_anchor,
)
from android_sources_faults import replace
from android_sources_replay import initialize, phone, reverse, server
from android_webdav_replay import ANNOTATIONS, LIBRARY
from source_replay import BOOK, CHAPTERS


def remote(dav, book, *, conflict):
    """Publish a second device's complete nonzero anchor, with or without a competing edit."""
    address, document = book.chapter(1)
    start = book.offset(1)
    assert start > 0
    context = book.texts[1].encode()[start:start+96].decode(errors="ignore")
    anchor = dict(chapter=address, document=document, offset=start, context=context)
    desired = {sha256(encoded(anchor)).hexdigest(): anchor}
    with dav.lock:
        library = json.loads(dav.files[LIBRARY])
        entry = library["books"][book.key]
        previous, = entry["positions"].values()
        if conflict:
            book.check_anchor(previous, 0)
            entry["positions"].update(desired)
        else:
            assert previous["document"] != document and context not in TEXT
            entry["positions"] = desired
        replace(dav, LIBRARY, encoded(library))
    return desired


def resolve(dav, book):
    choice = remote(dav, book, conflict=True)
    diverged = phone(dav, "sync", id=book.mobile)
    assert diverged["conflicts"] == 1, diverged
    book.check_phone(diverged, 0, NOTES)
    chosen = phone(dav, "resolve", id=book.mobile, index=1)
    assert chosen["conflicts"] == 0, chosen
    unchanged(dav, book, choice)
    assert not dav.visits, dav.visits
    assert_unpublished(book, 1)

    dav.site_down = False
    press(BOOK)
    visible_anchor("conflict-resolved")
    assert dav.visits == [TARGET], dav.visits
    assert local("cat", cache(book, 1))[64:] == TEXT.encode()
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    book.check_phone(phone(dav, "snapshot", id=book.mobile), 1, NOTES)
    synced = phone(dav, "sync", id=book.mobile)
    assert synced["conflicts"] == 0, synced
    book.check_phone(synced, 1, NOTES)
    unchanged(dav, book, choice)
    assert dav.visits == [TARGET], dav.visits
    print("PASS selected uncached chapter 2, fetched once on real open, restored the selected paragraph")


def inspect_changed(dav, book):
    # The peer's new edition has the same chapter URL but different prose.
    # Neither the fingerprint nor the text surrounding its anchor can match.
    revised = "修订版序言。\n" + TEXT.replace(MARKER, "船只在另一座港口抛锚。")
    peer = edition(book, texts=(book.texts[0], revised))
    dav.visits.clear()
    dav.site_down = True
    latest = remote(dav, peer, conflict=False)
    press(BOOK)
    displayed(CHAPTERS[1][0], "从章首读")
    (OUT / "changed-context.png").write_bytes(adb("exec-out", "screencap", "-p"))
    unchanged(dav, peer, latest)
    tap("从章首读")
    # The heading must be visible, not just a match in the long TextView.
    displayed("2 / 2", CHAPTERS[1][0], BEFORE[0].split("🌊")[-1])
    raw = adb("exec-out", "screencap", "-p")
    (OUT / "changed-chapter-start.png").write_bytes(raw)
    with Image.open(BytesIO(raw)) as frame:
        assert illustration(frame) is None, "still displaying the old mid-chapter position"
    # Looking at the first paragraph without scrolling is not a new edit.
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    unchanged(dav, peer, latest)
    synced = phone(dav, "sync", id=book.mobile)
    assert synced["conflicts"] == 0, synced
    unchanged(dav, peer, latest)
    assert local("cat", cache(book, 1))[64:] == TEXT.encode()
    assert not dav.visits and not dav.leaks, (dav.visits, dav.leaks)
    print("PASS inspected chapter start without overwriting the unlocatable remote position or creating a conflict")


def pause_and_resume(dav, book):
    """A remote edit arriving while the phone is paused is not an observed revision."""
    publish(dav, book)
    press(BOOK)
    visible_anchor("before-pause")
    url, document = book.chapter(0)
    peer = dict(chapter=url, document=document, offset=0, context="")
    key = sha256(encoded(peer)).hexdigest()
    with dav.lock:
        library = json.loads(dav.files[LIBRARY])
        library["books"][book.key]["positions"] = {key: peer}
        replace(dav, LIBRARY, encoded(library))
        start = len(dav.calls)
    # Temporarily cover the app. Don't touch any system setting.
    adb("shell", "am", "start", "-W", "-a", "android.settings.SETTINGS")
    try:
        deadline = time.monotonic() + 12
        while ("GET", ANNOTATIONS, 200) not in dav.calls[start:] and time.monotonic() < deadline:
            time.sleep(.1)
        assert ("GET", LIBRARY, 200) in dav.calls[start:], dav.calls[start:]
        assert ("GET", ANNOTATIONS, 200) in dav.calls[start:], dav.calls[start:]
    finally:
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
    visible_anchor("after-pause")
    with Image.open(OUT / "after-pause.png") as shot:
        x, y = shot.width // 2, shot.height
    adb("shell", "input", "swipe", str(3*x//2), str(y//2), str(x//2), str(y//2), "250")
    displayed("黎明前第10盏灯熄灭了。")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    synced = phone(dav, "sync", id=book.mobile)
    assert synced["conflicts"] == 1, synced
    positions = json.loads(dav.files[LIBRARY])["books"][book.key]["positions"]
    assert positions.pop(key, None) == peer, positions
    local_edit, = positions.values()
    assert local_edit["chapter"] == book.url(1) and local_edit["offset"] > book.offset(1), local_edit
    assert not dav.visits and not dav.leaks, (dav.visits, dav.leaks)
    print("PASS foreground reading kept its page and a new local edit did not replace the unseen peer position")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            book = prepare(dav)
            resolve(dav, book)
            inspect_changed(dav, book)
            pause_and_resume(dav, book)
    except Exception:
        (OUT / "conflict-failure.png").write_bytes(adb("exec-out", "screencap", "-p"))
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
