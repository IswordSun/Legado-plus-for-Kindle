"""Exercise large generated TOCs in the installed, isolated Plus parser.

Run with KL_PLUS_LAB=1. No book import, network traffic or changes to the shelf.
Times include adb transport and decoding. Verify the actual rows, never a speed
threshold that depends on the host machine.
"""
import json
from pathlib import PurePosixPath
import re
import struct
from time import perf_counter

from android_companion_replay import PACKAGE, adb, verify_emulator


def field(value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    data = value.encode()
    return struct.pack(">I", len(data)) + data


def check(executable, mode, size):
    toc = {"chapterList": "$.items[*]", "chapterName": "$.name", "chapterUrl": "$.url"}
    rule = {"ruleToc": toc}
    if mode == "rows":
        toc["chapterList"] += "@js:result.filter(row=>row.name)"
    elif mode == "direct":
        toc.update(chapterName="@js:result.name", chapterUrl="@js:JSON.parse(result).url")
    elif mode == "helper":
        rule["jsLib"] = "function title(row){ return row.name.trim(); }"
        toc.update(chapterName="@js:title(result)", chapterUrl="@js:result.url")
    else:
        assert mode == "plain"
    expected = [{"name": f"第{i}章 ⭐", "url": f"chapter/{i}"} for i in range(size)]
    body = {"items": expected}
    address = "https://reader.example/local"
    payload = b"".join(map(field, ["toc", rule, address, body]))
    start = perf_counter()
    reply = json.loads(adb("shell", "-T", "run-as", PACKAGE, executable, "online", data=payload))
    elapsed = round((perf_counter() - start) * 1000)
    assert "problem" not in reply, (mode, size, reply.get("problem"))
    rows = reply["items"]
    assert len(rows) == size, (mode, size, len(rows))
    for i, (item, row) in enumerate(zip(expected, rows, strict=True)):
        assert (row["url"], row["name"]) == (item["url"], item["name"]), (mode, i, row)
    print("PASS", mode, size, elapsed, "ms including IPC")


def run():
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("Requires assertions and the isolated Plus lab")
    verify_emulator()
    apk = adb("shell", "pm", "path", PACKAGE).decode().splitlines()[0].removeprefix("package:")
    assert re.fullmatch(r"/data/app/[a-zA-Z0-9~_.+=/-]+/base\.apk", apk)
    abi = adb("shell", "getprop", "ro.product.cpu.abi").decode().strip()
    arch = {"arm64-v8a": "arm64", "armeabi-v7a": "arm"}[abi]
    parser = str(PurePosixPath(apk).parent / "lib" / arch / "libplusreader.so")
    for mode in ("plain", "rows", "direct"):
        for size in (3000, 16384):
            check(parser, mode, size)
    # Two script fields used to fail at the first row beyond 8,192 calls.
    for size in (4097, 5000):
        check(parser, "helper", size)


if __name__ == "__main__":
    run()
