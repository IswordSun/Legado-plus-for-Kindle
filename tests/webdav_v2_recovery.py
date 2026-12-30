"""Exercise V1 recovery with production host workers and a disposable loopback DAV."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

from android_webdav_guest import BASE, V1, PROGRESS, LIBRARY, RESOURCES, NAME, RAW, URL, Dav, server
from webdav_v2_replay import Legacy, check_v2

ORIGINAL = "/dav/legado/books/" + NAME + ".txt"
NEW = BASE + "Books/" + NAME + ".txt"
HASH = URL[8:]


class Unavailable(Dav):
    def dispatch(self, path, body):
        if path == self.server.block and self.command == "PUT":
            return self.reply(503)
        return super().dispatch(path, body)


def store(dav, path, data):
    dav.collections.add(path.rsplit("/", 1)[0]+"/")
    dav.files[path] = data
    dav.etags[path] = "revision-" + sha256(data).hexdigest()


def verify(dav, old):
    assert all(dav.files[path] == data for path, data in old.items())
    assert all(m not in ("PUT", "MKCOL", "DELETE", "MOVE") or p.startswith(BASE)
               for m, p, _ in dav.calls[dav.started:])


def case(root, old_worker, new_worker, case):
    with server(True) as dav:
        original = Legacy(root / "seed", old_worker, dav.url)
        binding, _ = original.seed()
        if case == "legacy-hash":
            for path in (ORIGINAL, V1 + "book_file_"+HASH+".json"):
                del dav.files[path], dav.etags[path]
            store(dav, V1+"files_v1/"+HASH+".txt", RAW)
        if case == "collision":
            store(dav, NEW, b"Keep this unrelated book")
        dav.RequestHandlerClass = Unavailable
        dav.block = ""
        dav.allow_copy = case != "no-copy"
        old = dict(dav.files)
        dav.started = len(dav.calls)
        new = Legacy(root / "first", new_worker, dav.url)
        if case in ("split", "damaged-old", "damaged-v2"):
            if case == "split":
                dav.block = PROGRESS
            elif case == "damaged-old":
                store(dav, V1+"library_v1.json", b'{"version":1,"books":')
            else:
                store(dav, LIBRARY, b'{"version":999,"books":{}}')
            reply = new.reply("sync_webdav", config=new.config, progress=new.progress, shelf_data=True)
            assert not reply["ok"] or reply["result"]["status"] != "synced", reply
            assert PROGRESS not in dav.files
            if case == "split":
                assert LIBRARY in dav.files and json.loads(dav.files[RESOURCES])["pending"][HASH] == NAME
                dav.block = ""
                verify(dav, old)
            elif case == "damaged-old":
                assert LIBRARY not in dav.files
                store(dav, V1+"library_v1.json", old[V1+"library_v1.json"])
            else:
                assert dav.files[LIBRARY] == b'{"version":999,"books":{}}'
                del dav.files[LIBRARY], dav.etags[LIBRARY]
            new = Legacy(root / "rescue", new_worker, dav.url)
        if case == "wrong-bytes":
            store(dav, ORIGINAL, RAW + b"damaged")
            reply = new.sync()
            assert reply["migrationPending"], reply
            queue = json.loads(dav.files[RESOURCES])
            assert HASH not in queue["books"] and HASH in queue["pending"]
            store(dav, ORIGINAL, RAW)
        if case == "existing-client":
            new = Legacy(root / "seed", new_worker, dav.url)
        new.receive()
        new.assert_position(0)
        assert len(new.marks()) == 2
        verify(dav, old)
        if case in ("wrong-bytes", "collision"):
            path = json.loads(dav.files[RESOURCES])["books"][HASH]
            assert path == NAME+"-"+HASH[:12]+".txt"
            assert dav.files[BASE+"Books/"+path] == RAW
        else:
            check_v2(dav, binding)
        if case in ("split", "existing-client"):
            assert ("COPY", quote(ORIGINAL), 201) in dav.calls
            assert ("GET", quote(ORIGINAL), 200) not in dav.calls[dav.started:]
        if case == "no-copy":
            assert ("COPY", quote(ORIGINAL), 405) in dav.calls and ("GET", quote(ORIGINAL), 200) in dav.calls
        if case == "collision":
            assert dav.files[NEW] == b"Keep this unrelated book"
        # After a successful migration no further updates, old or new, are needed.
        new.sync()
        mark = len(dav.calls)
        new.sync()
        writes = [t for t in dav.calls[mark:] if t[0] in ("PUT","COPY","MKCOL")]
        assert not writes, writes
        print("PASS",case,flush=True)


if __name__ == "__main__":
    for scenario in sys.argv[3:] or ("split", "damaged-old", "damaged-v2", "no-copy", "collision",
                                    "wrong-bytes", "legacy-hash", "existing-client"):
        with TemporaryDirectory() as root:
            case(Path(root), *sys.argv[1:3], scenario)
