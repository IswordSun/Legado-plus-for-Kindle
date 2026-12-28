"""Interrupt real book upload receipts without touching any personal devices or accounts.

Run with assertions and KL_PLUS_LAB=1 on a disposable LegadoLab. Supply a guest
name (pw2, pw3, kv), a temporary test PIN on stdin, and the same isolated ARM
LegadoBox + Kindle importer as android_box_export_ui. Use a fresh local shelf.
"""
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
import time

import android_box_export_ui
from android_box_export_ui import open_sender, transfer
from android_box_notes_ui import PORTS, pair, visible
from android_groups_ui import IMPORTED, OTHER, OTHER_URL, PACKAGE, adb, tap, verify_emulator
from android_reader_find_ui import text, wait_for
from android_sources_file import pick
from android_sources_replay import phone, reverse, server

OUT = Path(".build/lifecycle-evidence/android-box-receipt")
ALT = OTHER.replace("邮船", "小船")
ALT_URL = "local://" + sha256(ALT.encode()).hexdigest()


class Faults(BaseHTTPRequestHandler):
    """Forward to one pinned guest. Never log request headers, authentication or book contents."""
    def log_message(self, *args):
        pass

    def relay(self):
        lab = self.server
        if lab.offline.is_set():
            return
        path = self.path.partition("?")[0]
        assert path.startswith("/api/")
        conn = HTTPConnection("127.0.0.1", lab.port, timeout=65)
        try:
            length = int(self.headers.get("Content-Length", 0))
            assert 0 <= length <= 1 << 20
            body = self.rfile.read(length)
            headers = {k: v for k, v in self.headers.items() if k.lower() not in ("connection", "host")}
            headers["Accept-Encoding"] = "identity"
            if path == "/api/books" and self.command == "POST":
                lab.uploads.append(sha256(body).hexdigest())
            conn.request(self.command, self.path, body, headers)
            response = conn.getresponse()
            data = response.read()
            code = response.status
        finally:
            conn.close()
        if path == "/api/books" and self.command == "POST" and code == 200:
            assert json.loads(data)["ok"]
            fault, lab.fault = lab.fault, ""
            if fault in ("drop", "disconnect"):
                if fault == "disconnect":
                    lab.offline.set()
                return  # no headers and no body, after the real worker already imported the book
            if fault == "batch":
                row = json.loads(data)
                row.update(autoImported=False, importedCount=1, failedCount=1,
                           importItems=[dict(name="unrelated.txt", status="failed")])
                data = json.dumps(row).encode()
        if path == "/api/shelf" and code == 200:
            lab.reads += 1
            if lab.mask:
                rows = json.loads(data)
                for item in rows["items"]:
                    if item["bookUrl"] == lab.mask:
                        item.update(hasLocalFile=False, cloudOnly=True)
                data = json.dumps(rows).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = relay


def snap(model, name):
    time.sleep(.25)
    (OUT / f"{model}-{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def send():
    tap(IMPORTED)
    visible(IMPORTED + ".txt")
    tap("发送")


def picker(model, lab):
    name = "Transfer-" + secrets.token_hex(4) + ".txt"
    path = "/sdcard/Download/" + name
    raw = OTHER.replace("邮船", "帆船").encode()
    adb("shell", "-T", f"set -C; cat >{path}", data=raw)
    assert adb("exec-out", "cat", path) == raw
    adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", "file://" + path)
    before = list(lab.uploads)
    tap("从手机文件选择")
    pick(name)
    visible("发送到 Lab " + model.upper(), name)
    lab.fault = "drop"
    tap("发送")
    visible("已确认这份原书在 Kindle 书架中")
    assert lab.uploads == before + [sha256(raw).hexdigest()] and not lab.fault
    print("PASS single stream document picker lost receipt and exact delivered bytes")


def exercise(model, lab, dav):
    phone(dav, "connect", auto=False)
    phone(dav, "import", id=OTHER_URL, raw=OTHER)
    open_sender(model)
    sent = [OTHER_URL[8:]]
    lab.fault = "drop"
    send()
    visible("已确认这份原书在 Kindle 书架中")
    assert lab.uploads == sent and not lab.fault
    snap(model, "recovered")
    send()
    visible("无需重传")
    assert lab.uploads == sent
    print("PASS lost response, verified original and skipped second upload")

    # Same filename and byte count, different text. The old file cannot prove receipt.
    adb("shell", "am", "force-stop", PACKAGE)
    phone(dav, "remove", id=OTHER_URL)
    phone(dav, "import", id=ALT_URL, raw=ALT)
    open_sender(model)
    calls = len(dav.calls)
    sent.append(ALT_URL[8:])
    lab.fault = "disconnect"
    send()
    wait_for("check after network interruption", lambda ui: "重新核对" in text(ui), timeout=30)
    assert lab.offline.is_set() and lab.uploads == sent
    snap(model, "unknown")
    lab.mask = ALT_URL
    lab.offline.clear()
    tap("重新核对")
    visible("暂未找到这份原书", "重新核对")
    assert lab.uploads == sent
    snap(model, "cloud-only")
    lab.mask = ""
    tap("重新核对")
    visible("已确认这份原书在 Kindle 书架中", absent=("重新核对",))
    assert lab.uploads == sent
    print("PASS same title and size, offline, cloud-only rejection, manual check sent no book")

    # Simulate an old shelf snapshot before sending, and a combined receipt afterwards.
    lab.mask = ALT_URL
    lab.fault = "batch"
    send()
    visible("暂未找到这份原书", "重新核对")
    assert lab.uploads == sent + [sent[-1]] and not lab.fault
    lab.mask = ""
    tap("重新核对")
    visible("已确认这份原书在 Kindle 书架中", absent=("重新核对",))
    assert len(lab.uploads) == 3 and len(dav.calls) == calls
    print("PASS mixed batch does not report unrelated success or failure, no DAV writes")
    if model == "kv":
        picker(model, lab)


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("requires KL_PLUS_LAB=1 and assertions")
    model, *options = sys.argv[1:]
    assert model in PORTS and options in ([], ["--serial"])
    pin = sys.stdin.read().strip()
    verify_emulator()
    OUT.mkdir(parents=True, exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Faults) as lab:
        lab.port = PORTS[model]
        lab.offline = threading.Event()
        lab.uploads, lab.reads = [], 0
        lab.fault = lab.mask = ""
        threading.Thread(target=lab.serve_forever, daemon=True).start()
        try:
            with reverse(lab.server_port), server(nutstore=True) as dav, reverse(dav.server_port):
                pair(model, pin, lab.server_port)
                if options:
                    android_box_export_ui.OUT = OUT
                    with server() as site, reverse(site.server_port):
                        transfer(model, dav, site, lab.offline, False)
                        assert len(lab.uploads) == 2 and lab.uploads[0] != lab.uploads[1]
                        print("PASS repeated export skipped; only two uploads for EPUB, TXT, EPUB")
                else:
                    exercise(model, lab, dav)
        finally:
            lab.shutdown()
