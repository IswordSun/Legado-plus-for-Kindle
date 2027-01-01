"""Typography previews, local themes and persistence on the isolated LegadoLab.

The bridge only imports a generated TXT. Settings are changed using the reader
and profile controls, then checked against actual text geometry and pixels.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import time

from PIL import Image

from android_groups_replay import initialize, phone
from android_groups_ui import IMPORTED, PACKAGE, adb, control, launch, press, server, tap
from android_reader_find_ui import bounds, text, wait_for

OUT = Path(".build/lifecycle-evidence/android-reader-themes")
TITLE = "第一章 启航"
START = "微风推开海雾"
RAW = (f"{TITLE}\n{START}，码头的灯一盏盏熄灭。\n\n"
       "一封迟来的明信片，落在渡船的甲板上。\n岸边最后一盏灯还亮着。\n"
       "第二章 归来\n夜色笼罩山谷。\n")
KEY = "local://" + sha256(RAW.encode()).hexdigest()
SLOT = "自定义 1"


def snap(name):
    time.sleep(.32)
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(raw)
    return Image.open(BytesIO(raw)).convert("RGB")


def body(name, geometry=lambda box: True):
    def region(ui):
        return next((bounds(n) for n, _ in ui if START in n.get("text", "")), None)
    ui = wait_for("reader " + name, lambda tree: TITLE in text(tree) and "1 / 2" in text(tree)
                  and region(tree) is not None and geometry(region(tree)))
    box = region(ui)
    return box, snap(name).crop(box).tobytes()


def panel(theme, size, font="霞鹜文楷", width=None):
    def ready(ui):
        if width is not None and not width(max(bounds(n)[2] for n, _ in ui)):
            return False
        return (all(label in text(ui) for label in ("阅读主题", "取消", "应用", "保存与管理"))
                and any(n.get("text", "").split("·")[0].strip() == theme and font in n.get("text", "")
                        and f"{size} 号" in n.get("text", "") for n, _ in ui))
    return wait_for((theme, font, size), ready)


def value(ui, label):
    return next((n.get("text") for n, _ in ui if n.get("content-desc") == label + "数值"), None)


def check_rotation():
    old = re.search(r"Override size: (\d+x\d+)", adb("shell", "wm", "size").decode())
    try:
        adb("shell", "wm", "size", "690x1430")
        panel("自选排版", 17, "衬线", lambda w: w <= 690)
        snap("compact")
        adb("shell", "wm", "size", "1430x690")
        panel("自选排版", 17, "衬线", lambda w: w > 840)
        snap("landscape")
    finally:
        adb("shell", "wm", "size", old.group(1) if old else "reset")
    panel("自选排版", 17, "衬线", lambda w: 690 < w <= 840)


def margins():
    ui = wait_for("scrollable parameters", lambda tree: value(tree, "字号") == "17")
    if "首行缩进" not in text(ui):
        regions = [bounds(n) for n, _ in ui if n.get("class") == "android.widget.ScrollView"
                   and n.get("scrollable") == "true" and n.get("content-desc") != "排版预览"]
        left, top, _, bottom = max(regions, key=lambda box: box[3] - box[1])
        x = str(left + 28)
        adb("shell", "input", "swipe", x, str(bottom - 44), x, str(top + 24), "420")
    control("首行缩进")
    tap("首行缩进")
    tap("增大上边距")
    tap("减小下边距")

    def changed(tree):
        checks = {n.get("text"): n.get("checked") for n, _ in tree if n.get("checkable") == "true"}
        return (checks.get("首行缩进") == "false" and checks.get("去除空行") == "true"
                and value(tree, "上边距") == "1" and value(tree, "下边距") == "13")
    wait_for("independent margins and switches", changed)
    snap("margins")


def customize():
    before = body("classic")
    adb("shell", "input", "tap", "420", "820")
    tap("阅读排版")
    panel("经典", 19)
    snap("controls")
    tap("大字")
    panel("大字", 26)
    snap("large-preview")
    tap("取消")
    assert body("cancelled") == before, "Preview changed the original page"

    adb("shell", "input", "tap", "420", "820")
    tap("阅读排版")
    tap("紧凑")
    panel("紧凑", 16)
    tap("增大字号")
    tap("正文字体")
    tap("衬线")
    tap("返回排版")
    ui = panel("自选排版", 17, "衬线")
    assert value(ui, "行间距") == "3"
    tap("行间距滑杆")
    wait_for("slider adjusted line spacing", lambda tree: value(tree, "行间距") not in (None, "3"))
    check_rotation()
    margins()
    tap("保存与管理")
    tap("保存" + SLOT)
    panel(SLOT, 17, "衬线")
    tap("应用")
    applied = body("applied", lambda box: box[0] < before[0][0])
    assert applied[1] != before[1]
    print("PASS cancelled preview pixel match, font, slider, rotation, margins and applied custom theme", flush=True)

    adb("shell", "input", "tap", "420", "820")
    tap("阅读排版")
    panel(SLOT, 17, "衬线")
    tap("大字")
    tap("保存与管理")
    tap("覆盖" + SLOT)
    control("确认覆盖")
    snap("overwrite")
    tap("取消")
    wait_for("unchanged slot", lambda ui: "衬线 · 17 号" in text(ui))
    tap("覆盖" + SLOT)
    tap("确认覆盖")
    panel(SLOT, 26, "衬线")
    tap("取消")
    assert body("saved-only") == applied, "Saving a custom slot applied the preview"
    print("PASS overwrite requires confirmation and does not alter the active style", flush=True)


def restart():
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("我的")
    tap("阅读主题")
    panel("自选排版", 17, "衬线")
    tap(SLOT)
    panel(SLOT, 26, "衬线")
    snap("profile")
    tap("应用")
    tap("书架")
    press(IMPORTED)
    box, _ = body("profile-applied")
    assert box[0] >= 40, box  # 22 dp on LegadoLab, not the previous compact 14 dp.
    adb("shell", "input", "tap", "420", "820")
    tap("阅读排版")
    tap("保存与管理")
    tap("删除" + SLOT)
    control("确认删除")
    snap("delete")
    tap("取消")
    tap("删除" + SLOT)
    tap("确认删除")
    ui = panel("大字", 26, "衬线")
    assert SLOT not in text(ui)
    tap("保存与管理")
    control("保存" + SLOT)
    snap("empty-slots")
    tap("返回")
    tap("取消")
    assert body("after-delete")[0] == box
    print("PASS restored separate reader/slot styles, applied via profile, cancelled and confirmed deletion", flush=True)


def run():
    initialize()
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as lab:
        phone(lab, "import", id=KEY, raw=RAW, local=True)
        press(IMPORTED)
        customize()
        restart()
        assert not lab.calls, lab.calls


if __name__ == "__main__":
    run()
