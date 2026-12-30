"""Verify the Android WebDAV source opt-in in the actual settings activity."""
from android_groups_ui import adb, control, launch, nodes, tap, PACKAGE, reverse, server
from android_sources_replay import EDITS, SHELF, initialize, phone, source, manifest
from android_sources_ui import snap, OUT


def toggle(expected):
    control("书架分组和置顶")
    adb("shell", "input", "swipe", "405", "1330", "405", "410", "380")
    control("书源规则")
    states = {n.get("text"): n.get("checked") for n, _ in nodes()}
    assert states["书源规则"] == expected
    assert states["书架分组和置顶"] == "false"
    assert states["自备字体"] == states["离线词典"] == "false"
    assert states["阅读统计"] == ("true" if expected == "false" else "false")


def run(dav):
    OUT.mkdir(parents=True, exist_ok=True)
    rule = dict(bookSourceName="海风文库", bookSourceUrl="https://fiction.example.test")
    phone(dav, "connect", auto=False, library=False, annotations=False, stats=True, groups=False)
    source(dav, "import", rules=[rule])
    assert not any(p in (SHELF, EDITS) for m, p, s in dav.calls)
    tap("我的")
    tap("WebDAV")
    toggle("false")
    tap("阅读统计")
    tap("书源规则")
    control("保存并同步")
    snap("webdav")
    # This fixture already approved its loopback address during connect.
    tap("保存并同步")
    control("立即同步")
    assert manifest(dav)["sources"][rule["bookSourceUrl"]]["bookSourceName"] == "海风文库"
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("我的")
    tap("WebDAV")
    toggle("true")
    print("PASS source sync off by default, enabled independently, local rule published, persisted after relaunch")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        run(dav)
