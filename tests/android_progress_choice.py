"""Reading position choices. Disposable local LegadoLab and Kindle simulators only."""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import time
from urllib.parse import unquote

from android_webdav_replay import (
    LIBRARY,
    NAME,
    PACKAGE,
    QUOTES,
    URL,
    adb,
    check_position,
    device,
    phone,
    server,
)
from android_companion_replay import reverse
from android_groups_replay import initialize
from android_groups_ui import cards, launch, nodes, press, tap
from android_illustrated_ui import displayed
from android_webdav_guest import CHAPTERS, Dav, RAW
from source_illustrations_replay import document_id

OUT = Path(".build/lifecycle-evidence/android-progress-choice")


def snap(name):
    time.sleep(0.35)
    (OUT / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def select(fragment):
    deadline = time.monotonic() + 9
    while time.monotonic() < deadline:
        choices = [
            (n.get("text"), point)
            for n, point in nodes()
            if n.get("class") == "android.widget.RadioButton"
        ]
        for text, point in choices:
            if fragment in text:
                adb("shell", "input", "tap", *point)
                return text
    raise AssertionError((fragment, choices))


def scroll_to(label):
    for attempt in range(5):
        for node, point in nodes():
            if (
                label in (node.get("text"), node.get("content-desc"))
                and int(point[1]) < 1440
            ):
                adb("shell", "input", "tap", *point)
                return
        adb("shell", "input", "swipe", "510", "1320", "510", "330", "300")
    raise AssertionError(label)


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def positions(dav):
    with dav.lock:
        (record,) = json.loads(dav.files[LIBRARY])["books"].values()
        return record["positions"]


def candidate(index, quote):
    chapter = CHAPTERS[index]
    offset = chapter.encode().index(quote.encode())
    anchor = dict(
        chapter=f"{URL}/{index}",
        document=document_id(chapter),
        offset=offset,
        context=chapter.encode()[offset : offset + 96].decode(errors="ignore"),
    )
    return {sha256(encoded(anchor)).hexdigest(): anchor}


def install(dav, versions):
    library = json.loads(dav.files[LIBRARY])
    (record,) = library["books"].values()
    record["positions"] = versions
    raw = encoded(library)
    dav.files[LIBRARY] = raw
    dav.etags[LIBRARY] = "revision-" + sha256(raw).hexdigest()


class Concurrent(Dav):
    def dispatch(self, path, body):
        # Called under the fixture's lock. Simulate another reader between
        # GET and PUT so the client has to reconsider its decision on retry.
        if (
            self.command == "PUT"
            and path == LIBRARY
            and self.server.advance is not None
        ):
            install(self.server, self.server.advance)
            self.server.advance = None
        return super().dispatch(path, body)


def back():
    adb("shell", "input", "keyevent", "KEYCODE_BACK")


def cloud(dav, guests):
    pw2, pw3, kv = guests
    pw2.seed()
    pw3.receive()
    kv.receive()
    pw3.set_position(1)
    pw3.sync()
    kv.set_position(2)
    result = kv.require(
        "sync_webdav", config=kv.config, progress=kv.progress, shelf_data=True
    )
    assert result["conflicts"] == 1, result
    both = positions(dav)
    assert len(both) == 2, both
    (path,) = [k for k, data in dav.files.items() if data == RAW]
    start = len(dav.calls)
    reply = phone(dav, "connect", auto=False)
    assert reply["cloud"] and reply["conflicts"] == 1, reply
    if "进度待确认" not in cards(NAME)[NAME][0]:
        raise AssertionError("missing conflict badge on cloud book")
    snap("cloud-shelf")
    press(NAME)
    displayed("选择阅读进度", "第 2 章", "第 3 章", QUOTES[1], QUOTES[2])
    snap("cloud-choice")
    select(QUOTES[1])
    tap("取消")
    cards(NAME)
    assert positions(dav) == both
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(NAME, hold=True)
    tap("图书详情")
    tap("选择进度")
    displayed("选择阅读进度", QUOTES[1], QUOTES[2])
    tap("取消")
    cards(NAME)
    tap("Kindle")
    scroll_to("WebDAV 同步")
    scroll_to(NAME)
    displayed("选择阅读进度", QUOTES[1], QUOTES[2])
    select(QUOTES[2])
    dav.stale_once(LIBRARY)
    tap("保留进度")
    displayed("已保存阅读进度")
    assert ("PUT", LIBRARY, 412) in dav.calls[start:]
    assert not any(
        method == "GET" and unquote(p) == path for method, p, _ in dav.calls[start:]
    )
    assert positions(dav) == {
        key: a for key, a in both.items() if a["chapter"] == URL + "/2"
    }
    back()
    tap("书架")
    assert "进度待确认" not in cards(NAME)[NAME][0]
    before = phone(dav, "snapshot")
    assert not before["conflicts"] and before["cloud"]
    check_position(phone(dav, "open"), 2)
    assert [
        (method, status)
        for method, p, status in dav.calls[start:]
        if unquote(p) == path
    ] == [("GET", 200)]
    for reader in guests:
        reader.sync()
        reader.assert_position(2)
        assert len(reader.marks()) == 2
    print(
        "PASS cloud-only choices, details, cancel/restart, Kindle tab, no original fetch, manual download and three peers"
    )


def local(dav):
    # Give the phone an independently observed anchor and a competing one
    # further along the same chapter, without changing either original.
    source = phone(dav, "edit", index=1, quote=QUOTES[1])
    check_position(source, 1)
    keep = positions(dav)
    assert len(keep) == 1
    later = candidate(1, "没有贴邮票")
    with dav.lock:
        install(dav, keep | later)
    assert phone(dav, "sync")["conflicts"] == 1
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("选择进度")
    displayed("本机", "云端", "同章靠前", "同章靠后", QUOTES[1], "第二章 钟楼")
    assert "云端" in select("同章靠后")
    snap("local-choice")
    # While the choice is open, the peer returns to a different chapter.
    new = keep | candidate(0, QUOTES[0])
    dav.RequestHandlerClass = Concurrent
    dav.advance = new
    start = len(dav.calls)
    tap("保留并阅读")
    cards(NAME)
    assert dav.advance is None and positions(dav) == new
    assert [
        code
        for method, path, code in dav.calls[start:]
        if method == "PUT" and path == LIBRARY
    ] == [412]
    check_position(phone(dav, "snapshot"), 1)
    press(NAME)
    displayed(QUOTES[0], QUOTES[1])
    assert "云端" in select(QUOTES[0])
    tap("保留并阅读")
    displayed("第一章 夜航", QUOTES[0])
    snap("selected-page")
    back()
    cards(NAME)
    check_position(phone(dav, "snapshot"), 0)
    assert positions(dav) == candidate(0, QUOTES[0])
    print(
        "PASS featured choice, same-chapter ordering, concurrent PUT preserved, fresh selection opened at target"
    )


def run(args):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        guests = [
            stack.enter_context(device(port, args.key, args.worker, dav))
            for port in args.ports
        ]
        cloud(dav, guests)
        local(dav)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--ports", type=int, nargs=3, required=True, metavar=("PW2", "KPW3", "KV")
    )
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        run(parser.parse_args())
    except Exception:
        snap("failure")
        raise
