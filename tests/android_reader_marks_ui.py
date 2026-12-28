"""Read, change and export synthetic annotations on the isolated LegadoLab AVD.

Use --edit or --export to run just one branch, or --selection for the separate
long-press editor test. The loopback fixture is offline for the entire UI
exercise. No existing document is selected or overwritten.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import time
from xml.etree import ElementTree

from android_groups_ui import IMPORTED, adb, cards, nodes, press, tap
from android_export_ui import picker
from android_reader_find_ui import bounds, text, wait_for
from android_sources_replay import initialize, phone, reverse, server
from android_sources_ui import enter

OUT = Path(".build/lifecycle-evidence/android-reader-marks")
FIRST, SECOND = "第一章 晨雾", "第二章 夜航"
OTHER, FLAG = "旧日的潮汐表。", "绿灯亮起。"
HIT, LINE = "Harbour [灯塔] 指引归途。", "Harbour 码头的白船。"
NOTE, DRAFT = "SeaNote", "NightWatch"
HINT = "查找章节、摘录或笔记"
RAW = f"{FIRST}\n{OTHER}\n{FLAG}\n{SECOND}\n{HIT}\n{LINE}\n第三章 归帆\n天边渐渐泛白。\n"
KEY = "local://" + sha256(RAW.encode()).hexdigest()
DIR = "/sdcard/Download/"


def snap(name):
    (OUT / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def visible(*parts, absent=()):
    def check(tree):
        value = text(tree)
        return all(s in value for s in parts) and not any(s in value for s in absent)
    return wait_for(str((parts, absent)), check)


def prepare(dav):
    phone(dav, "connect", auto=False)
    phone(dav, "import", id=KEY, raw=RAW)
    result = phone(dav, "notes", id=KEY, action="seed", items=[
        dict(index=0, quote=OTHER, note="Tide"),
        dict(index=0, quote=FLAG, bookmark=True),
        dict(index=1, quote=HIT, note=NOTE),
        dict(index=1, quote=LINE),
    ])["result"]
    assert result["count"] == 4, result["rows"]
    dav.offline = True
    press(IMPORTED)
    visible(FIRST, OTHER, "1 / 3")


def notes():
    # Reader controls now appear in an overlay when the centre of the page is tapped.
    adb("shell", "input", "tap", "420", "820")
    tap("书签与笔记")
    visible("阅读笔记", "4 条", "导出", "关闭")
    tap("笔记")
    visible("2 条", OTHER, HIT, NOTE, absent=(LINE, FLAG))


def landscape_editor(value):
    def aligned(tree):
        field = next((bounds(n) for n, _ in tree if n.get("class") == "android.widget.EditText"
                      and n.get("text") == value), None)
        save = next((bounds(n) for n, _ in tree if n.get("text") == "保存"), None)
        length = next((bounds(n) for n, _ in tree if n.get("text") == f"{len(value.encode())} / 256 字节"), None)
        if not field or not save or not length:
            return False
        # On the API 35 lab keyboard the suggestion strip starts at y=229.
        # Check a 40px text line. The counter also has transparent padding below.
        return (save[2] > 840 and field[2] < save[0] and field[3] - field[1] >= 70
                and max(field[3], save[3], length[1]+40) <= 229 and length[3] - length[1] >= 29
                and field[1] < save[3] and save[1] < field[3])
    wait_for("landscape input and save both clear of IME", aligned)


def edit():
    notes()
    snap("notes")
    tap(NOTE)
    visible("笔记详情", SECOND, HIT, NOTE, "跳转原文")
    snap("detail")
    tap("编辑笔记")
    enter(NOTE, DRAFT, old=NOTE)
    original = re.search(r"Override size: (\d+x\d+)", adb("shell", "wm", "size").decode())
    try:
        adb("shell", "wm", "size", "1430x690")
        landscape_editor(DRAFT)
        snap("edit-landscape")
    finally:
        adb("shell", "wm", "size", original.group(1) if original else "reset")
    wait_for("restored draft", lambda ui: DRAFT in text(ui) and "保存" in text(ui)
             and max(bounds(n)[2] for n, _ in ui) <= 840)
    tap("保存")
    visible("阅读笔记", "2 条", HIT, DRAFT, absent=(NOTE,))
    snap("edited")
    tap(DRAFT)
    tap("编辑笔记")
    tap(DRAFT)
    adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(["KEYCODE_DEL"] * len(DRAFT)))
    tap("只删笔记")
    visible("保留原划线", "确认删除")
    snap("clear-note")
    tap("确认删除")
    visible("阅读笔记", "1 条", OTHER, absent=(HIT, DRAFT))
    tap("划线")
    visible("2 条", HIT, LINE, absent=(DRAFT, NOTE))
    snap("kept-underline")
    tap(LINE)
    tap("删除")
    visible("删除划线", LINE, "确认删除")
    tap("确认删除")
    visible("阅读笔记", "1 条", HIT, absent=(LINE,))
    tap("全部")
    visible("3 条", "书签 · " + FIRST, OTHER, HIT, absent=(LINE,))
    tap(HIT)
    visible("划线详情", "添加笔记", "跳转原文")
    tap("跳转原文")
    visible("2 / 3", SECOND, HIT, LINE)
    snap("jump")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    visible("1 / 3", FIRST, OTHER)
    print("PASS rotated draft, saved edit, retained underline, separate deletion, jump and return", flush=True)


def fresh_name(name):
    # On a repeated run only edit the suggestion in DocumentsUI's name field.
    # A file row may carry the exact same text. Never click it or agree to replace.
    files = adb("shell", "ls", "-1", DIR).decode().splitlines()
    if name not in files:
        return name
    tail = Path(name).suffix
    tag = "lab" + token_hex(5)
    new = name[:-len(tail)] + tag + tail
    assert new not in files
    end = time.monotonic() + 15
    while time.monotonic() < end:
        try:
            raw = adb("shell", "-tt", "uiautomator dump /dev/tty")
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 137:
                raise
            raw = exc.stdout
        start, stop = raw.find(b"<hierarchy"), raw.rfind(b"</hierarchy>")
        if 0 <= start < stop:
            tree = ElementTree.fromstring(raw[start:stop+len(b"</hierarchy>")])
            fields = [n for n in tree.iter("node") if n.get("package") in
                      ("com.android.documentsui", "com.google.android.documentsui") and
                      n.get("class") == "android.widget.EditText" and n.get("enabled") == "true"
                      and n.get("text") == name]
            if len(fields) == 1:
                left, top, right, bottom = bounds(fields[0])
                assert right > left and bottom > top
                adb("shell", "input", "tap", str((left+right)//2), str((top+bottom)//2))
                adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(["KEYCODE_DPAD_LEFT"] * len(tail)))
                adb("shell", "input", "text", tag)
                return new
        time.sleep(.15)
    raise AssertionError("Document name already exists and no editable suggestion was found")


def export():
    notes()
    enter(HINT, "harbour")
    adb("shell", "input", "keyevent", "KEYCODE_ENTER")
    visible("1 条", HIT, NOTE, absent=(OTHER, LINE, FLAG))
    snap("filtered")
    original = adb("shell", "ls", "-1", DIR)
    tap("导出")
    tap("TXT")
    picker(f"{IMPORTED}-阅读笔记.txt", cancel=True)
    visible("阅读笔记", "1 条", "harbour", HIT, NOTE, absent=(OTHER, LINE, FLAG, "导出笔记"))
    assert adb("shell", "ls", "-1", DIR) == original
    print("PASS cancelled export preserved filters and created no document", flush=True)
    for button, suffix in (("TXT", "txt"), ("Markdown", "md")):
        tap("导出")
        visible("导出笔记", "当前筛选的 1 条记录", "Markdown", "TXT")
        snap("formats-" + suffix)
        tap(button)
        name = fresh_name(f"{IMPORTED}-阅读笔记.{suffix}")
        picker(name)
        visible("阅读笔记", "1 条", "harbour", HIT, NOTE, absent=(OTHER, LINE, FLAG, "导出笔记"))
        data = adb("exec-out", "cat", DIR + name)
        # Independent expectations check formatting, escaping and filter scope.
        md = suffix == "md"
        expected = ["# " + IMPORTED if md else IMPORTED, "笔记 · 1 条",
                    "## " + SECOND if md else SECOND, ("### " if md else "") + "1 · 笔记",
                    r"> Harbour \[灯塔\] 指引归途。" if md else HIT, "笔记　" + NOTE]
        assert data == ("\n\n".join(expected) + "\n\n").encode(), (name, len(data))
        print("PASS", button, "filtered export through system picker and byte check", name, flush=True)
    tap("关闭")
    tap("收起阅读菜单")
    visible(FIRST, "1 / 3")


def selection(dav):
    from io import BytesIO
    from PIL import Image

    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    raw = f"{FIRST}\nBeacon\n{OTHER}\n{SECOND}\n{FLAG}\n"
    key = "local://" + sha256(raw.encode()).hexdigest()
    phone(dav, "connect", auto=False)
    phone(dav, "import", id=key, raw=raw)
    assert phone(dav, "notes", id=key)["result"]["count"] == 0
    dav.offline = True
    press(IMPORTED)

    def reopen(expected):
        tree = visible(IMPORTED, FIRST, "Beacon", OTHER, "1 / 2")
        body, = [n for n, _ in tree if "Beacon" in n.get("text", "")]
        left, top, right, _ = bounds(body)
        x, y = str(left + (right - left) // 11), str(top + 24)
        adb("shell", "input", "swipe", x, y, x, y, "800")
        if any(n.get("text") == "写笔记" for n, _ in nodes()):
            tap("写笔记")
        else:
            # Android 15's floating selection toolbar may not be visible to
            # UiAutomator. Match 写笔记 AND its adjacent ellipsis with the
            # LegadoLab masks from android_reader_find_ui before any tap.
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                png = adb("exec-out", "screencap", "-p")
                frame = Image.open(BytesIO(png)).convert("L")
                assert frame.size == (840, 1640)
                (OUT / "selection-menu.png").write_bytes(png)
                def mask(rect):
                    return sha256(frame.crop(rect).point(lambda v: 255 if v < 105 else 0, "1").tobytes()).hexdigest()
                cy = top - 69
                if (mask((531, cy-22, 629, cy+22)) == "8db8bc24fe89f23ba8b2e5f1c0408ffba04c4e574358c31e5c4246d8a0b756d0"
                        and mask((675, cy-23, 725, cy+23)) == "c8b23709c7f84b5779409d7421c597fda7a8068465f1b8d31fb6557a3946cc3e"):
                    adb("shell", "input", "tap", "580", str(cy))
                    break
                time.sleep(.15)
            else:
                raise AssertionError("Unrecognized selection menu, refusing coordinate tap")
        if expected is None:
            visible("写笔记", "选中的文字", "Beacon", "保存")
            return
        wait_for("existing note prefilled", lambda ui: "保存" in text(ui) and "Beacon" in text(ui)
                 and any(n.get("class") == "android.widget.EditText" and n.get("text") == expected
                         for n, _ in ui))

    visible(FIRST, "Beacon", "1 / 2")
    tap("书签与笔记")
    visible("阅读笔记", "知道了", absent=("导出",))
    snap("empty")
    tap("知道了")
    reopen(None)
    enter("输入你的想法", NOTE)
    try:
        adb("shell", "wm", "size", "1430x690")
        landscape_editor(NOTE)
        snap("selection-new-landscape")
    finally:
        adb("shell", "wm", "size", "840x1640")
    visible("写笔记", "保存", NOTE)
    tap("保存")
    reopen(NOTE)
    snap("selection-prefilled")
    enter(NOTE, DRAFT, old=NOTE)
    try:
        adb("shell", "wm", "size", "1430x690")
        landscape_editor(DRAFT)
        snap("selection-edit-landscape")
    finally:
        adb("shell", "wm", "size", "840x1640")
    visible("编辑笔记", "保存", DRAFT)
    tap("保存")
    reopen(DRAFT)
    snap("selection-reopened")
    tap("取消")
    tap("书签与笔记")
    visible("阅读笔记", "1 条", "笔记 · " + FIRST, "Beacon", DRAFT, absent=(NOTE,))
    snap("selection-single")
    tap("关闭")
    tap("返回")
    cards(IMPORTED)
    result = phone(dav, "notes", id=key, action="list")["result"]
    assert result["count"] == 1 and result["rows"][0]["kind"] == "笔记", result["rows"]
    assert result["rows"][0]["revision"]
    print("PASS created from selection, rotated draft, prefilled, edited and reopened exactly one note", flush=True)


def run():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--edit", action="store_true")
    options.add_argument("--export", action="store_true")
    options.add_argument("--selection", action="store_true")
    args = options.parse_args()
    if args.selection and (args.edit or args.export):
        options.error("--selection uses its own fixture and must run alone")
    initialize()
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        if args.selection:
            selection(dav)
            return
        prepare(dav)
        if args.export or not args.edit:
            export()
        if args.edit or not args.export:
            edit()


if __name__ == "__main__":
    run()
