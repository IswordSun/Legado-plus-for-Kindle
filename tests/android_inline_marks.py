"""Exercise the reading-page actions using a generated offline chapter."""
from base64 import b64decode
from hashlib import sha256
from android_reader_marks_ui import (OUT, FIRST, SECOND, OTHER, IMPORTED, adb, bounds,
    initialize, phone, prepare, press, reverse, server, snap, tap, visible, cards)


def point(word, long=False):
    body, = [n for n,_ in visible(FIRST, word) if word in n.get("text", "")]
    l,t,_,_ = bounds(body)
    x,y = str(l+134), str(t+24)
    if long:
        adb("shell", "input", "swipe", x, y, x, y, "800")
    else:
        adb("shell", "input", "tap", x, y)


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as dav, reverse(dav.server_port):
        prepare(dav)
        point(OTHER)
        visible("笔记详情", "Tide", "关闭", absent=("跳转原文",))
        snap("inline-note")
        tap("关闭")
        visible(FIRST, OTHER, absent=("笔记详情",))
        print("PASS tap a saved note and return to the same page")
    initialize()
    raw = f"{FIRST}\nBeacon\n" + "海风吹来。" * 260 + f"\n{SECOND}\n归来。"
    key = "local://" + sha256(raw.encode()).hexdigest()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        phone(dav, "import", id=key, raw=raw)
        dav.offline = True
        press(IMPORTED)
        point("Beacon", True)
        visible("划线", "写笔记", "查词", "查全书", "复制")
        snap("inline-toolbar")
        tap("划线")
        visible(FIRST, "Beacon", absent=("查词",))
        point("Beacon")
        visible("划线详情", "添加笔记", "删除", "关闭")
        tap("删除")
        tap("确认删除")
        visible(FIRST, "Beacon", absent=("确认删除", "划线详情"))
        adb("shell","input","keyevent","BACK")
        cards(IMPORTED)
        assert phone(dav, "notes", id=key)["result"]["count"] == 0
        press(IMPORTED)
        print("PASS create, inspect and remove a highlight in the reader")
        point("Beacon", True)
        tap("选至下页")
        visible("复制", "划线")
        snap("inline-extended")
        tap("划线")
        visible("海风", absent=("查词",))
        adb("shell","input","keyevent","BACK")
        cards(IMPORTED)
        result = phone(dav, "notes", id=key)["result"]
        excerpt = b64decode(result["data"]).decode()
        assert result["count"] == 1 and "Beacon" in excerpt and excerpt.count("海风") >= 50
        print("PASS extend and save across a page break")


if __name__ == "__main__":
    run()
