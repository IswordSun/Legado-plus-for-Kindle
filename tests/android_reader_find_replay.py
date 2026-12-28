"""Find a cached passage in the Android reader and sync its precise position to four Kindles."""
from hashlib import sha256
import re

from android_downloads_replay import local
from android_groups_ui import press, tap
from android_online_replay import HTML, PHONE_NOTE, QUOTES, Edition, Sites, phone, source, sources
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


def roundtrip(dav, guests):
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
    tap("全书查找")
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
        tap("全书查找")
        enter("输入要查找的内容", QUERY)
        tap("查找")
        rows = wait_for("updated excerpt", lambda ui: "找到 1 处" in text(ui) and QUOTES[1] in text(ui))
        choose(rows, QUOTES[1])
        wait_for("result in cached chapter", lambda ui: "返回原处" in text(ui) and QUOTES[1] in text(ui))

    jump()
    tap("返回原处")
    wait_for("restored original", lambda ui: QUOTES[0] in text(ui) and "返回原处" not in text(ui))
    tap("返回")
    returned = phone(dav, "sync", id=book.mobile)
    book.check_phone(returned, 0, {0: PHONE_NOTE})
    book.check_cloud(dav, 0)
    assert not dav.visits, dav.visits
    print("PASS return restored the original nonzero UTF-8 anchor locally and on WebDAV")
    press(BOOK)
    wait_for("reopen at original", lambda ui: QUOTES[0] in text(ui))
    jump()
    snap("offline-selected")
    tap("结束查找")
    tap("返回")
    after = phone(dav, "sync", id=book.mobile)
    book.check_phone(after, 1, {0: PHONE_NOTE})
    book.check_cloud(dav, 1)
    assert not dav.visits, dav.visits
    print("PASS actual UI jumped to the exact UTF-8 offset offline, preserving existing bookmark and note")
    dav.site_down = False
    for guest in guests:
        guest.sync()
        book.read_guest(guest)
        book.check_guest(guest, 1, {0: PHONE_NOTE})
    assert not dav.leaks
    print("PASS PW2, KPW3, KV, PW6 all received Android's selected passage and intact annotations")


if __name__ == "__main__":
    main(__doc__, roundtrip)
