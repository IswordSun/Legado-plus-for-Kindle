"""Local-only return points after a handoff. Disposable Android and ARM guests."""

import argparse
from contextlib import ExitStack
from pathlib import Path
import time

from android_companion_replay import reverse
from android_groups_replay import initialize
from android_groups_ui import cards, launch, press, tap
from android_illustrated_ui import displayed
from android_progress_choice import candidate, install, positions, scroll_to
from android_webdav_replay import (
    NAME,
    PACKAGE,
    QUOTES,
    adb,
    check_position,
    device,
    phone,
    server,
)

OUT = Path(".build/lifecycle-evidence/android-resume-trail")


def snap(name):
    time.sleep(0.4)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def details():
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(NAME, hold=True)
    tap("图书详情")


def run(args):
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        pw2, pw3, kv = peers = [
            stack.enter_context(device(port, args.key, args.worker, dav))
            for port in args.ports
        ]
        pw2.seed()
        phone(dav, "connect", auto=False)
        check_position(phone(dav, "open"), 0)
        phone(dav, "keep")
        check_position(phone(dav, "edit", index=1, quote=QUOTES[1], note="门前的信"), 1)
        pw3.receive()
        pw3.assert_position(1)
        pw3.set_position(2)
        pw3.sync()
        check_position(phone(dav, "sync"), 2)
        kv.receive()
        kv.assert_position(2)
        kv.set_position(0)
        kv.sync()
        check_position(phone(dav, "sync"), 0)
        check_position(phone(dav, "sync"), 0)
        assert positions(dav) == candidate(0, QUOTES[0])
        dav.offline = True
        start = len(dav.calls)
        before = dav.files.copy()
        details()
        text = displayed("上次同步", "附近划线", QUOTES[0], "同步前的本机位置", QUOTES[1])
        assert QUOTES[2] not in text and "门前的信" not in text
        snap("received")
        scroll_to("回到本机位置")
        displayed("已回到本机", "附近划线  ·  " + QUOTES[1])
        snap("restored")
        tap("关闭")
        cards(NAME)
        check_position(phone(dav, "snapshot"), 1)
        details()
        scroll_to("切回同步位置")
        displayed("上次同步", "附近划线  ·  " + QUOTES[0])
        tap("关闭")
        cards(NAME)
        check_position(phone(dav, "snapshot"), 0)
        assert len(dav.calls) == start and dav.files == before
        print("PASS two peer moves, repeated sync, offline return after restart, nearby quote, no network")
        # A manual page turn after the handoff must be the return target.
        later = "一盏接着一盏"
        phone(dav, "edit", index=0, quote=later, expect=False)
        details()
        scroll_to("回到本机位置")
        displayed("已回到本机", "刚才读到", later)
        snap("continued")
        scroll_to("回到刚才")
        displayed("当前进度", later)
        tap("关闭")
        cards(NAME)
        assert phone(dav, "snapshot")["position"] == next(iter(candidate(0, later).values()))
        details()
        scroll_to("回到本机位置")
        displayed("已回到本机")
        tap("关闭")
        cards(NAME)
        assert dav.files == before
        dav.offline = False
        check_position(phone(dav, "sync"), 1)
        assert positions(dav) == candidate(1, QUOTES[1])
        for reader in peers:
            reader.sync()
            reader.assert_position(1)
            assert len(reader.marks()) == 4
        print("PASS phone movement, return to latest passage, normal upload, three peers and marks intact")
        with dav.lock:
            install(dav, positions_for_conflict())
        assert phone(dav, "sync")["conflicts"] == 1
        details()
        text = displayed("选择进度", "进度待确认")
        assert "回到本机位置" not in text and "回到刚才" not in text and "续读" not in text
        tap("关闭")
        assert positions(dav) == positions_for_conflict()
        print("PASS unresolved conflict blocks restore without changing either candidate")


def positions_for_conflict():
    return candidate(1, QUOTES[1]) | candidate(1, "没有贴邮票")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        run(parser.parse_args())
    except Exception:
        snap("failure")
        raise
