"""Test the same on-disk source identity on both Kindle ABIs. No external network."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path

from android_sources_replay import (
    SHELF, EDITS, Fixture, device, initialize, make_sources, manifest, phone, reverse,
    server, source, sources, exercise,
)
from android_sources_faults import BetweenReads, Faults, replace, scopes


def races(dav, readers, rule, file, before_read=False):
    dav.RequestHandlerClass = BetweenReads if before_read else Faults
    dav.busy = False
    dav.race = dav.drop = None
    url = rule["bookSourceUrl"]
    key = sha256(url.encode()).hexdigest()
    # Both peers are on the restored revision at this point. Another device
    # deletes the first rule while a Kindle tries to push a different edit.
    restored = manifest(dav)["sources"][url]
    flag = json.loads(dav.files[EDITS])[key]
    assert flag["value"] is False
    for index, reader in enumerate(readers):
        removed = index == 0
        flag = {"revision": flag["revision"] + 1, "value": removed}

        def publish(http):
            data = manifest(http)
            if removed:
                del data["sources"][url]
            else:
                data["sources"][url] = restored
            replace(http, EDITS, json.dumps({key: flag}).encode())
            replace(http, SHELF, json.dumps(data).encode())

        other = dict(rule, bookSourceUrl=url+("/early" if before_read else "/other"),
                     bookSourceName="独立修改 "+str(index))
        reader.require("import", sources=[other])
        dav.race = publish
        start = len(dav.calls)
        reader.sync()
        assert dav.race is None
        assert (("PUT", SHELF, 412) in dav.calls[start:]) != before_read
        latest = manifest(dav)["sources"]
        assert latest[other["bookSourceUrl"]]["bookSourceName"] == other["bookSourceName"]
        assert (url not in latest) == removed
        assert (file not in {r["source"] for r in reader.require("sources")}) == removed
        readers[1-index].sync()
        phone(dav, "sync")
        assert (url not in sources(dav)) == removed
    print("PASS Kindle writers retained concurrent deletion and restore",
          "between ledger and shelf GETs" if before_read else "on 412")


def run(args):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        dav.visits = []
        dav.RequestHandlerClass = Fixture
        stack.enter_context(reverse(dav.server_port))
        readers = [stack.enter_context(device(port, args.key, worker, dav))
                   for port, worker in ((args.soft, args.soft_worker), (args.hard, args.hard_worker))]
        scopes(dav)
        rule = make_sources("http://127.0.0.1:" + str(dav.server_port))[0]
        url = rule["bookSourceUrl"]
        file, = readers[0].require("import", sources=[rule])["files"]
        for reader in readers:
            reader.sync()
        phone(dav, "sync")
        assert sources(dav)[url]["kindleSourceFile"] == file
        for i, reader in enumerate(readers):
            # A different JSON serializer sorted the properties, omitted nulls
            # and added a field not yet understood by this Kindle version.
            data = manifest(dav)
            row = data["sources"][url]
            row["vendorOption"] = {"feature": "归一", "order": [0, 2, 1]}
            for k in list(row):
                if row[k] is None:
                    del row[k]
            with dav.lock:
                replace(dav, SHELF, json.dumps(data, sort_keys=True, indent=2).encode())
            updated = dict(rule, bookSourceName="纸页 " + str(i))
            assert reader.require("import", sources=updated)["updated"] == 1
            result = reader.sync()["shelfData"]
            assert not result["conflicts"], result
            remote = manifest(dav)["sources"][url]
            assert remote["bookSourceName"] == updated["bookSourceName"]
            assert remote["vendorOption"] == row["vendorOption"]
            assert remote["kindleSourceFile"] == file
            readers[1-i].sync()
            phone(dav, "sync")
            assert sources(dav)[url]["bookSourceName"] == updated["bookSourceName"]
            exercise(reader, dav, file, "html")
            print("PASS reordered, sparse rule and preserved vendor option on", ("softfp", "hardfp")[i])

        start = len(dav.calls)
        for reader in readers:
            reader.sync()
        phone(dav, "sync")
        assert not any(m == "PUT" and p == SHELF for m, p, _ in dav.calls[start:])
        source(dav, "delete", urls=[url])
        for reader in readers:
            reader.sync()
            assert not reader.require("sources")
        source(dav, "import", rules=[dict(rule, bookSourceName="重导后")])
        for reader in readers:
            reader.sync()
            only, = reader.require("sources")
            assert only["source"] == file and only["name"] == "重导后"
        print("PASS both ABIs converged, deletion and reimport reused the original source binding")
        races(dav, readers, rule, file)
        races(dav, readers, rule, file, before_read=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True)
    for target in ("soft","hard"):
        parser.add_argument("--"+target, type=int, required=True)
        parser.add_argument("--"+target+"-worker", type=Path, required=True)
    run(parser.parse_args())
