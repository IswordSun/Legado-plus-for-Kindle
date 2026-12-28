"""Synthetic JSON site and separate image origin, only reachable over adb reverse."""
from contextlib import ExitStack
from dataclasses import dataclass
import json
from threading import Event
import time
from urllib.parse import urlsplit

from android_artwork_replay import check_art, key
from android_artwork_ui import DETAIL, SEARCH
from android_companion_replay import adb, PACKAGE
from android_online_replay import Edition, JSON
from android_sources_faults import restart
from android_sources_replay import Dav, initialize, phone, reverse, server, source, sources
from source_replay import make_sources
from webdav_replay import COVERS


@dataclass(frozen=True)
class ImageBook(Edition):
    name: str

    @property
    def binding(self):
        return dict(super().binding, bookUrl=self.origin+"/"+self.name)


class Pictures(Dav):
    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith(("/json/", "/img/")):
            return super().do_GET()
        s = self.server
        s.visits.append(path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            s.leaks.append(path)
        if path.startswith("/img/"):
            if self.headers.get("X-Requested-With"):
                s.leaks.append(path)
            return self.reply(200, SEARCH.png(), **{"Content-Type": "image/png"})
        if self.headers.get("X-Requested-With") != "fixture":
            return self.reply(403)
        if path == "/json/search":
            value = {"items": [dict(title=name, url=name, art="./redirect") for name in
                               ("bad", "oversize", "delayed", "also-slow", "invalid")]}
        elif path == "/json/redirect":
            return self.reply(302, Location=s.image_origin+"/img/safe")
        elif path == "/json/broken":
            return self.reply(200, b"not an image")
        elif path == "/json/large":
            self.send_response(200)
            self.send_header("Content-Length", str(8*1024*1024+1))
            self.end_headers()
            return
        elif path == "/json/slow":
            s.arrived.set()
            s.release.wait(10)
            return self.reply(200, DETAIL.png())
        elif path == "/json/toc":
            value = dict(items=[dict(title="第一章", url="chapter")])
        elif path == "/json/chapter":
            value = dict(body="封面还在加载，正文可以阅读。")
        else:
            name = path.rsplit("/", 1)[1]
            image = {"bad": "broken", "oversize": "large", "invalid": "javascript:void(0)"}.get(name, "slow")
            value = dict(title=name, toc="toc", art=image)
        self.reply(200, json.dumps(value, ensure_ascii=False).encode(), **{"Content-Type": "application/json"})


def run():
    initialize()
    with ExitStack() as stack:
        dav, cdn = [stack.enter_context(server(nutstore=True)) for _ in range(2)]
        for host in (dav, cdn):
            stack.enter_context(reverse(host.server_port))
            host.visits, host.leaks = [], []
            host.RequestHandlerClass = Pictures
        dav.arrived, dav.release = Event(), Event()
        dav.image_origin = f"http://127.0.0.1:{cdn.server_port}"
        rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[1]
        rule["header"] = json.dumps({"X-Requested-With": "fixture", "Authorization": "dummy", "Cookie": "dummy"})
        for section in ("ruleSearch", "ruleBookInfo"):
            rule[section]["coverUrl"] = "$.art"
        url = rule["bookSourceUrl"]
        phone(dav, "connect", auto=False, sources=True)
        source(dav, "import", rules=[rule], sync=False)
        source_id = sources(dav)[url]["kindleSourceFile"]

        def online(action, **fields):
            return phone(dav, "online", action=action, **fields)["result"]

        hits = online("search", url=url, keyword="test")["items"]
        books = {hit["name"]: ImageBook(url, source_id, JSON, hit["name"]) for hit in hits}
        assert list(books) == ["bad", "oversize", "delayed", "also-slow", "invalid"]
        for hit in hits:
            info = online("info", hit=hit)
            name = hit["name"]
            assert len(info["coverVersion"]) == 64, name
            if name == "invalid":
                assert info["coverUrl"] == url+"/redirect" and not info.get("coverFallback")
                continue
            assert info["coverFallback"] == url+"/redirect"
            if name in ("delayed", "also-slow"):
                # A disabled source must not start a new request, including for fallback art.
                info.pop("coverFallback")
            chapters = online("toc", info=info)
            result = online("add", info=info, chapters=chapters)
            assert result["id"] == books[name].mobile
        try:
            assert dav.arrived.wait(3), dav.visits
            assert "正文可以阅读" in online("read", id=books["delayed"].mobile, chapter=0)["text"]
            source(dav, "enable", urls=[url], enabled=False, sync=False)
            assert not dav.release.is_set()
        finally:
            dav.release.set()
        time.sleep(.4)
        phone(dav, "sync", id=books["bad"].mobile)
        assert dav.visits.count("/json/slow") == 1, dav.visits
        assert not dav.leaks and not cdn.leaks and cdn.visits == ["/img/safe"], (dav.leaks, cdn.leaks, cdn.visits)
        assert all(dav.visits.count("/json/"+p) == 1 for p in ("large", "broken", "redirect"))
        assert set(json.loads(dav.files[COVERS])) == {key(books[n]) for n in ("bad", "oversize")}
        for name in ("bad", "oversize"):
            check_art(dav, books[name], SEARCH).verify_android(dav)
        files = adb("shell", "run-as", PACKAGE, "ls", "cache/online-covers").splitlines()
        assert len(files) == 1 and files[0].endswith(b".png"), files
        print("PASS corrupt and oversized images fell back to one shared search preview, invalid links ignored")
        print("PASS separate image origin received no source headers, credentials or cookies")
        print("PASS slow image deduplicated, reading continued, disabling source discarded late response")
        source(dav, "assign", urls=[url], group="测试书库", sync=False)
        source(dav, "enable", urls=[url], enabled=True, sync=False)
        restart()
        until = time.monotonic()+10
        while dav.visits.count("/json/slow") < 2 and time.monotonic() < until:
            time.sleep(.2)
        assert dav.visits.count("/json/slow") == 2, dav.visits
        phone(dav, "sync", id=books["delayed"].mobile)
        for name in ("delayed", "also-slow"):
            check_art(dav, books[name], DETAIL).verify_android(dav)
        print("PASS regrouped and re-enabled source filled two missing covers from one shared download")


if __name__ == "__main__":
    run()
