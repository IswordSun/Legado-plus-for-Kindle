"""Check that choosing a search destination survives process death in LegadoLab."""
from xml.etree import ElementTree

from android_groups_ui import IMPORTED, PACKAGE, adb, cards, press, tap
from android_reader_find_ui import (
    BOOK, MARKERS, OUT, QUERY, SECOND, TXT, bounds, choose, enter, initialize, origin,
    phone, results, server, snap, text, wait_for,
)
from android_resume_checkpoint import restart


def check_anchor():
    # This fixture has three matches on the same page. A chapter-only check
    # would also pass if the reader had saved the very start of the page.
    xml = adb("shell", "run-as", PACKAGE, "cat", "shared_prefs/home.xml")
    offset, = [int(n.get("value")) for n in ElementTree.fromstring(xml)
               if n.get("name") == "offset:" + BOOK]
    chapter = TXT.split(SECOND + "\n")[1]
    assert offset == chapter.index(QUERY, chapter.index(MARKERS[1])), offset


def find_second():
    adb("shell", "input", "tap", "420", "820")
    tap("全书查找")
    enter("输入要查找的内容", QUERY)
    tap("查找")
    choose(results(), MARKERS[1])
    wait_for("second match", lambda ui: SECOND in text(ui) and "返回原处" in text(ui))


def preview(ui):
    return "Beacon" in text(ui) and "返回原处" in text(ui)


def preview_first():
    adb("shell", "input", "tap", "420", "820")
    tap("全书查找")
    enter("输入要查找的内容", "Beacon")
    tap("查找")
    rows = wait_for("first chapter result", lambda ui: "找到 1 处" in text(ui))
    point, = [p for n, p in rows if n.get("text") == "Beacon" and
              n.get("class") != "android.widget.EditText"]
    adb("shell", "input", "tap", *point)
    wait_for("preview", preview)


def run():
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav:
        phone(dav, "import", local=True, id=BOOK, raw=TXT)
        press(IMPORTED)
        origin()
        find_second()
        tap("结束查找")
        wait_for("confirmed", lambda ui: SECOND in text(ui) and "返回原处" not in text(ui))
        restart(IMPORTED)
        wait_for("confirmed after restart", lambda ui: SECOND in text(ui) and "返回原处" not in text(ui))
        check_anchor()
        snap("confirmed-restart")
        print("PASS ending search commits the chosen chapter before leaving the reader")

        # Preview chapter one, rotate the Activity and force-stop with the hit still open.
        preview_first()

        try:
            adb("shell", "wm", "size", "1430x690")
            wait_for("landscape preview", lambda ui: preview(ui) and any(
                int(p[0]) > 840 for _, p in ui))
            snap("preview-rotated")
        finally:
            adb("shell", "wm", "size", "840x1640")
        wait_for("portrait preview", lambda ui: preview(ui) and max(bounds(n)[2] for n, _ in ui) <= 840)
        restart(IMPORTED)
        wait_for("last confirmed chapter", lambda ui: SECOND in text(ui) and "返回原处" not in text(ui))
        check_anchor()
        snap("preview-restart")
        print("PASS rotating and stopping an unconfirmed hit retained the previous chapter")

        # Choosing the shelf directly from a match is an intentional exit.
        preview_first()
        adb("shell", "input", "tap", "420", "820")
        tap("书架")
        cards(IMPORTED)
        restart(IMPORTED)
        origin()
        assert not dav.calls
        print("PASS direct shelf exit accepted the visible search destination")


if __name__ == "__main__":
    run()
