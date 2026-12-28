"""Ensure a fast flick past a backlog of slow images cannot starve visible rows."""
from io import BytesIO
import json
from threading import Event
import time
from urllib.parse import urlsplit

from PIL import Image

from android_artwork_ui import OUT, SEARCH, similar
from android_groups_ui import PACKAGE, adb, control, nodes, tap
from android_sources_replay import Dav, initialize, phone, reverse, server, source
from android_sources_ui import enter
from source_replay import make_sources


class LongList(Dav):
    image = SEARCH.png()

    def do_GET(self):
        s = self.server
        path = urlsplit(self.path).path
        if path == "/json/search":
            items = [dict(title=f"远航笔记 {i:02}", writer="林青", url=str(i), cover=f"poster/{i}")
                     for i in range(1, 81)]
            return self.reply(200, json.dumps(dict(items=items)).encode(),
                              **{"Content-Type": "application/json"})
        if path.startswith("/json/poster/"):
            s.visits.append(int(path.split("/")[-1]))
            if len(s.visits) == 3:
                s.started.set()
            if not s.release.wait(11):
                s.expired = True
            return self.reply(200, self.image, **{"Content-Type": "image/png"})
        return super().do_GET()


def browse(dav):
    phone(dav, "connect", auto=False, sources=True)
    api = make_sources(f"http://127.0.0.1:{dav.server_port}")[1]
    api["ruleSearch"]["coverUrl"] = "$.cover"
    source(dav, "import", rules=[api], sync=False)
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    assert dav.started.wait(5), dav.visits
    for _ in range(6):
        adb("shell", "input", "swipe", "408", "1460", "408", "460", "85")
    time.sleep(1)
    assert len(dav.visits) == 3 and not dav.expired, dav.visits
    dav.release.set()
    control("找到 80 本")
    rows = {int(node.get("text").split()[-1]): int(y) for node, (_, y) in nodes()
            if node.get("text", "").startswith("远航笔记 ") and 460 < int(y) < 1490}
    assert len(rows) >= 3 and max(rows) > 52, rows
    until = time.monotonic()+8
    while time.monotonic() < until:
        raw = adb("exec-out", "screencap", "-p")
        with Image.open(BytesIO(raw)) as image:
            if all(similar(image.getpixel((118, y)), SEARCH.sky) for y in rows.values()):
                (OUT / "ui-scrolled.png").write_bytes(raw)
                break
        time.sleep(.2)
    else:
        (OUT / "ui-scrolled-failed.png").write_bytes(raw)
        raise AssertionError((rows, dav.visits))
    assert rows.keys() <= set(dav.visits) and len(dav.visits) <= 16, (rows, dav.visits)
    print("PASS 80 results, three held requests, visible covers loaded after fast scroll", rows, dav.visits)


if __name__ == "__main__":
    initialize()
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        dav.RequestHandlerClass = LongList
        dav.visits, dav.expired = [], False
        dav.release, dav.started = Event(), Event()
        try:
            browse(dav)
        finally:
            dav.release.set()
            adb("shell", "am", "force-stop", PACKAGE)
