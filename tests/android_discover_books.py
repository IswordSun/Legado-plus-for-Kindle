"""Discovery is self-contained. Run only on the isolated lab, using synthetic books."""
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Event
import time
from android_groups_replay import initialize
from android_groups_ui import adb, cards, control, press, tap
from android_companion_replay import reader_reverse
from android_sources_ui import enter
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server
from android_formats_guest import make_book, NAMES
from android_folio_replay import comic

OUT = Path(".build/lifecycle-evidence/android-discovery")


def snap(name):
    time.sleep(.35)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (name+".png")).write_bytes(adb("exec-out", "screencap", "-p"))


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)
        if self.path == "/s/boat":
            html = '<a href="/bad.epub">Expired</a><a href="/slow.epub">Slow</a><a href="/book.epub">Book</a>'
        elif self.path == "/list.php?s=sea":
            html = '<a href="/volume">Series</a>'
        elif self.path == "/volume":
            html = '<a href="/attachment?id=2">Volume two</a>'
        elif self.path == "/":
            html = 'Reading room'
        elif self.path == "/book.epub":
            self.send_response(302)
            self.send_header("Location", "/files/book?id=1")
            self.end_headers()
            return
        elif self.path in ("/attachment?id=2", "/files/book?id=1", "/slow.epub", "/bad.epub"):
            volume = self.path == "/attachment?id=2"
            data = comic() if volume else make_book("epub")
            self.send_response(200)
            if volume:
                self.send_header("Content-Disposition", 'attachment; filename="Volume2.cbz"')
            if self.path == "/bad.epub":
                self.send_header("Content-Type", "text/html")
                data = b"<p>Expired</p>"
            else:
                self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.path == "/slow.epub":
                self.server.entered.set()
                self.server.release.wait(25)
            try:
                self.wfile.write(data)
            except (ConnectionResetError, BrokenPipeError):
                pass
            return
        else:
            self.send_error(404)
            return
        page = ('<meta name="viewport" content="width=device-width">'
                '<style>a{display:block;padding:20px}</style>'+html).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)


def configure(site, title, field, keyword):
    tap("发现")
    control("Kmoe 漫画")
    if keyword == "boat":
        snap("discover")
    tap(title)
    enter("https://", "http://127.0.0.1:"+str(site.server_port))
    tap("进入站点")
    wait_for("site home", lambda t: "Reading room" in text(t), timeout=15)
    enter(field, keyword)
    tap("搜索")
    wait_result("Book" if keyword == "boat" else "Series")


def wait_result(label):
    wait_for("site results", lambda t: any(label in (n.get("text"), n.get("content-desc"))
                                          for n, _ in t), timeout=15)


def download(label):
    tap(label)
    control("下载到书架")
    tap("下载")


def run(site):
    site.RequestHandlerClass = Site
    site.entered, site.release = Event(), Event()
    site.requests = []
    configure(site, "Z-Library", "输入书名或作者", "boat")
    tap("Book")
    snap("confirm")
    tap("取消")
    assert "/book.epub" not in site.requests
    download("Expired")
    control("下载失败，请重新选择有效的图书直链")
    download("Slow")
    try:
        assert site.entered.wait(4)
        tap("取消下载")
        wait_for("result list after cancellation", lambda tree: "Book" in text(tree)
                 or any(n.get("content-desc") == "Book" for n, _ in tree))
    finally:
        site.release.set()
    download("Book")
    cards(NAMES["epub"], absent=("bad", "slow"))
    assert site.requests.count("/book.epub") == site.requests.count("/files/book?id=1") == 1
    print("PASS Z-Library search, confirmation, error, cancellation and EPUB import")
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    download("Volume two")
    cards(NAMES["epub"], "Volume2")
    assert all(x in site.requests for x in ("/s/boat", "/list.php?s=sea", "/volume", "/attachment?id=2"))
    assert site.requests.count("/attachment?id=2") == 1, site.requests
    print("PASS Kmoe search, volume selection and CBZ import")
    snap("shelf")
    count = len(site.requests)
    press("Volume2")
    control("1 / 3")
    adb("shell", "input", "keyevent", "BACK")
    press(NAMES["epub"])
    wait_for("book text", lambda tree: "岸边的水面" in text(tree))
    assert count == len(site.requests)
    print("PASS both publications open locally without another site request")
    adb("shell", "input", "keyevent", "BACK")
    tap("发现")
    tap("Z-Library")
    wait_for("site home", lambda t: "Reading room" in text(t), timeout=15)
    enter("输入书名或作者", "boat")
    tap("搜索")
    wait_result("Book")
    tap("Book")
    control("本机已下载")
    tap("继续阅读")
    wait_for("local EPUB", lambda tree: "岸边的水面" in text(tree))
    adb("shell", "input", "keyevent", "BACK")
    control("Book")
    assert site.requests.count("/book.epub") == site.requests.count("/files/book?id=1") == 1
    print("PASS local EPUB from results without re-fetching redirected download")
    tap("站点设置")
    tap("清除地址和登录状态")
    control("https://")
    tap("返回")
    tap("Kmoe 漫画")
    control("输入漫画名")
    print("PASS clearing the book site preserves the comic site")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        try:
            run(fixture)
        except Exception:
            print(fixture.requests)
            raise
