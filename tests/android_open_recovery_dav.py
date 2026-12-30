"""Open an uncached WebDAV position through the real LegadoLab shelf.

Use a disposable Android AVD and one loopback server for a synthetic book
and DAV. Only setup and post-exit synchronization use the lab bridge.
"""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

from PIL import Image

from android_webdav_guest import LIBRARY
from android_downloads_isolation import assert_unpublished
from android_downloads_replay import cache, local
from android_groups_ui import PACKAGE, adb, cards, launch, press, tap
from android_illustrated_replay import add, check_dav
from android_illustrated_ui import displayed, illustration, sunset
from android_online_replay import HTML, PHONE_NOTE, QUOTES, Sites
from android_sources_faults import replace
from android_sources_replay import initialize, phone, reverse, server
from android_webdav_replay import PROGRESS, OTHER, OTHER_URL
from source_replay import BOOK, CHAPTERS, make_sources

OUT = Path(".build/lifecycle-evidence/android-open-recovery-dav")
TARGET = "/html/chapter-2"
MARKER = "船只终于抵达了灯塔。"
# Put the target early on page 3 at 840x1640 so its entire 16:9 landmark
# fits on the same page. With 55 lines the target was the last visible line.
BEFORE = [f"海风🌊越过第{i}座桥。" for i in range(1, 46)]
AFTER = [f"黎明前第{i}盏灯熄灭了。" for i in range(1, 56)]
TEXT = "\n".join([*BEFORE, MARKER, *AFTER])
NOTES = {0: PHONE_NOTE}


class RecoverySite(Sites):
    # A unique inline landmark one paragraph below the remote byte offset.
    # It needs no network request and is off-screen at the start of the chapter.
    routes = dict(Sites.routes)
    routes[TARGET] = (
        "<article>" + "".join(f"<p>{line}</p>" for line in [*BEFORE, MARKER])
        + f'<img src="data:image/png;base64,{b64encode(sunset()).decode()}">'
        + "".join(f"<p>{line}</p>" for line in AFTER) + "</article>"
    )

    def do_GET(self):
        if urlsplit(self.path).path == TARGET and self.server.site_down:
            # Record arrivals before the delay so a duplicate still in flight
            # cannot be mistaken for a new request after the user taps retry.
            self.server.visits.append(TARGET)
            if self.headers.get("Authorization") or self.headers.get("Cookie"):
                self.server.leaks.append(TARGET)
            # Cross the old 1200 ms shortcut that could silently open chapter 1.
            time.sleep(1.8)
            return self.send_error(503, "offline")
        super().do_GET()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def publish(dav, book):
    """A second reader moves to chapter 2 after the phone has loaded its shelf."""
    chapter, document = book.chapter(1)
    at = book.offset(1)
    assert at > 0 and TEXT.encode()[at:].decode().startswith(MARKER)
    anchor = dict(chapter=chapter, document=document, offset=at,
                  context=TEXT.encode()[at:at+96].decode(errors="ignore"))
    positions = {sha256(encoded(anchor)).hexdigest(): anchor}
    with dav.lock:
        library = json.loads(dav.files[PROGRESS])
        library["books"][book.key] = positions
        replace(dav, PROGRESS, encoded(library))
    return positions


def unchanged(dav, book, positions):
    with dav.lock:
        check_dav(dav, book, 1, NOTES)
        saved = json.loads(dav.files[PROGRESS])["books"][book.key]
        assert saved == positions, ("cloud position changed", saved, positions)


def prepare(dav):
    dav.visits, dav.leaks, dav.site_down = [], [], False
    dav.RequestHandlerClass = RecoverySite
    rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[0]
    rule["ruleContent"]["content"] = "@css:article@html"
    book = add(dav, rule, (HTML[0], TEXT))
    book.read_phone(dav, 0)
    edited = phone(dav, "edit", id=book.mobile, index=0, quote=QUOTES[0], note=PHONE_NOTE)
    book.check_phone(edited, 0, NOTES)
    check_dav(dav, book, 0, NOTES)
    phone(dav, "connect", auto=True, sources=True)
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    cards(BOOK)
    book.check_phone(phone(dav, "sync", id=book.mobile), 0, NOTES)
    assert TARGET not in dav.visits, dav.visits
    assert_unpublished(book, 1)
    dav.visits.clear()
    dav.site_down = True
    return book


def failed_open(dav, book, positions):
    start = len(dav.calls)
    press(BOOK)
    screen = displayed(CHAPTERS[1][0], "重试", "查看已存章节", "返回书架")
    assert HTML[0].splitlines()[0] not in screen and "1 / 2" not in screen, screen
    assert ("GET", PROGRESS, 200) in dav.calls[start:], dav.calls[start:]
    assert dav.visits == [TARGET], dav.visits
    assert_unpublished(book, 1)
    unchanged(dav, book, positions)


def visible_anchor(name):
    # Paged reading restores the page containing the anchor, not the old
    # scroll view's top edge. Require the text and complete adjacent image.
    displayed("2 / 2", MARKER)
    until = time.monotonic() + 10
    while time.monotonic() < until:
        raw = adb("exec-out", "screencap", "-p")
        with Image.open(BytesIO(raw)) as frame:
            box = illustration(frame)
            if box and 0 < box[1] and box[1]+box[3] < frame.height:
                (OUT / f"{name}.png").write_bytes(raw)
                return
        time.sleep(.25)
    raise AssertionError((name, "remote paragraph not visible", box))


def damaged_catalog(dav, book):
    """One unreadable local table must not prevent a metadata-only sync."""
    adb("shell", "am", "force-stop", PACKAGE)
    folder = cache(book, 0).rsplit("/", 1)[0]
    filename, = [name for name in local("ls", "-1", folder).decode().splitlines() if name.endswith(".toc")]
    path = f"{folder}/{filename}"
    original = local("cat", path)
    url, document = book.chapter(0)
    offset = book.offset(0)
    context = book.texts[0].encode()[offset:offset+96].decode(errors="ignore")
    anchor = dict(chapter=url, document=document, offset=offset, context=context)
    expected = {sha256(encoded(anchor)).hexdigest(): anchor}
    with dav.lock:
        library = json.loads(dav.files[PROGRESS])
        library["books"][book.key] = expected
        replace(dav, PROGRESS, encoded(library))
    try:
        local("tee", path, data=b"damaged")
        # A different title should still transfer while this one cannot be indexed.
        summary = phone(dav, "import", id=OTHER_URL, raw=OTHER)
        assert "1 本无法定位" in summary["status"], summary["status"]
        assert not dav.visits, dav.visits
        books = json.loads(dav.files[LIBRARY])["books"]
        assert json.loads(dav.files[PROGRESS])["books"][book.key] == expected
        assert any(row["binding"]["bookUrl"] == OTHER_URL for row in books.values())
        press(BOOK)
        displayed("本机目录已损坏", "重试")
        dav.site_down = False
        tap("重试")
        displayed("1 / 2", CHAPTERS[0][0], HTML[0].splitlines()[0])
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        cards(BOOK)
        book.check_phone(phone(dav, "sync", id=book.mobile), 0, NOTES)
        assert local("cat", path) == original
        assert json.loads(dav.files[PROGRESS])["books"][book.key] == expected
        assert dav.visits == ["/html/toc"] and not dav.leaks, dav.visits
    finally:
        if local("cat", path) != original:
            local("tee", path, data=original)
    print("PASS damaged catalogue did not block sync, explicit repair restored the latest remote position")


def replay(dav):
    book = prepare(dav)
    positions = publish(dav, book)
    failed_open(dav, book, positions)
    (OUT / "unavailable.png").write_bytes(adb("exec-out", "screencap", "-p"))
    tap("返回书架")
    cards(BOOK)
    unchanged(dav, book, positions)
    # Flush pending writes. A fallback to chapter 1 must not become a new edit.
    phone(dav, "sync", id=book.mobile)
    unchanged(dav, book, positions)
    assert_unpublished(book, 1)
    assert dav.visits == [TARGET], dav.visits
    print("PASS slow 503 fetched only the target once and exit preserved the remote anchor and marks")

    dav.visits.clear()
    failed_open(dav, book, positions)
    dav.site_down = False
    tap("重试")
    visible_anchor("retried")
    assert dav.visits == [TARGET, TARGET], dav.visits
    assert local("cat", cache(book, 1))[64:] == TEXT.encode()
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    book.check_phone(phone(dav, "snapshot", id=book.mobile), 1, NOTES)
    book.check_phone(phone(dav, "sync", id=book.mobile), 1, NOTES)
    unchanged(dav, book, positions)
    assert dav.visits == [TARGET, TARGET], dav.visits
    print("PASS one retry restored the visible cloud paragraph and its exact UTF-8 position")

    dav.visits.clear()
    dav.site_down = True
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(BOOK)
    visible_anchor("cached")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    cards(BOOK)
    book.check_phone(phone(dav, "sync", id=book.mobile), 1, NOTES)
    unchanged(dav, book, positions)
    assert not dav.visits and not dav.leaks, (dav.visits, dav.leaks)
    print("PASS cold restart with source offline used the cached paragraph without an extra source request")
    damaged_catalog(dav, book)


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            replay(dav)
    except Exception:
        (OUT / "failure.png").write_bytes(adb("exec-out", "screencap", "-p"))
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
