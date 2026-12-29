"""A GET consumes a download, including one issued before the user's confirmation."""
from collections import Counter
from urllib.parse import quote

from android_catalog_queue import Store, volume
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, snap
from android_groups_replay import initialize
from android_groups_ui import adb, tap, control, cards, press
from android_reader_find_ui import text, wait_for
from android_webdav_guest import server


class Once(Store):
    def do_HEAD(self):
        self.server.hits["HEAD"] += 1
        self.send_error(405)

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == "/list.php?s=sea":
            self.respond(b'<meta name="viewport" content="width=device-width">'
                         b'<style>a{display:block;padding:20px}</style>'
                         b'<a href="/series/1">Series</a>', **{"Content-Type": "text/html"})
        elif self.path == "/series/1":
            self.respond(b'<meta name="viewport" content="width=device-width">'
                         b'<style>a{display:block;padding:14px}</style>'
                         b'<a href="/attachment?id=1">First</a>'
                         b'<a href="/attachment?id=2">Second</a>'
                         b'<a href="/ticket/3" download="Preview.cbz">Third</a>'
                         b'<a href="/ticket/4">Fourth</a>'
                         b'<a href="/dl/5">Error page</a>', **{"Content-Type": "text/html"})
        elif self.path in ("/attachment?id=1", "/attachment?id=2", "/ticket/3", "/ticket/4", "/dl/5"):
            n = int(self.path[-1])
            self.server.hits[n] += 1
            if self.server.hits[n] > 1:
                self.send_error(410)
                return
            if n == 5:
                self.respond(b"<html>expired</html>", **{"Content-Type": "text/html"})
                return
            filename = quote("灯塔 第%d卷.cbz" % n)
            disposition = ("attachment; filename=sample.cbz; filename*=UTF-8''"+filename
                           if n != 4 else 'attachment; filename="Four.cbz"')
            self.respond(volume(n), **{"Content-Type": "application/octet-stream",
                                       "Content-Disposition": disposition})
        else:
            super().do_GET()


def run(site):
    site.RequestHandlerClass = Once
    site.requests, site.hits, site.paths = [], Counter(), []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    wait_for("single-use attachment list", lambda t: any(
        n.get("text") == "First" and n.get("enabled") == "true" for n, _ in t), timeout=18)
    tap("First")
    control("下载到书架")
    tap("取消")
    control("Second")
    assert not site.hits, ("consumed before confirmation", site.hits)
    tap("Error page")
    tap("下载")
    control("下载失败，请重新选择有效的图书直链")
    for label in ("First", "Second", "Third"):
        tap(label)
        tap("加入待下载")
    tree = wait_for("opaque link", lambda t: any(n.get("text") == "Fourth" for n, _ in t))
    point = next(p for n, p in tree if n.get("text") == "Fourth")
    adb("shell", "input", "swipe", *point, *point, "850")
    tap("加入待下载")
    tap("待下载 · 4")
    snap("once-review")
    review = text(wait_for("attachment review", lambda t: "Preview.cbz" in text(t)))
    for n, label in enumerate(("First", "Second", "Preview.cbz", "Fourth"), 1):
        assert label in review or f"图书附件 {n}" in review, review
    print("Attachment labels:", [label for label in ("First", "Second", "Fourth") if label in review])
    tap("完成")
    assert site.hits == {5: 1}, site.hits
    print("PASS selection and cancellation did not consume links, ordinary navigation and HTML rejection")
    tap("全部下载")
    cards("灯塔 第1卷", "灯塔 第2卷", "灯塔 第3卷", "Four", absent=("sample", "Preview"))
    assert site.hits == {n: 1 for n in range(1, 6)}, site.hits
    snap("once-shelf")
    press("灯塔 第3卷")
    control("1 / 3")
    assert site.hits == {n: 1 for n in range(1, 6)}, site.hits
    print("PASS four single-use files, Chinese response names, download attribute, long press, local CBZ reader")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        try:
            run(fixture)
        finally:
            print("Local attachment requests:", fixture.hits, fixture.paths)
