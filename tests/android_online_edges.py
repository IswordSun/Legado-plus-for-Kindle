"""Loopback-only lab test for fragmented, interrupted and reordered online books."""
import json
from urllib.parse import urlsplit

from android_sources_faults import restart
from android_sources_replay import Dav, initialize, make_sources, phone, reverse, server, source

WORD = '灯塔 / + "潮汐"'
A = {"title": "引子", "url": "a"}
B = {"title": "返航", "url": "b"}
C = {"title": "黎明", "url": "c"}


def post_page(page, address="toc"):
    options = {"method": "POST", "body": json.dumps({"token": f"page#{page}"})}
    return address + "," + json.dumps(options)


class Pages(Dav):
    def page(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode("gb18030")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=gbk")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def visit(self):
        self.server.visits.append(self.path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            self.server.leaks.append(self.path)

    def do_POST(self):
        self.visit()
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.sent.append(json.loads(body))
        if self.path == "/json/a":
            self.page({"body": "天亮了", "next": "b#title"})
            return
        if self.path == "/json/toc":
            token = self.server.sent[-1]["token"]
            if token == "page#2":
                self.page({"items": [B], "next": post_page(3)})
            elif token == "page#3":
                self.page({"items": [C]})
            else:
                self.page({}, 400)
            return
        self.page({"items": [{"title": "星河", "writer": "云", "url": "book"}]})

    def do_GET(self):
        if not urlsplit(self.path).path.startswith("/json/"):
            return super().do_GET()
        self.visit()
        if self.path == "/json/book":
            self.send_response(302)
            self.send_header("Location", "detail")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/json/detail":
            self.page({"title": "星河", "writer": "云", "toc": "toc"})
        elif self.path == "/json/toc":
            self.page({"items": [{"title": "上卷", "header": True}, A],
                       "next": post_page(2) if self.server.post_toc else "?p=2"})
        elif self.path == "/json/toc?p=2":
            self.page({"items": [A, B], "next": "toc" if self.server.loop else ""})
        elif self.path == "/json/a":
            self.page({"body": "第一次" if self.server.fail else "第二次", "next": "?p=2"})
        elif self.path == "/json/a?p=2":
            self.page({"body": "星光🌙照亮了海面", "next": post_page(3, "a")}, 503 if self.server.fail else 200)
        else:
            self.page({}, 404)


def run():
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        dav.RequestHandlerClass = Pages
        dav.sent, dav.visits, dav.leaks = [], [], []
        dav.loop = dav.fail = True
        dav.post_toc = False
        origin = f"http://127.0.0.1:{dav.server_port}"
        rule = make_sources(origin)[1]
        spec = dict(method="POST", body='{"word":"{{key}}","page":{{page}}}',
                    headers={"Cookie": "dummy", "Authorization": "dummy"})
        rule["searchUrl"] = origin + "/json/search," + json.dumps(spec)
        rule["ruleToc"].update(nextTocUrl="$.next", isVolume="$.header")
        rule["ruleContent"]["nextContentUrl"] = "$.next"
        url = rule["bookSourceUrl"]
        phone(dav, "connect", auto=False, sources=True)
        source(dav, "import", rules=[rule], sync=False)

        def online(action, error=None, **fields):
            reply = phone(dav, "online", action=action, expect=error is None, **fields)
            if error is None:
                return reply["result"]
            assert error in reply["status"], reply

        keywords = dict(url=url, keyword=WORD, page=5)
        hit, = online("search", **keywords)["items"]
        assert dav.sent == [dict(word=WORD, page=5)] and hit["name"] == "星河", hit
        info = online("info", hit=hit)
        assert info["tocUrl"] == url + "/toc" and info["author"] == "云", info
        online("toc", "重复", info=info)
        dav.loop = False
        toc = online("toc", info=info)
        assert [r["url"] for r in toc] == [url + "/a", url + "/b"], toc
        assert toc[0]["volume"] == "上卷" and "volume" not in toc[1], toc
        print("PASS JSON POST, GB18030, redirect, query-only pagination, loop and duplicate handling")
        dav.post_toc = True
        posted = online("toc", info=info)
        assert [r["url"] for r in posted] == [url + "/" + key for key in "abc"], posted
        assert dav.sent[1:] == [{"token": "page#2"}, {"token": "page#3"}], dav.sent
        dav.post_toc = False
        print("PASS different POST payloads at one address remain distinct, including literal hashes")
        book = online("add", info=info, chapters=toc)["id"]
        online("read", "503", id=book, chapter=0)
        dav.fail = False
        text = online("read", id=book, chapter=0)["text"]
        assert text == "第二次\n星光🌙照亮了海面\n天亮了" and dav.visits.count("/json/a") == 3, text
        assert dav.sent[-1] == {"token": "page#3"}, dav.sent
        assert "/json/b" not in dav.visits and not dav.leaks, dav.visits
        print("PASS incomplete response discarded, full retry and no prefetch into the next chapter")
        before = dav.visits.copy()
        phone(dav, "edit", id=book, index=0, quote="海面", note="灯光")
        online("add", "原阅读章节", info=info, chapters=toc[1:])
        assert online("add", info=info, chapters=toc[::-1])["id"] == book
        source(dav, "enable", urls=[url], enabled=False, sync=False)
        restart()
        online("search", "停用", **keywords)
        online("read", "停用", id=book, chapter=0)
        assert online("read", id=book, chapter=1)["text"] == text
        snapshot = phone(dav, "snapshot", id=book)
        assert snapshot["position"]["chapter"] == url + "/a", snapshot
        assert [m["index"] for m in snapshot["marks"]] == [1, 1], snapshot
        assert dav.visits == before
        print("PASS reordering preserved progress and marks, disabled source read from disk after restart")


if __name__ == "__main__":
    run()
