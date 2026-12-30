"""Stage two. Synthetic credentials and a localhost-only book site.

Use --host to exercise the native worker. --android drives the disposable
LegadoLab app. --ports runs the same source with three isolated ARM guests.
Neither the app nor a source obtains a login through WebDAV.
"""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from android_groups_ui import adb, control, nodes, tap
from android_online_replay import Edition, JSON, Sites, discover
from android_source_engine import chapter_request, kindle_read
from android_sources_faults import restart
from android_sources_replay import (
    check_rules,
    device,
    initialize,
    kindle_rules,
    manifest,
    phone,
    reverse,
    server,
    source,
    sources,
)
from android_webdav_guest import Dav
from android_webdav_replay import PACKAGE
from source_login_replay import submit
from source_replay import BOOK, KEYWORD, make_sources, request

USER = "fixture"
PASSWORD = "notAnAccount67"
SPECIAL = "海风 + 7&?%#灯塔"
FORMAT = {"Content-Type": "application/json; charset=utf-8"}


def fixture(origin):
    rule = make_sources(origin)[1]
    rule.update(
        bookSourceName="Harbor",
        enabledCookieJar=True,
        loginUi="""@js:[{name:"账号",type:"text"},{name:"密码",type:"password"},
            {name:"线路",type:"select",options:["甲","乙"]},
            {name:"登录",type:"button",action:"login()"}]""",
        loginUrl="""@js:
            function login() {
                let account = source.getLoginInfoMap();
                if (!java.deviceID() || java.deviceID()!==java.androidId()) return false;
                let data = {account: result.get('账号'), input:account.get('密码'), line:account.get('线路')};
                let res = java.post(source.getKey()+'/signin',JSON.stringify(data),
                    {'Content-Type':'application/json','X-Lab-Reader':java.deviceID()});
                if (!res.isSuccessful() || res.code() !== 200) return false;
                let grant=JSON.parse(res.body());
                if (!grant.ok) return false;
                source.putLoginHeader({'X-Reader':grant.grant});
                return true;
            }
        """,
        jsLib="""function pathFor(key,page) {
            const site=java.toURL(source.getKey());
            if (site.pathname!='/json') throw Error('site');
            source.setVariable('route', 'harbor'+(page+6));
            return site.origin+site.pathname+'/search?q='+java.encodeURIComponent(key)+'&page='+page;
        }
        function trimTitle(v) { return java.base64Decode(java.base64Encode(v.trim())); }""",
        searchUrl="@js:pathFor(key,page)",
        header="""@js:JSON.stringify({'Accept-Language':'zh-CN','X-Lab-Reader':java.androidId()})""",
        loginCheckJs="""if(!java.androidId() || java.deviceID()!==java.androidId()) throw Error("missing id");
            if (result.code() === 200 && result.body().startsWith("valid:"))
            result.body().slice(6); else result;""",
    )
    # Each field runs in fresh globals, while Android starts a new native
    # process per stage. Use the preceding stage's value as an actual dependency.
    rule["ruleSearch"]["name"] = """@js:
        if (source.getVariable('route')!=='harbor7') throw Error('route');
        cache.putMemory('selection',{slot:7}); trimTitle(result.title)"""
    rule["ruleBookInfo"]["name"] = """@js:
        if (cache.getMemory('selection').slot!==7) throw Error('selection');
        cache.putFile('route',source.getVariable('route')); trimTitle(JSON.parse(result).title)"""
    rule["ruleToc"]["chapterName"] = """@js:
        if (cache.getFile('route')!=='harbor7') throw Error('info');
        source.put('chapter',cache.getFile('route')+'9'); trimTitle(result.title)"""
    rule["ruleContent"]["content"] = """@js:
        if (source.get('chapter')!=='harbor79' || cache.getFile('route')!=='harbor7')
            throw Error('chapter');
        trimTitle(JSON.parse(result).body)"""
    return rule


class SessionSite(Dav):
    def do_POST(self):
        if self.path != "/json/signin":
            return self.reply(404)
        size = int(self.headers.get("Content-Length", "0"))
        if size not in range(1, 1024):
            return self.reply(400)
        # An explicit same-site re-login can carry this device's existing
        # session. No other device's login or WebDAV grant belongs here.
        previous = "labgrant" + str(self.server.serial) if self.server.allow_retry else None
        if (
            self.headers.get("Authorization")
            or self.headers.get("X-Reader") not in (None, previous)
            or self.headers.get("Cookie") not in (None, "reader=" + previous if previous else None)
        ):
            self.server.leaks.append("unexpected login at submit")
        fields = json.loads(self.rfile.read(size))
        good = fields == dict(account=USER, input=PASSWORD, line="甲")
        self.server.submits.append(good)
        if good:
            device = self.headers.get("X-Lab-Reader")
            if not device or device in self.server.owners.values():
                return self.reply(400)
            self.server.serial += 1
            token = "labgrant" + str(self.server.serial)
            self.server.owners[token] = device
        else:
            token = "rejected"
        self.server.allow_retry = good
        data = json.dumps(dict(ok=good, grant=token)).encode()
        self.reply(
            200,
            data,
            **FORMAT,
            **{"Set-Cookie": "reader=" + token + "; Path=/json; HttpOnly; Max-Age=3600"},
        )

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith("/dav/"):
            if self.headers.get("X-Reader") or self.headers.get("Cookie"):
                self.server.leaks.append("login at DAV")
            return super().do_GET()
        if not url.path.startswith("/json/"):
            if self.headers.get("Cookie") or self.headers.get("X-Reader"):
                self.server.leaks.append("wrong path")
            return self.reply(404)
        if self.headers.get("Authorization"):
            self.server.leaks.append("DAV auth at book site")
        token = self.headers.get("X-Reader", "")
        has_cookie = bool(token and "reader=" + token in self.headers.get("Cookie", ""))
        # Record facts about the request, never its credentials or body.
        self.server.visits.append((url.path, bool(token), has_cookie))
        if self.server.site_down:
            return self.reply(503)
        if token not in self.server.owners or not has_cookie:
            return self.reply(401, b"{}", **FORMAT)
        if self.headers.get("X-Lab-Reader") != self.server.owners[token]:
            return self.reply(401, b"{}", **FORMAT)
        if self.headers.get("Accept-Language") != "zh-CN":
            return self.reply(400)
        if url.path == "/json/search":
            query = parse_qs(url.query)
            if query.get("q") not in ([KEYWORD], [SPECIAL]) or query.get("page") != ["1"]:
                return self.reply(400)
        if url.path not in Sites.routes:
            return self.reply(404)
        body = json.dumps(Sites.routes[url.path], ensure_ascii=False).encode()
        self.reply(200, b"valid:" + body, **FORMAT)


def setup(dav):
    dav.RequestHandlerClass = SessionSite
    dav.visits, dav.submits, dav.leaks = [], [], []
    dav.owners, dav.serial, dav.site_down, dav.allow_retry = {}, 0, False, False
    return fixture("http://127.0.0.1:" + str(dav.server_port))


def native(label, raw, file, rule, dav):
    def require(op, **data):
        value = raw(op, **data)
        assert value["ok"], (label, op, value.get("errorCode"), value.get("error"), dav.visits[-2:])
        return value["result"]

    def login(password, stale=False):
        ui = require("source_login", source=file, action="open")
        assert [x["type"] for x in ui["items"]] == ["text", "password", "select", "button"]
        assert not any("action" in x for x in ui["items"])
        args = submit(file, ui, 3, {"账号": USER, "密码": password, "线路": "甲"})
        if stale:
            args["layout"] = "0" * 32
            assert not raw("source_login", **args)["ok"]
            return
        return require("source_login", **args)

    ed = Edition(rule["bookSourceUrl"], file, JSON)
    start = len(dav.submits)
    assert require("source_login", source=file, action="status")["status"] == "signedOut"
    login(PASSWORD, True)
    assert len(dav.submits) == start
    failed = raw("search", source=file, key=KEYWORD, page=1)
    assert not failed["ok"] and dav.visits[-1] == ("/json/search", False, False), (
        label,
        failed.get("errorCode"),
        dav.visits[-2:],
    )
    grant = login(PASSWORD)
    assert grant["status"] == "signedIn", (label, grant, dav.submits)
    bad = login("wrong")
    assert bad["outcome"] == "rejected" and bad["status"] == "signedIn", bad
    assert dav.submits[start:] == [True, False], dav.submits
    (special,) = require("search", source=file, key=SPECIAL, page=1)
    assert special["name"] == BOOK
    kindle_read(require, ed)
    before = len(dav.visits)
    dav.site_down = True
    try:
        kindle_read(require, ed, True)
    finally:
        dav.site_down = False
    assert len(dav.visits) == before and not dav.leaks, (dav.visits[before:], dav.leaks)
    assert require("source_login", source=file, action="logout")["status"] == "signedOut"
    assert not raw("content", **chapter_request(ed, 0), refresh=True)["ok"]
    assert dav.visits[-1] == ("/json/chapter-1", False, False)
    kindle_read(require, ed, True)
    print(
        "PASS",
        label,
        "local sign-in, stale layout, failed re-login, scripted search, "
        "response wrapper, TOC, two offline chapters and logout",
    )


def host(worker, dav, rule):
    with TemporaryDirectory() as tmp:
        os.environ.update(
            KL_SOURCE_SESSION=tmp + "/session",
            KL_SOURCE_AUTH=tmp + "/private",
            KL_SOURCE_CACHE=tmp + "/cache",
            KL_SOURCE_MEMORY=tmp + "/memory",
        )

        def raw(op, **fields):
            return request([worker, tmp + "/state"], op, **fields)

        (file,) = raw("import", sources=[rule])["result"]["files"]
        assert not dav.visits and not dav.submits
        native("host", raw, file, rule, dav)


def field(name, value):
    assert value.isalnum() and value.isascii()
    control(name)
    (pt,) = [
        pos
        for node, pos in nodes()
        if node.get("class") == "android.widget.EditText" and node.get("content-desc") == name
    ]
    adb("shell", "input", "tap", *pt)
    adb("shell", "input", "text", value)


def phone_login(dav):
    tap("发现")
    tap("书源管理")
    tap("登录 Harbor")
    control("线路")
    field("账号", USER)
    field("密码", PASSWORD)
    tap("登录")
    control("管理登录 Harbor")
    assert dav.submits == [True], dav.submits
    tap("管理登录 Harbor")
    tap("重新登录")
    field("账号", USER)
    field("密码", "wrong")
    tap("登录")
    control("书源未通过验证，请检查后重试")
    tap("取消")
    control("管理登录 Harbor")
    assert dav.submits == [True, False], dav.submits
    print("PASS Android native form, valid login, failed re-login and cancellation")


def exercise(dav, rule, guests):
    url = rule["bookSourceUrl"]
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[rule])
    phone(dav, "sync")
    index = sources(dav)
    file = index[url]["kindleSourceFile"]
    expected = {url: rule}
    check_rules(index, expected)
    check_rules(manifest(dav)["sources"], expected)
    for label, guest in guests:
        guest.sync()
        check_rules(kindle_rules(guest, {url: file}), expected)
    assert not dav.visits and not dav.submits
    phone_login(dav)
    restart()
    ed = Edition(url, file, JSON)
    special = phone(dav, "online", action="search", url=url, keyword=SPECIAL, page=1)["result"]
    assert special["items"][0]["name"] == BOOK
    info, toc = discover(dav, ed)
    assert phone(dav, "online", action="add", info=info, chapters=toc)["result"]["id"] == ed.mobile
    restart()
    for i in range(2):
        ed.read_phone(dav, i)
    phone(dav, "sync")
    assert not dav.leaks
    assert all(PASSWORD.encode() not in data and b"labgrant" not in data for data in dav.files.values())
    prefs = adb("shell", "run-as", PACKAGE, "cat", "shared_prefs/reader-source-profiles.xml")
    assert b"form-v1." in prefs and PASSWORD.encode() not in prefs and b"labgrant" not in prefs
    local = adb("shell", "run-as", PACKAGE, "cat", "shared_prefs/reader-source-variables-v1.xml")
    assert b"<string " in local and b"harbor79" not in local and b"selection" not in local
    print("PASS Android script values from search to content across process restart")
    adb("shell", "am", "force-stop", PACKAGE)
    for label, guest in guests:
        assert not adb("shell", f"pidof {PACKAGE} || true").strip()

        def raw(op, **fields):
            root = guest.root
            env = (
                f"KL_SOURCE_AUTH={root}/private KL_SOURCE_SESSION={root}/session "
                f"KL_SOURCE_MEMORY={root}/memory KL_SOURCE_CACHE={root}/cache"
            )
            data = json.dumps(dict(op=op, **fields), ensure_ascii=False).encode()
            return json.loads(guest.run(f"{env} {root}/worker {root}/state", data))

        native(label, raw, file, rule, dav)
    assert not adb("shell", f"pidof {PACKAGE} || true").strip()
    before = len(dav.visits)
    dav.site_down = True
    restart()
    for i in range(2):
        ed.read_phone(dav, i)
    assert len(dav.visits) == before and not dav.leaks
    assert len(dav.owners) == len(guests) + 1
    print("PASS separate stable device IDs, offline reopen after process death, no grants in DAV")
    tap("发现")
    tap("书源管理")
    tap("管理登录 Harbor")
    tap("清除本机登录")
    control("登录 Harbor")
    restart()
    for key in ("profiles", "variables-v1"):
        doc = adb("shell", "run-as", PACKAGE, "cat", f"shared_prefs/reader-source-{key}.xml")
        assert b"<string " not in doc
    for i in range(2):
        ed.read_phone(dav, i)
    assert len(dav.visits) == before
    dav.site_down = False
    phone(dav, "online", action="search", url=url, keyword=SPECIAL, page=1, expect=False)
    assert dav.visits[before:] == [("/json/search", False, False)] and not dav.leaks
    print("PASS Android logout removes script state and grant, preserving both offline chapters")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--key", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--host", action="store_true")
    mode.add_argument("--android", action="store_true")
    mode.add_argument("--ports", type=int, nargs=3, metavar=("PW2", "KPW3", "KV"))
    args = parser.parse_args()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        rule = setup(dav)
        if args.host:
            host(args.worker.resolve(), dav, rule)
        else:
            initialize()
            stack.enter_context(reverse(dav.server_port))
            guests = []
            if args.ports:
                assert args.key and args.worker and len(set(args.ports)) == 3
                for label, port in zip(("PW2", "KPW3", "KV"), args.ports, strict=True):
                    guest = stack.enter_context(device(port, args.key, args.worker, dav))
                    guests.append((label, guest))
            exercise(dav, rule, guests)
