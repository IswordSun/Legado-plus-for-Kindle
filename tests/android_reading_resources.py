"""Only generated accounts, local PW2/PW3/Voyage guests and the disposable LegadoLab AVD."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path

from android_groups_replay import PACKAGE, initialize, phone, reverse, server
from android_webdav_guest import device
from android_wifi_transfer import ANDROID, receive, adb
from android_words_replay import words

BASE = "/dav/kindle-legado/legado/"
FILES = BASE + "files_v1/"
FONTS, DICTS = (BASE + "reading_" + k + "_v1.json" for k in ("fonts", "dictionaries"))


def connect(http, **options):
    defaults = dict(auto=False, library=False, groups=False, annotations=False, stats=False)
    return phone(http, "connect", **{**defaults, **options})


def catalog(http, domain):
    doc = json.loads(http.files[domain])
    assert doc["version"] == 1
    for key, item in doc["items"].items():
        data = http.files[FILES + key + "." + item["format"]]
        assert key == sha256(data).hexdigest() and len(data) == item["bytes"]
    return doc["items"]


def bodies(http, start):
    return [(method, path, code) for method, path, code in http.calls[start:]
            if path.startswith(FILES) and path != FILES and method in ("GET", "PUT")]


class Reader:
    def __init__(self, guest):
        self.guest = guest
        self.root = guest.root + "/kindle-legado"
        self.config = self.root + "/inbox/webdav.json"
        self.settings = self.root + "/inbox/webdav-sync.json"
        self.state = self.root + "/data/source-state"
        guest.run(f"mkdir -p {self.root}/inbox/dictionaries {self.state} {guest.root}/fonts; "
                  f"cp {guest.config} {self.config}")

    def enable(self, **flags):
        self.guest.write(self.settings, dict(library=False, annotations=False, shelfData=False, **flags))

    def call(self, op, *, good=True, **args):
        request = json.dumps(dict(op=op, **args)).encode()
        reply = json.loads(self.guest.run(f"{self.guest.root}/worker {self.state}", request))
        assert reply["ok"] == good, (op, reply)
        return reply.get("result")

    def sync(self, **flags):
        return self.call("sync_webdav", config=self.config, progress=self.guest.progress,
                         shelf_data=True, **flags)

    def browse(self, kind, **fields):
        return self.call("webdav_resources", config=self.config, kind=kind, **fields)

    def all_items(self):
        return [item for category in ("fonts", "dictionaries") for item in self.browse(category)["items"]]

    def add_dict(self, name, body):
        assert name.isascii() and name.isalpha()
        self.guest.run(f"cat > {self.root}/inbox/dictionaries/{name}.tsv", body.encode())
        rows = self.call("dictionary", action="browse")["items"]
        key, = [row["id"] for row in rows if row["name"] == name+".tsv"]
        self.call("dictionary", action="import", id=key)


def android_files():
    initialize()
    font = (ANDROID / "app/src/main/assets/fonts/LegadoRareHan.ttf").read_bytes()
    with receive() as send:
        send("connect")
        send("fonts", ("远山字体.ttf", font))
        send("dictionary", ("岛屿.tsv", "远行\t去往遥远的地方\n晨光\t清晨的阳光\n".encode()))
    return font


def replay(http, readers, font):
    http.body_limit = 8 << 20
    mark = len(http.calls)
    connect(http, stats=True)
    for reader in readers:
        assert all(reader.browse(k)["status"] == "disabled" for k in ("fonts", "dictionaries"))
    assert not any(p in (FONTS, DICTS) for _, p, _ in http.calls[mark:])
    assert not bodies(http, mark)
    print("PASS default off, neither side touches resource catalogs")

    http.stale_once(FONTS)
    mark = len(http.calls)
    connect(http, fonts=True)
    assert not any(p == DICTS for _, p, _ in http.calls[mark:])
    font_id, = catalog(http, FONTS)
    assert font_id == sha256(font).hexdigest()
    assert bodies(http, mark) == [("PUT", FILES + font_id + ".ttf", 201)]
    mark = len(http.calls)
    connect(http, dictionaries=True)
    assert not any(p == FONTS for _, p, _ in http.calls[mark:])
    dict_id, = catalog(http, DICTS)
    assert bodies(http, mark) == [("PUT", FILES + dict_id + ".kld", 201)]
    print("PASS Android opt-in separately, CAS retry without duplicate file")

    # A missing catalog must not turn an unverified file into a downloadable entry.
    file_path = FILES + dict_id + ".kld"
    original = http.files[file_path]
    del http.files[DICTS], http.etags[DICTS]
    http.files[file_path] = original[:-1] + bytes([original[-1] ^ 1])
    connect(http, dictionaries=True, expect=False)
    assert DICTS not in http.files and http.files[file_path] != original
    http.files[file_path] = original
    mark = len(http.calls)
    connect(http, dictionaries=True)
    assert list(catalog(http, DICTS)) == [dict_id]
    assert bodies(http, mark) == [("PUT", file_path, 412), ("GET", file_path, 200)]
    print("PASS Android refuses damaged orphans, references only verified files after interruption")

    for name, reader in zip(("PW2", "KPW3", "KV"), readers):
        reader.enable(fonts=True)
        mark = len(http.calls)
        assert reader.sync()["resources"]["fonts"]["uploaded"] == 0
        assert len(reader.browse("fonts")["items"]) == 1
        assert reader.browse("dictionaries")["status"] == "disabled"
        reader.browse(id=dict_id, kind="dictionaries", good=False)
        assert not any(p == DICTS for _, p, _ in http.calls[mark:])
        reader.enable(fonts=True, dictionaries=True)
        assert reader.sync()["resources"]["status"] == "synced"
        rows = reader.all_items()
        assert len(rows) == 2 and not any(r["installed"] for r in rows), rows
        assert not bodies(http, mark), bodies(http, mark)
        assert not reader.call("dictionary", action="list")["items"]
        for key, suffix, kind in [(dict_id, ".kld", "dictionaries"), (font_id, ".ttf", "fonts")]:
            mark = len(http.calls)
            assert reader.browse(id=key, kind=kind)["status"] == "installed"
            assert reader.browse(id=key, kind=kind)["status"] == "installed"
            assert bodies(http, mark) == [("GET", FILES + key + suffix, 200)]
        mark = len(http.calls)
        assert all(row["installed"] for row in reader.all_items())
        assert reader.sync()["resources"]["status"] == "synced"
        assert not bodies(http, mark)
        item, = reader.call("dictionary", action="list")["items"]
        assert item["name"] == "岛屿" and item["count"] == 2
        assert reader.guest.run(f"cat {reader.guest.root}/fonts/*.ttf") == font
        print("PASS", name, "Android files listed, exactly one GET per tap, correct font and dictionary")

    origin = readers[0]
    origin.add_dict("Voyage", "白帆\t临海升起的帆\n")
    # A distinct valid face for the other direction. Give each excluded
    # path a distinct body too so hash deduplication cannot hide a bad scan.
    other = font + b"\0\0\0\0"
    origin.guest.run(f"cat > {origin.guest.root}/fonts/Cliffs.ttf", other)
    origin.guest.run(f"cd {origin.guest.root}/fonts; mkdir -p nested; "
                     "for f in NotoEmoji.ttf nested/Other.ttf .Hidden.ttf LinkTarget; do "
                     "cp Cliffs.ttf $f; echo $f >> $f; done; ln -s LinkTarget Link.ttf; "
                     "echo invalid-font-data > Bad.ttf")
    mark = len(http.calls)
    assert origin.sync(background=True, checkpoint=True)["status"] == "no_content"
    assert origin.sync(background=True)["resourcesPending"]
    assert not bodies(http, mark)
    http.stale_once(DICTS)
    status = origin.call("publish_webdav_books", config=origin.config)
    assert status["resources"]["status"] == "synced", status
    assert {v["name"] for v in catalog(http, DICTS).values()} == {"岛屿", "Voyage"}
    assert {v["name"] for v in catalog(http, FONTS).values()} == {"远山字体", "Cliffs"}
    key, = set(catalog(http, DICTS)) - {dict_id}
    other_id = sha256(other).hexdigest()
    assert len(bodies(http, mark)) == 2
    print("PASS PW2 idle uploader, no body on checkpoint or shelf pass, conflict, local font exclusions")

    mark = len(http.calls)
    connect(http, fonts=True, dictionaries=True)
    for k, remote in (("fonts", other_id), ("dictionaries", key)):
        items = phone(http, "resources", kind=k)["result"]
        assert {i["id"] for i in items if not i["installed"]} == {remote}
    assert not bodies(http, mark)
    assert len(words(http, "catalog")["items"]) == 1
    for k, remote, suffix in (("fonts", other_id, ".ttf"), ("dictionaries", key, ".kld")):
        path = FILES + remote + suffix
        original = http.files[path]
        http.files[path] = original[:-1] + bytes([original[-1] ^ 1])
        phone(http, "resources", expect=False, kind=k, hash=remote)
        readers[1].browse(kind=k, id=remote, good=False)
        assert not any(i["installed"] and i["id"] == remote for i in readers[1].browse(k)["items"])
        http.files[path] = original
        mark = len(http.calls)
        for _ in range(2):
            assert all(r["installed"] for r in phone(http, "resources", kind=k, hash=remote)["result"])
        assert bodies(http, mark) == [("GET", path, 200)]
    assert "临海升起的帆" in words(http, "lookup", term="白帆")["card"]["meaning"]
    assert "去往遥远" in words(http, "lookup", term="远行")["card"]["meaning"]
    assert "Cliffs" in adb("shell", "-T", "run-as", PACKAGE, "cat", "shared_prefs/local-fonts.xml").decode()
    print("PASS PW2 → Android, damaged bodies refused, retry, both dictionaries searchable")
    # Even if the transport and SHA-256 both check out, a bad KLD index
    # must not be installed. Keep every pre-existing lookup available.
    bad = bytearray(http.files[FILES + key + ".kld"])
    bad[-16] ^= 1
    damaged_id = sha256(bad).hexdigest()
    blob = FILES + damaged_id + ".kld"
    prior = http.files[DICTS]
    http.files[blob] = bytes(bad)
    http.etags[blob] = "revision-" + damaged_id
    doc = json.loads(prior)
    doc["items"][damaged_id] = dict(name="Broken Index", format="kld", bytes=len(bad))
    http.files[DICTS] = json.dumps(doc).encode()
    phone(http, "resources", expect=False, kind="dictionaries", hash=damaged_id)
    readers[1].browse(kind="dictionaries", id=damaged_id, good=False)
    assert len(words(http, "catalog")["items"]) == 2
    assert len(readers[1].call("dictionary", action="list")["items"]) == 1
    assert "临海升起的帆" in words(http, "lookup", term="白帆")["card"]["meaning"]
    print("PASS invalid KLD index rejected after successful digest check on Android and KPW3")

    # Bad dictionary metadata must not suppress a healthy font catalog.
    mark = len(http.calls)
    doc["items"][dict_id]["bytes"] += 1
    http.files[DICTS] = json.dumps(doc).encode()
    phone(http, "resources", expect=False, kind="dictionaries")
    assert len(phone(http, "resources", kind="fonts")["result"]) == 2
    readers[1].browse("dictionaries", good=False)
    mark = len(http.calls)
    response = readers[1].browse("fonts")
    assert not any(p == DICTS for _, p, _ in http.calls[mark:])
    assert len(response["items"]) == 2
    assert all(it["kind"] == "fonts" for it in response["items"])
    assert not bodies(http, mark)
    http.files[DICTS] = prior
    print("PASS independent catalogs, invalid local length refused without downloading")

    # A label collision cannot replace another file or the user's active font.
    prior = http.files[FONTS]
    doc = json.loads(prior)
    doc["items"][other_id]["name"] = "远山字体"
    http.files[FONTS] = json.dumps(doc, ensure_ascii=False).encode()
    target = readers[2]
    target.browse(kind="fonts", id=other_id)
    directory = target.guest.root + "/fonts"
    assert target.guest.run(f"cat {directory}/远山字体.ttf") == font
    assert target.guest.run(f"cat {directory}/远山字体-{other_id[:12]}.ttf") == other
    http.files[FONTS] = prior
    print("PASS KV keeps a local same-name font and installs the distinct face separately")

    mark = len(http.calls)
    connect(http, fonts=True, dictionaries=True)
    connect(http, stats=True)
    phone(http, "resources", expect=False, kind="dictionaries", hash=key)
    assert not bodies(http, mark)
    print("PASS second sync did not re-upload, switching off blocks new requests")


def run(args):
    font = android_files()
    with ExitStack() as stack:
        http = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(http.server_port))
        readers = []
        for index, port in enumerate(args.ports):
            worker = args.bin / ("kindlepw2" if index == 0 else "kindlehf") / "kindle-worker"
            readers.append(Reader(stack.enter_context(device(port, args.key, worker, http))))
        replay(http, readers, font)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--bin", type=Path, default=Path(".build/device/kindle-legado/bin"))
    run(parser.parse_args())
