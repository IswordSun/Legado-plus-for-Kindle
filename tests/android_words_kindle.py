"""Produce Android comparison dictionaries on four disposable Kindle emulators.

Requires Zig, two ARM kindle-worker binaries and restricted local QEMU guests.
No ADB, WebDAV, external accounts or network forwards are needed.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from browser_multidomain import guest
from browser_simulator import check
from dictionary_replay import star_fixture


ROOT = Path(__file__).resolve().parents[1]
MODELS = ("pw2", "kpw3", "kv", "pw6")


def reader_probe(folder, hard):
    # Run the same assertions as the desktop replay, with the device's ABI.
    native = ROOT / "native"
    units = ("reading/dictionary.c", "book.c", "reader_script.c", "core/reader/reader.c",
             "core/reader/layout.c", "core/protocol/json_util.c")
    target = "arm-linux-musleabihf" if hard else "arm-linux-musleabi"
    probe = folder / target
    env = os.environ.copy()
    env.setdefault("ZIG_GLOBAL_CACHE_DIR", str(ROOT / ".build/zig-cache"))
    env.setdefault("ZIG_LOCAL_CACHE_DIR", str(folder / "zig-cache"))
    # Zig defines NDEBUG at -O1. dictionary.c performs its review actions in assert().
    subprocess.run(["zig", "cc", "-target", target, "-mcpu=cortex_a9", "-static", "-s",
                    "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O1", "-UNDEBUG", "-ffunction-sections",
                    "-fdata-sections", "-Wl,--gc-sections", "-I", native, "-I", native / "core",
                    ROOT / "tests/c/dictionary.c", *[native / unit for unit in units], "-o", probe],
                   env=env, check=True)
    return probe.read_bytes()


def fixtures():
    # Inputs for tests/c/dictionary.c's auto, manual and aliases modes.
    definition = "phonetic\0<b>灯塔</b>".encode()
    files = {
        "words.tsv": "\ufeff海风\t第一义\r\nOne word\t词语\n海风\t第二义\n坏行\n".encode(),
        "chinese.u8": "辭典 词典 [ci2 dian3] /dictionary/\n".encode(),
        "English.ifo": (b"StarDict's dict ifo file\nwordcount=1\nbookname=English\n"
                        b"sametypesequence=th\n"),
        "English.idx.gz": gzip.compress(b"lighthouse\0" + struct.pack(">II", 0, len(definition))),
        "English.dict.dz": gzip.compress(definition),
    }
    files.update({"Star." + suffix: data for suffix, data in star_fixture(True).items()})
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, BytesIO(data))
    return stream.getvalue()


def exercise(run, root, worker, probe, inputs):
    state = root + "/data/source-state"
    inbox = root + "/inbox/dictionaries"
    run(f"umask 077; mkdir -p {state} {inbox}; cd {inbox}; tar xf -", inputs)
    run(f"cat > {root}/builtin.tsv", "海风\tsea breeze\n长句的\tlong sentence\n".encode())
    for name, binary in (("worker", worker), ("read", probe)):
        run(f"cat > {root}/{name}; chmod 500 {root}/{name}", binary)

    def call(action, key=None, ok=True):
        payload = json.dumps(dict(op="dictionary", action=action, id=key)).encode()
        reply = json.loads(run(f"{root}/worker {state}", payload))
        check(reply["ok"] == ok, reply)
        return reply.get("result")

    def read(mode):
        run(f"{root}/read {state} {root}/builtin.tsv {mode}")

    check(not call("list")["items"], "non-empty test directory")
    keys = {row["name"]: row["id"] for row in call("browse")["items"]}
    check(keys.keys() == {"words.tsv", "chinese.u8", "English.ifo", "Star.ifo"}, keys)
    tsv = keys["words.tsv"]
    result = call("import", tsv)
    check(result["skipped"] == 1 and result["items"][0]["count"] == 3, result)
    for name in ("chinese.u8", "English.ifo"):
        call("import", keys[name])
    check(call("prefer", tsv)["items"][0]["id"] == tsv, "priority")

    # The native reader saves four cards, sets 海风 to mastered on its second
    # lookup, then manually stores and deletes One word and reopens 海风.
    read("auto")
    cards = state + "/vocabulary"
    wind = cards + "/" + "海风".encode().hex()
    record = json.loads(run(f"cat {wind}.done"))
    check(record["hits"] == 2 and record["example"] == "海风吹帆。", record)
    check(call("auto")["manual"], "manual mode")
    read("manual")
    removed = cards + "/" + b"one word".hex()
    run(f"test ! -e {removed}.json; test ! -e {removed}.done; test ! -e {wind}.done")
    check(json.loads(run(f"cat {wind}.json")) == record, "review lost card data")
    check(not call("enable", tsv)["items"][0]["enabled"], "disable")
    read("disabled")
    call("remove", tsv)
    read("removed")

    result = call("import", keys["Star.ifo"])
    item = result["items"][0]
    check(result["skipped"] == 2 and item["name"] == "航海" and item["count"] == 7, result)
    check(re.fullmatch("[0-9a-f]{32}", item["file"]), "unexpected dictionary path")
    read("aliases")
    path = state + "/dictionaries/" + item["file"]
    blob = run(f"cat {path}")
    magic, table, count = struct.unpack_from("<4sII", blob)
    check(magic == b"KLD1" and count == 7 and table + 16 * count == len(blob), "invalid KLD1")
    # A failed replacement must leave both the lookup table and the card intact.
    run(f"cat > {inbox}/Star.syn", b"bad")
    call("import", keys["Star.ifo"], ok=False)
    check(call("list")["items"] == result["items"] and run(f"cat {path}") == blob, "replacement")
    read("alias-saved")
    return blob


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=4, required=True, metavar=tuple(MODELS))
    for name in ("key", "soft", "hard", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    check(len(set(args.ports)) == 4 and all(0 < p < 65536 for p in args.ports), "invalid ports")
    args.output.mkdir(parents=True, exist_ok=True)
    inputs = fixtures()
    with TemporaryDirectory(dir=args.output) as folder:
        probes = [reader_probe(Path(folder), hard) for hard in (False, True)]
    workers = [path.read_bytes() for path in (args.soft, args.hard)]
    for hard, worker in enumerate(workers):
        check(worker[:6] == b"\x7fELF\x01\x01" and worker[18:20] == b"\x28\x00" and
              struct.unpack_from("<I", worker, 36)[0] & 0x600 == (0x400 if hard else 0x200),
              "wrong ARM worker ABI")

    def replay(model, port):
        hard = model == "pw6"
        with guest(port, args.key, []) as (_, run):
            root = run("umask 077; mktemp -d /dev/shm/kl-words-XXXXXX").decode().strip()
            check(re.fullmatch("/dev/shm/kl-words-[A-Za-z0-9]+", root), "unexpected guest path")
            try:
                blob = exercise(run, root, workers[hard], probes[hard], inputs)
            finally:
                run(f"rm -rf {root}")
        (args.output / f"kindle-{model}.kld").write_bytes(blob)
        print(f"PASS {model} TSV, CC-CEDICT, StarDict, review, delete, damaged replacement, "
              f"KLD1 {len(blob)} bytes sha256={sha256(blob).hexdigest()}", flush=True)
        return blob

    with ThreadPoolExecutor(2) as pool:
        blobs = list(pool.map(replay, MODELS, args.ports))
    check(len(set(blobs)) == 1, "different KLD1 across guests")
    print("PASS identical KLD1 from all four emulators")


if __name__ == "__main__":
    main()
