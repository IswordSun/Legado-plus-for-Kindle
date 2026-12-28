"""Read a generated UTF-8 JSON file via Android's real system document picker.

This runs only on the disposable LegadoLab AVD. It never selects another
file and does not require a device-wide storage permission.
"""
import json
import re
import secrets
import subprocess
import time
from xml.etree import ElementTree

from android_sources_ui import OUT, adb, control, initialize, phone, reverse, server, snap, tap, wait
from source_replay import make_sources


def picker_buttons():
    # Restrict navigation to the platform document picker. Do not save a UI
    # dump or select files by location, index, or a partial name match.
    try:
        xml = adb("shell", "-tt", "uiautomator dump /dev/tty")
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 137:
            raise
        xml = exc.stdout
    start, end = xml.find(b"<hierarchy"), xml.rfind(b"</hierarchy>")
    if min(start, end) < 0:
        return {}
    choices = {}
    for node in ElementTree.fromstring(xml[start:end+len(b"</hierarchy>")]).iter("node"):
        if node.get("package") not in ("com.android.documentsui", "com.google.android.documentsui"):
            continue
        if node.get("enabled") != "true":
            continue
        l, t, r, b = map(int, re.findall(r"-?\d+", node.get("bounds")))
        if r <= l or b <= t:
            continue
        for key in ("text", "content-desc"):
            label = node.get(key, "").strip()
            if label:
                choices[label] = (str((l+r)//2), str((t+b)//2))
    return choices


def pick(name):
    end = time.monotonic() + 22
    opened = downloads = False
    while time.monotonic() < end:
        choices = picker_buttons()
        if name in choices:
            adb("shell", "input", "tap", *choices[name])
            return
        if not opened and not downloads:
            for key in ("Show roots", "显示根目录", "Show navigation drawer", "显示导航抽屉"):
                if key in choices:
                    adb("shell", "input", "tap", *choices[key])
                    opened = True
                    break
        elif opened and not downloads:
            for key in ("Downloads", "下载内容", "下载"):
                if key in choices:
                    adb("shell", "input", "tap", *choices[key])
                    downloads = True
                    break
        time.sleep(.25)
    raise AssertionError(("Generated document missing from picker", opened, downloads))


def exercise(dav):
    phone(dav, "connect", sources=True, auto=True, library=False, groups=False, stats=False, annotations=False)
    names = ["海潮书房", "山野文库", "晨光漫画", "岛屿随笔", "旅人手记", "灯塔小站"]
    tags = ["小说，文学", "自然", "漫画", "文学", "旅行", ""]
    rows, expected = [], {}
    for index, title in enumerate(names):
        row = make_sources(f"https://s{index+1}.example.test")[index % 2]
        enabled = index != 2
        row.update(bookSourceName=title, bookSourceGroup=tags[index], enabled=enabled)
        expected[row["bookSourceUrl"]] = (title, tags[index], enabled)
        rows.append(row)
    # Name is random, and noclobber prevents replacing an existing document.
    name = "LP" + secrets.token_hex(3) + ".json"
    path = "/sdcard/Download/" + name
    raw = json.dumps(rows, ensure_ascii=False).encode()
    adb("shell", "-T", f"set -C; cat >{path}", data=raw)
    assert adb("exec-out", "cat", path) == raw
    adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", "file://" + path)
    tap("发现")
    tap("书源管理")
    tap("导入书源")
    tap("从文件导入")
    pick(name)
    control("确认导入")
    snap("file-preview")
    tap("确认导入")
    saved = wait(dav, expected)
    for row in rows:
        actual = saved[row["bookSourceUrl"]]
        assert actual["ruleSearch"] == row["ruleSearch"]
        assert actual["ruleContent"] == row["ruleContent"]
    control("山野文库")
    snap("file-list")
    tap("全部分组")
    tap("文学")
    tap("多选")
    tap("全选")
    control("已选 2 个")
    print("PASS real document picker, UTF-8 JSON, six source rules, upload and multi-tag filter")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
