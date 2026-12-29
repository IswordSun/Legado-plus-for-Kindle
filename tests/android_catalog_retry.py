"""Selective retries against a loopback site on the disposable Android lab."""
from android_catalog_queue import Store, volume
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, snap
from android_groups_replay import initialize
from android_groups_ui import adb, cards, control, tap
from android_reader_find_ui import text, wait_for
from android_webdav_guest import server


class Interrupted(Store):
    def do_HEAD(self):
        self.server.visits.append("HEAD")
        self.send_error(405)

    def do_GET(self):
        if self.path == "/list.php?s=sea":
            page = '<meta name="viewport" content="width=device-width">'
            for n in range(1, 5):
                page += f'<p><a href="/book{n}.cbz">Series</a></p>'
            return self.respond(page.encode(), **{"Content-Type": "text/html"})
        if self.path.startswith("/book"):
            n = int(self.path[5])
            visits = self.server.visits
            visits.append(n)
            if n in (2, 3) and visits.count(n) == 1:
                return self.send_error(503 if n == 2 else 429)
            return self.respond(volume(n), **{"Content-Type": "application/octet-stream"})
        super().do_GET()


def run(site):
    site.RequestHandlerClass = Interrupted
    site.requests, site.visits = [], []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("选卷")
    tap("全选")
    tap("加入待下载")
    control("待下载 · 4")
    assert site.visits == []
    tap("全部下载")
    control("站点限制了下载频率，请稍后重试")
    control("待下载 · 3")
    tap("重试 · 2")
    tree = wait_for("two reasons", lambda t: "503" in text(t) and "下载频率" in text(t))
    assert not any(name in text(tree) for name in ("book1.cbz", "book4.cbz"))
    choices = {node.get("text").splitlines()[0]: point for node, point in tree
               if node.get("checked") == "true"}
    assert set(choices) == {"book2.cbz", "book3.cbz"}, choices
    confirm, = [point for n, point in tree if n.get("text") == "重试所选"]
    snap("select-retry")
    for name, point in choices.items():
        adb("shell", "input", "tap", *point)
        wait_for("unchecked "+name, lambda t: any(n.get("text", "").startswith(name)
                 and n.get("checked") == "false" for n, _ in t))
    # The shared nodes() helper returns only enabled controls.
    wait_for("disable empty retry", lambda t: "选择要重试的文件" in text(t) and "重试所选" not in text(t))
    adb("shell", "input", "tap", *confirm)
    control("选择要重试的文件")
    tap("取消")
    assert site.visits == [1, 2, 3], site.visits
    print("PASS pause and per-file reasons; empty selection and cancel make no requests")
    tap("重试 · 2")
    control("选择要重试的文件")
    adb("shell", "input", "tap", *choices["book3.cbz"])
    tap("重试所选")
    control("已加入 1 本，剩余 2 本待下载")
    control("待下载 · 2")
    assert site.visits == [1, 2, 3, 2], site.visits
    tap("重试 · 1")
    tap("重试所选")
    control("已加入 1 本，剩余 1 本待下载")
    tree = wait_for("queue left open", lambda t: "待下载 · 1" in text(t))
    assert "重试 ·" not in text(tree)
    assert site.visits == [1, 2, 3, 2, 3], site.visits
    tap("全部下载")
    cards("book1", "book2", "book3", "book4")
    assert site.visits == [1, 2, 3, 2, 3, 4], site.visits
    print("PASS single retry, remaining failure, untouched fourth item, four imports", site.visits)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, reader_reverse(site.server_port):
        run(site)
