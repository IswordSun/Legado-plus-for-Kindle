"""Exercise shelf management through Android UI on the disposable LegadoLab AVD.

Only account setup and the initial import use the lab bridge. Edits, including
the ones sent to the loopback WebDAV server, all originate in the shelf UI.
"""
import json
from pathlib import Path
import re
import subprocess
import time
from xml.etree import ElementTree

from android_webdav_replay import (
    ENTRY, LIBRARY, OTHER, OTHER_URL, PACKAGE, adb, control, phone, server, verify_emulator,
)
from android_companion_replay import reverse
from webdav_replay import binding_id

OUT = Path(".build/lifecycle-evidence/android-groups")
SHELF = LIBRARY.replace("library_v1", "shelf_data_v1")
BOOK = binding_id(dict(source="local-book", bookUrl=OTHER_URL))
IMPORTED, SAMPLE, THIRD = "星港样书", "山野手记", "橘子汽水"


def launch():
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    control("开源阅读plus")


def tap(title):
    control(title, tap=True)


def snap(name):
    time.sleep(.5)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def nodes():
    # Read only this package's controls. Android 15 can terminate the dump
    # process during teardown even after the complete XML has been emitted.
    try:
        xml = adb("shell", "-tt", "uiautomator dump /dev/tty")
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 137:
            raise
        xml = exc.stdout
    start, end = xml.find(b"<hierarchy"), xml.rfind(b"</hierarchy>")
    if 0 <= start < end:
        for node in ElementTree.fromstring(xml[start:end+len(b"</hierarchy>")]).iter("node"):
            if node.get("package") != PACKAGE or node.get("enabled") != "true":
                continue
            l, t, r, b = map(int, re.findall(r"-?\d+", node.get("bounds")))
            if r > l and b > t:
                yield node, (str((l+r)//2), str((t+b)//2))


def cards(*titles, absent=()):
    """Match accessible tiles, ignoring duplicate text in the featured header."""
    until = time.monotonic() + 10
    while time.monotonic() < until:
        visible = {}
        for node, point in nodes():
            label = node.get("content-desc", "")
            name, comma, _ = label.partition("，")
            if comma and node.get("clickable") == "true":
                visible[name] = label, point
        if all(t in visible for t in titles) and not any(t in visible for t in absent):
            return visible
        time.sleep(.2)
    raise AssertionError((titles, absent, visible))


def press(title, *, hold=False):
    _, point = cards(title)[title]
    if hold:
        adb("shell", "input", "swipe", *point, *point, "750")
    else:
        adb("shell", "input", "tap", *point)


def name_group(name, previous=""):
    # The stock AVD's 'input text' keyboard supports ASCII without another IME.
    until = time.monotonic() + 10
    while time.monotonic() < until:
        fields = [point for node, point in nodes() if node.get("class") == "android.widget.EditText"]
        if len(fields) == 1:
            adb("shell", "input", "tap", *fields[0])
            if previous:
                adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(["KEYCODE_DEL"] * len(previous)))
            adb("shell", "input", "text", name)
            tap("确定")
            return
        time.sleep(.2)
    raise AssertionError("group name field missing")


def synced(dav, name, *, group_pin, book_pin, member):
    """Wait for automatic publication. Trial book IDs must stay off WebDAV."""
    until = time.monotonic() + 12
    while time.monotonic() < until:
        with dav.lock:
            org = json.loads(dav.files.get(SHELF, b"{}")).get("organization", {})
        if org.get("groups"):
            group, = org["groups"]
            pins = {key: row["value"] for key, row in org["pins"].items()}
            members = {key: row["value"] for key, row in org["members"].get(group, {}).items()}
            assert set(pins) <= {group, BOOK} and set(members) <= {BOOK}, org
            if (org["groups"][group]["value"] == name and pins.get(group) is group_pin
                    and pins.get(BOOK) is book_pin and members.get(BOOK) is member):
                return group
        time.sleep(.2)
    raise AssertionError((name, org, dav.calls[-6:]))


def exercise(dav):
    phone(dav, "connect", groups=True)
    phone(dav, "import", id=OTHER_URL, raw=OTHER)
    cards(IMPORTED, SAMPLE, THIRD)
    tap("管理")
    tap(IMPORTED)
    tap(SAMPLE)
    control("移入分组")
    snap("multi-select")
    tap("移入分组")
    tap("新建分组")
    name_group("Summer")
    control("返回书架")
    cards(IMPORTED, SAMPLE, absent=(THIRD,))
    press(IMPORTED, hold=True)
    tap("置顶书籍")
    tap("分组设置")
    tap("置顶分组")
    group = synced(dav, "Summer", group_pin=True, book_pin=True, member=True)
    tap("分组设置")
    tap("重命名")
    name_group("Journeys", "Summer")
    assert synced(dav, "Journeys", group_pin=True, book_pin=True, member=True) == group
    assert "已置顶" in cards(IMPORTED, SAMPLE)[IMPORTED][0]
    snap("inside")
    tap("返回书架")
    tiles = cards("Journeys", THIRD, absent=(IMPORTED, SAMPLE, "Summer"))
    assert tiles["Journeys"][0] == "Journeys，分组，2 本，已置顶", tiles
    snap("grid")
    tap("列表视图")
    control("封面视图")
    cards("Journeys", THIRD, absent=(IMPORTED, SAMPLE))
    snap("list")
    print("PASS multi-select, create and move, rename, group and book pins, mixed grid and list", flush=True)

    press(THIRD, hold=True)
    tap("移入分组")
    tap("Journeys")
    control("返回书架")
    cards(IMPORTED, SAMPLE, THIRD)
    adb("shell", "input", "keyevent", "BACK")
    cards("Journeys", absent=(IMPORTED, SAMPLE, THIRD))
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    control("封面视图")
    tiles = cards("Journeys", absent=(IMPORTED, SAMPLE, THIRD))
    assert tiles["Journeys"][0] == "Journeys，分组，3 本，已置顶", tiles
    press("Journeys")
    tiles = cards(IMPORTED, SAMPLE, THIRD)
    assert "已置顶" in tiles[IMPORTED][0], tiles
    snap("restored")
    press(IMPORTED, hold=True)
    tap("取消置顶")
    press(IMPORTED, hold=True)
    tap("移出分组")
    cards(SAMPLE, THIRD, absent=(IMPORTED,))
    assert synced(dav, "Journeys", group_pin=True, book_pin=False, member=False) == group
    tap("返回书架")
    tiles = cards("Journeys", IMPORTED, absent=(SAMPLE, THIRD))
    assert int(tiles["Journeys"][1][1]) < int(tiles[IMPORTED][1][1]), tiles
    print("PASS existing group, restart, unpin one book, return to shelf with group still pinned", flush=True)

    press("Journeys", hold=True)
    tap("取消置顶")
    assert synced(dav, "Journeys", group_pin=False, book_pin=False, member=False) == group
    press("Journeys", hold=True)
    tap("删除分组")
    control("删除")
    snap("delete-confirmation")
    tap("删除")
    cards(IMPORTED, SAMPLE, THIRD, absent=("Journeys",))
    assert synced(dav, None, group_pin=False, book_pin=False, member=False) == group
    tap("封面视图")
    control("列表视图")
    cards(IMPORTED, SAMPLE, THIRD, absent=("Journeys",))
    press(IMPORTED)
    control("第一章 晨雾")
    adb("shell", "input", "keyevent", "BACK")
    control("继续阅读")
    print("PASS independent group unpin, delete only the group, all three books retained", flush=True)


def run():
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("Requires assertions and an isolated Plus lab build")
    verify_emulator()
    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    adb("shell", "run-as", PACKAGE, "id")
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    launch()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)


if __name__ == "__main__":
    run()
