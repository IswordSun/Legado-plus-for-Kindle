"""Remember only the chosen source across visits on the disposable Android lab."""
from pathlib import Path
import re

from android_groups_ui import PACKAGE, nodes, phone
from android_phone_source_login import login
from android_search_scope import (
    BOOK, Site, adb, control, enter, fixture, initialize, reverse, server, source, tap,
)
from android_sources_faults import restart

OUT = Path(".build/lifecycle-evidence/android-scope-memory")
FILE = "no_backup/search-scope-offline"


def reopen():
    restart()
    tap("发现")
    tap("在线搜书")


def exercise(dav):
    primary, other = fixture(dav)
    dav.RequestHandlerClass = Site
    dav.searches = []
    source(dav, "import", rules=[primary, other])
    login(dav)
    tap("返回发现")
    tap("在线搜书")
    tap("全部书源")
    tap("Beacon")
    control("仅搜此书源")
    enter("书名或作者", "beacon")
    tap("返回发现")
    tap("书架")
    tap("发现")
    tap("在线搜书")
    control("仅搜此书源")
    assert not dav.searches
    reopen()
    control("仅搜此书源")
    assert all(node.get("text") != "beacon" for node, _ in nodes())
    assert re.fullmatch(rb"[a-f0-9]{64}", adb("shell", "run-as", PACKAGE, "cat", FILE))
    (OUT / "restored.png").write_bytes(adb("exec-out", "screencap", "-p"))
    enter("书名或作者", "beacon")
    tap("搜索")
    control(BOOK)
    expected = ["/html/search?q=beacon&page=1"]
    assert dav.searches == expected and dav.visits == [("/html/search", True)]
    print("PASS shelf return, cold start, only rule fingerprint saved, query sent only to selected source")
    source(dav, "import", rules=[dict(primary, searchUrl=other["searchUrl"])])
    reopen()
    control("请重新选择")
    enter("书名或作者", "private")
    tap("搜索")
    control("2 个可用书源")
    assert not any(node.get("text") == "当前" for node, _ in nodes())
    tap("返回在线搜书")
    tap("书源管理")
    tap("返回在线搜书")
    control("请重新选择")
    (OUT / "changed.png").write_bytes(adb("exec-out", "screencap", "-p"))
    assert dav.searches == expected and not dav.files and not dav.leaks
    print("PASS changed rule blocked even after picker cancel and management return")
    adb("shell", "-T", "run-as", PACKAGE, "tee", FILE, data=b"truncated")
    reopen()
    control("无法读取上次的搜书范围，请重新选择书源。")
    tap("选择书源")
    tap("全部书源")
    reopen()
    control("全部书源")
    assert dav.searches == expected
    print("PASS corrupt preference requires explicit choice, all sources restored")


def accounts(first, second):
    primary, other = fixture(first)
    for dav, name in [(first, "Beacon"), (second, "Harbor")]:
        phone(dav, "connect", sources=True, auto=False)
        source(dav, "import", rules=[primary, other])
        synced = dav.files.copy()
        reopen()
        tap("全部书源")
        tap(name)
        control("仅搜此书源")
        assert synced == dav.files
    phone(first, "connect", sources=True, auto=False)
    synced = first.files.copy()
    reopen()
    control("Beacon")
    control("仅搜此书源")
    tap("书源管理")
    tap("Harbor")
    tap("仅搜此书源")
    reopen()
    control("Harbor")
    control("仅搜此书源")
    assert not first.visits and synced == first.files
    print("PASS account isolation and direct choice from source detail")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
    initialize()
    with server(nutstore=True) as first, reverse(first.server_port), \
            server(nutstore=True) as second, reverse(second.server_port):
        accounts(first, second)
