"""Check repeated searches using a loopback site, layout signals and real touch events."""
import argparse
from threading import Event
from time import monotonic
from android_companion_replay import reader_reverse
from android_discover_books import Site, configure, download, NAMES
from android_groups_replay import initialize
from android_groups_ui import adb, cards, control, nodes, tap
from android_reader_find_ui import wait_for, text
from android_sources_ui import enter
from android_webdav_guest import server


class Probe(Site):
    def do_GET(self):
        if self.path == "/ready":
            self.server.ready.set()
            self.send_response(204)
            self.end_headers()
            return
        if self.path != "/s/boat":
            return super().do_GET()
        self.server.requests.append(self.path)
        page = b"""<meta name="viewport" content="width=device-width">
        <style>a{display:block;padding:20px}</style>
        <a href="/bad.epub">Expired</a><a href="/slow.epub">Slow</a><a id="book" href="/book.epub">Book</a>
        <script>
          requestAnimationFrame(()=>requestAnimationFrame(()=>{
            const link=document.getElementById('book'), r=link.getBoundingClientRect();
            if (document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===link) fetch("/ready");
          }));
        </script>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)


def run(site, static):
    site.RequestHandlerClass = Site if static else Probe
    site.requests, site.ready = [], Event()
    configure(site, "Z-Library", "输入书名或作者", "boat")
    if not static:
        assert site.ready.wait(5)
    point = next(pt for n, pt in nodes() if "Book" in (n.get("text"), n.get("content-desc")))
    download("Book")
    cards(NAMES["epub"])
    for i in range(3):
        site.ready.clear()
        tap("发现")
        tap("Z-Library")
        wait_for("home", lambda t: "Reading room" in text(t), timeout=15)
        enter("输入书名或作者", "boat")
        tap("搜索")
        start = monotonic()
        if not static:
            assert site.ready.wait(10), site.requests
            print("Layout ready", i+1, round(monotonic()-start, 2))
        until = monotonic()+15
        seen = False
        while monotonic() < until:
            tree = list(nodes())
            if any("Book" in (n.get("text"), n.get("content-desc")) for n, _ in tree):
                seen = True
                break
        print("Link in accessibility tree", seen, round(monotonic()-start, 2))
        if not seen:
            print("Visible nodes", [(n.get("class"),n.get("bounds")) for n,_ in tree])
        adb("shell", "input", "tap", *point)
        control("本机已下载")
        tap("继续阅读")
        wait_for("local prose", lambda tree: "岸边的水面" in text(tree))
        assert site.requests.count("/files/book?id=1") == 1, site.requests
        assert site.requests.count("/s/boat") == i+2, site.requests
        print("PASS real tap and local text", i+1)
        if i < 2:
            adb("shell", "input", "keyevent", "BACK")
            control("boat")
            tap("返回")
            wait_for("home", lambda t: "Reading room" in text(t), timeout=15)
            tap("返回")
            tap("书架")
            cards(NAMES["epub"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--static", action="store_true", help="Use the original site without layout probes")
    args = parser.parse_args()
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        run(fixture, args.static)
