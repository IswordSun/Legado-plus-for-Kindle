"""A long result list retains its place on the isolated Android lab."""
from hashlib import sha256
import re
import time
from android_reader_find_ui import (OUT, IMPORTED, initialize, adb, server, phone,
    press, wait_for, tap, text, snap, enter, bounds)


def open_find():
    adb("shell", "input", "tap", "420", "820")
    tap("全书查找")


def results(key, wide=False):
    def ready(ui):
        return ("找到 70 处" in text(ui) and key in text(ui) and
                (max(bounds(n)[2] for n,_ in ui)>840) == wide)
    tree = wait_for("long result list", ready)
    return [int(m[1]) for n,_ in tree
            if (m:=re.fullmatch(r"港口(\d+) "+key+r" 船只停靠。", n.get("text","")))]


def run():
    initialize()
    OUT.mkdir(parents=True,exist_ok=True)
    raw = "第一章 海湾\n" + "".join(f"港口{i:02} {key} 船只停靠。\n"
            for i in range(70) for key in ("Pier","Boat"))
    with server() as dav:
        phone(dav,"import",local=True,id="local://"+sha256(raw.encode()).hexdigest(),raw=raw)
        press(IMPORTED)
        wait_for("reader",lambda ui:"第一章 海湾" in text(ui))
        open_find()
        enter("输入要查找的内容","Pier")
        tap("查找")
        assert results("Pier")[0] == 0
        adb("shell","input","swipe","432","1080","432","620","800")
        time.sleep(.7)
        scrolled = results("Pier")
        assert 0 < scrolled[0] < 62, scrolled
        snap("scrolled")
        tap("关闭")
        open_find()
        restored = results("Pier")
        assert restored == scrolled, (restored, scrolled)
        try:
            adb("shell","wm","size","1430x690")
            rotated = results("Pier",True)
            assert abs(rotated[0]-scrolled[0])<=1, (rotated, scrolled)
            snap("scrolled-wide")
        finally:
            adb("shell","wm","size","840x1640")
        assert abs(results("Pier")[0]-scrolled[0])<=1
        enter("Pier","Boat",old="Pier")
        tap("查找")
        assert results("Boat")[0] == 0
        assert not dav.calls
        print("PASS list preserved on reopen/rotation and reset on query change",scrolled,rotated)


if __name__=="__main__":
    run()
