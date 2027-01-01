"""Highlights across a real 24k Android layout boundary, in both directions."""
from base64 import b64decode
import json

from android_groups_ui import adb, cards, press, tap
from android_page_turn_ui import OUT, ink_rows, snap, touch, same
from android_reader_find_formats import add
from android_reader_marks_ui import visible, enter
from android_sources_replay import initialize, phone, reverse, server
from android_webdav_replay import ANNOTATIONS

LEAD = "第一章 夜航\n"
NIGHT = ("离开码头时，岸上还有人在收渔网。船头慢慢转向外海，"
         "两盏桅灯沿着防波堤滑过，过了好一会儿才消失在雾里。"
         "船舱里传来一阵杯碟相碰的声音。有人推开窗，问还要走多久。"
         "老船长看了一眼表，没有回答，只把舵向左带了一点。"
         "等海风吹散薄雾，抬头就能看见")
SHORE = ("那天傍晚，我们搭上了去岛上的最后一班船。雨刚停，码头边的水洼还映着一块块蓝天。"
         "卖票的姑娘把两张船票对折递给我，指了指堤岸尽头那艘漆成白色的小船。")
LEFT = "海" * (23996 - len(SHORE + NIGHT)) + SHORE + NIGHT + "远方灯塔"
RIGHT = "🌙亮起。小船驶来。"
RAW = LEAD + LEFT + RIGHT + "\n第二章 归来\n港口的晨雾。\n"


def select(x, y):
    adb("shell", "input", "swipe", str(x), str(y), str(x), str(y), "800")
    visible("复制", "划线")


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        key = add(dav, "txt", RAW.encode(), 2)
        phone(dav, "edit", id=key, index=0, quote=RIGHT)
        dav.offline = True
        requests = len(dav.calls)
        press("sample")
        visible(RIGHT, "1 / 2 章")
        original = snap("passage-first")
        # On displays with a taller status bar the old point hits the chapter title.
        # Only the single body line extends past x=200 in this fixture.
        a, b = ink_rows(original, 200, 800, 108, 1530)[0]
        first = min(i for i in range(40, 800)
                    if any(original.getpixel((i, j))[1] < 120 for j in range(a, b+1)))
        moon = (first + 16, (a+b)//2)
        select(*moon)
        tap("选至上页")
        visible("跨页选取", "点击文字调整起点", "塔🌙亮起", "4 字")
        snap("passage-back")
        tap("延长选区")
        visible("5 字")
        tap("缩短选区")
        visible("4 字")
        tap("取消")
        visible(RIGHT, absent=("跨页选取", "复制"))
        same(original, snap("passage-cancel"))
        select(*moon)
        tap("选至上页")
        tap("延长选区")
        tap("写笔记")
        visible("选中的文字", "灯塔🌙亮起", "输入你的想法")
        enter("输入你的想法", "Beacon")
        tap("保存")
        visible(RIGHT, absent=("保存",))
        touch(*moon)
        visible("笔记详情", "灯塔🌙", "Beacon")
        tap("关闭")
        visible(RIGHT, absent=("笔记详情",))
        touch(90)
        visible("远方灯塔", "1 / 2 章")
        left = snap("passage-left")
        # Locate the last glyph from the ink, independent of the last line's width.
        a, b = ink_rows(left, 40, 800, 108, 1530)[-1]
        x = max(i for i in range(40, 800) if any(left.getpixel((i, j))[1] < 120
                                                  for j in range(a, b+1))) - 16
        y = (a+b)//2
        touch(x, y)
        visible("笔记详情", "灯塔🌙", "Beacon")
        tap("关闭")
        visible("远方灯塔", absent=("笔记详情",))
        select(x, y)
        tap("选至下页")
        visible("跨页选取", "点击文字调整终点", "塔🌙")
        preview = snap("passage-tap")
        # Tap the right half of 亮, one 18sp glyph beyond the highlight.
        selected = [(i, j) for j in range(300, 1300) for i in range(40, 800)
                    if preview.getpixel((i, j)) == (188, 228, 214)]
        assert selected
        touch(max(i for i, _ in selected)+27, selected[len(selected)//2][1])
        visible("4 字")
        snap("passage-forward")
        tap("划线")
        visible("远方灯塔", absent=("跨页选取",))
        adb("shell", "input", "keyevent", "BACK")
        cards("sample")
        marks = phone(dav, "snapshot", id=key)["marks"]
        assert len(marks) == 2, marks
        assert any(m["quote"] == "灯塔🌙亮起" and m["note"] == "Beacon" for m in marks), marks
        assert any(m["quote"].endswith("塔🌙亮") and not m["note"] for m in marks), marks
        export = phone(dav, "notes", id=key, markdown=False)["result"]
        body = b64decode(export["data"]).decode()
        for m in marks:
            assert m["quote"] in body and m["start"] == RAW.encode().index(m["quote"].encode()), m
        press("sample")
        visible("远方灯塔", "1 / 2 章")
        touch(735)
        visible(RIGHT)
        touch(*moon)
        visible("详情", "塔🌙")
        assert len(dav.calls) == requests
        tap("关闭")
        visible(RIGHT, absent=("详情",))
        adb("shell", "input", "keyevent", "BACK")
        cards("sample")
        dav.offline = False
        phone(dav, "sync", id=key)
        book, = json.loads(dav.files[ANNOTATIONS])["books"].values()
        remote = list(book["marks"].values())
        assert len(remote) == len(marks)
        for m in marks:
            found, = [r for r in remote if r["quote"] == m["quote"] and r["note"] == m["note"]]
            assert found["start"] == m["start"] and found["end"] == m["start"] + len(m["quote"].encode())
        print("PASS cancelled selection, reverse note, both hits, forward highlight, offsets, export, reopen and sync")


if __name__ == "__main__":
    run()
