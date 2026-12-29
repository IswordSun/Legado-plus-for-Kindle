"""Mixed editions and comic categories on the isolated LegadoLab emulator."""
from collections import Counter

from android_catalog_history import reopen
from android_catalog_once import Once
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, snap
from android_groups_replay import initialize
from android_groups_ui import cards, control, tap
from android_reader_find_ui import text, wait_for
from android_webdav_guest import server


class Mixed(Once):
    def do_GET(self):
        if self.path == "/series/1":
            return self.respond("""<!doctype html><meta charset="UTF-8">
                <meta name="viewport" content="width=device-width">
                <style>a{display:block;padding:10px}</style>
                <a href="/attachment?id=1" download="A.cbz">第一卷</a>
                <a href="/ticket/other" download="A.epub">第一卷</a>
                <a href="/attachment?id=2" download="B.cbz">第2話</a>
                <a href="/ticket/3" download="C.cbz">番外</a>
                <a href="/ticket/4" download="D.cbz">第二卷</a>
                <a href="/dl/5">Preview</a>""".encode(), **{"Content-Type": "text/html"})
        if self.path == "/ticket/other":
            self.server.hits["other format"] += 1
            return self.send_error(410)
        super().do_GET()


def run(site):
    site.RequestHandlerClass = Mixed
    site.requests, site.hits, site.paths = [], Counter(), []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    control("番外")
    tap("选卷")
    control("已选 0 / 6 卷")
    tap("全部类型")
    tap("单行本")
    control("当前 3 卷 · 已选 0 卷")
    tap("全部格式")
    tap("CBZ")
    tap("全选当前")
    tree = wait_for("two CBZ volumes", lambda t: "当前 2 卷 · 已选 2 卷" in text(t))
    assert [n.get("text") for n, _ in tree if n.get("checked") == "true"] == [
        "第一卷 · A.cbz", "第二卷 · D.cbz"]
    snap("comic-category")
    tap("单行本")
    tap("单话")
    tap("第2話 · B.cbz")
    control("已选 3 / 6 卷")
    tap("清空当前")
    control("已选 2 / 6 卷")
    tap("CBZ")
    tap("EPUB")
    control("没有匹配的分卷，请切换筛选条件")
    tap("EPUB")
    tap("全部格式")
    tap("单话")
    tap("番外")
    tap("全选当前")
    control("已选 3 / 6 卷")
    tap("加入待下载")
    control("待下载 · 3")
    assert not site.hits, site.hits
    print("PASS format and type intersection, empty result, independent selections, no probes")
    tap("全部下载")
    cards("灯塔 第1卷", "灯塔 第3卷", "Four", absent=("灯塔 第2卷",))
    assert list(site.hits.items()) == [(1, 1), (3, 1), (4, 1)], site.hits
    reopen()
    tap("选卷")
    tap("全部类型")
    tap("单行本")
    tap("只选未下载")
    tree = wait_for("remaining edition", lambda t: "当前 3 卷 · 已选 1 卷" in text(t))
    assert [n.get("text") for n, _ in tree if n.get("checked") == "true"] == ["第一卷 · A.epub"]
    snap("comic-edition")
    tap("取消")
    assert list(site.hits.items()) == [(1, 1), (3, 1), (4, 1)], site.hits
    print("PASS original site order, editions kept distinct, filtered missing only")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, reader_reverse(site.server_port):
        try:
            run(site)
        except Exception:
            snap("category-debug")
            raise
