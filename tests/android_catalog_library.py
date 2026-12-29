"""Local download history on an isolated LegadoLab AVD with the sample site disconnected."""
from android_companion_replay import reader_reverse
from android_catalog_queue import pick
from android_discover_books import OUT, NAMES, Site, configure, download, snap
from android_groups_replay import ENTRY, PACKAGE, initialize
from android_groups_ui import adb, cards, control, press, tap
from android_page_turn_ui import touch
from android_reader_find_ui import wait_for, text
from android_sources_ui import enter
from android_webdav_guest import server


class Copies(Site):
    def do_GET(self):
        if self.path == "/slow.epub":
            self.path = "/files/book?id=1"
        super().do_GET()


def back():
    adb("shell", "input", "keyevent", "BACK")


def launch():
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    control("开源阅读plus")


def expect(*titles):
    label = "本机可读 %d 本 · 最近下载在前" % len(titles) if titles else "本机暂无可阅读的下载记录"
    tree = wait_for(label, lambda t: label in text(t))
    actual = [n.get("text") for n, _ in tree if n.get("text") in (NAMES["epub"], "Volume2")]
    assert actual == list(titles), actual


def run(site):
    book = NAMES["epub"]
    site.RequestHandlerClass = Copies
    site.requests = []
    with reader_reverse(site.server_port):
        configure(site, "Z-Library", "输入书名或作者", "boat")
        pick("Book")
        pick("Slow")
        tap("全部下载")
        cards(book)
        assert site.requests.count("/files/book?id=1") == 2
        configure(site, "Kmoe 漫画", "输入漫画名", "sea")
        tap("Series")
        download("Volume two")
        cards(book, "Volume2")
    print("PASS downloaded two links to one book and one comic, disconnected site")
    before = len(site.requests)
    launch()
    tap("发现")
    tap("站点下载记录")
    expect("Volume2", book)
    snap("local-downloads")
    tap("Z-Library")
    expect(book)
    tap(book)
    wait_for("prose", lambda t: "岸边的水面" in text(t))
    back()
    expect(book)
    tap("Kmoe")
    expect("Volume2")
    tap("Volume2")
    control("1 / 3")
    touch(760, 800)
    control("2 / 3")
    back()
    expect("Volume2")
    tap("Volume2")
    control("2 / 3")
    back()
    expect("Volume2")
    tap("全部")
    expect("Volume2", book)
    enter("搜索书名或作者", "volume")
    expect("Volume2")
    print("PASS offline restart, newest first, original dedup, filters, EPUB, CBZ resume and title search")
    tap("返回")
    tap("书架")
    press("Volume2", hold=True)
    tap("移出书架")
    tap("移出书架")
    cards(book, absent=("Volume2",))
    tap("发现")
    tap("站点下载记录")
    expect(book)
    assert len(site.requests) == before
    print("PASS removed originals disappear from offline history")
    tap("返回")
    with reader_reverse(site.server_port):
        tap("Z-Library")
        control("输入书名或作者")
        tap("站点设置")
        tap("清除地址和登录状态")
        control("https://")
        tap("返回")
        tap("站点下载记录")
        expect()
        tap("返回")
        tap("书架")
        cards(book)
    print("PASS site reset clears receipts, preserves the shelf book")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site:
        try:
            run(site)
        except Exception:
            snap("library-debug")
            raise
