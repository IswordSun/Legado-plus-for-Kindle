"""Kmoe page picker using disposable LegadoLab and synthetic single-use attachments."""
from collections import Counter

from android_catalog_once import Once
from android_catalog_queue import pick
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, snap
from android_groups_replay import initialize
from android_groups_ui import cards, control, tap
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


class Volumes(Once):
    def do_GET(self):
        if self.path == "/series/1":
            return self.respond(b"""<!doctype html><meta name="viewport" content="width=device-width">
              <style>a{display:block;padding:12px}</style>
              <a href="/attachment?id=1">First</a>
              <a href="/attachment?id=1#again">Duplicate</a>
              <a href="/attachment?id=2">Second</a>
              <a href="/many">More</a>
              <a href="/dl/5" style="display:none">Hidden</a>
              <a href="http://127.0.0.1:1025/omit.cbz">External</a>
              <a href="/ignored.html">Page</a>
              <script>
                document.body.insertAdjacentHTML('beforeend',
                  '<a download="Preview.cbz" href="/ticket/3">Third</a>'+
                  '<a href="/ticket/4" download>Fourth</a>');
              </script>""", **{"Content-Type": "text/html"})
        if self.path == "/many":
            links = "".join(f'<a href="/comic/{n}.mobi">Vol {n}</a>' for n in range(52))
            return self.respond(('<meta name="viewport" content="width=device-width">'
                                 '<a href="/series/1">Back to series</a>'+links).encode(),
                                **{"Content-Type": "text/html"})
        if self.path.startswith("/comic/"):
            self.server.hits["extra"] += 1
            return self.send_error(410)
        super().do_GET()


def run(site):
    site.RequestHandlerClass = Volumes
    site.requests, site.hits, site.paths = [], Counter(), []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    control("First")
    tap("选卷")
    tree = wait_for("four distinct volumes", lambda t: "已选 0 / 4 卷" in text(t))
    assert all(n in text(tree) for n in ("First", "Second", "Preview.cbz", "Fourth"))
    tap("全选")
    control("已选 4 / 4 卷")
    tap("清空")
    control("已选 0 / 4 卷")
    tap("取消")
    pick("First")
    control("待下载 · 1")
    tap("More")
    control("Back to series")
    tap("选卷")
    tap("补选至 49 卷")
    control("已选 49 / 52 卷")
    tap("取消")
    control("待下载 · 1")
    assert not site.hits, site.hits
    print("PASS filtered, deduplicated and cancelled; preserved existing selection and 50-volume limit")
    tap("Back to series")
    control("First")
    tap("选卷")
    control("已选 0 / 3 卷")
    tap("全选")
    tap("Preview.cbz")
    control("已选 2 / 3 卷")
    snap("pick-volumes")
    tap("加入待下载")
    control("待下载 · 3")
    assert not site.hits, site.hits
    tap("全部下载")
    cards("灯塔 第1卷", "灯塔 第2卷", "Four", absent=("灯塔 第3卷", "Preview"))
    assert list(site.hits.items()) == [(1, 1), (2, 1), (4, 1)], site.hits
    print("PASS mixed single and page selection, no probes, ordered single-use downloads, deselected volume skipped")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, reader_reverse(site.server_port):
        run(site)
