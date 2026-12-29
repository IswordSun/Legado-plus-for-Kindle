"""Full-book search on the disposable LegadoLab AVD, using only a local TXT.

The lab bridge imports the fixture once, with no DAV account or reverse tunnel.
Search, navigation, rotation, and selection all use the real reader controls.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import time

from PIL import Image

from android_groups_replay import initialize, phone
from android_groups_ui import IMPORTED, adb, nodes, press, server, tap
from android_sources_ui import enter

OUT = Path(".build/lifecycle-evidence/android-reader-find")
FIRST, SECOND = "第一章 晨雾", "第二章 港口"
QUERY = "Harbour"
MARKERS = ("蓝色钟塔", "码头北侧", "红砖仓库")
TXT = f"""{FIRST}
Beacon
一束光穿过海雾，照亮了清晨的航道。
{SECOND}
蓝色钟塔上的 Harbour 是旧时的港名。潮水退去之后，船工们把渔网铺在石阶上，准备迎接第一班邮轮。
码头北侧的 Harbour 刻在一块铜牌上。孩子们趴在栏杆边，听海鸥从桅杆上飞过，船长轻轻拉响汽笛。
红砖仓库门口也有 Harbour 的字样。暮色降临，港湾里的灯一盏盏亮起来。
第三章 归帆
明天的海风仍会吹向远方。
"""
BOOK = "local://" + sha256(TXT.encode()).hexdigest()


def snap(name):
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(raw)
    return Image.open(BytesIO(raw)).convert("RGB")


def wait_for(description, predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tree = list(nodes())
        if tree and predicate(tree):
            return tree
        time.sleep(.15)
    raise AssertionError((description, [(n.get("text", "")[:80], n.get("content-desc")) for n, _ in tree]))


def text(tree):
    return "\n".join(n.get("text", "") for n, _ in tree)


def bounds(n):
    return tuple(map(int, re.findall(r"-?\d+", n.get("bounds"))))


def origin():
    return wait_for("original chapter", lambda ui: FIRST in text(ui) and "Beacon" in text(ui)
                    and not any(n.get("content-desc") == "收起阅读菜单" for n,_ in ui)
                    and "返回原处" not in text(ui) and "Harbour" not in text(ui))


def results(current=False, landscape=False):
    def ready(tree):
        labels = text(tree)
        return (all(token in labels for token in ("全书查找", QUERY, "找到 3 处", "已查 3 / 3 章", SECOND))
                and ("当前 · " + SECOND in labels if current else all(m in labels for m in MARKERS))
                and (not landscape or max(bounds(n)[2] for n, _ in tree) > 840))

    return wait_for("three matching excerpts", ready)


def excerpt(tree, marker):
    row, = [(n, point) for n, point in tree if marker in n.get("text", "") and QUERY in n.get("text", "")]
    return row


def choose(tree, marker):
    _, point = excerpt(tree, marker)
    adb("shell", "input", "tap", *point)


def hit(index, name):
    def ready(tree):
        return ("返回原处" in text(tree) and QUERY in text(tree)
                and any(n.get("content-desc") == "查找结果"
                        and n.get("text", "").replace(" ", "") == f"结果{index}/3" for n, _ in tree))

    tree = wait_for(f"reading match {index}/3", ready)
    labels = {n.get("text", "") for n, _ in tree}
    assert labels.isdisjoint(("上一章", "下一章", "2 / 3")), labels
    controls = {"返回原处", "查找结果", "结束查找"}
    if index > 1:
        controls.add("上一处")
    if index < 3:
        controls.add("下一处")
    centers = {n.get("content-desc") or n.get("text"): int(point[1]) for n, point in tree}
    y = [centers[action] for action in controls]
    assert max(y) - min(y) <= 4, centers
    frame = snap(name)
    body, = [n for n, _ in tree if QUERY in n.get("text", "")]
    colors = frame.crop(bounds(body)).getcolors(maxcolors=frame.width * frame.height)
    assert sum(count for count, rgb in colors if rgb == (138, 219, 196)) > 500, name  # 0xff8adbc4
    # A focused selectable TextView used to tint the entire text block grey.
    left, top, right, bottom = bounds(body)
    paper = frame.getpixel((left-4, (top+bottom)//2))
    assert sum(n for n,rgb in colors if rgb == paper) > (right-left)*(bottom-top)*.45, name


def navigate():
    adb("shell", "input", "tap", "420", "820")
    tap("全书查找")
    enter("输入要查找的内容", QUERY)
    tap("查找")
    tree = results()
    frame = snap("matches")
    # Require a real highlight inside every excerpt, not just three matching labels.
    for marker in MARKERS:
        node, _ = excerpt(tree, marker)
        colors = frame.crop(bounds(node)).getcolors(maxcolors=frame.width * frame.height)
        assert node.get("text").startswith(marker), node.get("text")
        assert sum(count for count, rgb in colors if rgb == (255, 223, 160)) > 50, marker
    choose(tree, MARKERS[0])
    hit(1, "first")
    tap("下一处")
    hit(2, "second")
    tap("下一处")
    hit(3, "last")
    tap("上一处")
    hit(2, "previous")
    tap("查找结果")
    results(current=True)
    snap("current")
    print("PASS three highlighted excerpts, chapter jump, forward/back and active match", flush=True)


def landscape():
    size = adb("shell", "wm", "size").decode()
    original = re.search(r"Override size: (\d+x\d+)", size)
    try:
        adb("shell", "wm", "size", "1430x690")
        tree = results(current=True, landscape=True)
        snap("landscape-results")
        choose(tree, MARKERS[1])
        hit(2, "landscape-reader")
        tap("返回原处")
        origin()
        snap("returned")
    finally:
        adb("shell", "wm", "size", original.group(1) if original else "reset")
    origin()
    print("PASS rotation kept query and active match, returned to the original chapter", flush=True)


def select_beacon(action, capture):
    assert action in {"查全书", "查词"}
    tree = wait_for("portrait body", lambda ui: FIRST in text(ui)
                    and "Beacon" in text(ui) and "一束光穿过海雾" in text(ui)
                    and max(bounds(n)[2] for n, _ in ui) <= 840)
    body, = [n for n, _ in tree if "Beacon" in n.get("text", "")]
    left, top, right, _ = bounds(body)
    x, y = str(left + 134), str(top + 24)
    adb("shell", "input", "swipe", x, y, x, y, "800")
    wait_for("reader selection actions", lambda ui: action in text(ui) and "划线" in text(ui))
    capture("selection")
    tap(action)


def selection():
    select_beacon("查全书", snap)
    wait_for("selection started search", lambda ui: "找到 1 处" in text(ui) and FIRST in text(ui)
             and any(n.get("class") == "android.widget.EditText" and n.get("text") == "Beacon"
                     for n, _ in ui))
    snap("selection-results")
    tap("关闭")
    print("PASS selection launched an immediate full-book query for Beacon", flush=True)


def run():
    initialize()
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as lab:
        phone(lab, "import", local=True, id=BOOK, raw=TXT)
        press(IMPORTED)
        origin()
        navigate()
        landscape()
        selection()
        assert not lab.calls, lab.calls


if __name__ == "__main__":
    run()
