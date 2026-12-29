"""Verify the Android reader's real action-mode lookup and retained result on LegadoLab."""
from io import BytesIO
from pathlib import Path
import time
from PIL import Image

import android_reader_find_ui as find_ui
from android_groups_replay import adb, initialize, phone, server
from android_groups_ui import IMPORTED, cards, press, tap
from android_reader_find_ui import BOOK, TXT, origin, select_beacon, text, wait_for
from android_words_replay import words, write

OUT = Path(".build/lifecycle-evidence/android-reader-words")


def snap(name):
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name + ".png")).write_bytes(raw)
    return Image.open(BytesIO(raw)).convert("RGB")


def result():
    wait_for("actual lookup", lambda tree: all(s in text(tree) for s in
             ["离线词典", "beacon", "灯塔", "航标", "已收录 1 次", "待复习", IMPORTED, "Beacon"]))


def run():
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as lab:
        write("sailing.tsv", "beacon\t灯塔，航标\n")
        words(lab, "install", files=["sailing.tsv"])
        original = phone(lab, "import", local=True, id=BOOK, raw=TXT)
        press(IMPORTED)
        origin()
        select_beacon("查词", snap)
        result()
        time.sleep(.32)
        snap("lookup")
        try:
            adb("shell", "wm", "size", "1430x690")
            time.sleep(.9)
            wait_for("landscape", lambda tree: "离线词典" in text(tree) and "关闭" in text(tree))
            snap("wide-lookup")
        finally:
            adb("shell", "wm", "size", "840x1640")
        result()
        tap("关闭")
        origin()
        # The adjacent existing reader action must still work with 查词 present.
        find_ui.OUT.mkdir(parents=True, exist_ok=True)
        find_ui.selection()
        origin()
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        cards(IMPORTED)
        final = phone(lab, "words", action="list", id=BOOK)
        assert final["marks"] == original["marks"] == []
        assert final["position"] == original["position"], (original["position"], final["position"])
        card, = final["result"]["cards"]
        assert card["term"] == "beacon" and card["hits"] == 1
        assert card["example"] == "Beacon" and card["book"] == IMPORTED, card
        assert not lab.calls
        print("PASS real reader word, book, example, portrait/landscape retained single hit, original chapter")


if __name__ == "__main__":
    run()
