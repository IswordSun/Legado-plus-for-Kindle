"""Change layout during an active illustration transfer. No extra network access."""
import re
from threading import Event
import time
from urllib.parse import urlsplit

from android_groups_ui import adb, press, tap
from android_illustrated_ui import FIRST, IMAGE, LAST, NOTE, Site, displayed, illustration, marker, paragraph_gap
from android_reader_themes_ui import OUT, panel, snap
from android_reader_paper import PAPER, adjusted, near
from android_sources_replay import initialize, phone, reverse, server, source
from source_replay import BOOK, make_sources


class SlowArt(Site):
    def do_GET(self):
        if urlsplit(self.path).path != IMAGE:
            return super().do_GET()
        dav = self.server
        dav.visits.append(IMAGE)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            dav.leaks.append(IMAGE)
            return self.reply(403)
        self.send_response(200)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(self.png)))
        self.end_headers()
        # Keep the connection alive until the new layout is on screen.
        for n in range(60):
            self.wfile.write(self.png[16*n:16*(n+1)])
            self.wfile.flush()
            dav.started.set()
            if dav.ready.wait(.7):
                self.wfile.write(self.png[16*(n+1):])
                return
        dav.expired = True


def run(dav):
    base = f"http://127.0.0.1:{dav.server_port}"
    rule, _ = make_sources(base)
    rule["bookUrlPattern"] = re.escape(base + "/html/book")
    rule["ruleContent"]["content"] = "@css:article@html"
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[rule])
    phone(dav, "online", action="link", text=base+"/html/book", confirm=True)
    press(BOOK)
    assert dav.started.wait(14), dav.visits
    displayed(FIRST, LAST)
    start = dav.visits.copy()
    adb("shell", "input", "tap", "420", "820")
    tap("阅读排版")
    tap("紧凑")
    panel("紧凑", 16)
    tap("应用")
    displayed("1 / 2 章", FIRST, LAST)
    assert not dav.expired and not illustration(snap("pending-art"))
    dav.ready.set()
    deadline = time.monotonic()+10
    while time.monotonic() < deadline:
        frame = snap("reflow-art")
        box = illustration(frame)
        if box:
            break
    assert box and box[2] > 760 and 3 <= paragraph_gap(frame, box) < 65, box
    adb("shell", "input", "tap", "420", "820")
    tap("设备")
    tap("护眼模式")
    tap("完成")
    displayed(FIRST, LAST)
    warm = snap("warm-art")
    assert near(warm.getpixel((16, 355)), adjusted(PAPER))
    left, top, width, height = box
    interior = (left+4, top+4, left+width-4, top+height-4)
    sample = [(x,y) for x in range(interior[0],interior[2],7)
              for y in range(interior[1],interior[3],7)]
    assert len(sample) > 1000
    assert all(near(warm.getpixel(pt), adjusted(frame.getpixel(pt))) for pt in sample)
    assert sum(warm.getpixel(pt)[2]+20 < frame.getpixel(pt)[2] for pt in sample) > 1000
    print("PASS color temperature applied to entire illustration without shifting it")
    x, y = marker(frame, box[1])
    assert NOTE not in displayed(FIRST, LAST)
    adb("shell", "input", "tap", str(x), str(y))
    displayed("注释", NOTE)
    snap("reflow-footnote")
    tap("关闭")
    assert NOTE not in displayed(FIRST, LAST)
    adb("shell", "input", "tap", "420", "820")
    tap("设备")
    tap("护眼模式")
    tap("完成")
    displayed(FIRST, LAST)
    restored = snap("restored-art")
    assert restored.crop(interior).tobytes() == frame.crop(interior).tobytes()
    assert dav.visits == start and start.count(IMAGE) == 1 and not dav.leaks, dav.visits
    print("PASS single in-flight image reappeared at new width, footnote opened, no duplicate requests", box)


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as lab, reverse(lab.server_port):
        lab.RequestHandlerClass = SlowArt
        lab.visits, lab.leaks, lab.site_down, lab.expired = [], [], False, False
        lab.ready, lab.started = Event(), Event()
        try:
            run(lab)
        finally:
            lab.ready.set()
