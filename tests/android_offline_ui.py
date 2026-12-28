"""Check the real shelf, offline dialog and contents on a disposable LegadoLab.

Seed a discontinuous library and corrupt a chapter in the lab package only.
All navigation, filtering and repair actions after setup use visible controls.
"""
from hashlib import sha256
from pathlib import Path
from threading import Event

from android_downloads_replay import local
from android_downloads_ui import Library, SERIAL, hold
from android_groups_ui import PACKAGE, adb, launch, press, tap
from android_illustrated_ui import IMAGE, displayed
from android_sources_replay import initialize, phone, reverse, server, source
from source_replay import BOOK, make_sources

OUT = Path(".build/lifecycle-evidence/android-offline-check")


def snap(name):
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def prepare(site):
    site.visits, site.leaks, site.site_down = [], [], False
    site.retry, site.sent_bad, site.fail_six = False, Event(), False
    site.attempts, site.timeout, site.waiting = [], False, None
    site.RequestHandlerClass = Library
    phone(site, "connect", auto=False, sources=True)
    html, _ = make_sources(f"http://127.0.0.1:{site.server_port}")
    html["bookSourceName"] = "海风书屋"
    html["ruleContent"]["content"] = "@css:article@html"
    source(site, "import", rules=[html])

    def online(action, **options):
        return phone(site, "online", action=action, **options)["result"]

    entries = online("search", url=html["bookSourceUrl"], keyword="beacon", page=1)["items"]
    assert {item["name"] for item in entries} == {BOOK, SERIAL}
    for item in entries:
        info = online("info", hit=item)
        toc = online("toc", info=info)
        mobile = online("add", info=info, chapters=toc)["id"]
        if item["name"] == BOOK:
            online("read", id=mobile, chapter=0)
            continue
        for index in (0, 1, 2, 4, 6):
            online("read", id=mobile, chapter=index)
        folder = "app_books/" + sha256(mobile.encode()).hexdigest() + ".online/"
        catalog, = [f for f in local("ls", "-1", folder).decode().splitlines() if f.endswith(".toc")]
        site.serial_toc = folder + catalog
        filename = folder + sha256(toc[2]["url"].encode()).hexdigest() + ".txt"
        assert local("cat", filename).endswith("海风第 3 次吹过船舷。".encode())
        assert local("tee", filename, data=b"damaged") == b"damaged"
    assert IMAGE not in site.visits
    site.visits.clear()
    site.attempts.clear()
    adb("shell", "am", "force-stop", PACKAGE)
    launch()


def artwork(site):
    press(BOOK, hold=True)
    tap("离线阅读")
    displayed("可连读 1 章", "1 章缺 1 处插图", "只补插图")
    snap("missing-art")
    assert not site.visits, site.visits
    tap("只补插图")
    displayed("可连读 1 章", "已存章节未发现缺图")
    assert site.visits == [IMAGE], site.visits
    tap("关闭")
    print("PASS shelf check and image-only repair did not fetch the absent chapter")


def navigate(site):
    press(SERIAL, hold=True)
    tap("离线阅读")
    displayed("可连读 2 章", "补齐 1–10 章", "补齐整本", "查看已存章节")
    snap("coverage")
    tap("查看已存章节")
    text = displayed("航行第 1 天", "航行第 5 天", "航行第 7 天")
    assert "航行第 3 天" not in text and "航行第 4 天" not in text
    snap("jump")
    tap("5    航行第 5 天")
    displayed("5 / 12", "海风第 5 次吹过船舷。")
    tap("目录")
    displayed("已存 4 / 12 章", "损坏 1 章", "航行第 3 天", "未存")
    snap("contents")
    tap("只看已存")
    text = displayed("航行第 1 天", "航行第 5 天", "航行第 7 天")
    assert "航行第 3 天" not in text and "航行第 4 天" not in text and "未存" not in text
    snap("filtered")
    tap("全部章节")
    tap("检查缓存")
    displayed("从第 5 章起", "可连读 1 章", "补齐 5–12 章")
    assert not site.attempts and site.visits == [IMAGE], site.visits
    print("PASS offline list and contents used real chapter indices and skipped a damaged chapter")


def repair(site):
    with hold(site, 6) as entered:
        tap("补齐 5–12 章")
        assert entered.wait(8), site.attempts
        displayed("暂停下载", "取消下载")
        tap("暂停下载")
        displayed("继续下载", "取消下载")
        snap("paused")
    tap("继续下载")
    displayed("可连读 8 章", "补齐整本")
    assert site.attempts == [6, 6, 8, 9, 10, 11, 12], site.attempts
    tap("补齐整本")
    text = displayed("已存章节未发现缺图", "查看已存章节", "可连读 8 章")
    assert "补齐整本" not in text and site.attempts[7:] == [3, 4], site.attempts
    snap("repaired")
    tap("关闭")
    displayed("5 / 12", "海风第 5 次吹过船舷。")
    tap("目录")
    displayed("已存 12 / 12 章")
    assert not site.timeout and not site.leaks
    print("PASS paused, resumed and repaired only the gaps without leaving chapter 5")
    original = local("cat", site.serial_toc)
    visits = site.visits.copy()
    try:
        assert local("tee", site.serial_toc, data=b"broken") == b"broken"
        tap("检查缓存")
        text = displayed("检查中断", "本机目录已损坏")
        assert "查看已存章节" not in text
        snap("catalog-error")
    finally:
        assert local("tee", site.serial_toc, data=original) == original
    tap("重新检查")
    displayed("可连读 8 章", "查看已存章节")
    assert site.visits == visits
    print("PASS warm reader noticed a broken on-disk catalogue and recovered without a request")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with server(nutstore=True) as dav, reverse(dav.server_port):
            prepare(dav)
            artwork(dav)
            navigate(dav)
            repair(dav)
            adb("shell", "am", "force-stop", PACKAGE)
        launch()
        press(SERIAL)
        displayed("5 / 12", "海风第 5 次吹过船舷。")
        snap("cold-resume")
        tap("离线下载")
        displayed("已完成", "12 / 12 章")
        tap("检查缓存")
        displayed("从第 5 章起", "可连读 8 章")
        tap("关闭")
        displayed("已完成", "12 / 12 章")
        tap("关闭")
        displayed("5 / 12", "海风第 5 次吹过船舷。")
        print("PASS completed task persisted and its offline check returned to the reader")
        tap("目录")
        displayed("已存 12 / 12 章")
        tap("航行第 3 天")
        displayed("3 / 12", "海风第 3 次吹过船舷。")
        print("PASS repaired chapter readable after cold restart with both servers offline")
    except Exception:
        snap("failure")
        raise
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
