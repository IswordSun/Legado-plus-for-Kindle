"""Migrate opt-in V1 fonts and dictionaries on an isolated mixed-device DAV."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from android_groups_replay import initialize, phone, reverse, server
from android_reading_resources import Reader, connect
from android_reading_resources_ui import seed
from android_webdav_guest import BASE, V1, FONTS, DICTS, asset, device


def old_resources(http):
    sample = SimpleNamespace(files={}, collections=set(), etags={})
    seed(sample)
    http.collections.update({"/dav/kindle-legado/", V1, V1+"files_v1/"})
    items = {}
    for dest, kind in ((FONTS, "fonts"), (DICTS, "dictionaries")):
        digest, item = next(iter(json.loads(sample.files[dest])["items"].items()))
        suffix = "."+item["format"]
        filename = digest+suffix
        file = sample.files[asset(digest, suffix)]
        http.files[V1+"files_v1/"+filename] = file
        http.files[V1+"reading_"+kind+"_v1.json"] = json.dumps(dict(version=1, items={digest:item})).encode()
        items[kind] = (digest, asset(digest, suffix), file)
    for path, body in http.files.items():
        http.etags[path] = "revision-"+sha256(body).hexdigest()
    return items


def run(args, android_first, copy):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        items = old_resources(dav)
        dav.allow_copy = copy
        old = dict(dav.files)
        stack.enter_context(reverse(dav.server_port))
        readers = [Reader(stack.enter_context(device(port,args.key,args.worker,dav))) for port in args.ports]
        # Keep both resources disabled while synchronizing unrelated metadata.
        connect(dav, stats=True)
        assert not any("reading_fonts" in p or "reading_dictionaries" in p or p in (FONTS,DICTS)
                       for _,p,_ in dav.calls)
        for reader in readers:
            reader.enable(fonts=True, dictionaries=True)
        if android_first:
            connect(dav, fonts=True)
            assert FONTS in dav.files and DICTS not in dav.files
            connect(dav, fonts=True, dictionaries=True)
        else:
            readers[0].sync()
        assert all(key in dav.files for key in (FONTS,DICTS)), dav.calls
        assert not any(m == "GET" and p.endswith((".ttf",".kld")) for m,p,_ in dav.calls)
        for kind,(key,path,data) in items.items():
            assert (path in dav.files) == copy
            if copy:
                assert dav.files[path] == data
            if android_first:
                for reader in readers:
                    assert not reader.browse(kind)["items"][0]["installed"]
                    assert reader.browse(kind, id=key)["status"] == "installed"
            else:
                if kind == "fonts":
                    connect(dav, fonts=True, dictionaries=True)
                assert not phone(dav, "resources", kind=kind)["result"][0]["installed"]
                phone(dav, "resources", kind=kind, hash=key)
                assert phone(dav, "resources", kind=kind)["result"][0]["installed"]
            assert dav.files[path] == data
        assert all(dav.files[key] == data for key,data in old.items())
        assert all(p.startswith(BASE) for m,p,_ in dav.calls if m in ("PUT","MKCOL"))
        print("PASS V1 -> V2 assets; Android first:",android_first,"COPY:",copy,flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--ports",type=int,nargs=3,required=True)
    parser.add_argument("--key",type=Path,required=True)
    parser.add_argument("--worker",type=Path,required=True)
    args=parser.parse_args()
    for lead in (True,False):
        for copy in (True,False):
            run(args,lead,copy)
