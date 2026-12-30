"""Test resource consent and interruption handling with a host worker and local WebDAV only."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from android_webdav_guest import Dav, PASSWORD, USER, server
from source_replay import request

BASE = "/dav/kindle-legado/legado/"
DICTS = BASE + "reading_dictionaries_v1.json"
FONTS = BASE + "reading_fonts_v1.json"
FILES = BASE + "files_v1/"


class ChangeDuringTransfer(Dav):
    def dispatch(self, path, body):
        http = self.server
        if http.intercept and http.intercept[:2] == (self.command, path):
            _, _, callback = http.intercept
            http.intercept = None
            callback()
        super().dispatch(path, body)


def exercise(root, worker, http):
    http.intercept = None
    http.RequestHandlerClass = ChangeDuringTransfer
    config = root / "inbox" / "webdav.json"
    flags = config.with_name("webdav-sync.json")
    state = root / "data" / "source-state"
    words = config.parent / "dictionaries"
    words.mkdir(parents=True)
    state.mkdir(parents=True)
    account = dict(url=http.url, username=USER, password=PASSWORD, allowHttp=True)

    def configure(**updates):
        config.write_text(json.dumps({**account, **updates}))

    def enable(active):
        flags.write_text(json.dumps(dict(library=False, annotations=False, shelfData=False, dictionaries=active)))

    def call(op, good=True, **fields):
        response = request([worker, state], op, **fields)
        assert response["ok"] == good, response
        return response.get("result")

    def publish():
        return call("publish_webdav_books", config=str(config))["resources"]["status"]

    def browse(**params):
        return call("webdav_resources", config=str(config), kind="dictionaries", **params)

    configure()
    enable(False)
    assert browse()["status"] == "disabled" and not http.calls
    for name in ("Earth", "Ocean"):
        (words / (name + ".tsv")).write_text(name + "\t" + name + " description\n")
    for item in call("dictionary", action="browse")["items"]:
        call("dictionary", action="import", id=item["id"])
    assert len(call("dictionary", action="list")["items"]) == 2

    enable(True)
    for change in (lambda: enable(False), lambda: configure(username="other"),
                   lambda: configure(autoSync=False)):
        http.intercept = ("GET", DICTS, change)
        assert publish() == "failed" and http.intercept is None
        assert not http.files
        enable(True)
        configure()
    print("PASS no upload after opt-out, account change or automatic sync being disabled during list fetch")

    # A catalog conflict should not send both dictionary files a second time.
    def conflict_once():
        http.stale.add(DICTS)
    http.intercept = ("PUT", DICTS, conflict_once)
    assert publish() == "synced" and http.intercept is None
    items = json.loads(http.files[DICTS])["items"]
    assert len(items) == 2
    assert sum(m == "PUT" and p.startswith(FILES) for m, p, _ in http.calls) == 2
    assert all(p != FONTS for _, p, _ in http.calls)
    assert all(row["installed"] for row in browse()["items"])
    print("PASS conflict reuses verified uploads without re-sending them")

    # Simulate a process that completed its file PUT but never wrote the catalog.
    digest = next(iter(items))
    path = FILES + digest + ".kld"
    original = http.files[path]
    assert sha256(original).hexdigest() == digest
    del http.files[DICTS], http.etags[DICTS]
    http.files[path] = bytes([original[0] ^ 1]) + original[1:]
    assert publish() == "failed" and DICTS not in http.files
    assert http.files[path] != original
    http.files[path] = original
    start = len(http.calls)
    assert publish() == "synced" and json.loads(http.files[DICTS])["items"] == items
    assert ("GET", path, 200) in http.calls[start:]
    assert not any(m == "PUT" and p.startswith(FILES) and code < 300 for m, p, code in http.calls[start:])
    print("PASS orphaned uploads validated before reuse, damaged objects never published or overwritten")

    # Simulate a new device, never drag the original local dictionary IDs across.
    state = root.parent / "client" / "kindle-legado" / "data" / "source-state"
    state.mkdir(parents=True)
    for change in (lambda: enable(False), lambda: configure(username="other")):
        http.intercept = ("GET", path, change)
        browse(id=digest, good=False)
        assert http.intercept is None
        assert not call("dictionary", action="list")["items"]
        enable(True)
        configure()
    assert browse(id=digest)["status"] == "installed"
    assert len(call("dictionary", action="list")["items"]) == 1
    print("PASS interrupted consent prevents installation, fresh explicit tap recovers")

    original = http.files[DICTS]
    for version, entries in (
        (2, items),
        (1, {"invalid": items[digest]}),
        (1, {digest: {**items[digest], "name": "line\nbreak"}}),
        (1, {digest: {**items[digest], "format": "ttf"}}),
        (1, {digest: {**items[digest], "bytes": 1 << 32}}),
        (1, {f"{n:064x}": items[digest] for n in range(257)}),
    ):
        http.files[DICTS] = json.dumps(dict(version=version, items=entries)).encode()
        before = len(http.calls)
        browse(good=False)
        assert not any(path.startswith(FILES) for _, path, _ in http.calls[before:])
        assert len(call("dictionary", action="list")["items"]) == 1
    http.files[DICTS] = original
    assert len(browse()["items"]) == 2
    print("PASS malformed catalogs rejected without downloading or altering installed files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder, server(nutstore=True) as dav:
        exercise(Path(folder) / "kindle-legado", args.worker.resolve(), dav)
