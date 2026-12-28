"""Device-note replay with the real LegadoBox ARM server in isolated Kindle guests.

Write fixture(model) into each disposable server root and forward its port to the
matching loopback port below. Run with KL_PLUS_LAB=1 and the model name, passing
the synthetic server's temporary four-digit PIN on stdin. Use a fresh LegadoLab
AVD. No existing export is selected or replaced.
"""
import re
import select
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

from android_export_ui import picker
from android_companion_replay import reverse
from android_groups_replay import initialize
from android_groups_ui import PACKAGE, adb, tap, verify_emulator
from android_reader_find_ui import bounds, text, wait_for
from android_reader_marks_ui import fresh_name

PORTS = {"pw2": 19521, "pw3": 19522, "kv": 19523}
OUT = Path(".build/lifecycle-evidence/android-box-notes")
LONG = "船沿着海岸出发，暮色落在灯塔的窗台上。" * 60 + "长摘录末尾"
HIDDEN = "https://example.invalid/book?secret=sample"


def title(model):
    return "灯塔来信·" + model.upper()


def fixture(model):
    assert model in PORTS
    books = [dict(id="sample" + model + str(i), name=title(model) if i < 2 else "空白样书",
                  author=author, lastOpened=130-i, source="示例书源", bookUrl=HIDDEN+str(i))
             for i, author in enumerate(["青禾", "Haven", "海风"])]
    marks = [dict(kind="note", chapter="Night航程" if i < 12 else HIDDEN,
                  quote=f"海岛 {i:02} [Harbour]\n" + (LONG if i == 12 else "白色的船帆。"),
                  note=f"Tide {i:02} <海风>", start=10+i, end=35+i) for i in range(13)]
    marks.extend([dict(kind="highlight", quote="Harbour 灯塔划线", start=30, end=50),
                  dict(kind="bookmark", quote="书签不应出现", start=50, end=50)])
    second = [dict(kind="note", quote="Harbour 第二本书", note="Tide 远航", start=8, end=12)]
    return {"kindle-legado/data/source-state/kindle-shelf.json": books,
            f"kindle-legado/data/progress/sample{model}0.json.annotations.json": marks,
            f"kindle-legado/data/progress/sample{model}1.json.annotations.json": second}


def visible(*parts, absent=()):
    def ready(ui):
        value = text(ui)
        return all(s in value for s in parts) and not any(s in value for s in absent)
    return wait_for(str(parts), ready)


def snap(model, name):
    time.sleep(.35)
    (OUT / f"{model}-{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


class Link(socketserver.BaseRequestHandler):
    """Disconnect active keep-alives as well as new requests, without inspecting traffic."""
    def handle(self):
        if self.server.offline.is_set():
            return
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as device:
            while not self.server.offline.is_set():
                ready, _, _ = select.select([self.request, device], [], [], .1)
                for source in ready:
                    block = source.recv(65536)
                    if not block:
                        return
                    (device if source is self.request else self.request).sendall(block)


def pair(model, pin, port):
    assert re.fullmatch(r"\d{4}", pin, re.ASCII)
    initialize()
    tap("Kindle")
    tap("输入地址")
    visible("输入工具箱地址")
    adb("shell", "input", "text", "127.0.0.1:" + str(port))
    tap("连接")
    visible("4 位验证码")
    adb("shell", "-T", data=("input text " + pin + "\n").encode())
    tap("连接")
    visible("Lab " + model.upper())


def search(query, count):
    tap("搜索笔记")
    visible("书名、作者、章节、摘录或笔记")
    adb("shell", "input", "text", query)
    tap("搜索")
    visible(" " + str(count) + " 条", "「" + query + "」")


def save(name, kind, count, cancel=False):
    tap("导出")
    visible(f"导出当前结果 · {count} 条")
    tap(kind)
    name = fresh_name(name)
    path = "/sdcard/Download/" + name
    picker(name, cancel)
    visible(f" {count} 条")
    if cancel:
        adb("shell", "test", "!", "-e", path)
        return
    data = adb("exec-out", "cat", path).decode()
    assert all(x not in data for x in ("secret=", "://", "sample", "书签不应出现", "示例书源"))
    assert data.count("白色的船帆。") == 12 and LONG in data
    return data


def rotate(model):
    original = re.search(rb"Override size: (\d+x\d+)", adb("shell", "wm", "size"))
    try:
        adb("shell", "wm", "size", "1430x690")
        wait_for("landscape filters and results", lambda ui: "「tide」" in text(ui)
                 and "海岛 00" in text(ui) and max(bounds(n)[2] for n, _ in ui) > 840)
        snap(model, "landscape")
    finally:
        adb("shell", "wm", "size", original.group(1).decode() if original else "reset")
    visible("「tide」", " 14 条", "海岛 00")


def exercise(model, offline):
    tap("笔记划线")
    visible(" 15 条", "海岛 00", "全部书籍")
    snap(model, "all")
    offline.set()
    try:
        tap("重新加载")
        visible("未能刷新", "海岛 00")
        snap(model, "offline")
        if model == "pw3":
            search("tide", 14)
            rotate(model)
            data = save("Kindle-阅读笔记.txt", "TXT", 14)
            assert data.count(" · 笔记") == 14 and "Haven" in data and "灯塔划线" not in data
            assert "[Harbour]" in data and "<海风>" in data and "第二本书" in data
            print("PASS KPW3 offline cross-book TXT and rotation", flush=True)
            return
        if model == "kv":
            for key, count in [("kV", 15), ("NIGHT", 12), ("HaVeN", 1)]:
                search(key, count)
                if count != 1:
                    tap("清除搜索")
            visible("第二本书", absent=("海岛 00",))
            tap(title(model))
            tap("只看这本书")
            tap("清除搜索")
            visible("Haven", "第二本书", " 1 条", absent=("海岛 00",))
            snap(model, "one")
            print("PASS KV title, chapter, author and single book with duplicate title", flush=True)
            return
        search("noMatch", 0)
        tree = visible("没有匹配的记录")
        assert "导出" not in text(tree)  # nodes() excludes disabled actions
        tap("清除搜索")
        search("harbour", 15)
        tap("全部类型")
        tap("划线")
        visible(" 1 条", "灯塔划线", absent=("海岛 00",))
        tap("划线")
        tap("笔记")
        visible(" 14 条", "海岛 00")
        tap("全部书籍")
        tap(title(model) + " · 青禾")
        visible(" 13 条", "海岛 00", "「harbour」")
        snap(model, "filtered")
        name = title(model) + "-阅读笔记.md"
        save(name, "Markdown", 13, cancel=True)
        md = save(name, "Markdown", 13)
        assert md.count("### ") == 13 and "Haven" not in md and "灯塔划线" not in md
        assert r"\[Harbour\]" in md and "\n> 白色的船帆。" in md and r"\<海风\>" in md
    finally:
        offline.clear()
    tap("重新加载")
    visible(" 13 条", "「harbour」", "海岛 00")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    tap("设备书架")
    tap("空白样书")
    tap("本书笔记")
    visible("这本书还没有笔记或划线", "空白样书")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    tap(title(model))
    tap("本书笔记")
    visible("本书笔记", " 14 条", "青禾", "海岛 00", absent=("第二本书", "书签不应出现"))
    snap(model, "shelf-notes")
    print(model, "PASS offline filters, identical titles, cancel, Markdown, shelf notes", flush=True)


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("requires KL_PLUS_LAB=1 and assertions")
    pin = sys.stdin.read().strip()
    verify_emulator()
    OUT.mkdir(exist_ok=True, parents=True)
    model, = sys.argv[1:]
    assert model in PORTS
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Link) as relay:
        relay.daemon_threads = True
        relay.port = PORTS[model]
        relay.offline = threading.Event()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        try:
            with reverse(relay.server_address[1]):
                pair(model, pin, relay.server_address[1])
                exercise(model, relay.offline)
        finally:
            relay.shutdown()
