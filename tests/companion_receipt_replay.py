"""Loopback test of Android receipts. Never open the challenge's site."""
import argparse
from contextlib import contextmanager, closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import select
import socket
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from browser_authorize_replay import BITS, SITE, portal


@contextmanager
def interactive_portal(command, mode):
    request = dict(op="authorize_browser", address="127.0.0.1", netmask="255.0.0.0",
                   mode=mode, url=SITE)
    if mode == "scan":
        request["qr"] = BITS
    env = os.environ.copy()
    env.pop("KL_UPLOAD_FIREWALL", None)
    reader, sidecar = socket.socketpair()
    with reader, sidecar:
        reader.settimeout(5)
        # Match native/worker.c. The private socket is distinct from stdin
        # (the request) and stdout (portal readiness and completion).
        fd = sidecar.fileno()
        args = ["/bin/sh", "-c", f'exec 3<&{fd}; exec "$@"',
                "companion-portal", *command, "--interactive"]
        with subprocess.Popen(args, pass_fds=(fd,), env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            sidecar.close()
            try:
                child.stdin.write(json.dumps(request).encode())
                child.stdin.close()
                assert select.select([child.stdout], [], [], 10)[0], "portal did not start"
                ready = json.loads(child.stdout.readline())
                assert "address" in ready and "code" in ready, "worker could not start a loopback portal"
                address = urlsplit(ready["address"])
                assert address.scheme == "http" and address.hostname == "127.0.0.1" and address.port

                def post(path, **headers):
                    headers.setdefault("X-Kindle-Code", ready["code"])
                    headers.setdefault("Origin", ready["address"])
                    client = HTTPConnection(address.hostname, address.port, timeout=25)
                    client.request("POST", path, headers=headers)
                    return client

                yield reader, post
                assert child.wait(timeout=5) == 0
                assert json.loads(child.stdout.read()) == {"ok": True, "result": {"confirmed": True}}
                assert reader.recv(1) == b"", "unexpected second verdict request"
            finally:
                if child.poll() is None:
                    child.kill()


def receipt(command, mode, answer, expected):
    with interactive_portal(command, mode) as (reader, post):
        headers = {"X-Kindle-Receipt": "1"}
        with closing(post("/confirm", **headers)) as denied:
            assert denied.getresponse().status == 403, "accepted before pairing"
        with closing(post("/challenge")) as challenge:
            response = challenge.getresponse()
            assert response.status == 200 and json.loads(response.read())["mode"] == mode
        with closing(post("/confirm", **headers, **{"X-Kindle-Code": "invalid"})) as denied:
            assert denied.getresponse().status == 403
        assert not select.select([reader], [], [], 0)[0], "invalid request resumed login"
        with closing(post("/confirm", **headers)) as client:
            assert reader.recv(1) == b"?"
            assert not select.select([client.sock], [], [], 0)[0], "confirmation alone sent a verdict"
            if answer is not None:
                if answer:
                    reader.sendall(answer)
                reader.shutdown(socket.SHUT_WR)  # close_portal also closes after sending a verdict
            response = client.getresponse()
            assert response.status == 200 and "no-store" in response.headers["Cache-Control"]
            assert json.loads(response.read()) == {"result": expected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path)
    parser.add_argument("--timeout", action="store_true", help="also wait for a silent reader")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="kindle-companion-") as temporary:
        command = [args.worker.resolve(), Path(temporary) / "state"]
        for mode, answer, expected in [("web", b"Y", "verified"), ("scan", b"Y", "verified"),
                                      ("web", b"P", "siteSessionRequired"), ("web", b"N", "unverified"),
                                      ("web", b"!", "unknown"), ("scan", b"", "unknown")]:
            receipt(command, mode, answer, expected)
        if args.timeout:
            receipt(command, "web", None, "unknown")
        # Old portals, manual code entry and ordinary browser notifications
        # return 204. None may wait for or fabricate a login result.
        with portal(command, "web", False) as (_, http, _):
            assert http("/challenge")[0] == 200
            assert http("/confirm", **{"X-Kindle-Receipt": "1"})[0] == 204
        for mode, headers in [("code", {"X-Kindle-Receipt": "1"}), ("web", {}), ("scan", {})]:
            with interactive_portal(command, mode) as (_, post):
                with closing(post("/challenge")) as challenge:
                    assert challenge.getresponse().status == 200
                with closing(post("/confirm", **headers)) as client:
                    response = client.getresponse()
                    assert response.status == 204 and response.read() == b""
    print("Companion receipts passed: pairing, private verdicts, missing reader and 204 fallback")


if __name__ == "__main__":
    main()
