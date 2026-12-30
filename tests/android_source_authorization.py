"""Same synthetic reader, identity, consent and library sites in isolated lab builds.

Android talks only to adb reverse on loopback. The three disposable Kindle
guests forward an isolated HTTPS service using the site_cookie_fixture CA.
Never use a real login or a released package here.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import ssl
import struct
import tempfile
from threading import Thread
import time
from urllib.parse import urlencode, urlsplit

from android_groups_ui import adb, control, tap
from android_login_steps import SCREENS
from android_source_login_engine import field
from android_source_engine import chapter_request, kindle_read
from android_online_replay import Edition, JSON, Sites, discover
from android_sources_faults import restart
from android_sources_replay import device, initialize, kindle_rules, manifest, phone, reverse, server, source, sources
from android_webdav_replay import PACKAGE
from browser_multidomain import guest
from site_cookie_fixture import FIXTURE
from source_login_flow import exercise, finish, flow_spec, interactive
from source_replay import BOOK, KEYWORD, make_sources, request

LIB = b"""function resolveBook(title) {
    const origin=java.toURL(source.getKey()).origin;
    const first=java.post(origin+'/start','request=one',{'X-Lab-Stage':'begin'});
    if(first.code()!==200) throw Error('request');
    const second=java.get(origin+'/'+first.body());
    if(second.body()==='optional') {
        const list=java.ajaxAll([origin+'/via',origin+'/missing',origin+'/right']);
        if(list[0].url()!==origin+'/left'||list[0].body()!=='light'||
           list[1].code()!==404||list[1].isSuccessful()||list[1].message()!=='Not Found'||
           list[2].body()!=='house'||java.head(origin+'/finish').body()!=='') throw Error('optional');
        return cleanTitle(title);
    }
    if(second.body()==='quota') {
        for(let i=0;i<7;i++) java.ajax(origin+'/left');
        return title;
    }
    if(second.body()==='bytes') {
        for(let i=1;i<=3;i++) java.ajax(origin+'/bytes-'+i);
        java.ajax(origin+'/finish');
        return title;
    }
    const pair=java.ajaxAll([origin+'/left',origin+'/right']);
    const last=java.ajax(origin+'/'+second.body());
    if(last!==pair[0].body()+pair[1].body()) throw Error('order');
    return cleanTitle(title);
}
function readPart(text) {
    const origin=java.toURL(source.getKey()).origin;
    const chapter=JSON.parse(text);
    const path=java.get(origin+'/stage-'+chapter.id).body();
    const line=java.get(origin+path);
    // Even if a script would return partial prose, the host must not
    // publish it after a transport failure.
    if(line.code()!==200) return chapter.body;
    return cleanTitle(chapter.body)+'\\n'+line.body();
}"""
PRIMARY = b"function cleanTitle(title){return title.trim();}"
LOGIN_HELPER = b"""function acceptDemo() {
    const url=source.getKey();
    const key=java.get(url+'/obtain').body();
    if(key!=='harbor') throw Error('first request');
    const reply=java.post(url+'/validate','test='+key,{'Content-Type':'application/x-www-form-urlencoded'});
    if(reply.code()!==200 || reply.body()!=='accepted') throw Error('final request');
    source.putLoginHeader({'X-Reader':'demo'});
}"""
FLOW = ["/start", "/ticket", "/left", "/right", "/finish"]
STATE = "fictitious-attempt-123"
SESSION = "localreader=synthetic"
REFUSALS = ("twice", "denied-check", "twice-http", "denied-check-http")
IDP = "localid=synthetic"
PREFLIGHT = "begin=synthetic"
LOGINS = ["/sign-in", "/authorize", "/login", "/consent", "/yes", "/callback", "/ready", "/account"]


class LocalSite(BaseHTTPRequestHandler):
    def log_message(self, *unused):
        pass

    def send(self, code, body=b"", kind="text/plain", cookie=None, location=None):
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        truncated = self.server.lab.case == "truncated" and self.path == "/tools.js"
        self.send_header("Content-Length", str(len(body) + (10 if truncated else 0)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if cookie:
            value = cookie + "; Path=/; Max-Age=900; HttpOnly; SameSite=Lax"
            self.send_header("Set-Cookie", value + ("; Secure" if self.server.lab.tls else ""))
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def form(self, label, action):
        self.send(200, (f'<!DOCTYPE html><html><head><title>{label}</title>'
                        '<meta name="viewport" content="width=device-width"></head><body>'
                        f'<form action="{action}" method="post">'
                        '<input type="hidden" name="reader" value="fictional">'
                        f'<button name="grant" value="yes" type="submit" style="height:240px;width:100%">'
                        f'{label}</button></form></body></html>').encode(), "text/html",
                  IDP if action == "/login" else None)

    def do_GET(self):
        lab = self.server.lab
        path = urlsplit(self.path).path
        if path == "/favicon.ico":
            return self.send(404)
        lab.visits.append(path)
        site, identity, consent, cdn = lab.origins
        who = next((i for i, origin in enumerate(lab.origins)
                    if urlsplit(origin).netloc == self.headers["Host"]), -1)
        cookies = self.headers.get("Cookie", "")
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if (who < 0 or (who != 0 and (SESSION in cookies or PREFLIGHT in cookies))
                or (who != 1 and IDP in cookies) or self.headers.get("Authorization")
                or (path.endswith(".js") and (cookies or self.headers.get("X-Lab-Stage")
                                                or self.headers.get("X-Reader")))):
            lab.leaks.append(path)
            return self.send(403)
        if path == "/sign-in" and who == 0:
            args = urlencode(dict(response_type="code", state=STATE, redirect_uri=site + "/callback"))
            return self.send(302, cookie=PREFLIGHT, location=identity + "/authorize?" + args)
        if path == "/authorize" and who == 1:
            return self.form("Sign in as fictional reader", "/login")
        if path in ("/login", "/yes"):
            if self.command != "POST" or data != b"reader=fictional&grant=yes":
                return self.send(400)
            if who == 1 and path == "/login" and IDP in cookies:
                return self.send(303, location=consent + "/consent")
            if who == 2 and path == "/yes":
                callback = site + "/callback"
                state = STATE
                if lab.case == "mismatch":
                    state = "wrong-state"
                if lab.case == "undeclared":
                    callback = cdn + "/untrusted"
                if lab.case == "denied":
                    return self.send(303, location=callback + "?error=denied&state=" + state)
                if lab.case == "wrong-path":
                    callback = site + "/wrong"
                return self.send(303, location=callback + "?code=one-use&state=" + state)
        if path == "/consent" and who == 2:
            return self.form("Allow reading", "/yes")
        if path == "/callback" and who == 0 and PREFLIGHT in cookies:
            if urlsplit(self.path).query == "code=one-use&state=" + STATE:
                return self.send(303, cookie=SESSION, location="/ready")
        if path == "/ready" and who == 0:
            return self.send(200, b"Ready", "text/html")
        if path == "/account" and who == 0:
            if lab.case == "check-down":
                return self.send(503)
            if lab.case == "invalid-check":
                return self.send(200, b'{"authenticated":"true"}', "application/json")
            status = SESSION in cookies and lab.case not in ("unconfirmed", "denied-check", "denied-check-http")
            if status and lab.case in ("renew", "renew-json", "twice", "twice-http", "chapter"):
                return self.send(200, b'{"authenticated":true}', "application/json",
                                 cookie="validated=" + lab.case)
            return self.send(200, json.dumps(dict(authenticated=status)).encode(), "application/json")
        if path in ("/untrusted", "/wrong"):
            lab.leaks.append(path)
            return self.send(403)
        if path == "/common.js" and who == 0:
            return self.send(200, PRIMARY, "application/javascript")
        if path == "/helper.js" and who == 3:
            return self.send(200, LOGIN_HELPER, "application/javascript")
        if path == "/tools.js" and who == 3:
            return self.send(200, LIB, "application/javascript")
        if who != 0:
            return self.send(404)
        if path == "/flow/obtain" and self.command == "GET":
            return self.send(200, b"harbor")
        if path == "/flow/validate" and self.command == "POST" and data == b"test=harbor":
            return self.send(200, b"accepted", cookie="revision=first")
        if path == "/probe":
            self.close_connection = True
            return
        if lab.form and self.headers.get("X-Reader") != "demo":
            return self.send(401)
        if not lab.form and lab.restricted and SESSION not in cookies:
            return self.send(401)
        if path == "/json/chapter-2" and lab.case == "chapter" and "validated=chapter" not in cookies:
            return self.send(401)
        if path == "/json/search" and self.command == "GET":
            if lab.case == "rotate" and "revision=third" not in cookies:
                return self.send(401, cookie="revision=third")
            if lab.case == "interstitial":
                return self.send(200, b'{"notice":"chapter 401"}', "application/json", cookie="revision=notice")
            if lab.case == "reject":
                return self.send(403)
            if lab.case == "denied-check" or (lab.case == "twice" and "validated=twice" in cookies):
                return self.send(200, b'{"code":"401","msg":"expired"}', "application/json")
            if lab.case in ("check-down", "invalid-check") or lab.case in REFUSALS:
                return self.send(401)
            if lab.case in ("renew", "renew-json") and ("validated=" + lab.case + ";") not in cookies + ";":
                if lab.case == "renew-json":
                    return self.send(200, b'{"code":401,"message":"expired"}', "application/json")
                return self.send(401)
        if lab.case == "latency" and path in FLOW:
            # Several individually prompt replies can outlast one JS evaluation.
            time.sleep(.82)
        if path == "/start":
            if lab.case == "post-denied":
                return self.send(401)
            if (self.command != "POST" or data != b"request=one"
                    or self.headers.get("X-Lab-Stage") != "begin"):
                return self.send(400)
            return self.send(200, b"ticket", cookie="revision=second" if lab.form else None)
        if path == "/ticket" and lab.form and "revision=second" not in cookies:
            return self.send(503)
        if path == "/ticket" and lab.case == "interrupt":
            return self.send(503)
        if path == "/ticket" and lab.case in ("quota", "optional", "bytes"):
            return self.send(200, lab.case.encode())
        if path in ("/bytes-1", "/bytes-2", "/bytes-3"):
            return self.send(200, b"a" * (2816 * 1024))
        if path == "/via":
            return self.send(302, location="/left")
        if path in FLOW:
            return self.send(200, {"/ticket": b"finish", "/left": b"light",
                                   "/right": b"house", "/finish": b"lighthouse"}[path])
        for i, chapter in enumerate(JSON, start=1):
            if path == f"/json/chapter-{i}":
                head = chapter.split("\n", 1)[0]
                return self.send(200, json.dumps(dict(body=head, id=i)).encode(), "application/json")
            if path == f"/stage-{i}":
                return self.send(200, f"/line-{i}".encode())
            if path == f"/line-{i}":
                if lab.case == "lost-line":
                    return self.send(503)
                return self.send(200, chapter.split("\n", 1)[1].encode())
        if path.startswith("/json/") and path in Sites.routes:
            return self.send(200, json.dumps(Sites.routes[path]).encode(), "application/json")
        self.send(404)

    do_POST = do_GET
    do_HEAD = do_GET


class Lab:
    def __init__(self, stack, tls):
        self.visits, self.leaks, self.case = [], [], "success"
        self.tls, self.restricted, self.form = tls, True, False
        self.origins, self.ports = [], []
        for host in ("login", "identity", "consent", "library"):
            if not tls or not self.ports:
                http = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), LocalSite))
                http.lab = self
                self.ports.append(http.server_port)
                if tls:
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    ctx.load_cert_chain(FIXTURE / "site.crt", FIXTURE / "site.key")
                    http.socket = ctx.wrap_socket(http.socket, server_side=True)
                thread = Thread(target=http.serve_forever, daemon=True)
                thread.start()
                stack.callback(thread.join)
                stack.callback(http.shutdown)
            base = "https://" + host + ".example.invalid" if tls else "http://127.0.0.1"
            self.origins.append(f"{base}:{self.ports[-1]}")

    def rule(self, case="success"):
        site, identity, consent, cdn = self.origins
        script = cdn + "/tools.js"
        rule = make_sources(site)[1]
        rule.update(bookSourceName="Harbor", enabledCookieJar=True,
                    loginUrl=site + "/sign-in",
                    loginWebAuth=dict(providers=[identity, consent], callback="/callback", check="/account"),
                    jsLib=[{"url": "/common.js"}, {"url": script, "sha256": sha256(LIB).hexdigest()}])
        rule["ruleSearch"]["name"] = "@js:resolveBook(result.title)"
        rule["ruleContent"]["content"] = "@js:readPart(result)"
        if case in ("bad-pin", "unsigned"):
            rule["bookSourceUrl"] += "/" + case
            rule["bookSourceName"] += case
            if case == "bad-pin":
                rule["jsLib"][1]["sha256"] = "0" * 64
            else:
                rule["jsLib"][1].pop("sha256")
        return rule

    def form_rule(self):
        self.form = True
        row = flow_spec(self.origins[0])
        row["bookSourceName"] = "Harbor"
        row["loginUrl"] = row["loginUrl"].replace("source.putLoginHeader({'X-Reader':'demo'});", "acceptDemo();")
        row["jsLib"] = [{"url": self.origins[3] + "/helper.js", "sha256": sha256(LOGIN_HELPER).hexdigest()},
                        *self.rule()["jsLib"]]
        row["loginCheckJs"] = 'if(result.body().indexOf("chapter 401")>=0)source.login(); result'
        row["ruleSearch"]["name"] = "@js:resolveBook(result.title)"
        return row

    def probe_rule(self):
        rule = self.rule()
        rule["bookSourceName"] += " Probe"
        rule["bookSourceUrl"] += "/route"
        rule["searchUrl"] = """@js:(function(){
            const origin=java.toURL(source.getKey()).origin;
            const r=java.connect(origin+'/probe');
            if(r.code()!==0 || r.isSuccessful() || r.body()!=='') return origin+'/unexpected';
            return origin+'/json/search?q='+encodeURIComponent(key)+'&page=1';
        })()"""
        return rule

    def verify_probe(self, label, search):
        self.visits.clear()
        assert search(True) == [BOOK]
        assert "/probe" in self.visits and "/unexpected" not in self.visits, self.visits
        self.sequence(FLOW)
        print("PASS", label, "optional search probe with explicit code-zero fallback")

    def recovery(self, label, search, damage):
        self.case = "latency"
        self.visits.clear()
        assert search(True) == [BOOK]
        self.sequence(FLOW)
        print("PASS", label, "five delayed replies complete once beyond a single JS deadline")

        self.case = "bytes"
        self.visits.clear()
        search(False)
        assert [p for p in self.visits if p.startswith("/bytes-")] == [
            "/bytes-1", "/bytes-2", "/bytes-3"
        ], self.visits
        self.sequence(FLOW[:2])
        print("PASS", label, "three 2816 KiB replies exhausted the 8 MiB budget before the next call")
        # Corrupt only the two anonymous libraries written by this run.
        damage()
        self.case = "truncated"
        self.visits.clear()
        search(False)
        assert "/common.js" in self.visits and "/tools.js" in self.visits, self.visits
        self.sequence([])
        self.case = "success"
        self.visits.clear()
        assert search(True) == [BOOK]
        assert self.visits.count("/tools.js") == 1 and "/common.js" not in self.visits, self.visits
        self.sequence(FLOW)
        print("PASS", label, "corrupt cache ignored, truncated library rejected, clean retry")

    def verify_form(self, label, search):
        assert [v for v in self.visits if v.startswith("/flow/")] == ["/flow/obtain", "/flow/validate"], self.visits
        assert self.visits.count("/helper.js") == 1, self.visits
        self.visits.clear()
        assert search(True) == [BOOK]
        self.sequence(FLOW)
        assert not any(path.endswith(".js") for path in self.visits)
        print("PASS", label, "external library in a two-step form, retry, two login requests, cookie renewal and search")

        self.case = "rotate"
        self.visits.clear()
        assert search(True) == [BOOK]
        assert self.visits == ["/json/search"] * 2 + FLOW, self.visits
        self.case = "success"
        print("PASS", label, "ordinary source replaced its own session cookie, one GET replay, no form submission")
        self.case = "post-denied"
        self.visits.clear()
        search(False)
        assert self.visits == ["/json/search", "/start"], self.visits
        self.case = "success"
        print("PASS", label, "refused inline POST never repeated")

        self.case = "interstitial"
        self.visits.clear()
        search(False)
        assert self.visits == ["/json/search"], self.visits
        self.case = "success"
        print("PASS", label, "script asks for login, unrelated chapter number 401 does not replay")

    def renewal(self, label, search):
        query, check = "/json/search", "/account"
        for case, ok, sequence in (
            ("renew", True, [query, check, query] + FLOW),
            ("renew-json", True, [query, check, query] + FLOW),
            ("reject", False, [query]),
            ("check-down", False, [query, check]),
            ("invalid-check", False, [query, check]),
            ("success", True, [query] + FLOW),
        ):
            self.visits.clear()
            self.case = case
            assert search(ok) == ([BOOK] if ok else None)
            assert self.visits == sequence, (case, self.visits)
            assert not self.leaks
            print("PASS", label, case, "requests", len(sequence))

    def check_chapter(self, label):
        read = "/json/chapter-2"
        stages = [p for p in self.visits if p in (read, "/account", "/stage-2", "/line-2")]
        assert stages == [read, "/account", read, "/stage-2", "/line-2"], stages
        assert not self.leaks
        self.case = "success"
        print("PASS", label, "mid-book expiry, resume only second chapter, each dependency once")

    def refusal(self, label, search, case):
        self.case = case
        self.visits.clear()
        assert search(False) is None
        expected = ["/json/search", "/account"]
        if case.startswith("twice"):
            expected.append("/json/search")
        assert self.visits == expected, (case, self.visits)
        assert not self.leaks
        self.case = "success"
        print("PASS", label, case, "returned to interactive login after", len(expected), "requests")

    def wait(self, path):
        limit = time.monotonic() + 12
        while path not in self.visits and time.monotonic() < limit:
            time.sleep(.1)
        assert path in self.visits, (path, self.visits)
        time.sleep(.55)

    def sequence(self, expected):
        paths = [path for path in self.visits if path in FLOW]
        assert paths == expected, self.visits
        assert not self.leaks, self.leaks

    def chain(self, label, search):
        self.visits.clear()
        assert search(True) == [BOOK]
        self.sequence(FLOW)
        assert self.visits.count("/common.js") == self.visits.count("/tools.js") == 1, self.visits
        self.visits.clear()
        assert search(True) == [BOOK]
        self.sequence(FLOW)
        assert "/tools.js" not in self.visits and "/common.js" not in self.visits, self.visits
        print("PASS", label, "anonymous external libraries, cache hit, ordered dependent requests and one POST")
        self.case = "optional"
        self.visits.clear()
        assert search(True) == [BOOK]
        self.sequence(FLOW)
        assert "/via" in self.visits and "/missing" in self.visits
        print("PASS", label, "same-origin redirect, optional 404 in batch and HEAD")
        self.case = "interrupt"
        self.visits.clear()
        search(False)
        self.sequence(FLOW[:2])
        print("PASS", label, "interruption stops before the next request")
        self.case = "quota"
        self.visits.clear()
        search(False)
        self.sequence(FLOW[:2] + ["/left"] * 6)
        self.case = "success"
        assert search(True) == [BOOK]
        print("PASS", label, "ninth request refused, next search starts clean")


def search_phone(dav, rule, expect):
    result = phone(dav, "online", action="search", url=rule["bookSourceUrl"],
                   keyword=KEYWORD, page=1, expect=expect)
    if expect:
        return [item["name"] for item in result["result"]["items"]]


def mobile_grant(dav, lab, case):
    lab.visits.clear()
    lab.case = case
    tap("发现")
    tap("书源管理")
    if case == "success":
        tap("登录 Harbor")
    else:
        tap("管理登录 Harbor")
        tap("重新登录")
    lab.wait("/authorize")
    if case == "cancel":
        tap("取消")
        control("管理登录 Harbor")
        assert lab.visits == LOGINS[:2], lab.visits
        return
    for stage in ("/consent", "/callback" if case in ("success", "unconfirmed") else "/yes"):
        adb("shell", "input", "tap", "420", "400")
        lab.wait(stage)
    if case in ("success", "unconfirmed"):
        lab.wait("/ready")
        control("完成")
        tap("完成")
        lab.wait("/account")
        if case == "success":
            control("管理登录 Harbor")
            assert lab.visits == LOGINS, lab.visits
        else:
            control("书源未确认登录，原登录状态未变")
            tap("取消")
    else:
        control("授权站点或回调验证失败，原登录状态未变")
        assert lab.visits == LOGINS[:5], lab.visits
        tap("取消")
    assert not lab.leaks, lab.leaks


def sync_authorized_rule(dav, lab, rule, args):
    """The shared configuration travels through DAV, not the authorization."""
    url = rule["bookSourceUrl"]
    before = lab.visits.copy()
    variants = []
    if args.sync:
        # Text that looks like JSON must stay text. The array and object
        # forms are real JSON values. Neither import nor sync executes them.
        form = flow_spec(lab.origins[0])
        options = [{"name": "Reader", "type": "text"}]
        common = {"common": lab.origins[0] + "/common.js"}
        for suffix, ui, lib in (
            ("object", form["loginUi"], common),
            ("array", options, rule["jsLib"]),
            ("legacy", json.dumps(options), json.dumps(common)),
        ):
            variants.append(dict(form, bookSourceName=suffix, loginUi=ui, jsLib=lib,
                                 bookSourceUrl=form["bookSourceUrl"] + "/" + suffix))
        source(dav, "import", rules=variants)
    phone(dav, "sync")
    index = sources(dav)
    file = index[url]["kindleSourceFile"]

    def assert_rules(rows):
        row = rows[url]
        for key in ("loginUrl", "loginWebAuth", "jsLib"):
            assert row[key] == rule[key], key
        for stage in ("ruleSearch", "ruleContent"):
            for key, value in rule[stage].items():
                assert row[stage][key] == value, (stage, key)
        for item in variants:
            for key in ("loginUi", "jsLib"):
                assert rows[item["bookSourceUrl"]][key] == item[key], (item["bookSourceName"], key)

    assert_rules(index)
    assert_rules(manifest(dav)["sources"])
    assert all(value.encode() not in data for data in dav.files.values()
               for value in (SESSION, PREFLIGHT, IDP, STATE, "code=one-use"))
    assert before == lab.visits and not lab.leaks
    print("PASS Android kept the authorizations local and synced the exact library and callback rules")
    if not args.sync:
        return
    adb("shell", "am", "force-stop", PACKAGE)
    for (label, _), port in zip(SCREENS, args.ports, strict=True):
        assert not adb("shell", f"pidof {PACKAGE} || true").strip()
        with device(port, args.key, args.worker, dav) as reader:
            reader.sync()
            assert_rules(kindle_rules(reader, {url: file}))
            status = reader.require("source_login", source=file, action="status")
            assert status["status"] == "signedOut" and status.get("webAuth"), status
            assert before == lab.visits and not lab.leaks
            print("PASS", label, "received the public rule with Android stopped and no active login")
            if label == "KV":
                reader.require("set_source", source=file, enabled=False)
                reader.sync()
    assert_rules(manifest(dav)["sources"])
    restart()
    phone(dav, "sync")
    restored = sources(dav)
    assert not restored[url]["enabled"]
    assert_rules(restored)
    assert before == lab.visits and not lab.leaks
    adb("shell", "am", "force-stop", PACKAGE)
    print("PASS round trip after KV update kept array, dictionary and string declarations distinct")


def android(args):
    with ExitStack() as stack:
        initialize()
        dav = stack.enter_context(server(nutstore=True))
        lab = Lab(stack, False)
        for port in [dav.server_port, *lab.ports]:
            stack.enter_context(reverse(port))
        phone(dav, "connect", auto=False, sources=True)
        rule = lab.form_rule() if args.form else lab.rule()
        if not args.form and not args.sync:
            rule["loginUrl"] = "/sign-in"
        source(dav, "import", rules=[rule])
        assert not lab.visits
        if args.form:
            tap("发现")
            tap("书源管理")
            tap("登录 Harbor")
            field("账号", "demo")
            tap("下一步")
            field("验证码", "0000")
            tap("登录")
            control("书源未通过验证，请检查后重试")
            assert "/flow/obtain" not in lab.visits
            field("验证码", "3569")
            tap("登录")
            control("管理登录 Harbor")
            restart()
            lab.verify_form("Android", lambda ok: search_phone(dav, rule, ok))
            adb("shell", "am", "force-stop", PACKAGE)
            return
        if args.chain:
            lab.restricted = False
        else:
            mobile_grant(dav, lab, "success")
            sync_authorized_rule(dav, lab, rule, args)
            if args.sync:
                return
            restart()
            print("PASS Android independent source and provider windows, code callback, account check, restart")
        lab.chain("Android", lambda ok: search_phone(dav, rule, ok))
        if not args.chain:
            lab.renewal("Android", lambda ok: search_phone(dav, rule, ok))
        if args.chain:
            def damage():
                assert PACKAGE == "org.legado.plus.lab"
                names = adb("shell", "run-as", PACKAGE, "ls", "cache").decode().split()
                files = [n for n in names if re.fullmatch("reader-library-[0-9]+", n)]
                assert len(files) == 2
                for name in files:
                    adb("shell", "-T", "run-as", PACKAGE, "tee", "-a", "cache/" + name, data=b"!")

            lab.recovery("Android", lambda ok: search_phone(dav, rule, ok), damage)
            probe = lab.probe_rule()
            source(dav, "import", rules=[probe])
            lab.verify_probe("Android", lambda ok: search_phone(dav, probe, ok))
        if not args.chain:
            book = Edition(rule["bookSourceUrl"], sources(dav)[rule["bookSourceUrl"]]["kindleSourceFile"], JSON)
            info, toc = discover(dav, book)
            phone(dav, "online", action="add", info=info, chapters=toc)
            lab.visits.clear()
            lab.case = "lost-line"
            phone(dav, "online", action="read", id=book.mobile, chapter=0, expect=False)
            assert lab.visits == ["/json/chapter-1", "/stage-1", "/line-1"], lab.visits
            lab.case = "success"
            lab.visits.clear()
            book.read_phone(dav, 0)
            assert lab.visits == ["/json/chapter-1", "/stage-1", "/line-1"], lab.visits
            print("PASS Android discarded partial chapter and retried both dependent requests")
            lab.case = "chapter"
            lab.visits.clear()
            phone(dav, "online", action="download", command="enqueue", id=book.mobile, first=0, last=1)
            for _ in range(30):
                tasks = phone(dav, "online", action="download", command="list")["result"]["tasks"]
                if tasks and tasks[0]["state"] == "done" and tasks[0]["done"] == 2:
                    break
                time.sleep(.4)
            else:
                raise AssertionError("failed to download")
            lab.check_chapter("Android")
            restart()
            lab.visits.clear()
            for i in range(2):
                book.read_phone(dav, i)
            assert not lab.visits, lab.visits
            print("PASS Android authenticated search, detail, TOC, online reading and both downloaded chapters offline")
            for case in ("cancel", "mismatch", "denied", "wrong-path", "undeclared", "unconfirmed"):
                restart()
                mobile_grant(dav, lab, case)
                lab.case = "success"
                assert search_phone(dav, rule, True) == [BOOK]
                assert not lab.leaks
                print("PASS Android", case, "prior session retained")
            for index, case in enumerate(REFUSALS):
                if index:
                    restart()
                    mobile_grant(dav, lab, "success")
                lab.refusal("Android", lambda ok: search_phone(dav, rule, ok), case)
            restart()
            tap("发现")
            tap("书源管理")
            control("登录 Harbor")
            print("PASS Android both HTTP and JSON refusals return to the login entry after restart")
        lab.restricted = False
        for case in ("bad-pin", "unsigned"):
            invalid = lab.rule(case)
            lab.visits.clear()
            source(dav, "import", rules=[invalid])
            assert not lab.visits
            search_phone(dav, invalid, False)
            assert not lab.leaks and not set(lab.visits).intersection(FLOW)
            if case == "unsigned":
                assert "/tools.js" not in lab.visits
            print("PASS Android rejects", case, "without script side effects")
        assert not any(any(v.encode() in data for v in [SESSION, IDP, STATE]) for data in dav.files.values())
        adb("shell", "am", "force-stop", PACKAGE)


def host_flow(cmd, name, case):
    if case == "form":
        return exercise(cmd, name, "success", lambda: None)
    with interactive(cmd, name) as (child, ui, stream):
        for who in ("identity", "consent"):
            header = stream.read(4)
            assert len(header) == 4, ("missing confirmation", who, finish(child))
            size, = struct.unpack(">I", header)
            assert 0xc0000000 < size < 0xc0005000
            prompt = json.loads(stream.read(size - 0xc0000000))
            assert prompt["host"].startswith(who + ".example.invalid:")
            assert [item["type"] for item in prompt["items"]] == ["submit"]
            assert STATE not in str(prompt)
            if case == "cancel":
                return
            reply = json.dumps({"index": 0, "values": [""]}).encode()
            ui.sendall(struct.pack(">I", len(reply)) + reply)
        result = finish(child)["result"]
        assert result["outcome"] == ("success" if case == "success" else "webAuthFailed"), result
        assert result["status"] == "signedIn", result


def native(lab, args, label, raw, login, damage):
    def require(op, **kwargs):
        result = raw(op, **kwargs)
        assert result["ok"], (label, op, result.get("errorCode"), result.get("error"), lab.visits)
        return result["result"]

    def search(ok):
        result = raw("search", source=name, key=KEYWORD, page=1)
        if lab.case == "bytes":
            assert result.get("errorCode") == "SOURCE_PAGE_TOO_LARGE", (label, result.get("errorCode"), lab.visits)
        assert result["ok"] == ok, (label, result.get("errorCode"), result.get("error"), lab.visits,
                                  [x.get("name", "")[:38] for x in result.get("result", [])] if result["ok"] else [])
        if ok:
            return [item["name"] for item in result["result"]]

    lab.visits.clear()
    lab.leaks.clear()
    lab.restricted = not args.chain
    lab.case = "success"
    rule = lab.form_rule() if args.form else lab.rule()
    if args.layout:
        rule["loginUrl"] = "/sign-in"
    (name,) = require("import", sources=[rule])["files"]
    status = require("source_login", source=name, action="status")
    if args.form:
        assert status["status"] == "signedOut"
        login(name, "form")
        assert require("source_login", source=name, action="status")["status"] == "signedIn"
        return lab.verify_form(label, search)
    if args.layout:
        login(name, "success")
        assert lab.visits == LOGINS and not lab.leaks
        assert require("source_login", source=name, action="status")["status"] == "signedIn"
        print("PASS", label, "authorization layout and confirmation")
        return
    assert status.get("webAuth") and status["status"] == "signedOut", status
    assert not lab.visits
    if not args.chain:
        login(name, "success")
        assert lab.visits == LOGINS, lab.visits
        assert not lab.leaks, lab.leaks
        assert require("source_login", source=name, action="status")["status"] == "signedIn"
        print("PASS", label, "two providers, source-only callback and positive status")
    lab.chain(label, search)
    if not args.chain:
        lab.renewal(label, search)
    if args.chain:
        lab.recovery(label, search, damage)
        (name,) = require("import", sources=[lab.probe_rule()])["files"]
        lab.verify_probe(label, search)
    if not args.chain:
        book = Edition(rule["bookSourceUrl"], name, JSON)
        lab.case = "chapter"
        lab.visits.clear()
        kindle_read(require, book)
        lab.check_chapter(label)
        assert "/line-1" in lab.visits and "/line-2" in lab.visits
        print("PASS", label, "independent search, detail, TOC and chained reading")
        lab.visits.clear()
        lab.case = "lost-line"
        assert not raw("content", **chapter_request(book, 0), refresh=True)["ok"]
        assert lab.visits == ["/json/chapter-1", "/stage-1", "/line-1"], lab.visits
        lab.visits.clear()
        kindle_read(require, book, offline=True)
        assert not lab.visits, lab.visits
        print("PASS", label, "failed dependent request preserved both complete offline chapters")
        for case in ("cancel", "mismatch", "denied", "wrong-path", "undeclared", "unconfirmed"):
            lab.case = case
            lab.visits.clear()
            login(name, case)
            assert lab.visits == (LOGINS if case == "unconfirmed" else LOGINS[:2 if case == "cancel" else 5]), (case, lab.visits)
            assert not lab.leaks
            assert require("source_login", source=name, action="status")["status"] == "signedIn"
            assert search(True) == [BOOK]
            print("PASS", label, case, "prior session retained")
        for index, case in enumerate(REFUSALS):
            if index:
                lab.visits.clear()
                login(name, "success")
                assert lab.visits == LOGINS, lab.visits
            lab.refusal(label, search, case)
            assert require("source_login", source=name, action="status")["status"] == "expired"
        require("source_login", source=name, action="logout")
        search(False)
        assert require("source_login", source=name, action="status")["status"] == "signedOut"
        print("PASS", label, "logout revoked local access")
    lab.restricted = False
    for case in ("bad-pin", "unsigned"):
        lab.visits.clear()
        (name,) = require("import", sources=[lab.rule(case)])["files"]
        assert not lab.visits
        search(False)
        assert not lab.leaks and not set(lab.visits).intersection(FLOW)
        if case == "unsigned":
            assert "/tools.js" not in lab.visits
        print("PASS", label, "rejects", case)


def on_host(lab, args):
    with tempfile.TemporaryDirectory() as home:
        def damage():
            files = list((Path(home) / "cache").glob("jslib-*.json"))
            assert len(files) == 2
            for item in files:
                with item.open("ab") as cache:
                    cache.write(b"!")

        os.environ.update(KL_SOURCE_AUTH=home + "/private", KL_SOURCE_SESSION=home + "/session",
                          KL_SOURCE_CACHE=home + "/cache", KL_SOURCE_MEMORY=home + "/memory")
        cmd = [str(FIXTURE / "host/kindle-worker"), home + "/state"]
        native(lab, args, "host", lambda op, **kw: request(cmd, op, **kw),
               lambda name, case: host_flow(cmd, name, case), damage)


def on_reader(lab, args, label, screen, port):
    worker = FIXTURE / ".build/device/kindle-legado/bin/kindlepw2/kindle-worker"
    assert worker.is_file() and len(lab.ports) == 1
    with guest(port, args.key, [(lab.ports[0], lab.ports[0])]) as (_, run):
        root = run("umask 077; mktemp -d /dev/shm/kl-auth-lab-XXXXXX").decode().strip()
        assert re.fullmatch("/dev/shm/kl-auth-lab-[A-Za-z0-9]+", root)
        cmd = (f"cd {root}; export KL_SOURCE_AUTH={root}/private KL_SOURCE_SESSION={root}/session "
               f"KL_SOURCE_CACHE={root}/cache KL_SOURCE_MEMORY={root}/memory; ")
        try:
            for dest, path in (("worker", worker), ("ui", args.ui), ("font.ttf", args.font)):
                run(f"cd {root}; cat >{dest}; chmod 500 {dest}", path.read_bytes())

            def raw(op, **kwargs):
                payload = json.dumps(dict(op=op, **kwargs)).encode()
                return json.loads(run(cmd + f"{root}/worker {root}/state", payload, timeout=60))

            def login(name, case):
                if case == "form":
                    out = run(cmd + f"KL_TEST_LOGIN_STEPS=1 KL_TEST_CAPTURE= {root}/ui "
                              f"{root}/font.ttf {root}/worker {root}/state {screen} {shlex.quote(name)} unused",
                              timeout=120)
                    assert b"interactive multi-step login" in out
                    return
                screens = ["web-entry.pgm", "web-sign-in.pgm", "web-consent.pgm"]
                capture = ",".join(screens) if case == "success" else ""
                out = run(cmd + f"KL_TEST_WEB_AUTH={case} KL_TEST_CAPTURE={capture} {root}/ui "
                          f"{root}/font.ttf {root}/worker {root}/state {screen} {shlex.quote(name)} unused",
                          timeout=120)
                assert (b"authorization cancelled" if case == "cancel" else b"verified authorization outcome") in out
                if args.evidence and capture:
                    args.evidence.mkdir(exist_ok=True, parents=True)
                    for image in screens:
                        data = run(f"cat {root}/{image}")
                        assert data.startswith(b"P5")
                        (args.evidence / (label.lower() + "-" + image)).write_bytes(data)

            def damage():
                run(f'cd {root}/cache || exit 1; set -- jslib-*.json; test "$#" = 2 || exit 2; '
                    'for file do test -f "$file" && printf "!" >>"$file" || exit 3; done')

            native(lab, args, label, raw, login, damage)
        finally:
            run(f"rm -rf {root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--android", action="store_true")
    mode.add_argument("--host", action="store_true")
    mode.add_argument("--ports", nargs=3, type=int)
    mode_subset = parser.add_mutually_exclusive_group()
    mode_subset.add_argument("--chain", action="store_true")
    mode_subset.add_argument("--form", action="store_true")
    mode_subset.add_argument("--layout", action="store_true", help="alternate viewport sizes on the three guests")
    mode_subset.add_argument("--sync", action="store_true", help="local Android grant, then DAV to three guests")
    parser.add_argument("--worker", type=Path, default=Path(".build/device/kindle-legado/bin/kindlepw2/kindle-worker"))
    parser.add_argument("--key", type=Path, default=Path("../eink-emulator/build/ssh/id_ed25519"))
    parser.add_argument("--ui", type=Path, default=Path(".build/native/kindlepw2/login-ui"))
    parser.add_argument("--font", type=Path, default=Path(".build/device/fonts/AlibabaPuHuiTi-3-55-Regular.ttf"))
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if (args.layout or args.sync) and not args.ports:
        parser.error("--layout and --sync require --ports")
    if args.ports and len(set(args.ports)) != len(SCREENS):
        parser.error("three separate temporary guests are required")
    if not __debug__:
        raise RuntimeError("Assertions are required")
    if args.android or args.sync:
        android(args)
    else:
        with ExitStack() as scope:
            local = Lab(scope, True)
            if args.host:
                on_host(local, args)
            else:
                sizes = (("compact", "600 800 167"), ("landscape", "1448 1072 300"),
                         ("large", "1986 2648 300")) if args.layout else SCREENS
                for (label, screen), port in zip(sizes, args.ports, strict=True):
                    on_reader(local, args, label, screen, port)
