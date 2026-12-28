"""Exercise the browser handoff over loopback. Never follow the fictional website link."""
import argparse
import base64
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import select
import socket
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


SITE = "https://accounts.example.invalid/auth?x=42"
BITS = "1001000" * 63


@contextmanager
def portal(command, mode, cancel):
    request = dict(op="authorize_browser", address="127.0.0.1", netmask="255.0.0.0",
                   mode=mode, url=SITE)
    if mode == "scan":
        request["qr"] = BITS
    # Never touch the host's firewall, including when run from a device test shell.
    env = os.environ.copy()
    env.pop("KL_UPLOAD_FIREWALL", None)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=env, text=True) as worker:
        try:
            worker.stdin.write(json.dumps(request))
            worker.stdin.close()
            assert select.select([worker.stdout], [], [], 10)[0], "portal did not start"
            ready = json.loads(worker.stdout.readline())
            address = urlsplit(ready["address"])
            assert address.scheme == "http" and address.hostname == "127.0.0.1" and address.port
            code = ready["code"]
            assert len(code) == 8 and code.isascii() and code.isdecimal()

            def http(path, key=code, data=None, **headers):
                conn = HTTPConnection(address.hostname, address.port, timeout=5)
                headers.setdefault("Origin", ready["address"])
                if key is not None:
                    headers["X-Kindle-Code"] = key
                try:
                    conn.request("GET" if path == "/" else "POST", path, body=data, headers=headers)
                    response = conn.getresponse()
                    return response.status, response.headers, response.read()
                finally:
                    conn.close()

            yield worker, http, code
            assert worker.wait(timeout=5) == 0
            result = json.loads(worker.stdout.readline())
            assert result == {"ok": True, "result": {"confirmed": not cancel}}
            assert not worker.stdout.read()
            with socket.socket() as probe:
                probe.settimeout(1)
                assert probe.connect_ex((address.hostname, address.port)) != 0, "portal still open"
        finally:
            if worker.poll() is None:
                worker.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="kindle-browser-login-") as temporary:
        command = [args.worker.resolve(), Path(temporary) / "state"]
        for mode, cancel in (("scan", False), ("web", False), ("code", False), ("code", True)):
            with portal(command, mode, cancel) as (worker, http, code):
                status, headers, page = http("/", None)
                assert status == 200 and "no-store" in headers["Cache-Control"]
                assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
                assert code.encode() not in page and b"accounts.example.invalid" not in page
                assert b'type="password"' not in page and b'type="file"' not in page
                if mode == "scan":
                    assert http("/upload?name=demo.txt")[0] == 404
                    assert http("/finish")[0] == 404
                    assert 400 <= http("/confirm")[0] < 500
                    for kwargs in [dict(key=None), dict(key=code[:-1] + str((int(code[-1])+1) % 10)),
                                   dict(Host="other.example.invalid"), dict(Origin="https://other.example.invalid")]:
                        status, _, body = http("/challenge", **kwargs)
                        assert 400 <= status < 500 and SITE.encode() not in body
                status, headers, body = http("/challenge")
                assert status == 200 and "no-store" in headers["Cache-Control"]
                challenge = json.loads(body)
                assert challenge["url"] == SITE and challenge["host"] == urlsplit(SITE).netloc
                assert challenge["mode"] == mode and code.encode() not in body
                if mode == "scan":
                    assert challenge["size"] == 21
                    assert base64.b64decode(challenge["qr"], validate=True) == bytes(map(int, BITS))
                assert http("/confirm", data=b"not-accepted")[0] == 403
                assert 400 <= http("/confirm", Origin="https://other.example.invalid")[0] < 500
                if cancel:
                    worker.terminate()
                else:
                    assert http("/confirm")[0] == 204
        with portal(command, "web", True) as (_, http, _):
            for _ in range(5):
                assert http("/challenge", "invalid")[0] == 403
    print("Browser portal passed: scan, web, code, cancellation, access checks and shutdown")


if __name__ == "__main__":
    main()
