"""Search an ARM LegadoBox shelf from LegadoLab. Only local emulators and generated books.

Seed fixture(model) in the disposable Kindle's LegadoBox root before opening the
service. Run with KL_PLUS_LAB=1, a model argument and the temporary PIN on stdin.
No user books, public network, WebDAV server or permanent association needed.
"""
import argparse
import json
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time

from android_box_notes_ui import PORTS, pair, visible
from android_companion_replay import reverse
from PIL import Image

from android_groups_ui import PACKAGE, adb, launch, tap, verify_emulator
from android_reader_find_ui import bounds, text, wait_for
from android_webdav_guest import QUOTES, RAW, URL, server
from android_webdav_replay import phone

OUT = Path(".build/lifecycle-evidence/android-box-shelf")
BOOK = "潮汐 Tide"
AUTHOR = "青禾 · 航站 Bay"
OTHER = "林川 · 沙洲 Dune"


def fixture(model):
    assert model in PORTS
    shelf = []
    files = {}
    for idx, name in enumerate((AUTHOR, OTHER, "云上 Cloud", "未下载 Unavailable")):
        raw = RAW if not idx else RAW.replace("港口".encode(), f"另一版{idx}".encode())
        key = sha256(raw).hexdigest()
        url = "local://" + key
        ident = f"shelf{model}{idx}"
        shelf.append(dict(id=ident, name=BOOK, author=name, bookUrl=url, source="local-book",
                          cloudOnly=idx == 2, lastOpened=2000-idx))
        if idx >= 2:
            continue
        files[f"data/books/{key}/original.txt"] = raw
        if idx:
            files[f"data/books/{key}/index.json"] = json.dumps({
                "chapters": [{"title": "夜航 Night"}, {"title": "远岸"}]
            }).encode()
            files[f"data/progress/{ident}.json"] = json.dumps({"chapter": url+"/0"}).encode()
    for n in range(48):
        shelf.append(dict(id=f"serial{n}", name=f"群岛 Island {n:02}", author="海风",
                          source="example", bookUrl=f"https://example.invalid/read/{n}", lastOpened=1000-n))
    files["data/source-state/kindle-shelf.json"] = json.dumps(shelf, ensure_ascii=False).encode()
    return files


class Bridge(BaseHTTPRequestHandler):
    """Drop requests or change only device identity. Never store tokens or HTTP bodies."""

    def log_message(self, *args):
        pass

    def forward(self):
        lab = self.server
        path = self.path.partition("?")[0]
        assert (self.command == "GET" and path in ("/api/auth/status", "/api/shelf", "/api/shelf/download")
                or self.command == "POST" and path == "/api/auth/verify")
        lab.calls.append(path)
        if lab.offline:
            return
        length = int(self.headers.get("Content-Length", 0))
        assert 0 <= length <= 4096
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("connection", "host")}
        headers["Accept-Encoding"] = "identity"
        peer = HTTPConnection("127.0.0.1", lab.port, timeout=20)
        try:
            peer.request(self.command, self.path, self.rfile.read(length), headers)
            response = peer.getresponse()
            data = response.read()
            code = response.status
        finally:
            peer.close()
        if lab.changed and path == "/api/auth/status":
            lab.sent_token |= "Authorization" in self.headers
            data = json.dumps(dict(json.loads(data), deviceId="other-simulated-reader")).encode()
        if path == "/api/shelf" and lab.revoked:
            code, data = 403, b'{"ok":false}'
        if path == "/api/shelf/download" and code == 200:
            lab.files.append("local://" + sha256(data).hexdigest())
        self.send_response(code)
        for name in ("Content-Disposition", "Content-Type"):
            if response.getheader(name):
                self.send_header(name, response.getheader(name))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = forward


def snap(model, label):
    time.sleep(.3)
    (OUT / f"{model}-{label}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def check_status(model, label, tree, expected):
    """Accessibility text can exist in a column too narrow to paint even one glyph."""
    snap(model, label)
    with Image.open(OUT / f"{model}-{label}.png") as screen:
        right = [(n.get("text", ""), bounds(n)) for n, _ in tree
                 if bounds(n)[0] > screen.width * .68 and n.get("clickable") != "true"]
        for name in expected:
            rect = next((r for value, r in right if value == name), None)
            assert rect, (name, right)
            x, y, end, bottom = rect
            assert end-x >= (bottom-y)*(.4 if name.isascii() else .6)*len(name), (name, rect)
            histogram = screen.crop(rect).convert("L").histogram()
            assert sum(histogram[:175]) > 18*len(name), (name, rect)


def search(query, count):
    tap("搜索设备书架")
    visible("书名、作者或章节")
    adb("shell", "input", "text", query.replace(" ", "%s"))
    tap("搜索")
    visible(f" {count} 本 / 共 52 本", "「"+query+"」")


def rotate(model):
    assert b"Override size: 840x1640" in adb("shell", "wm", "size")
    try:
        adb("shell", "wm", "size", "1430x690")
        tree = wait_for("landscape filter", lambda ui: "「TIDE night」" in text(ui)
                        and "林川" in text(ui) and max(bounds(n)[2] for n, _ in ui) > 840)
        check_status(model, "landscape", tree, ("可下载",))
    finally:
        adb("shell", "wm", "size", "840x1640")
    visible("「TIDE night」", "林川", " 1 本 / 共 52 本")


def exercise(model, lab):
    tap("设备书架")
    tree = visible(" 52 本", AUTHOR, OTHER, "仅云端", "仅记录")
    check_status(model, "all", tree, ("可下载", "仅云端", "仅记录", "0%"))
    initial = lab.calls.copy()
    tap("可下载")
    visible(" 2 本 / 共 52 本", AUTHOR, OTHER, absent=("仅云端", "仅记录"))
    search("TIDE night", 1)
    visible("林川", absent=(AUTHOR,))
    if model == "pw3":
        rotate(model)
    tap("清除搜索")
    visible(AUTHOR, OTHER, " 2 本 / 共 52 本")
    tap("手机可读")
    visible(" 0 本 / 共 52 本", "手机上还没有")
    tap("全部")
    search("cloud", 1)
    tap("云上 Cloud")
    visible("仅在云端", absent=("在手机阅读", "下载到手机"))
    tap("关闭")
    tap("清除搜索")
    search("bay", 1)
    visible(AUTHOR, absent=(OTHER,))
    assert lab.calls == initial
    print("PASS title, author, chapter, cloud-only, no matching phone copy, no network while filtering")
    tap(AUTHOR)
    tap("下载到手机")
    visible("已保存到手机书架", AUTHOR)
    assert lab.files == [URL]
    tap("清除搜索")
    tap("可下载")
    visible(" 1 本 / 共 52 本", OTHER, absent=(AUTHOR,))
    tap("手机可读")
    tree = visible(" 1 本 / 共 52 本", AUTHOR, absent=(OTHER,))
    check_status(model, "downloaded", tree, ("手机可读",))
    print("PASS exact download, availability switches, second edition remains downloadable")
    lab.offline = True
    tap("重新加载")
    visible("未能刷新", AUTHOR)
    start = len(lab.calls)
    search("nothing", 0)
    visible("上次读取", "没有匹配的书籍")
    tap("清除搜索")
    visible(AUTHOR, "上次读取", absent=(OTHER,))
    snap(model, "offline")
    assert len(lab.calls) == start and lab.files == [URL]
    if model == "pw2":
        tap(AUTHOR)
        tap("在手机阅读")
        visible(QUOTES[0], "第一章 夜航", absent=("另一版",))
        assert len(lab.calls) == start
        adb("shell", "input", "keyevent", "BACK")
        visible("设备书架", "WebDAV 同步")
        print("PASS offline search, reading and return without Box traffic")
    else:
        lab.offline = False
        search("bay", 1)
        tap("重新加载")
        visible(" 1 本 / 共 52 本", AUTHOR, "「bay」", absent=("上次读取", "正在连接"))
        before = len(lab.calls)
        if model == "pw3":
            lab.changed = True
        else:
            lab.revoked = True
        tap("重新加载")
        visible("返回重新连接", absent=(AUTHOR, "「bay」", "手机可读", "清除搜索"))
        assert not lab.sent_token
        if lab.changed:
            assert lab.calls[before:] == ["/api/auth/status"]
        snap(model, "disconnected")
        print("PASS recovered query and cleared the prior shelf on identity change or revoke")


def removed(model, lab):
    with server(nutstore=True) as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        phone(dav, "import", id=URL, raw=RAW.decode())
        phone(dav, "remove", id=URL)
        adb("shell", "am", "force-stop", PACKAGE)
        launch()
        tap("Kindle")
        visible("Lab " + model.upper())
        before = len(dav.calls)
        tap("设备书架")
        visible("已移出", AUTHOR)
        search("bay", 1)
        check_status(model, "removed", visible("已移出", AUTHOR), ("已移出",))
        tap(AUTHOR)
        visible("这本书已从手机书架移出", absent=("在手机阅读", "下载到手机"))
        tap("关闭")
        tap("可下载")
        visible(" 0 本 / 共 52 本")
        assert not lab.files and len(dav.calls) == before
        print("PASS removed original unavailable for download or open, no WebDAV calls")


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("Use the isolated LegadoLab with KL_PLUS_LAB=1")
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=PORTS)
    parser.add_argument("--hidden", action="store_true")
    args = parser.parse_args()
    model = args.model
    pin = sys.stdin.read().strip()
    verify_emulator()
    OUT.mkdir(exist_ok=True, parents=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Bridge) as lab:
        lab.port = PORTS[model]
        lab.calls, lab.files = [], []
        lab.changed = lab.revoked = lab.offline = lab.sent_token = False
        threading.Thread(target=lab.serve_forever, daemon=True).start()
        try:
            with reverse(lab.server_port):
                pair(model, pin, lab.server_port)
                (removed if args.hidden else exercise)(model, lab)
        except Exception:
            snap(model, "failure")
            raise
        finally:
            lab.shutdown()
