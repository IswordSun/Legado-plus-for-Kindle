"""A synthetic comic page rotates attachment URLs. No requests outside LegadoLab."""
from android_catalog_history import reopen
from android_catalog_once import Once
from android_catalog_queue import pick, volume
from android_companion_replay import reader_reverse
from android_discover_books import OUT, configure, snap
from android_groups_replay import initialize
from android_groups_ui import cards, control, tap
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


class Rotate(Once):
    def do_HEAD(self):
        self.server.files.append("HEAD")
        self.send_error(405)

    def do_GET(self):
        if self.path in ("/series/1", "/renew"):
            self.server.version += 1
            revision = self.server.version
            self.server.current = f"/0081/50016/Vol01.cbz?sign=fixture%2B{revision}&expires={revision}"
            page = f"""<meta charset="UTF-8"><meta name="viewport" content="width=device-width">
                <style>a{{display:block;padding:10px}}</style>
                <a href="{self.server.current}">第一卷</a>
                <a href="/renew">刷新地址</a>
                <a href="/0081/50016/Vol01.mobi?sign={revision}">另一格式</a>
                <a href="/0082/50016/Vol01.cbz?sign={revision}">另一作品</a>
                <a href="/0081/50016/Vol01.cbz?sign={revision}&revision=2">第二版</a>
                <a href="/0081/50017/Vol02.cbz?sign={revision}">第二卷</a>
                <p>Revision {revision}</p>"""
            return self.respond(page.encode(), **{"Content-Type": "text/html"})
        if self.path.startswith(("/0081/", "/0082/")):
            self.server.files.append(self.path)
            if self.path != self.server.current or self.server.version != 2:
                return self.send_error(410)
            return self.respond(volume(1), **{"Content-Type": "application/octet-stream"})
        super().do_GET()


def run(site):
    site.RequestHandlerClass = Rotate
    site.version, site.files, site.requests, site.paths = 0, [], [], []
    configure(site, "Kmoe 漫画", "输入漫画名", "sea")
    tap("Series")
    wait_for("initial volumes", lambda t: "第一卷" in text(t), timeout=18)
    pick("第一卷")
    control("待下载 · 1")
    tap("刷新地址")
    wait_for("new address", lambda t: "Revision 2" in text(t))
    tap("第一卷")
    control("已更新待下载链接")
    control("待下载 · 1")
    assert not site.files
    expected = site.current
    tap("全部下载")
    cards("Vol01")
    assert site.files == [expected], site.files
    print("PASS refresh updated one pending slot and downloaded only the latest unmodified URL")
    reopen()
    tap("第一卷")
    control("本机已下载")
    tap("取消")
    tap("选卷")
    tap("只选未下载")
    tree = wait_for("one previous download", lambda t: "已选 4 / 5 卷" in text(t))
    marked = [n.get("text") for n, _ in tree if n.get("text", "").startswith("已下载")]
    assert marked == ["已下载 · 第一卷 · Vol01.cbz"], marked
    assert sorted(n.get("text") for n, _ in tree if n.get("checked") == "true") == sorted(
        ["Vol01.mobi", "另一作品 · Vol01.cbz", "第二版 · Vol01.cbz", "Vol02.cbz"])
    snap("refreshed-links")
    tap("取消")
    assert site.version == 3 and site.files == [expected], site.files
    print("PASS refreshed receipt, distinct series, volume, edition and format; no extra download")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server() as site, reader_reverse(site.server_port):
        try:
            run(site)
        finally:
            print("Series visits", site.version, "attachment requests", site.files, "other paths", site.paths)
