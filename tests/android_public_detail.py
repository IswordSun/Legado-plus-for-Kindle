# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise the first search detail on LegadoLab with synthetic public responses."""
import json
from urllib.parse import urlsplit

from android_companion_replay import PACKAGE, adb, reverse
from android_online_replay import Sites, initialize, server
from android_webdav_replay import phone
from source_public_reading_replay import BOOK, BUNDLE, ORIGIN, public_directory, sample

PAGE = "/books.example/page/" + BOOK


class Web(Sites):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path not in (PAGE, "/find.example/books"):
            return super().do_GET()
        self.server.visits.append(path)
        if self.headers.get("Cookie") or self.headers.get("Authorization"):
            return self.send_error(403)
        if path == PAGE:
            return self.reply(200, self.server.html.encode(), **{"Content-Type": "text/html"})
        item = dict(book_id=BOOK, title="远山", author="甲", genre="0")
        result = dict(code=0, data=dict(ret_data=[item]))
        self.reply(200, json.dumps(result).encode(), **{"Content-Type": "application/json"})


def exercise(site):
    raw, config = sample(ORIGIN)
    raw["enabled"] = True
    phone(site, "connect", auto=False, sources=False, library=False, groups=False,
          annotations=False, stats=False)
    for data in ([raw], {BUNDLE: [config]}):
        phone(site, "source", action="import", raw=json.dumps(data), sync=False)

    def online(action, **fields):
        return phone(site, "online", action=action, sync=False, **fields)["result"]

    hit, = online("search", url=ORIGIN, keyword="远山", page=1)["items"]
    detail = online("searchDetail", hit=hit)
    assert site.visits == ["/find.example/books", PAGE]
    assert detail["previewCount"] == detail["firstPreview"] == 1
    rows = detail["chapters"]
    assert len(rows) == 3 and all("webPreview" not in row for row in rows)
    assert rows == online("toc", info=detail["info"])
    # A second opening must see changed availability, with stable edition data.
    site.html = site.html.replace('"isChapterLock": true', '"isChapterLock": false')
    again = online("searchDetail", hit=hit)
    assert again["previewCount"] == 0 and again["firstPreview"] == -1
    assert again["chapters"] == rows and site.visits.count(PAGE) == 3
    print("PASS one public detail request, refreshed preview labels, stable catalogue")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as site, reverse(site.server_port):
        site.RequestHandlerClass = Web
        site.visits, site.html = [], public_directory()
        hosts = "files/public-reading-hosts"
        adb("reverse", "--no-rebind", "tcp:18938", f"tcp:{site.server_port}")
        try:
            adb("shell", "-T", "run-as", PACKAGE, "tee", hosts, data=b"books.example\nfind.example\n")
            exercise(site)
        finally:
            adb("shell", "run-as", PACKAGE, "rm", "-f", hosts)
            adb("reverse", "--remove", "tcp:18938")
