"""Do not publish syntactically valid but incomplete HTTP responses on LegadoLab.

Only the Android lab bridge and the two loopback fixtures participate. Count
bytes on the wire, not Python characters, for both JSON and supplementary text.
"""
from hashlib import sha256
import json
from urllib.parse import urlsplit

from android_downloads_isolation import assert_unpublished
from android_downloads_replay import Chapters, cache, install, local, path
from android_online_replay import PHONE_NOTE, QUOTES
from android_sources_replay import edited, initialize, phone, reverse, server, sources

TOC = "/json/toc"
NEW = 21
MESSAGE = "书源响应不完整"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def complete(data):
    return f"bytes 0-{len(data)-1}/{len(data)}"


class Partial(Chapters):
    def do_GET(self):
        site = self.server
        route = urlsplit(self.path).path
        if not site.response or route != site.response[0]:
            return super().do_GET()
        _, code, data, ranges = site.response
        site.hits.append(route)
        site.requests.append(self.headers.get_all("Range", []))
        if self.headers.get("Cookie") or self.headers.get("Authorization"):
            site.leaks.append(route)
            return self.reply(403)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        for i, value in enumerate(ranges):
            self.send_header("Content-Range" if i == 0 else "content-range", value)
        self.end_headers()
        self.wfile.write(data)


def check(dav, site):
    _, book, _ = install(dav, site)
    first = phone(dav, "edit", id=book.mobile, index=0, quote=QUOTES[0], note=PHONE_NOTE)
    book.check_phone(first, 0, {0: PHONE_NOTE})
    assert first["position"]["offset"] > 0
    site.requests, site.response = [], None
    site.RequestHandlerClass = Partial
    toc = site.routes[TOC]
    toc["items"].append(dict(title="续章", url=path(NEW)))
    site.routes[path(NEW)] = {"body": "第 22 封信🌊终于抵达港口。\n这里才是完整的结尾。"}

    def online(action, ok=True, **values):
        row = phone(dav, "online", id=book.mobile, action=action, expect=ok, **values)
        if not ok:
            assert MESSAGE in row["status"], row
        assert row["position"] == first["position"] and row["marks"] == first["marks"], row
        return row.get("result")

    initial = online("refresh")
    assert initial["count"] == 22 and initial["unread"] == [book.url(NEW)], initial
    folder = cache(book, NEW).rsplit("/", 1)[0]
    file = folder + "/" + initial["catalog"] + ".toc"
    before = local("cat", file)
    assert sha256(before).hexdigest() == initial["catalog"]

    def send(route, data, code, *headers, ok=False, requested=None, index=NEW):
        site.hits.clear()
        site.requests.clear()
        site.response = route, code, data, headers
        result = online("refresh", ok) if route == TOC else online("read", ok, chapter=index)
        assert site.hits == [route], site.hits
        assert site.requests == [[requested] if requested else []], site.requests
        if not ok:
            assert_unpublished(book, index)
            assert online("updates") == initial
            assert local("cat", file) == before
        return result

    # All payloads are valid JSON. Even the shortened catalogue contains the
    # current chapter, so validating just the parser and the current URL is unsafe.
    short = encode({"items": toc["items"][:2]})
    fragment = encode({"body": "第 22 封信🌊"})
    send(TOC, short, 206, f"bytes 0-{len(short)-1}/{len(encode(toc))}")
    send(TOC, short, 200, f"bytes 0-{len(short)-1}/*")
    send(TOC, short, 206)
    send(TOC, short, 206, complete(short), complete(short))
    send(TOC, short, 206, "bytes abc-def/100")
    send(TOC, short, 206, f"bytes 0-{len(short)}/{len(short)+1}")
    assert send(TOC, encode(toc), 206, complete(encode(toc)), ok=True) == initial
    print("PASS 206 and 200 partial catalogues left the original TOC, unread chapter and annotated position intact")

    route = path(NEW)
    n = len(fragment)
    send(route, fragment, 206, f"bytes 0-{n-1}/{n+16}")
    send(route, fragment, 200, f"bytes 0-{n-1}/{n+16}")
    send(route, fragment, 206, f"bytes 1-{n}/{n+1}")
    send(route, fragment, 206, f"bytes 0-{n-1}/*")
    send(route, fragment, 206, f"bytes 0-{n-2}/{n-1}")
    send(route, fragment, 206, "bytes */99")
    send(route, fragment, 206, f"bytes 0-{n-1}/99999999999999999999999999")
    send(route, fragment, 206, complete(fragment), "bytes 0-7/8")
    print("PASS partial, shifted, unknown, malformed and duplicate ranges wrote neither text nor metadata")

    send(path(20), fragment, 206, f"bytes 0-{n-1}/{n+1}", index=20)
    site.response = None
    site.hits.clear()
    assert online("read", chapter=20)["text"] == book.texts[20]
    assert site.hits == [path(20)] and local("cat", cache(book, 20))[64:] == book.texts[20].encode()

    rule = sources(dav)[book.origin]
    full = encode(site.routes[route])
    edited(dav, dict(rule, header=json.dumps({"Range": "bytes=0-4"})), sync=False)
    send(route, full, 206, complete(full), requested="bytes=0-4")
    requested = f"bytes=0-{len(full)-1}"
    edited(dav, dict(rule, header=json.dumps({"Range": requested})), sync=False)
    read = send(route, full, 206, complete(full), ok=True, requested=requested)
    assert read["text"] == site.routes[route]["body"]
    assert local("cat", cache(book, NEW))[64:] == read["text"].encode()
    # A source may intentionally address one complete chapter within a larger file.
    part = encode(site.routes[path(19)])
    requested = f"bytes=0-{len(part)-1}"
    edited(dav, dict(rule, header=json.dumps({"Range": requested})), sync=False)
    region = f"bytes 0-{len(part)-1}/{len(part)+512}"
    assert send(path(19), part, 206, region, ok=True, requested=requested, index=19)["text"] == book.texts[19]
    edited(dav, rule, sync=False)
    site.response = None
    site.hits.clear()
    assert online("refresh") == initial
    assert online("read", chapter=NEW)["text"] == read["text"]
    assert site.hits == [TOC], site.hits
    assert not site.leaks and not dav.leaks
    print("PASS complete 206 matched the explicit request and a normal 200 refresh reused the intact cache")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        check(dav, site)
