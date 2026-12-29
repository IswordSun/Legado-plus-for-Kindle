"""Watch an actual reader-to-shelf transition on disposable LegadoLab."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import secrets
import subprocess
import time
from PIL import Image
from android_covers_replay import PACKAGE, adb, initialize, phone, reverse, sample, server
from android_groups_ui import cards, press, tap
from android_online_replay import Edition, HTML, Sites, discover, source, sources
from source_replay import BOOK, make_sources
from webdav_edits_replay import png
from webdav_replay import THUMBNAILS

OUT = Path(".build/lifecycle-evidence/android-shelf-return")
recreate = False


def check(name, shade):
    # The tile location moves when a book first becomes the last-read book.
    if recreate:
        from android_login_recreate import destroyed
        before = destroyed("HomeActivity")
    press(BOOK)
    time.sleep(2)
    if recreate:
        assert destroyed("HomeActivity") > before, "Shelf was not destroyed"
    path = "/data/local/tmp/legado-return-" + secrets.token_hex(6) + ".mp4"
    with subprocess.Popen(["adb", "-s", "emulator-5576", "shell", "screenrecord", "--time-limit",
                           "4", "--bit-rate", "10000000", path]) as recorder:
        time.sleep(.85)
        adb("shell", "input", "keyevent", "BACK")
        assert recorder.wait(timeout=12) == 0
    movie = OUT / (name + ".mp4")
    movie.write_bytes(adb("exec-out", "cat", path))
    adb("shell", "rm", path)
    x, y = map(int, cards(BOOK)[BOOK][1])
    snap = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(snap)
    image = Image.open(BytesIO(snap)).convert("RGB")
    # The list row is full-width. Locate its cover instead of sampling the title.
    span = [i for i in range(image.width) if image.getpixel((i,y))[1] < 15
            and abs(image.getpixel((i,y))[2]-100)<12 and abs(image.getpixel((i,y))[0]-shade)<14]
    assert len(span)>60, (name,x,y)
    x = span[len(span)//2]
    # Sample a patch inside the book, excluding the badge and the page-turn edge.
    data = subprocess.check_output([os.environ.get("FFMPEG", "ffmpeg"), "-loglevel", "error",
        "-i", str(movie), "-vf", f"crop=40:40:{x-20}:{y-20},scale=1:1,settb=1/30,setpts=N", "-vsync", "0",
        "-enc_time_base", "1:30", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    frames = list(zip(data[::3], data[1::3], data[2::3]))
    matches = [abs(r-shade)<22 and g<25 and abs(b-100)<25 for r,g,b in frames]
    print(name, len(frames), "frames", "".join("+" if value else "." for value in matches))
    assert sum(matches)>=3 and all(matches[matches.index(True):]), frames


class Jacket(Sites):
    routes = dict(Sites.routes)
    routes["/html/book"] += '<img class="jacket" src="jacket.png">'

    def do_GET(self):
        if self.path == "/html/jacket.png":
            self.server.pictures += 1
            return self.reply(200, png(168), **{"Content-Type": "image/png"})
        super().do_GET()


def online(dav):
    dav.RequestHandlerClass = Jacket
    dav.pictures, dav.visits, dav.leaks, dav.site_down = 0, [], [], False
    rule, _ = make_sources(f"http://127.0.0.1:{dav.server_port}")
    rule["ruleBookInfo"]["coverUrl"] = "@css:.jacket@src"
    phone(dav, "connect", auto=True, sources=True)
    source(dav, "import", rules=[rule])
    url = rule["bookSourceUrl"]
    book = Edition(url, sources(dav)[url]["kindleSourceFile"], HTML)
    info, toc = discover(dav, book)
    phone(dav, "online", action="add", info=info, chapters=toc)
    cards(BOOK)
    check("online-grid", 168)
    assert dav.pictures == 1, dav.pictures


def cloud(dav):
    # Start again with no local publication. Only the DAV thumbnail is
    # available until the test opens the cloud book for the first time.
    raw = sample(145)
    uid = "local://" + sha256(raw).hexdigest()
    phone(dav, "connect", auto=True)
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample.epub", data=raw)
    phone(dav, "file", id=uid, format="epub")
    assert raw in dav.files.values()
    initialize()
    phone(dav, "connect", auto=True)
    phone(dav, "sync", id=uid)
    assert phone(dav, "snapshot", id=uid)["cloud"]
    cards(BOOK)
    start = len(dav.calls)
    check("cloud-grid", 145)
    assert not any(method == "GET" and path.startswith(THUMBNAILS)
                   for method, path, _ in dav.calls[start:])


if __name__ == "__main__":
    initialize()
    recreate = adb("shell", "settings", "get", "global", "always_finish_activities").strip() == b"1"
    if recreate:
        OUT = OUT / "recreated"
        print("Checking shelf recreation with activity destruction events")
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=True)
        raw = sample(220)
        uid = "local://" + sha256(raw).hexdigest()
        adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample.epub", data=raw)
        assert phone(dav, "file", id=uid, format="epub")["name"] == BOOK
        check("embedded-grid", 220)
        adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample-cover", data=png(87))
        phone(dav, "cover", id=uid, action="choose")
        check("edited-grid", 87)
        tap("列表视图")
        check("edited-list", 87)
    initialize()
    with server() as dav, reverse(dav.server_port):
        online(dav)
    initialize()
    with server() as dav, reverse(dav.server_port):
        cloud(dav)
    print("PASS no visible cover drops after returning to the shelf")
