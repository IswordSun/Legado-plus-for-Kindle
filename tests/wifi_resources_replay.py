"""Exercise Kindle Wi-Fi file categories with a private worker on loopback."""
import argparse
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import select
import socket
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit

from dictionary_replay import star_fixture
from source_replay import request
from wifi_upload_replay import wait_for

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("kindle-legado/data/source-state")
PNG = (ROOT / "device/assets/developer-avatar.png").read_bytes()  # Original RGBA data.
NAME = "月光 01.PNG"
TEXT = "潮汐\t海水的涨落\n".encode()
COUNTS = dict(added=1, fonts=1, wallpapers=1, dictionaries=3, sources=1)
LAUNCH = b'{"op":"upload_books","address":"127.0.0.1"}'


def bundle(wide, omit=None):
    parts = star_fixture(wide)
    if omit:
        del parts[omit]
    stem = "港口" if wide else "航海"
    if wide:
        parts["ifo"] = parts["ifo"].replace("航海".encode(), stem.encode())
    # Browsers may supply the IFO last. The payload order follows the manifest.
    items = list(reversed(parts.items()))
    manifest = [dict(name=f"{stem}.{ext}", size=len(data)) for ext, data in items]
    return stem + ".ifo", b"".join(data for _, data in items), manifest


def exercise(port, code, font, incoming=None, *, interactive=False):
    def http(method, path, body=None, *, key=code, length=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=75)
        headers = {"X-Kindle-Code": key}
        if length is not None:
            headers["Content-Length"] = str(length)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def path(kind, name, manifest):
        query = dict(kind=kind, name=name)
        if manifest is not None:
            query["parts"] = json.dumps(manifest, ensure_ascii=False)
        return "/upload?" + urlencode(query)

    def send(kind, name, data, manifest=None, expected=200, **kwargs):
        status, body = http("POST", path(kind, name, manifest), data, **kwargs)
        assert status == expected, (kind, name, status, body[:160])
        return json.loads(body) if status == 200 else None

    status, page = http("GET", "/", key="")
    assert status == 200 and code.encode() not in page
    for kind in ("books", "fonts", "dictionary", "sources", "wallpapers"):
        assert f'data-kind="{kind}"'.encode() in page
    send("wallpapers", NAME, b"no", key="wrong", expected=403)
    send("wallpapers", "../bad.png", PNG, expected=400)
    send("wallpapers", "bad.png", b"not an image", expected=422)
    send("wallpapers", "bad.jpg", PNG, expected=422)
    send("wallpapers", "large.png", b"", length=(8 << 20)+1, expected=413)
    send("books", NAME, PNG, expected=415)
    send("fonts", "bad.ttf", b"not a font", expected=422)
    send("fonts", "large.ttf", b"", length=(64 << 20)+1, expected=413)
    send("fonts", "LXGWWenKai-Regular.ttf", font, expected=422)
    send("dictionary", "bad.txt", b"not dictionary data\n", expected=422)
    send("dictionary", "single.ifo", b"ifo", expected=400)
    send("dictionary", *bundle(True, "idx.gz"), expected=400)
    send("dictionary", *bundle(True, "syn"), expected=422)
    name, data, parts = bundle(False)
    send("dictionary", name, data[:-1], parts, expected=400)
    send("dictionary", name, data, [parts[0], parts[0], *parts[2:]], expected=400)
    send("dictionary", name, data, [dict(parts[0], name="另一部.syn"), *parts[1:]], expected=400)

    if incoming is not None:
        # Interrupt a complete-looking set partway through its last file.
        with socket.create_connection(("127.0.0.1", port), timeout=3) as stream:
            target = path("dictionary", name, parts)
            stream.sendall((f"POST {target} HTTP/1.1\r\nHost: localhost\r\n"
                            f"Content-Length: {len(data)}\r\nX-Kindle-Code: {code}\r\n\r\n").encode()
                           + data[:-1])
            wait_for(lambda: any(p.is_dir() for p in incoming.iterdir()))
        wait_for(lambda: not list(incoming.iterdir()))
        assert not (incoming.parents[1] / "dictionaries/index.json").exists()

    assert send("wallpapers", NAME, PNG) == {"wallpapers": 1}
    send("wallpapers", NAME, PNG, expected=409)
    assert send("fonts", "远山.ttf", font) == {"fonts": 1}
    send("fonts", "远山.ttf", font, expected=409)
    assert send("dictionary", "潮汐.txt", TEXT)["entries"] == 1
    send("dictionary", "潮汐.txt", TEXT, expected=409)
    for wide in (False, True):
        result = send("dictionary", *bundle(wide))
        assert result["entries"] >= 3 and result["dictionaries"] == 1, result
    assert send("books", "潮汐.txt", "第一章 夜\n海边的微风。".encode()) == {"added": True}
    rules = [{"bookSourceName": "样本", "bookSourceUrl": "https://demo.invalid"}]
    if interactive:
        send("sources", "样本.json", json.dumps(rules).encode(), expected=422)
    assert send("sources", "样本.json", json.dumps(rules).encode())["sources"] == 1
    assert http("POST", "/finish")[0] == 204


def verify(read, font):
    assert read(Path("fonts/远山.ttf")) == font
    assert read(Path("kindle-legado/inbox/wallpapers") / NAME) == PNG
    dictionaries = STATE / "dictionaries"
    catalog = json.loads(read(dictionaries / "index.json"))["installed"]
    assert [(d["name"], d["enabled"]) for d in catalog] == [("港口", True), ("航海", True), ("潮汐", True)]
    for entry in catalog:
        raw = read(dictionaries / entry["file"])
        assert raw.startswith(b"KLD1") and ("海水".encode() if entry["count"] == 1 else b"beacon") in raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path)
    parser.add_argument("font", type=Path, help="Local, valid TTF fixture")
    args = parser.parse_args()
    font = args.font.read_bytes()
    assert __debug__ and not os.getenv("KL_LOCAL_BOOKS") and not os.getenv("KL_UPLOAD_FIREWALL")
    with TemporaryDirectory(prefix="kl-wifi-resources-") as path:
        root = Path(path)
        state = root / STATE
        state.mkdir(parents=True)
        incoming = state / "books/.wifi-upload"
        command = [str(args.worker.resolve()), str(state)]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as worker:
            try:
                worker.stdin.write(LAUNCH)
                worker.stdin.close()
                assert select.select([worker.stdout], [], [], 15)[0]
                ready = json.loads(worker.stdout.readline())
                address = urlsplit(ready["address"])
                assert address.hostname == "127.0.0.1"
                exercise(address.port, ready["code"], font, incoming)
                assert worker.wait(timeout=10) == 0
                assert json.loads(worker.stdout.readline()) == {"ok": True, "result": COUNTS}
            finally:
                if worker.poll() is None:
                    worker.terminate()
        verify(lambda name: (root / name).read_bytes(), font)
        assert not incoming.exists()
        assert len(list((root / "fonts").iterdir())) == 1
        assert len(list((root / "kindle-legado/inbox/wallpapers").iterdir())) == 1
        assert len(list((state / "dictionaries").iterdir())) == 4
        shelf = request(command, "shelf")
        assert shelf["ok"] and len(shelf["result"]) == 1, shelf
        print("PASS Wi-Fi multi-category transfer, names, cancellation, StarDict, RGBA and shelf isolation")


if __name__ == "__main__":
    main()
