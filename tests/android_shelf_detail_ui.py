"""Exercise local book details and refresh preferences on the disposable LegadoLab AVD.

The bridge seeds two independent editions with identical titles and authors,
and reads back saved positions. All details and refresh actions use the UI.
"""
from pathlib import Path
import time

from android_groups_ui import PACKAGE, adb, launch, nodes, tap
from android_illustrated_ui import displayed
from android_online_replay import HTML, PHONE_NOTE, QUOTES
from android_online_ui import INTRO, UiSites
from android_serial_shelf_ui import catalogue
from android_sources_replay import initialize, phone, reverse, server, source
from source_replay import AUTHOR, BOOK, make_sources


OUT = Path(".build/lifecycle-evidence/android-shelf-view")
TOGGLE = "参与整架刷新"
FIRST, SECOND = "海风书屋", "远山文库"
OTHER_INTRO = "渡船在晨雾中靠岸，信封里藏着半张航海图。"


class DetailsSite(UiSites):
    routes = dict(UiSites.routes)
    routes["/json/book"] = dict(routes["/json/book"], intro=OTHER_INTRO)
    updated = dict(routes)
    updated["/html/toc"] += '<div class="chapter"><a class="title" href="chapter-3">第三章 归航</a></div>'
    updated["/json/toc"] = {"items": [*routes["/json/toc"]["items"], {"title": "第三章 返港", "url": "chapter-3"}]}

    def do_GET(self):
        if self.server.updated:
            self.routes = self.updated
        super().do_GET()


def snap(name):
    # Keep any earlier runs, including interrupted runs, for comparison.
    data = adb("exec-out", "screencap", "-p")
    path = OUT / f"details-{name}.png"
    if path.exists():
        path = OUT / f"details-{name}-{time.time_ns()}.png"
    with path.open("xb") as image:
        image.write(data)
    print("Saved", path, flush=True)


def prepare(site):
    site.visits, site.leaks = [], []
    site.site_down = site.json_down = site.updated = False
    site.RequestHandlerClass = DetailsSite
    phone(site, "connect", auto=False, sources=True)
    html, api = make_sources(f"http://127.0.0.1:{site.server_port}")
    html["bookSourceName"], api["bookSourceName"] = FIRST, SECOND
    html["ruleBookInfo"]["intro"] = "@css:.intro@text"
    api["ruleBookInfo"]["intro"] = "$.intro"
    source(site, "import", rules=[html, api])

    def online(action, **args):
        return phone(site, "online", action=action, **args)["result"]

    def add(rule, intro):
        hit, = online("search", url=rule["bookSourceUrl"], keyword="beacon", page=1)["items"]
        info = online("info", hit=hit)
        assert (info["name"], info["author"], info["intro"]) == (BOOK, AUTHOR, intro), info
        chapters = online("toc", info=info)
        assert len(chapters) == 2
        return online("add", info=info, chapters=chapters)["id"]

    first, second = add(html, INTRO), add(api, OTHER_INTRO)
    assert first != second
    assert online("read", id=first, chapter=1)["text"] == HTML[1]
    saved = phone(site, "edit", id=first, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    assert saved["position"]["offset"] > 0 and len(saved["marks"]) == 2
    untouched = phone(site, "snapshot", id=second)
    assert not untouched.get("position") and not untouched["marks"], untouched
    site.visits.clear()
    site.site_down = True
    return first, second, saved


def restart():
    adb("shell", "am", "force-stop", PACKAGE)
    launch()


def select(source_name):
    # cards() keys by title. Match both accessible tiles by their independent
    # progress instead, and confirm the actual source in the opened panel.
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        tiles = [(node.get("content-desc"), point) for node, point in nodes()
                 if node.get("content-desc", "").startswith(BOOK + "，")
                 and node.get("long-clickable") == "true"]
        if len(tiles) == 2 and sum("已读" in label for label, _ in tiles) == 1:
            point, = [pt for label, pt in tiles if ("已读" in label) == (source_name == FIRST)]
            adb("shell", "input", "swipe", *point, *point, "750")
            tap("图书详情")
            return
        time.sleep(.2)
    raise AssertionError(("missing independent same-title tiles", tiles))


def checked(expected):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        switches = [n.get("checked") for n, _ in nodes() if n.get("text") == TOGGLE
                    and n.get("checkable") == "true"]
        if switches == [str(expected).lower()]:
            return
        time.sleep(.2)
    raise AssertionError((TOGGLE, expected, switches))


def details(name, enabled, count=2):
    select(name)
    cached = int(name == FIRST)
    displayed(BOOK, AUTHOR, name, INTRO if cached else OTHER_INTRO,
              "第 2 章" if cached else "未读", f"共 {count} 章",
              f"正文已存 {cached} / {count} 章", TOGGLE, "刷新目录", "关闭")
    checked(enabled)


def exercise(site):
    first, second, saved = prepare(site)
    initial = catalogue(first), catalogue(second)
    requests = list(site.calls)
    restart()
    details(FIRST, True)
    tap(TOGGLE)
    checked(False)
    snap("opted-out")
    tap("关闭")
    restart()
    details(FIRST, False)
    tap("关闭")
    details(SECOND, True)
    snap("other-edition")
    tap("关闭")
    assert not site.visits and site.calls == requests, (site.visits, site.calls)
    print("PASS offline details, per-book switch persisted across restart, no source or DAV requests")

    site.site_down, site.updated = False, True
    tap("刷新书架目录")
    displayed("书架目录刷新结果", "已检查 1 / 1 本，1 本有变化", "关闭")
    snap("refresh-result")
    tap("关闭")
    assert site.visits == ["/json/toc"], site.visits
    assert catalogue(first) == initial[0] and catalogue(second) != initial[1]
    details(FIRST, False)
    tap("刷新目录")
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and site.visits == ["/json/toc"]:
        time.sleep(.2)
    assert site.visits == ["/json/toc", "/html/toc"], site.visits
    details(FIRST, False, count=3)
    snap("manual-refresh")
    tap("关闭")
    assert catalogue(first) != initial[0]
    assert site.visits == ["/json/toc", "/html/toc"] and not site.leaks, (site.visits, site.leaks)
    site.site_down = True
    for identity in (first, second):
        row = phone(site, "snapshot", id=identity)
        assert row["count"] == 3, row
        if identity == first:
            assert row["position"] == saved["position"] and row["marks"] == saved["marks"], row
        else:
            assert not row.get("position") and not row["marks"], row
    assert site.visits == ["/json/toc", "/html/toc"] and site.calls == requests
    print("PASS shelf refresh skipped opted-out edition, manual refresh still worked, both positions and marks preserved")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            exercise(dav)
    except Exception:
        snap("failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
