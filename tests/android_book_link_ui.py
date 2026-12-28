"""Import a synthetic book by link through LegadoLab's actual Android UI.

Only the account and source rule are supplied through the lab bridge. The
emulator keyboard types ASCII URLs directly. No clipboard API is involved.
"""
import json
from pathlib import Path
import re
import time

from android_groups_ui import PACKAGE, adb, cards, control, launch, nodes, tap
from android_illustrated_ui import displayed
from android_online_replay import Edition, HTML
from android_online_ui import INTRO, UiSites, wait_cloud
from android_sources_replay import initialize, phone, reverse, server, source, sources
from android_sources_ui import enter
from android_webdav_replay import LIBRARY
from source_replay import AUTHOR, BOOK, CHAPTERS, make_sources


OUT = Path(".build/lifecycle-evidence/android-book-link")
HINT = "粘贴书籍链接或分享文字"
SITE = "海风书屋"
CHAPTER_COUNT = f"共 {len(CHAPTERS)} 章"


def snap(name):
    time.sleep(.3)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def remote(dav):
    with dav.lock:
        return json.loads(dav.files[LIBRARY])["books"] if LIBRARY in dav.files else {}


def shelf(dav, edition=None):
    state = phone(dav, "folders")
    online = [key for key in state["visible"] if key.startswith("cloud://")]
    if edition is None:
        assert not online and not remote(dav), state
    else:
        assert online == [edition.mobile] and state["lastOpened"][edition.mobile] == 0, state
        assert state["last"] != edition.mobile, state
        assert list(remote(dav)) == [edition.key]


def resize_preview(dav):
    # Preserve the initial display override even if an assertion fails.
    size = adb("shell", "wm", "size").decode()
    original = re.search(r"Override size: (\d+x\d+)", size)
    visits = dav.visits.copy()
    try:
        for mode, name in (("690x1430", "compact"), ("1430x690", "landscape")):
            adb("shell", "wm", "size", mode)
            time.sleep(.7)
            displayed(BOOK, AUTHOR, INTRO, SITE, CHAPTER_COUNT, "修改链接", "加入书架")
            width, height = map(int, mode.split("x"))
            bounds = {n.get("text"): list(map(int, re.findall(r"-?\d+", n.get("bounds"))))
                      for n, _ in nodes() if n.get("clickable") == "true"}
            for action in ("修改链接", "加入书架"):
                left, top, right, bottom = bounds[action]
                assert 0 <= left < right <= width and 0 <= top < bottom <= height, (mode, bounds)
            snap(name)
    finally:
        adb("shell", "wm", "size", original.group(1) if original else "reset")
        time.sleep(.7)
    displayed(BOOK, AUTHOR, CHAPTER_COUNT, INTRO, SITE, "加入书架")
    assert visits == dav.visits, dav.visits


def exercise(dav):
    dav.RequestHandlerClass = UiSites
    dav.visits, dav.leaks, dav.site_down = [], [], False
    base = f"http://127.0.0.1:{dav.server_port}"
    url = base + "/html/book"
    phone(dav, "connect", auto=True, sources=True)

    # A valid address with no enabled source must not be fetched directly.
    tap("导入书籍")
    displayed("导入本地书", "通过链接添加")
    snap("import")
    tap("通过链接添加")
    enter(HINT, url)
    tap("预览书籍")
    displayed("没有匹配的已启用书源", "重试", url)
    snap("unmatched")
    tap("取消")
    control("导入书籍")
    shelf(dav)
    assert not dav.visits, dav.visits

    rule = make_sources(base)[0]
    rule["bookSourceName"] = SITE
    rule["bookUrlPattern"] = re.escape(url)
    rule["ruleBookInfo"]["intro"] = "@css:.intro@text"
    source(dav, "import", rules=[rule])
    origin = rule["bookSourceUrl"]
    book = Edition(origin, sources(dav)[origin]["kindleSourceFile"], HTML)
    tap("导入书籍")
    tap("通过链接添加")
    enter(HINT, "bad")
    tap("预览书籍")
    displayed("请输入有效的书籍详情页链接", "bad", "重试")
    snap("invalid")
    assert not dav.visits, dav.visits
    enter("bad", url, old="bad")
    dav.site_down = True
    tap("重试")
    displayed("无法获取书籍详情或目录", url, "重试")
    assert dav.visits and set(dav.visits) == {"/html/book"}, dav.visits
    snap("unavailable")
    dav.site_down = False
    dav.visits.clear()
    tap("重试")
    displayed("确认书籍", BOOK, AUTHOR, SITE, CHAPTER_COUNT, INTRO, "加入书架")
    assert dav.visits == ["/html/book", "/html/toc"], dav.visits
    assert not remote(dav)
    snap("preview")
    resize_preview(dav)
    tap("修改链接")
    control(url)
    tap("预览书籍")
    control("加入书架")
    tap("取消")
    control("导入书籍")
    cards(absent=(BOOK,))
    shelf(dav)
    print("PASS no unmatched requests, invalid link and HTTP retry, rotation and cancel without adding", flush=True)

    # Enter through Discover as well, then confirm only once.
    tap("发现")
    control("在线搜书")
    tap("通过链接添加")
    enter(HINT, url)
    tap("预览书籍")
    displayed(BOOK, AUTHOR, SITE, CHAPTER_COUNT, INTRO, "加入书架")
    assert not remote(dav)
    tap("加入书架")
    cards(BOOK)
    snap("shelf")
    wait_cloud(dav, book)
    shelf(dav, book)
    before = remote(dav)
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    cards(BOOK)
    tap("导入书籍")
    tap("通过链接添加")
    enter(HINT, url)
    tap("预览书籍")
    preview = displayed("已在书架", "关闭", BOOK, AUTHOR, SITE, CHAPTER_COUNT)
    assert "加入书架" not in preview, preview
    snap("duplicate")
    tap("关闭")
    cards(BOOK)
    shelf(dav, book)
    assert remote(dav) == before
    assert set(dav.visits) == {"/html/book", "/html/toc"} and not dav.leaks, dav.visits
    print("PASS one confirmed unread book on Android and DAV, duplicate blocked after restart, no chapter fetch")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as fixture, reverse(fixture.server_port):
        try:
            exercise(fixture)
        except Exception:
            snap("failed")
            raise
