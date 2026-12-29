"""Resume at a tiny trailing window of a very long, unsampled TXT chapter."""
import re

from android_groups_replay import initialize
from android_groups_ui import PACKAGE, adb, launch, press, tap
from android_page_turn_ui import OUT, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import text, wait_for
from android_sources_replay import phone, reverse, server


def whole(name, marker):
    pattern = re.compile(r"约 (\d+) / (\d+) 页  ·  (\d+)%")
    tree = wait_for(name, lambda ui: marker in text(ui) and pattern.search(text(ui)), timeout=20)
    result = tuple(map(int, pattern.search(text(tree)).groups()))
    print(name, result, flush=True)
    snap("index-" + name)
    return result


def test_tail(dav):
    phone(dav, "connect", auto=False)
    tail = "灯塔亮了"
    sample = "".join(f"第{i}章 港口\n" + ("湖" * 24000 + tail if i == 2 else f"来信第{i}封") + "\n"
                     for i in range(1, 172))
    key = add(dav, "txt", sample.encode(), 171)
    phone(dav, "edit", id=key, index=1, quote=tail)
    press("sample")
    label = re.compile(r"2 / 171 章  ·  (\d+) / (\d+) 页")
    first = wait_for("chapter two", lambda ui: tail in text(ui) and label.search(text(ui)))
    chapter_page, chapter_total = map(int, label.search(text(first)).groups())
    assert chapter_page == chapter_total > 1
    before = len(dav.calls)
    tap(next(n.get("text") for n, _ in first if "2 / 171 章" in n.get("text", "")))
    last, total, _ = whole("tail", tail)
    assert last == chapter_total + 1, (last, chapter_total)
    touch(744)
    following, after, _ = whole("next", "来信第3封")
    assert following == last+1 and total == after, (last, total, following, after)
    assert 35 < last < 130 and total == last+169
    touch(72)
    assert whole("back", tail)[:2] == (last, total)
    touch(72)
    assert whole("previous-window", "湖湖")[:2] == (last-1, total)
    touch(744)
    assert whole("tail-again", tail)[:2] == (last, total)
    touch()
    tap("阅读排版")
    tap("大字")
    tap("应用")
    large, updated, _ = whole("tail-large", tail)
    assert large > last and updated == large + 169, (last, large, updated)
    touch(744)
    assert whole("next-large", "来信第3封")[:2] == (large+1, updated)
    assert len(dav.calls) == before, dav.calls[before:]
    # Stop directly on chapter three. A shelf round-trip would invoke onPause
    # and could mask a lost checkpoint on abrupt process death.
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press("sample")
    assert whole("reopen", "来信第3封")[:2] == (large+1, updated)
    touch(72)
    assert whole("reopen-tail", tail)[:2] == (large, updated)
    print("PASS late resume, cross-window and chapter turns, larger type and no network access")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as fixture, reverse(fixture.server_port):
        test_tail(fixture)
