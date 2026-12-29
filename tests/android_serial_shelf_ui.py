"""Refresh two loopback serials from the Android shelf and browse folded volumes.

The lab bridge loads disposable rules and books. Refresh, filtering, volume
expansion and reading all use real controls in the isolated LegadoLab AVD.
"""
from hashlib import sha256

from android_downloads_replay import local
from android_downloads_ui import CHAPTER, SERIAL
from android_groups_ui import PACKAGE, adb, cards, control, launch, press, tap
from android_illustrated_ui import displayed
from android_online_ui import UiSites
from android_serial_updates_ui import OUT, TOC, Serial, badge, body, filtered, snap, title
from android_sources_replay import initialize, phone, reverse, server, source
from source_replay import BOOK, make_sources

FIRST = "上卷 初航"
SECOND = "下卷 归港"
FAILED_TOC = "/json/toc"


def contents(updated):
    def volume(name):
        return f'<div class="chapter"><h2 class="title volume">{name}</h2></div>'

    def day(number):
        return f'<div class="chapter"><a class="title" href="day-{number}">{title(number)}</a></div>'

    return volume(FIRST) + day(1) + day(2) + volume(SECOND) + day(3) + (day(13) if updated else "") + day(4)


class Volumes(Serial):
    routes = dict(Serial.routes)
    routes[TOC] = contents(False)
    refreshed = contents(True)


def catalogue(mobile):
    folder = "app_books/" + sha256(mobile.encode()).hexdigest() + ".online/"
    name, = (f for f in local("ls", "-1", folder).decode().splitlines() if f.endswith(".toc"))
    raw = local("cat", folder + name)
    assert name == sha256(raw).hexdigest() + ".toc"
    return raw


def prepare(site, broken):
    for host in (site, broken):
        host.visits, host.leaks, host.site_down = [], [], False
    site.attempts, site.waiting, site.fail_six, site.updated = [], None, False, False
    site.RequestHandlerClass = Volumes
    broken.RequestHandlerClass = UiSites
    broken.json_down = False
    phone(site, "connect", auto=False, sources=True)
    html = make_sources(f"http://127.0.0.1:{site.server_port}")[0]
    api = make_sources(f"http://127.0.0.1:{broken.server_port}")[1]
    html["ruleToc"]["isVolume"] = "@css:.volume@text"
    html["ruleContent"]["content"] = "@css:article@html"
    source(site, "import", rules=[html, api])

    def online(action, **args):
        return phone(site, "online", action=action, **args)["result"]

    for host, rule, name in ((site, html, SERIAL), (broken, api, BOOK)):
        hits = online("search", url=rule["bookSourceUrl"], keyword="beacon", page=1)["items"]
        hit, = (item for item in hits if item["name"] == name)
        info = online("info", hit=hit)
        rows = online("toc", info=info)
        if host is site:
            assert [r["name"] for r in rows] == [title(day) for day in range(1, 5)], rows
            assert [r.get("volume") for r in rows] == [FIRST, None, SECOND, None], rows
        host.mobile = online("add", info=info, chapters=rows)["id"]
        host.original = catalogue(host.mobile)
        host.visits.clear()
    assert site.mobile != broken.mobile
    # Both books begin without any cached chapter. A shelf refresh must not
    # fetch their text, even if one catalogue is unavailable.
    site.updated, broken.site_down = True, True
    adb("shell", "am", "force-stop", PACKAGE)
    launch()


def refresh(site, broken):
    initial = cards(SERIAL, BOOK)
    assert all("章更新" not in initial[name][0] for name in (SERIAL, BOOK)), initial
    tap("刷新书架目录")
    displayed("书架目录刷新结果", "已检查 2 / 2 本，1 本有变化，1 本失败", BOOK, "关闭")
    snap("batch-results")
    tap("关闭")
    badge(1)
    assert "章更新" not in cards(BOOK)[BOOK][0]
    snap("batch-shelf")
    assert site.visits == [TOC] and broken.visits == [FAILED_TOC], (site.visits, broken.visits)
    assert catalogue(site.mobile) != site.original
    assert catalogue(broken.mobile) == broken.original
    print("PASS shelf refresh counted both books, updated only the working source and kept the 503 catalogue")


def collapsed():
    control("折叠" + FIRST)
    control("展开" + SECOND)
    text = displayed("1 章更新", title(1), title(2))
    assert all(title(day) not in text for day in (3, 13, 4)), text


def browse(site, broken):
    press(SERIAL)
    displayed("1 / 5", body(1))
    adb("shell", "input", "tap", "420", "820")
    tap("目录")
    collapsed()
    snap("batch-folded")
    filtered(13)
    snap("batch-only-new")
    tap("全部章节")
    collapsed()
    snap("batch-fold-preserved")
    tap("展开" + SECOND)
    control("折叠" + SECOND)
    displayed(title(3), title(13), title(4))
    snap("batch-expanded")
    assert site.attempts == [1], site.attempts
    tap(title(13))
    displayed("4 / 5", body(13))
    snap("batch-reading")
    adb("shell", "input", "keyevent", "BACK")
    assert "章更新" not in cards(SERIAL)[SERIAL][0]
    assert site.visits == [TOC, CHAPTER + "1", CHAPTER + "13"], site.visits
    assert broken.visits == [FAILED_TOC] and not site.leaks and not broken.leaks
    print("PASS filtering exposed the inserted chapter without opening its volume or marking it read")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, server() as other:
            with reverse(dav.server_port), reverse(other.server_port):
                prepare(dav, other)
                refresh(dav, other)
                browse(dav, other)
    except Exception:
        snap("batch-failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
