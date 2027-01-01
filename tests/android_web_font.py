"""Replay imported web fonts on disposable lab emulators. Supply a local OTF/TTF."""
import argparse
from hashlib import sha256
from pathlib import Path

from android_online_replay import Edition, JSON, Sites, discover, initialize, reverse, server
from android_sources_replay import phone, source, sources
from android_webdav_guest import device
from source_replay import make_sources

TEXT = JSON[0] + "\ue001\ue002。\n\uf8ff"
FONT = "/font.otf"


class Pages(Sites):
    routes = {**Sites.routes, "/json/chapter-1": {"body": TEXT},
              "/html/chapter-1": ('<style>@font-face{src:url(/other.otf);font-weight:700}'
                                  '@font-face{src:url(/x.woff2),url("/font.otf");font-weight:400}</style>'
                                  '<article>' + TEXT.replace("\n", "<br>") + '</article>'),
              "/html/chapter-2": '<article>' + JSON[1].replace("\n", "<br>") + '</article>'}

    def do_GET(self):
        if self.path != FONT:
            return super().do_GET()
        if self.headers.get("Cookie") or self.headers.get("Authorization"):
            self.server.leaks.append(FONT)
            return self.send_error(403)
        self.server.visits.append(FONT)
        data = self.server.face
        if self.server.visits.count(FONT) == 1:
            data = data[:-1]  # format signature intact, digest incorrect
        self.reply(200, data, **{"Content-Type": "font/otf"})


def android(site, rule):
    initialize()
    with reverse(site.server_port):
        phone(site, "connect", auto=False, sources=True)
        source(site, "import", rules=[rule])
        url = rule["bookSourceUrl"]
        book = Edition(url, sources(site)[url]["kindleSourceFile"], (TEXT, JSON[1]))
        info, toc = discover(site, book)
        added = phone(site, "online", action="add", info=info, chapters=toc)["result"]
        book.read_phone(site, 1)
        assert FONT not in site.visits
        phone(site, "online", action="read", id=added["id"], chapter=0, expect=False)
        assert site.visits.count(FONT) == 1
        book.read_phone(site, 0)
        site.site_down = True
        book.read_phone(site, 0)
        draws = phone(site, "online", action="read", id=book.mobile, chapter=0,
                      verifyWebFont=True)["result"]["glyphs"]
        # The supplied test face need not cover these synthetic code points.
        # Compare its exact Android rendering, not any particular character.
        assert draws["webDistinct"] == 3 and draws["differences"] == 0, draws
        assert site.visits.count(FONT) == 2
        site.site_down = False
    print("PASS Android plain chapter, bad digest, retry, private text and cache")


def kindle(site, rule, worker, key, port):
    with device(port, key, worker, site) as guest:
        name, = guest.require("import", sources=[rule])["files"]
        book = Edition(rule["bookSourceUrl"], name, (TEXT, JSON[1]))
        fields = dict(source=name, book_url=book.binding["bookUrl"])
        plain = guest.require("content", url=book.url(1), **fields)
        assert "webFontPath" not in plain and plain["body"] == JSON[1]
        directory = guest.root + "/state/web-fonts"
        filename = sha256(site.face).hexdigest() + ".otf"
        path = directory + "/" + filename
        guest.run(f"mkdir -p {directory}; cat > {path}", site.face)
        fields["url"] = book.url(0)
        chapter = guest.require("content", **fields)
        assert chapter["body"] == TEXT and chapter["webFontPath"].endswith(filename)
        site.site_down = True
        assert guest.require("content", **fields, cached_read=True) == chapter
        guest.run(f"cat > {path}", site.face[:-1])
        assert not guest.reply("content", **fields, cached_read=True)["ok"]
        site.site_down = False
    print("PASS Kindle", port, "plain chapter, private text, offline cache and bad digest")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--ports", nargs="+", type=int)
    parser.add_argument("--android", action="store_true")
    parser.add_argument("--auto", action="store_true", help="Test HTML detection instead of a fixed face")
    args = parser.parse_args()
    assert __debug__ and (args.ports or args.android)
    with server(nutstore=True) as site:
        site.RequestHandlerClass = Pages
        site.site_down, site.visits, site.leaks = False, [], []
        site.face = args.font.read_bytes()
        base = f"http://127.0.0.1:{site.server_port}"
        html_rule, json_rule = make_sources(base)
        rule = html_rule if args.auto else json_rule
        face = dict(url=base + FONT, sha256=sha256(site.face).hexdigest())
        rule["ruleContent"]["webFont"] = (dict(auto=True, faces=[
            dict(url=base + "/other.otf", sha256="0"*64), face,
        ]) if args.auto else face)
        if args.android:
            android(site, rule)
        for port in args.ports or []:
            kindle(site, rule, args.worker, args.key, port)
        assert not site.leaks
