"""Compare requests reaching a local site, including literals and form bodies."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from android_groups_ui import adb
from android_online_replay import Sites
from android_sources_replay import device, initialize, phone, reverse, server, source
from android_webdav_guest import Dav
from android_webdav_replay import PACKAGE
from source_replay import BOOK, make_sources, request

TERM = '海岛 C++ & #?= "引号" \\%2F {page} {{key}} searchKey searchPage <a,b>'


class Capture(Dav):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith("/dav/"):
            return super().do_GET()
        if url.path != "/json/search":
            return self.reply(404)
        data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.requests.append((self.command, url.query, data, self.headers.get("Accept-Language")))
        self.reply(
            200, json.dumps(Sites.routes[url.path]).encode(), **{"Content-Type": "application/json"}
        )

    do_POST = do_GET


def templates(origin):
    base = origin + "/json/search"
    params = {"searchKey": TERM, "searchPage": "2"}
    yield "legacy", base + "?searchKey=searchKey&searchPage=searchPage", params
    yield (
        "branches",
        base + "?q={{ key }}&r=<start,more-{{page}}>&offset={{(page-1)*20}}",
        {"q": TERM, "r": "more-2", "offset": "20"},
    )
    yield (
        "raw",
        f"""<js>'{base}?q='+key+'&p={{{{page}}}}&again='+key</js>""",
        {"q": TERM, "p": "2", "again": TERM},
    )
    yield "gbk", base + '?q={{key}}&fixed=a%2Fb,{"charset":"GBK"}', {"q": TERM, "fixed": "a/b"}
    yield "rewrite", base + """?q={{key}},{"js":"result + '&p=' + page"}""", {"q": TERM, "p": "2"}
    yield "form", base + ',{"method":"POST","body":"searchKey={{key}}&searchPage={{page}}"}', params
    yield (
        "object",
        base + ',{"method":"POST","body":{"q":{{key}},"p":{{page}},"fixed":true}}',
        {"q": TERM, "p": 2, "fixed": True},
    )
    yield "dated", "@js:pathFor(source.getKey(),key)", {"q": TERM, "date": "19700101-0800"}
    yield (
        "login-helper",
        """@js:eval(String(source.loginUrl));
let path=path+'/search';
java.toURL(source.getKey()).origin+path+queryFor(key,page)""",
        {"q": TERM, "p": "2"},
    )


def rules_for(origin):
    for mode, template, expected in templates(origin):
        rule = make_sources(origin)[1]
        rule.update(bookSourceName=mode, bookSourceUrl=origin + "/case/" + mode)
        rule.pop("searchUrl")
        rule["ruleSearchUrl" if mode == "legacy" else "searchUrl"] = template
        if mode == "login-helper":
            rule["loginUrl"] = """let path='/json';
function queryFor(k,p) {return '?q='+java.encodeURIComponent(k)+'&p='+p}"""
        if mode == "dated":
            rule.update(
                jsLib="""function pathFor(site,k) {
                    var stamp=java.timeFormatUTC(0,'yyyyMMdd-HHmm',28800000);
                    return java.toURL(site).origin+'/json/search?q='+java.encodeURIComponent(k)+'&date='+stamp;
                }""",
                header="@js:JSON.stringify({'Accept-Language':'zh-CN'})",
            )
        yield rule, expected


def check(dav, label, rows, fetch):
    for rule, expected in rows:
        mode = rule["bookSourceName"]
        before = len(dav.requests)
        names = fetch(rule)
        assert names == [BOOK], (label, mode, names)
        (item,) = dav.requests[before:]
        method, query, body, language = item
        assert method == ("POST" if mode in ("form", "object") else "GET")
        assert language == ("zh-CN" if mode == "dated" else None)
        if mode == "object":
            actual = json.loads(body)
        else:
            pairs = parse_qs(
                body.decode() if body else query, encoding="gbk" if mode == "gbk" else "utf-8"
            )
            assert all(len(values) == 1 for values in pairs.values())
            actual = {key: values[0] for key, values in pairs.items()}
        assert actual == expected, (label, mode, actual)
        print("PASS", label, mode)


def native(dav, rows, label, require):
    files = {}
    for rule, _ in rows:
        (file,) = require("import", sources=[rule])["files"]
        files[rule["bookSourceUrl"]] = file

    def names(rule):
        hits = require("search", source=files[rule["bookSourceUrl"]], key=TERM, page=2)
        return [h["name"] for h in hits]

    check(dav, label, rows, names)


def android(dav, rows):
    def names(rule):
        reply = phone(dav, "online", action="search", url=rule["bookSourceUrl"], keyword=TERM, page=2)
        return [h["name"] for h in reply["result"]["items"]]

    initialize()
    with reverse(dav.server_port):
        phone(dav, "connect", auto=False, sources=True)
        source(dav, "import", rules=[rule for rule, _ in rows])
        check(dav, "Android", rows, names)
        adb("shell", "am", "force-stop", PACKAGE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--key", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--host", action="store_true")
    mode.add_argument("--android", action="store_true")
    mode.add_argument("--ports", type=int, nargs=3, metavar=("PW2", "KPW3", "KV"))
    args = parser.parse_args()
    with server(nutstore=True) as dav:
        dav.RequestHandlerClass = Capture
        dav.requests = []
        rows = list(rules_for(f"http://127.0.0.1:{dav.server_port}"))
        if args.host:
            with TemporaryDirectory() as tmp:

                def require(op, **fields):
                    result = request([args.worker.resolve(), tmp], op, **fields)
                    assert result["ok"], (op, result.get("errorCode"), result.get("error"))
                    return result["result"]

                native(dav, rows, "host", require)
        else:
            android(dav, rows)
            if args.ports:
                assert len(set(args.ports)) == 3
                for label, port in zip(("PW2", "KPW3", "KV"), args.ports, strict=True):
                    with device(port, args.key, args.worker, dav) as guest:
                        native(dav, rows, label, guest.require)
