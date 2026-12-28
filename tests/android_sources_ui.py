"""Drive the real source manager on disposable LegadoLab using synthetic JSON.

Only account setup uses the replay bridge. All source mutations go through
the app's controls and are verified at the other end of a local DAV server.
"""
import json
from pathlib import Path
import shlex
import time

from android_sources_replay import EDITS, SHELF, initialize, ledger, manifest, phone
from android_groups_ui import PACKAGE, adb, control, launch, nodes, reverse, server, tap

OUT = Path(".build/lifecycle-evidence/android-sources")
FIRST = "https://alpha.example.test"
SECOND = "https://beta.example.test"
THIRD = "https://gamma.example.test"


def snap(name):
    time.sleep(.4)
    (OUT / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def enter(label, value, old=""):
    # The AVD keyboard accepts ASCII. Keep metacharacters inside one argument
    # on Android, including the quotes around JSON field names.
    assert value.isascii() and " " not in value and "%s" not in value
    end = time.monotonic() + 10
    while time.monotonic() < end:
        fields = [pt for n, pt in nodes() if n.get("class") == "android.widget.EditText"
                  and label in (n.get("text"), n.get("content-desc"), n.get("hint"))]
        if fields:
            adb("shell", "input", "tap", *fields[0])
            break
        time.sleep(.16)
    else:
        raise AssertionError("Missing field: " + label)
    if old:
        adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(["KEYCODE_DEL"] * len(old)))
    # Each virtual keystroke is synchronous. Splitting the JSON keeps even a
    # busy cold emulator below the helper's ten second per-command timeout.
    for start in range(0, len(value), 36):
        adb("shell", "input text " + shlex.quote(value[start:start+36]))
    control(value)


def paste(rows):
    tap("导入书源")
    tap("粘贴 JSON")
    enter("书源 JSON", json.dumps(rows, separators=(",", ":")))
    tap("预览")
    control("导入预览")


def wait(dav, expected, deleted=()):
    end = time.monotonic() + 14
    while time.monotonic() < end:
        with dav.lock:
            data = manifest(dav)["sources"] if SHELF in dav.files else {}
            if set(expected) == set(data):
                same = all(
                    (row["bookSourceName"], row.get("bookSourceGroup", ""), row.get("enabled", True)) == expected[url]
                    for url, row in data.items()
                )
                if same and all(EDITS in dav.files and ledger(dav, url)["value"] is True for url in deleted):
                    return data
        time.sleep(.2)
    raise AssertionError((expected, data, dav.calls[-8:]))


def exercise(dav):
    phone(dav, "connect", sources=True, auto=True, library=False, groups=False, stats=False, annotations=False)
    tap("发现")
    tap("书源管理")
    control("还没有书源")
    snap("empty")
    initial = [
        dict(bookSourceUrl=FIRST, bookSourceName="Atlas", bookSourceGroup="Travel"),
        dict(bookSourceUrl=SECOND, bookSourceName="Beacon", bookSourceGroup="Travel"),
        dict(bookSourceUrl=THIRD, bookSourceName="Cloud", bookSourceGroup="Science", enabled=False),
    ]
    paste(initial)
    control("确认导入")
    snap("preview")
    assert not dav.files.get(SHELF) or not manifest(dav)["sources"]
    tap("确认导入")
    expected = {FIRST: ("Atlas", "Travel", True), SECOND: ("Beacon", "Travel", True),
                THIRD: ("Cloud", "Science", False)}
    wait(dav, expected)
    control("多选")
    control("启用Cloud")
    snap("list")
    paste(dict(initial[1], bookSourceName="Maple"))
    control("确认覆盖")
    assert manifest(dav)["sources"][SECOND]["bookSourceName"] == "Beacon"
    tap("确认覆盖")
    expected[SECOND] = ("Maple", "Travel", True)
    wait(dav, expected)
    tap("启用Cloud")
    expected[THIRD] = ("Cloud", "Science", True)
    wait(dav, expected)
    print("PASS paste preview, same-address update, explicit confirmation and individual enable", flush=True)

    enter("搜索名称、网址或分组", "tlas")
    control("Atlas")
    assert "Cloud" not in {node.get("text") for node, _ in nodes()}
    tap("清除")
    tap("全部分组")
    tap("Travel")
    tap("多选")
    tap("全选")
    control("已选 2 个")
    control("分组")
    snap("selected")
    try:
        adb("shell", "wm", "size", "690x1430")
        control("已选 2 个")
        snap("compact")
        adb("shell", "wm", "size", "1430x690")
        control("已选 2 个")
        control("停用")
        snap("landscape")
    finally:
        adb("shell", "wm", "size", "840x1640")
    control("已选 2 个")
    tap("停用")
    expected[FIRST] = ("Atlas", "Travel", False)
    expected[SECOND] = ("Maple", "Travel", False)
    wait(dav, expected)
    tap("Travel")
    tap("全部分组")
    tap("已停用")
    tap("多选")
    tap("全选")
    control("已选 2 个")
    tap("分组")
    enter("书源分组", "Library")
    tap("保存")
    expected[FIRST] = ("Atlas", "Library", False)
    expected[SECOND] = ("Maple", "Library", False)
    wait(dav, expected)
    print("PASS search, group/status filters, rotation, filtered selection, batch disable and assign", flush=True)

    tap("全部")
    tap("Atlas")
    control("书源详情")
    snap("detail")
    tap("编辑信息")
    enter("书源名称", "Ocean", old="Atlas")
    tap("保存")
    expected[FIRST] = ("Ocean", "Library", False)
    wait(dav, expected)
    tap("编辑规则")
    control("书源 JSON")
    snap("editor")
    tap("取消编辑")
    tap("返回书源管理")
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("发现")
    tap("书源管理")
    control("Ocean")
    tap("已停用")
    tap("多选")
    tap("全选")
    tap("删除")
    control("取消")
    snap("delete")
    tap("取消")
    assert len(manifest(dav)["sources"]) == 3
    tap("删除")
    tap("删除")
    wait(dav, {THIRD: expected[THIRD]}, (FIRST, SECOND))
    tap("全部")
    control("Cloud")
    print("PASS detail, rename, JSON editor, relaunch, cancelled and confirmed deletion with tombstones", flush=True)


if __name__ == "__main__":
    initialize()
    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
