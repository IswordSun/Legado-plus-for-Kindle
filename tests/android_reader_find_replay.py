"""Find a cached passage in the Android reader and sync its precise position to four Kindles."""
from hashlib import sha256
import re
import sys

from android_downloads_replay import local
from android_groups_ui import PACKAGE, adb, cards, launch, press, tap
from android_online_replay import HTML, KV_NOTE, PHONE_NOTE, QUOTES, Edition, Sites, phone, source, sources
from android_reader_find_ui import OUT, QUERY, choose, snap, text, wait_for
from android_sources_ui import enter
from android_switch_replay import main
from source_replay import BOOK, make_sources

TEXTS = HTML[0], HTML[1].replace("船只", QUERY + " 船只")


class Harbour(Sites):
    routes = dict(Sites.routes)
    routes["/html/chapter-2"] = "<article>" + TEXTS[1].replace("\n", "<br>") + "</article>"


class CacheBook(Edition):
    def offset(self, index):
        return self.texts[1].encode().index(QUERY.encode()) if index == 1 else super().offset(index)


def open_find():
    adb("shell","input","tap","420","820")
    tap("全书查找")


def exit_reader():
    adb("shell","input","keyevent","KEYCODE_BACK")
    cards(BOOK)


def android_roundtrip(dav, guests=()):
    OUT.mkdir(parents=True, exist_ok=True)
    dav.RequestHandlerClass = Harbour
    base = f"http://127.0.0.1:{dav.server_port}"
    rule, _ = make_sources(base)
    rule["bookUrlPattern"] = re.escape(base + "/html/book")
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[rule])
    url = rule["bookSourceUrl"]
    book = CacheBook(url, sources(dav)[url]["kindleSourceFile"], TEXTS)
    phone(dav, "online", action="link", text=url + "/book", confirm=True)
    phone(dav, "sync", id=book.mobile)
    book.read_phone(dav, 1)
    dav.site_down = dav.offline = True
    dav.visits.clear()
    calls = len(dav.calls)
    result = phone(dav, "find", id=book.mobile, query=QUERY.lower())["result"]
    assert (result["scanned"], result["missing"], result["skipped"], result["total"]) == (2, 1, 0, 1), result
    hit, = result["hits"]
    assert hit["chapter"] == 1 and hit["byte"] == book.offset(1), hit
    assert hit["excerpt"].startswith(QUERY), hit
    assert hit["start"] == len(TEXTS[1].split(QUERY)[0].encode("utf-16-le")) // 2, hit
    assert phone(dav, "find", id=book.mobile, query=QUOTES[0])["result"]["total"] == 0
    assert not dav.visits and len(dav.calls) == calls, (dav.visits, dav.calls[calls:])
    print("PASS partial online book scanned offline without fetching missing chapters")

    dav.site_down = dav.offline = False
    book.read_phone(dav, 0)
    before = phone(dav, "edit", id=book.mobile, index=0, quote=QUOTES[0], note=PHONE_NOTE)
    book.check_phone(before, 0, {0: PHONE_NOTE})
    dav.site_down = True
    dav.visits.clear()
    press(BOOK)
    wait_for("cached first chapter", lambda ui: QUOTES[0] in text(ui))
    open_find()
    enter("输入要查找的内容", QUERY)
    tap("查找")
    results = wait_for("second chapter excerpt", lambda ui: "找到 1 处" in text(ui) and QUOTES[1] in text(ui))
    snap("offline-query")
    # Replace just the synthetic chapter after the scan. A valid cache checksum
    # must not be enough to let the stale text anchor through.
    folder = "app_books/" + sha256(book.mobile.encode()).hexdigest() + ".online/"
    path = folder + sha256(book.url(1).encode()).hexdigest() + ".txt"
    original = local("cat", path)
    replacement = "正文有新的修订，旧的标记失效。".encode()
    assert original.endswith(TEXTS[1].encode())
    try:
        local("tee", path, data=sha256(replacement).hexdigest().encode() + replacement)
        choose(results, QUOTES[1])
        wait_for("invalidated search", lambda ui: "输入关键词" in text(ui) and QUERY in text(ui))
        tap("关闭")
        wait_for("first chapter intact", lambda ui: QUOTES[0] in text(ui) and "返回原处" not in text(ui))
        snap("stale-safe")
    finally:
        local("tee", path, data=original)
    print("PASS changed cached text invalidates stale hits without jumping or downloading")
    def jump():
        open_find()
        enter("输入要查找的内容", QUERY)
        tap("查找")
        rows = wait_for("updated excerpt", lambda ui: "找到 1 处" in text(ui) and QUOTES[1] in text(ui))
        choose(rows, QUOTES[1])
        wait_for("result in cached chapter", lambda ui: "返回原处" in text(ui) and QUOTES[1] in text(ui))

    jump()
    # Until the reader chooses a destination, neither pausing nor the next
    # sync should publish a temporary match to another device.
    adb("shell", "input", "keyevent", "KEYCODE_HOME")
    # The lab command bridge is in Entry, not BookActivity. A launcher intent
    # otherwise just foregrounds the previous task, skipping the test request.
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    paused = phone(dav, "sync", id=book.mobile)
    book.check_phone(paused, 0, {0: PHONE_NOTE})
    book.check_cloud(dav, 0)
    assert not dav.visits, dav.visits
    print("PASS sync after backgrounding a preview preserved the original anchor")
    for guest in guests:
        guest.sync()
        book.check_guest(guest, 0, {0: PHONE_NOTE})
    if guests:
        print("PASS all four Kindles retained the original paragraph and marks during preview")
    press(BOOK)
    wait_for("original after preview", lambda ui: QUOTES[0] in text(ui))
    jump()
    tap("返回原处")
    wait_for("restored original", lambda ui: QUOTES[0] in text(ui) and "返回原处" not in text(ui))
    exit_reader()
    returned = phone(dav, "sync", id=book.mobile)
    book.check_phone(returned, 0, {0: PHONE_NOTE})
    book.check_cloud(dav, 0)
    assert not dav.visits, dav.visits
    for guest in guests:
        guest.sync()
        book.check_guest(guest, 0, {0: PHONE_NOTE})
    print("PASS return restored the original nonzero UTF-8 anchor locally and on WebDAV")
    press(BOOK)
    wait_for("reopen at original", lambda ui: QUOTES[0] in text(ui))
    jump()
    tap("查找结果")
    tap("本章查找")
    rows = wait_for("only the open cached chapter", lambda ui:
                    "第 2 章 · 找到 1 处" in text(ui) and QUOTES[1] in text(ui))
    assert "未缓存" not in text(rows) and not dav.visits
    snap("offline-chapter")
    choose(rows, QUOTES[1])
    wait_for("local preview", lambda ui: "返回原处" in text(ui) and QUOTES[1] in text(ui))
    snap("offline-selected")
    tap("结束查找")
    wait_for("confirmed destination", lambda ui: QUOTES[1] in text(ui) and "返回原处" not in text(ui))
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    after = phone(dav, "sync", id=book.mobile)
    book.check_phone(after, 1, {0: PHONE_NOTE})
    book.check_cloud(dav, 1)
    assert not dav.visits, dav.visits
    print("PASS actual UI jumped to the exact UTF-8 offset offline, preserving existing bookmark and note")
    assert not dav.leaks
    return book


def roundtrip(dav, guests):
    book = android_roundtrip(dav, guests)
    dav.site_down = False
    for guest in guests:
        guest.sync()
        book.read_guest(guest)
        book.check_guest(guest, 1, {0: PHONE_NOTE})
    assert not dav.leaks
    print("PASS PW2, KPW3, KV, PW6 all received Android's selected passage and intact annotations")

    # Move within the same chapter from the match to the next Chinese word.
    # A chapter-only comparison cannot tell these two UTF-8 anchors apart.
    other = Edition(book.origin, book.source, book.texts)
    assert other.offset(1) != book.offset(1)
    notes = {0: PHONE_NOTE, 1: KV_NOTE}
    kv = guests[2]
    dav.site_down = True
    dav.visits.clear()
    other.edit_guest(kv, 1, KV_NOTE)
    kv.sync()
    other.check_cloud(dav, 1)
    phone(dav, "sync", id=book.mobile)
    press(BOOK)
    wait_for("KV destination from cache", lambda ui: QUOTES[1] in text(ui) and "返回原处" not in text(ui))
    exit_reader()
    other.check_phone(phone(dav, "sync", id=book.mobile), 1, notes)
    for guest in guests:
        guest.sync()
        other.check_guest(guest, 1, notes)
    other.check_cloud(dav, 1)
    assert not dav.visits and not dav.leaks, dav.visits
    print("PASS KV → Android and four Kindles at byte", other.offset(1),
          "after search at byte", book.offset(1), "with both annotations and no source requests")


if __name__ == "__main__":
    if sys.argv[1:] == ["--android-only"]:
        from android_switch_replay import configure, initialize, reverse, server
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            configure(dav, ambiguous=True)
            android_roundtrip(dav)
    else:
        main(__doc__, roundtrip)
