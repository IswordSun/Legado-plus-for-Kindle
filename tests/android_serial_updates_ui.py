"""Follow a changing serial in the real LegadoLab shelf and reader.

Seed a bookmark, a note and a nonzero position through the lab bridge.
Only visible controls refresh the catalogue, download and open new chapters.
The synthetic source and disposable DAV both live on loopback.
"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

from PIL import Image

from android_downloads_replay import local
from android_downloads_ui import CHAPTER, SERIAL, Library
from android_groups_ui import PACKAGE, adb, cards, launch, nodes, press, tap
from android_illustrated_ui import displayed, illustration
from android_open_recovery_dav import MARKER, TARGET, TEXT, RecoverySite
from android_sources_replay import initialize, phone, reverse, server, source
from source_illustrations_replay import document_id
from source_replay import make_sources

OUT = Path(".build/lifecycle-evidence/android-serial-updates")
TOC = "/html/days"
NOTE = "海风里的航标"
# Day 13 is inserted near the beginning, day 14 appended. Previously read
# day 2 moves from slot 2 to slot 4. Eleven old chapters remain uncached.
ORDER = (3, 13, 1, 2, *range(4, 13), 14)


def title(day):
    return f"航行第 {day} 天"


def body(day):
    return f"海风第 {day} 次吹过船舷。"


class Serial(Library):
    routes = dict(Library.routes)
    routes[CHAPTER + "2"] = RecoverySite.routes[TARGET]
    for day in (13, 14):
        routes[CHAPTER + str(day)] = f"<article><p>{body(day)}</p></article>"
    refreshed = "".join(
        f'<div class="chapter"><a class="title" href="day-{i}">{title(i)}</a></div>'
        for i in ORDER)

    def do_GET(self):
        if urlsplit(self.path).path == TOC and self.server.updated:
            self.routes = {**self.routes, TOC: self.refreshed}
        super().do_GET()


def snap(name):
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def prepare(site):
    site.visits, site.leaks, site.site_down, site.updated = [], [], False, False
    site.attempts, site.timeout, site.waiting, site.fail_six = [], False, None, False
    site.RequestHandlerClass = Serial
    phone(site, "connect", auto=False, sources=True)
    rule = make_sources(f"http://127.0.0.1:{site.server_port}")[0]
    rule["ruleContent"]["content"] = "@css:article@html"
    source(site, "import", rules=[rule])

    def online(action, **options):
        return phone(site, "online", action=action, **options)["result"]

    hits = online("search", url=rule["bookSourceUrl"], keyword="beacon", page=1)["items"]
    hit, = (item for item in hits if item["name"] == SERIAL)
    info = online("info", hit=hit)
    toc = online("toc", info=info)
    assert len(toc) == 12
    site.mobile = online("add", info=info, chapters=toc)["id"]
    site.folder = "app_books/" + sha256(site.mobile.encode()).hexdigest() + ".online/"
    row = online("read", id=site.mobile, chapter=1)
    assert row["text"] == TEXT and site.attempts == [2]
    saved = phone(site, "edit", id=site.mobile, index=1, quote=MARKER, note=NOTE)
    site.anchor = saved["position"]
    assert site.anchor["chapter"] == toc[1]["url"] and site.anchor["document"] == document_id(TEXT)
    assert site.anchor["offset"] == TEXT.encode().index(MARKER.encode()) > 0
    check_state(site, saved, 2)
    site.visits.clear()
    site.attempts.clear()
    adb("shell", "am", "force-stop", PACKAGE)
    launch()


def check_state(site, row, day):
    assert row["count"] == (14 if site.updated else 12), row
    if day == 2:
        assert row["position"] == site.anchor, row
    else:
        assert row["position"]["chapter"].endswith(CHAPTER + str(day)), row
        assert row["position"]["document"] == document_id(body(day)), row
    marks = row["marks"]
    assert len(marks) == 2 and sum(m["bookmark"] for m in marks) == 1, marks
    assert any(m["note"] == NOTE and m["quote"] == MARKER for m in marks), marks
    slot = ORDER.index(2) if site.updated else 1
    assert all(m["index"] == slot and m["start"] == site.anchor["offset"] for m in marks), marks


def catalogue(site):
    entries = local("ls", "-1", site.folder).decode().splitlines()
    name, = (f for f in entries if f.endswith(".toc"))
    raw = local("cat", site.folder + name)
    assert name == sha256(raw).hexdigest() + ".toc"
    rows = json.loads(raw)
    assert [row["name"] for row in rows] == [title(day) for day in ORDER], rows
    assert [urlsplit(row["url"]).path for row in rows] == [CHAPTER + str(day) for day in ORDER]
    return raw


def reading(name, counter="4 / 14"):
    # The accessibility tree of a TextView can contain invisible paragraphs.
    # Check the actual visible landmark just below the saved line, too.
    displayed(counter, MARKER)
    until = time.monotonic() + 9
    while time.monotonic() < until:
        raw = adb("exec-out", "screencap", "-p")
        with Image.open(BytesIO(raw)) as frame:
            box = illustration(frame)
            if box and box[1] < frame.height // 3:
                (OUT / f"{name}.png").write_bytes(raw)
                return
        time.sleep(.2)
    raise AssertionError((name, "saved paragraph no longer visible", box))


def badge(count):
    label = f"{count} 章更新"
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        desc, _ = cards(SERIAL)[SERIAL]
        if label in desc:
            return
        time.sleep(.15)
    raise AssertionError((label, desc))


def filtered(*days):
    tap("只看新章")
    text = displayed(*(title(day) for day in days))
    assert not any(title(day) in text for day in ORDER if day not in days), text


def download(site):
    press(SERIAL)
    reading("before", "2 / 12")
    tap("目录")
    displayed("已存 1 / 12 章", "刷新目录")
    assert not site.visits, site.visits
    site.updated = True
    tap("刷新目录")
    displayed("已存 1 / 14 章", "2 章更新", title(13), title(2))
    snap("refreshed")
    filtered(13, 14)
    snap("new-only")
    assert site.visits == [TOC] and not site.attempts, (site.visits, site.attempts)
    tap("下载新章")
    until = time.monotonic() + 20
    while time.monotonic() < until:
        text = [node.get("text", "") for node, _ in nodes()]
        if text.count("已存") == 2 and title(13) in text and title(14) in text:
            break
        time.sleep(.2)
    else:
        raise AssertionError(("missing both saved badges", text, site.attempts))
    assert sorted(site.attempts) == [13, 14], (site.attempts, text)
    displayed("2 章更新", "已存 3 / 14 章")
    snap("saved-new")
    tap("关闭")
    reading("same-paragraph")
    tap("返回")
    badge(2)
    snap("shelf-two")
    check_state(site, phone(site, "snapshot", id=site.mobile), 2)
    assert sorted(site.visits) == sorted([TOC, CHAPTER + "13", CHAPTER + "14"]), site.visits
    print("PASS reordered chapter retained its paragraph and notes, only the two new chapters were fetched")
    return catalogue(site)


def offline(site):
    adb("shell", "am", "force-stop", PACKAGE)
    site.site_down = True
    site.visits.clear()
    site.attempts.clear()
    launch()
    badge(2)
    press(SERIAL)
    reading("cold-resume")
    tap("目录")
    displayed("已存 3 / 14 章")
    filtered(13, 14)
    snap("offline-new")
    tap(title(13))
    displayed("2 / 14", body(13))
    snap("offline-insert")
    tap("目录")
    filtered(14)
    snap("remaining")
    tap("关闭")
    tap("返回")
    badge(1)
    snap("shelf-one")
    check_state(site, phone(site, "snapshot", id=site.mobile), 13)
    assert not site.visits and not site.attempts, (site.visits, site.attempts)
    print("PASS no source access on cold restart; reading the inserted chapter left just one update")


def failed_refresh(site, before):
    press(SERIAL, hold=True)
    displayed("刷新目录")
    snap("shelf-menu")
    tap("刷新目录")
    displayed("刷新失败", "关闭")
    snap("refresh-failed")
    tap("关闭")
    assert site.visits == [TOC], site.visits
    badge(1)
    assert catalogue(site) == before
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    badge(1)
    press(SERIAL)
    displayed("2 / 14", body(13))
    tap("目录")
    filtered(14)
    snap("after-failed-refresh")
    assert site.visits == [TOC] and not site.attempts and not site.leaks, (site.visits, site.leaks)
    print("PASS shelf refresh HTTP 503 kept the same catalogue, unread badge and current chapter")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            prepare(dav)
            original = download(dav)
            offline(dav)
            failed_refresh(dav, original)
    except Exception:
        snap("failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
