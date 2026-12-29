"""Cross-format reader footer checks on an isolated Android lab device."""
import re

from android_formats_edges import fixed
from android_formats_guest import NAMES, make_book
from android_groups_replay import initialize
from android_groups_ui import control, press, tap
from android_online_ui import UiSites
from android_page_turn_ui import OUT, TXT, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import text, wait_for
from android_sources_replay import phone, reverse, server, source
from source_replay import BOOK, make_sources


def projection(dav):
    phone(dav, "connect", auto=False)
    add(dav, "epub", fixed(), 3)
    press("群岛画册")
    before = len(dav.calls)
    tap("1 / 3")
    control("1 / 3 页  ·  33%")
    touch(744)
    control("2 / 3 页  ·  66%")
    touch(744)
    control("3 / 3 页  ·  100%")
    snap("fixed-end")
    assert len(dav.calls) == before, dav.calls[before:]
    print("PASS fixed-page EPUB, including image-only pages")

    initialize()
    phone(dav, "connect", auto=False)
    add(dav, "epub", make_book("epub"), 3)
    press(NAMES["epub"])
    chapter = re.compile(r"1 / 3 章  ·  1 / \d+ 页")
    tree = wait_for("flow EPUB", lambda ui: chapter.search(text(ui)))
    before = len(dav.calls)
    tap(chapter.search(text(tree)).group())
    wait_for("projection", lambda ui: re.search(r"约 1 / \d+ 页  ·  \d+%", text(ui)))
    snap("whole-epub")
    assert len(dav.calls) == before, dav.calls[before:]
    print("PASS reflowable EPUB with note and illustration uses an explicit estimate")

    initialize()
    phone(dav, "connect", auto=False)
    # Two display windows within one 96 KiB TXT chapter, including paragraph gaps.
    raw = TXT + "\n第四章 夜航\n" + ("水" * 22 + "\n") * 1200
    add(dav, "txt", raw.encode(), 4)
    press("sample")
    before = len(dav.calls)
    tap("1 / 4 章  ·  1 / 3 页")
    amount = re.compile(r"1 / (\d+) 页  ·  \d+%")
    tree = wait_for("multiple slices", lambda ui: amount.search(text(ui)))
    total = int(amount.search(text(tree))[1])
    assert total > 80, total
    touch()
    tap("阅读排版")
    tap("大字")
    tap("应用")
    wait_for("count after reflow", lambda ui: amount.search(text(ui)) and int(amount.search(text(ui))[1]) > total)
    snap("whole-large")
    assert len(dav.calls) == before, dav.calls[before:]
    print("PASS long TXT chapter spans multiple windows, large font increases page count")


def editions(dav):
    phone(dav, "connect", auto=False)
    for fmt, count in (("mobi", 1), ("azw3", 3)):
        add(dav, fmt, make_book(fmt), count)
    sample = "".join(f"第{i}章 灯塔\n第{i}封信寄到了。\n" for i in range(1, 172))
    add(dav, "txt", sample.encode(), 171)
    for name in (NAMES["mobi"], NAMES["azw3"], "sample"):
        press(name)
        chapter = re.compile(r"\d+ / \d+ 章  ·  1 / \d+ 页")
        tree = wait_for(name, lambda ui: chapter.search(text(ui)))
        original = chapter.search(text(tree)).group()
        tap(original)
        page = re.compile(r"(?:约 )?1 / \d+ 页  ·  \d+%")
        tree = wait_for(name, lambda ui: page.search(text(ui)))
        label = page.search(text(tree)).group()
        if name == "sample":
            assert label == "约 1 / 171 页  ·  0%", label
        tap(label)
        control(original)
        touch()
        tap("书架")
        print("PASS", name, label)


def partial(dav):
    base = f"http://127.0.0.1:{dav.server_port}"
    rule, _ = make_sources(base)
    rule["bookUrlPattern"] = re.escape(base + "/html/book")
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[rule])
    phone(dav, "online", action="link", text=base+"/html/book", confirm=True)
    press(BOOK)
    control("1 / 2 章  ·  1 / 1 页")
    assert dav.visits.count("/html/chapter-1") == 1, dav.visits
    before = dav.visits.copy()
    tap("1 / 2 章  ·  1 / 1 页")
    control("下载后显示全书页码")
    snap("whole-partial")
    assert dav.visits == before and not dav.leaks, dav.visits
    touch(735)
    control("2 / 2 页  ·  100%")
    assert dav.visits == before + ["/html/chapter-2"], dav.visits
    print("PASS only explicit reading loads chapter two, then cached book counts offline")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as fixture, reverse(fixture.server_port):
        projection(fixture)
    initialize()
    with server(nutstore=True) as fixture, reverse(fixture.server_port):
        fixture.visits, fixture.leaks, fixture.site_down = [], [], False
        fixture.RequestHandlerClass = UiSites
        partial(fixture)
    initialize()
    with server() as fixture, reverse(fixture.server_port):
        editions(fixture)
