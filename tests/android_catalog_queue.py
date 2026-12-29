"""Drive catalog selection and local-only site authorization on disposable LegadoLab."""
from io import BytesIO
from threading import Event
from zipfile import ZipFile

from android_companion_replay import reader_reverse, reverse
from android_discover_books import OUT, Site, configure, download, snap
from android_folio_replay import comic
from android_groups_replay import initialize
from android_groups_ui import adb, tap, control, cards
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


def volume(number):
    stream = BytesIO(comic())
    with ZipFile(stream, "a") as parts:
        parts.comment = f"Volume {number}".encode()
    return stream.getvalue()


class Store(Site):
    def respond(self, data, **headers):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError):
            pass

    def redirect(self, url):
        self.send_response(302)
        self.send_header("Location", url)
        self.end_headers()

    def do_GET(self):
        if self.path == "/list.php?s=sea":
            return self.respond(self.server.page, **{"Content-Type": "text/html"})
        if self.path == "/signed":
            return self.respond(self.server.page.replace(b"Sign in", b"Signed in"),
                                **{"Content-Type": "text/html",
                                   "Set-Cookie": "reader=fixture; Path=/; HttpOnly; SameSite=Lax"})
        if self.path.startswith("/v/"):
            signed = "reader=fixture" in self.headers.get("Cookie", "")
            self.server.calls_ui.append((self.path, signed))
            if not signed:
                return self.send_error(401)
            if self.path == "/v/one.cbz":
                if self.server.limited:
                    self.server.limited = False
                    return self.send_error(429)
                return self.redirect("/v/file")
            if self.path == "/v/two.cbz":
                if self.server.retry:
                    self.server.retry = False
                    return self.send_error(503)
                return self.respond(volume(2), **{"Content-Type": "application/octet-stream"})
            if self.path == "/v/three.cbz":
                return self.redirect(self.server.files_url)
            if self.path == "/v/four.cbz":
                self.server.slow.set()
                self.server.release.wait(25)
                if self.server.release.is_set():
                    return self.respond(volume(4), **{"Content-Type": "application/octet-stream"})
                return self.send_error(408)
            if self.path == "/v/file":
                return self.respond(volume(1), **{"Content-Type": "application/octet-stream"})
            return self.send_error(404)
        return super().do_GET()


class Files(Store):
    def do_GET(self):
        assert self.path == "/three"
        self.server.visits.append("Cookie" in self.headers or "Authorization" in self.headers)
        self.respond(volume(3), **{"Content-Type": "application/octet-stream"})


def pick(label):
    tap(label)
    tap("加入待下载")


def run(site, files):
    site.RequestHandlerClass, files.RequestHandlerClass = Store, Files
    site.requests, site.calls_ui, files.visits = [], [], []
    site.retry = site.limited = True
    site.slow, site.release = Event(), Event()
    site.files_url = f"http://127.0.0.1:{files.server_port}/three"
    site.page = (b'<meta name="viewport" content="width=device-width">'
                 b'<style>a{display:block;padding:14px}</style><a href="/signed">Sign in</a>'
                 b'<a href="/v/one.cbz">Series</a><a href="/v/two.cbz">Second</a>'
                 b'<a href="/v/three.cbz">Third</a><a href="/v/four.cbz">Fourth</a>')
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    download("Series")
    control("请在站内登录或检查下载权限")
    assert site.calls_ui == [("/v/one.cbz", False)]
    tap("Sign in")
    control("Signed in")
    pick("Series")
    tap("Series")
    control("待下载 · 1")
    pick("Second")
    pick("Fourth")
    pick("Third")
    tap("待下载 · 4")
    snap("review")
    tree = wait_for("review list", lambda tree: "four.cbz" in text(tree))
    point, = [p for n, p in tree if "four.cbz" in n.get("text", "")]
    adb("shell", "input", "tap", *point)
    tap("完成")
    control("待下载 · 3")
    assert len(site.calls_ui) == 1
    tap("全部下载")
    control("站点限制了下载频率，请稍后重试")
    assert site.calls_ui[1:] == [("/v/one.cbz", True)]
    control("待下载 · 3")
    print("PASS HTTP 429 paused the batch without touching subsequent volumes")
    tap("全部下载")
    control("已加入 2 本，1 本失败，可重试")
    control("待下载 · 1")
    assert site.calls_ui[2:] == [(path, True) for path in
                                  ("/v/one.cbz", "/v/file", "/v/two.cbz", "/v/three.cbz")]
    assert files.visits == [False]
    print("PASS local site login, same-origin redirect, anonymous second origin, duplicate, deselection and partial failure")
    pick("Fourth")
    tap("全部下载")
    try:
        assert site.slow.wait(12)
        tap("取消下载")
        control("待下载 · 1")
        control("已取消，未完成的文件仍在待下载列表")
    finally:
        site.release.set()
    assert site.calls_ui[-2:] == [("/v/two.cbz", True), ("/v/four.cbz", True)]
    tap("站点设置")
    tap("取消")
    control("待下载 · 1")
    tap("全部下载")
    cards("one", "two", "three", "four")
    assert site.calls_ui[-1] == ("/v/four.cbz", True)
    assert len(site.calls_ui) == 9 and files.visits == [False]
    snap("volumes")
    print("PASS cancelled batch kept completed books, retry downloaded only outstanding files")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, server() as files, reverse(files.server_port), reader_reverse(site.server_port):
        try:
            run(site, files)
        except Exception:
            print(site.calls_ui, files.visits)
            raise
