"""Check the shared shelf_data_v1 byte limit in the disposable Android lab.

The only DAV fixture is loopback, all rules are synthetic and all large payloads
stay in memory. The app uses its normal Android parsing and upload code.
"""
from base64 import b64encode
import json

from android_groups_faults import replace, scopes
from android_groups_replay import SHELF, android, initialize, organize, phone
from android_companion_replay import reverse
from android_webdav_guest import Dav, PASSWORD, USER, server
from source_replay import make_sources

MIB = 1024 * 1024
LIMIT = 16 * MIB


class LargeShelfDav(Dav):
    def do_PUT(self):
        # The shared fixture caps every request at 1 MiB. Keep its auth,
        # locking and conditional writes, extending only this exact resource.
        if self.path != SHELF:
            return super().do_PUT()
        self.event(self.command)
        expected = "Basic " + b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if self.headers.get("Authorization") != expected:
            return self.reply(401, **{"WWW-Authenticate": 'Basic realm="local test"'})
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            return self.reply(400)
        if not 0 <= length <= LIMIT:
            return self.reply(413)
        body = self.rfile.read(length)
        if len(body) != length:
            return self.reply(400)
        with self.server.lock:
            self.dispatch(SHELF, body)


def rules(size):
    """Generate a real object of the exact UTF-8 byte count, not whitespace padding."""
    sources = {}
    marker = b"__JS_COMMENT__"
    count = max(1, size // (128 * 1024))
    for i in range(count):
        rule = make_sources(f"https://example.test/{i}")[0]
        rule["bookSourceName"] = f"灯塔 · {i}"
        rule["jsLib"] = r'function title() { return "书架 } \" { "; } /*__JS_COMMENT__*/'
        rule["extra"] = [True, None, 18446744073709551614]
        sources[rule["bookSourceUrl"]] = rule
    raw = json.dumps(sources, ensure_ascii=False, indent=2).encode()
    assert raw.count(marker) == count
    width, rest = divmod(size - len(raw) + count * len(marker), count)
    assert width > 0
    block = b"x" * width
    raw = raw.replace(marker, block + b"y" * rest, 1).replace(marker, block)
    assert len(raw) == size
    return raw


def install(dav, org, size, *, sources_first=False):
    data = json.dumps(org, ensure_ascii=False, separators=(",", ":")).encode()
    left, right = b'{"organization":' + data + b',"sources":', b'}'
    if sources_first:
        left, right = b'{"sources":', b',"organization":' + data + b'}'
    raw = rules(size - len(left) - len(right))
    with dav.lock:
        replace(dav, left + raw + right)
    assert len(dav.files[SHELF]) == size
    return raw


def refused(dav, detail, groups):
    old, tag = dav.files[SHELF], dav.etags[SHELF]
    start = len(dav.calls)
    status = phone(dav, "sync", expect=False)["status"]
    assert "分组未同步" in status and detail in status, status
    # A 413 from the fixture would be a failure: the client must not try a PUT.
    assert dav.calls[start:] == [("GET", SHELF, 200)], dav.calls[start:]
    assert (dav.files[SHELF], dav.etags[SHELF]) == (old, tag)
    android(dav, groups)


def run(dav):
    dav.RequestHandlerClass = LargeShelfDav
    scopes(dav)
    local = organize(dav, "create", name="本机")["movedTo"]
    org = json.loads(dav.files[SHELF])["organization"]
    peer = "a" * 32
    org["groups"][peer] = {"revision": 1, "value": "云端"}

    # The two-character names occupy the same number of UTF-8 bytes. This
    # tests the inclusive boundary on both GET and PUT, even after the rename.
    for size, name in ((5 * MIB, "夜读"), (LIMIT, "行旅")):
        raw = install(dav, org, size, sources_first=size == LIMIT)
        start = len(dav.calls)
        organize(dav, "rename", group=local, name=name)
        assert dav.calls[start:] == [("GET", SHELF, 200), ("PUT", SHELF, 204)], dav.calls[start:]
        assert raw in dav.files[SHELF] and len(dav.files[SHELF]) == size
        org = json.loads(dav.files[SHELF])["organization"]
        assert org["groups"][local]["value"] == name
        assert org["groups"][peer] == {"revision": 1, "value": "云端"}
        android(dav, {local: (name, set(), False), peer: ("云端", set(), False)})
        print("PASS merged", size, "bytes, source rules and JS preserved byte-for-byte", flush=True)

    pending = organize(dav, "create", name="待合并", local=True)["movedTo"]
    expected = {local: ("行旅", set(), False), peer: ("云端", set(), False),
                pending: ("待合并", set(), False)}
    refused(dav, "16 MiB", expected)
    install(dav, org, LIMIT + 1)
    refused(dav, "上限", expected)
    print("PASS rejected oversized merge and 16 MiB + 1 byte GET without writing", flush=True)

    raw = install(dav, org, LIMIT - 1024)
    start = len(dav.calls)
    phone(dav, "sync")
    assert raw in dav.files[SHELF] and LIMIT - 1024 < len(dav.files[SHELF]) <= LIMIT
    assert json.loads(dav.files[SHELF])["organization"]["groups"][pending]["value"] == "待合并"
    phone(dav, "sync")
    assert dav.calls[start:] == [("GET", SHELF, 200), ("PUT", SHELF, 204),
                                 ("GET", SHELF, 200)], dav.calls[start:]
    android(dav, expected)
    print("PASS pending group published once after recovery, no duplicate PUT", flush=True)


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        run(dav)
