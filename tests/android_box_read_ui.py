"""Read an exact local original from the Kindle tab without a second transfer.

Use the disposable LegadoLab and the same forwarded ARM servers and PIN input
as android_box_notes_ui. Seed each isolated Box root with fixture(model) first.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import socketserver
import sys
import threading

from android_box_notes_ui import Link, PORTS, pair, visible
from android_companion_replay import reverse
from android_groups_ui import PACKAGE, adb, tap, verify_emulator
from android_resume_trail import OUT, snap
from android_webdav_guest import NAME, QUOTES, RAW, device, server
from android_webdav_replay import check_position, phone


def fixture(model):
    assert model in PORTS
    files = {}
    shelf = []
    for index, author in enumerate(("青禾", "林川")):
        raw = RAW if index == 0 else RAW.replace("港口".encode(), "另一版".encode())
        key = sha256(raw).hexdigest()
        files[f"data/books/{key}/original.txt"] = raw
        shelf.append(dict(id=f"sample{model}{index}", name=NAME, author=author,
                          source="local-book", bookUrl="local://" + key, lastOpened=120-index))
    files["data/source-state/kindle-shelf.json"] = json.dumps(shelf, ensure_ascii=False).encode()
    return files


def exercise(model, offline, chapter=0):
    tap("设备书架")
    visible(NAME, "青禾", "林川")
    tap("青禾")
    tap("下载到手机")
    visible("已保存到手机书架")
    tap("林川")
    visible("下载到手机", absent=("在手机阅读",))
    tap("关闭")
    tap("青禾")
    visible("本书笔记", "在手机阅读", "WebDAV", absent=("下载到手机",))
    snap(model + "-phone-copy")
    # The reader should not reconnect to Box or reopen the other edition.
    offline.set()
    tap("在手机阅读")
    visible(("第一章 夜航", "第二章 钟楼", "第三章 归帆")[chapter],
            QUOTES[chapter], absent=("另一版",))
    snap(model + ("-device-dav" if chapter else "-device-read"))
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    visible("设备书架", "书源助手", "WebDAV 同步")
    print(model, "PASS download, same-title isolation, offline read, return to Kindle tab")


def handoff(args, offline):
    with server(nutstore=True) as dav, reverse(dav.server_port), device(
        args.port, args.key, args.worker, dav
    ) as peer:
        peer.seed()
        peer.set_position(2)
        peer.sync()
        assert phone(dav, "connect", auto=True)["cloud"]
        start = len(dav.calls)
        exercise(args.model, offline, chapter=2)
        state = phone(dav, "snapshot")
        check_position(state, 2)
        assert len(state["marks"]) == 2
        assert not any(method == "GET" and "/books/" in path.lower()
                       for method, path, _ in dav.calls[start:])
        print(args.model, "PASS Box original, WebDAV chapter and annotations, no second download")


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("requires KL_PLUS_LAB=1 and assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=PORTS)
    parser.add_argument("--port", type=int)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--worker", type=Path)
    args = parser.parse_args()
    model = args.model
    if args.port is not None:
        assert args.key and args.worker
    # Read before any adb child process inherits stdin.
    pin = sys.stdin.read().strip()
    verify_emulator()
    OUT.mkdir(exist_ok=True, parents=True)
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Link) as relay:
        relay.daemon_threads = True
        relay.port = PORTS[model]
        relay.offline = threading.Event()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        try:
            with reverse(relay.server_address[1]):
                pair(model, pin, relay.server_address[1])
                if args.port is None:
                    exercise(model, relay.offline)
                else:
                    handoff(args, relay.offline)
        except Exception:
            snap(model + "-box-failure")
            raise
        finally:
            relay.shutdown()
