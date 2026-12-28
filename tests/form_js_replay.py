#!/usr/bin/env python3
"""Offline checks for the single-use Kindle JavaScript form helper."""
import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess
from urllib.parse import urlsplit

from browser_fixture_sites import (
    LAZY_BODY, LAZY_INTEGRITY, LAZY_URL,
    CONTINUE_BOOKMARK, _PADDED_LENGTHS, _STORAGE_QUOTA, _STORAGE_READ, _STORAGE_START,
    _bootstrap_script, _browser_login, _canvas_assets, _widget_bundle,
)
from site_cookie_replay import ENGINE_LOGIN


DEFAULT = Path(__file__).resolve().parents[1] / ".build/classic-js/target/release/kindle-form-js"
SCRIPT, = re.findall(r"<script>(.*?)</script>", ENGINE_LOGIN, re.S)
MARKER = "private-fixture-do-not-print"


def frame(data):
    return struct.pack(">I", len(data)) + data


def packet(*scripts, mounts=(), defer=(), cookies=None, location=None, data=(), panel=False, parent=None,
           config=False, viewport=None, runtime=None, descriptors=None):
    init = "globalThis.__loginPanel=true;" if panel else ""
    if descriptors is not None:
        assert not panel and len(descriptors) == len(scripts)
        init += "globalThis.__loginScripts=" + json.dumps(descriptors) + ";"
    if config:
        init += "globalThis.__panelConfig=true;"
    if parent is not None:
        init += "globalThis.__parentOrigin=" + json.dumps(parent) + ";"
    init += "globalThis.__mounts=" + json.dumps(mounts, separators=(",", ":")) + ";"
    if cookies is not None:
        init += "globalThis.__loginCookies=" + json.dumps(cookies, separators=(",", ":")) + ";"
    if location is not None:
        init += "globalThis.__loginLocation=" + json.dumps(location, separators=(",", ":")) + ";"
    if not panel:
        init += "globalThis.__loginViewport=" + json.dumps([600,720,viewport]) + ";"
    if runtime is not None:
        init += "globalThis.__loginRuntime=" + json.dumps(runtime) + ";"
    if data:
        init += "globalThis.__loginData=" + json.dumps(data, separators=(",", ":")) + ";"
    segments = []
    for i, source in enumerate((init, *scripts), start=-1):
        data = source.encode()
        flag = 1 << 31 if i in defer else 0
        segments.append(struct.pack(">I", len(data) | flag) + data)
    return frame(b"".join(segments))


def replay_canvas(binary):
    origin = "https://login.example.invalid:4433"
    host = "guard.example.invalid"
    location = dict(origin="https://" + host, hostname=host, host=host, protocol="https:",
                    port="", pathname="/panel")
    init = dict(type="init", min=0, max=100, step=5, value=50)

    def interact(case, gestures=(), success=False, sizes=None):
        _, script = _canvas_assets(case, origin)
        start = packet(script.decode(), panel=True, parent=origin, location=location, config=case == CONTINUE_BOOKMARK,
                       data=[["config", json.dumps({"origin": origin})]], mounts=["preview"], defer=[0])
        if case == CONTINUE_BOOKMARK:
            start += frame(b'{"paper":"/panel/image.png","ribbons":"/panel/bookmark.png"}')
        if sizes is not None:
            start += frame(json.dumps(sizes).encode())
        events = [init, *(dict(type=kind, value=value) for kind, value in gestures)]
        payload = start + b"".join(frame(json.dumps(e).encode()) for e in events) + frame(b"KLEND")
        result = subprocess.run([binary], input=payload, timeout=10, capture_output=True)
        assert result.returncode == (0 if success else 1), (case, result.returncode)
        assert not result.stderr and MARKER.encode() not in result.stdout
        reply = result.stdout
        if case == CONTINUE_BOOKMARK:
            config_request = frame(b'KLJ1/panel/config')
            assert reply.startswith(config_request)
            reply = reply[len(config_request):]
        if sizes is not None:
            request = frame(b'KLI1["/panel/image.png","/panel/bookmark.png"]')
            assert reply.startswith(request), case
            reply = reply[len(request):]
            if sizes != [[220,72],[88,112]]:
                assert not reply
                return
        if case.endswith(("-origin", "-message", "-size")):
            assert not reply, case
            return
        ready = frame(b"KLR1" + origin.encode())
        assert reply.startswith(ready), case
        reply = reply[len(ready):]
        drawings = []
        for _ in range(len(events) if success else len(events) - 1):
            size, = struct.unpack(">I", reply[:4])
            assert 4 < size <= 8192 and reply[4:8] == b"KLD1"
            data = json.loads(reply[8:4+size])
            reply = reply[4+size:]
            assert set(data) == {"width", "height", "ops"}
            assert (data["width"], data["height"]) == (220, 72)
            assert 0 < len(data["ops"]) <= 128
            if sizes is not None:
                event = events[len(drawings)]
                active = event["type"] in ("pointerdown", "pointermove")
                left = 4 + (19 * event["value"] + 5) // 10
                assert data["ops"] == [[0,0,0,220,72,0,0,220,72],
                                       [1,44 if active else 0,0,44,112,left,0,22,56]]
            else:
                for x, y, w, h, gray in data["ops"]:
                    assert 0 <= x < x+w <= 220 and 0 <= y < y+h <= 72 and 0 <= gray <= 255
            drawings.append(data["ops"])
        assert reply == (frame(b"KLEND") if success else b""), case
        return drawings

    gestures = [("pointerdown", 25), ("pointercancel", 50), ("pointerdown", 50),
                ("pointermove", 75), ("pointerup", 75), ("input", 70)]
    frames = interact("classic-canvas", gestures, True)
    sizes = [[220,72],[88,112]]
    interact("classic-canvas-images", gestures, True, sizes)
    interact(CONTINUE_BOOKMARK, gestures, True, sizes)
    interact("classic-canvas-images-origin")
    interact("classic-canvas-images-bounds", sizes=sizes)
    for bad in ([], [[220,72]], [[513,72],[88,112]], [[220,72],[0,112]]):
        interact("classic-canvas-images", sizes=bad)
    assert frames[0] == frames[2] and frames[0] != frames[1]
    assert frames[3] != frames[4] and frames[4] != frames[5] and frames[5] != frames[6]
    # Exercise one long-lived VM. Each input redraw must clear the prior
    # command list, even after many repeated updates to the same bookmark.
    repeated = interact("classic-canvas", [("input", 50)] * 63, True)
    assert len(repeated) == 64 and all(ops == frames[0] for ops in repeated)
    for suffix in ("origin", "message", "size", "budget"):
        interact("classic-canvas-" + suffix)
    for gesture in (("pointermove", 50), ("input", 19), ("input", 105)):
        interact("classic-canvas", [gesture])


def replay_navigation(run, location, inline, html):
    """Pass the helper's two-frame response to a fresh VM, without a network."""
    def document(code, seed=b"[[],[]]", path="/reader/login"):
        page = dict(location, pathname=path, href=location["origin"] + path)
        return b"KLW1" + frame(seed) + packet(code, descriptors=[inline], location=page)

    start = r"""
        if (typeof __loginStorage !== "undefined" || __formStorage() !== "" ||
            localStorage.length || sessionStorage.length) throw Error();
        localStorage.setItem("__proto__", "shelf");
        localStorage.title = "📖\n\u0000";
        sessionStorage.title = "session";
        sessionStorage.setItem("remove", "unused");
        delete sessionStorage.remove;
        try { localStorage.title = "\ud800"; } catch (_) {}
        Array.prototype.toJSON = Object.prototype.toJSON = String.prototype.toJSON =
            JSON.stringify = () => { throw Error("unexpected page hook"); };
        location.assign("/reader/continue");
    """
    first = run("navigate with both storage areas", document(start), True,
                messages=[b"KLN1/reader/continue"])
    assert json.loads(first) == [[["__proto__", "shelf"], ["title", "📖\n\0"]], [["title", "session"]]]
    middle = r"""
        if (location.pathname !== "/reader/continue" || localStorage.title !== "📖\n\u0000" ||
            window.localStorage.getItem("__proto__") !== "shelf" ||
            window.sessionStorage.title !== "session" || "remove" in sessionStorage) throw Error();
        sessionStorage.clear();
        sessionStorage.stage = 2;
        location.replace(location.origin + "/reader/finish");
    """
    second = run("same origin absolute URL", document(middle, first.encode(), "/reader/continue"),
                 True, messages=[b"KLN1/reader/finish"])
    assert json.loads(second) == [json.loads(first)[0], [["stage", "2"]]]
    finish = """
        if (location.pathname !== "/reader/finish" || sessionStorage.stage !== "2" ||
            localStorage.length !== 2 || "title" in sessionStorage) throw Error();
        localStorage.hidden = "MARKER";
    """.replace("MARKER", MARKER)
    assert run("native form exports no storage", document(finish + SCRIPT, second.encode(),
                                                         "/reader/finish"), True) == html
    def window(code, seed=b"[[],[]]"):
        return b"KLW2" + document(code, seed)[4:]

    script = """
        if (sessionStorage.stage !== '2' || localStorage.length !== 2) throw Error();
        localStorage.removeItem('title');
        sessionStorage.secret = "MARKER";
        localStorage.setItem('display', '繁體字');
    """.replace("MARKER", MARKER)
    saved = run("final form returns private local area only", window(script + SCRIPT, second.encode()),
                True, messages=[html.encode()])
    assert json.loads(saved) == [[["__proto__", "shelf"], ["display", "繁體字"]], []]
    reopen = """
        if (localStorage.display !== "繁體字" || sessionStorage.length) throw Error();
        localStorage.clear();
    """
    assert run("reopen then clear", window(reopen + SCRIPT, saved.encode()), True,
               messages=[html.encode()]) == "[[],[]]"
    assert json.loads(run("new protocol navigation", window(start), True,
                          messages=[b"KLN1/reader/continue"])) == json.loads(first)
    run("no state from invalid form", window("localStorage.test = 2"))
    run("panel cannot request a saved window", b"KLW2" + frame(saved.encode()) +
        packet("1", location=location, panel=True))
    # A late widget can schedule a navigation after it sees a real child
    # insertion, but cannot read any entered data or keep the VM alive.
    observed = """
        const region = document.createElement('div');
        const watch = new MutationObserver((records, self) => {
            if (records.length !== 2 || records[1].target !== region ||
                records[0].addedNodes[0] !== region) throw Error();
            self.disconnect();
            sessionStorage.stage = "observed";
            document.location = "/next";
        });
        watch.observe(document.body, {childList:true, subtree:true});
        document.body.appendChild(region);
        region.appendChild(document.createElement("span"));
    """
    assert json.loads(run("observer navigation", document(observed), True,
                          messages=[b"KLN1/next"])) == [[], [["stage", "observed"]]]
    run("observer callback error", document(observed.replace(
        'self.disconnect();', 'throw Error();')))
    for change in ("window.location = '/next'", "location.href = '/next'", "location = '/next'"):
        assert run(change, document(change), True, messages=[b"KLN1/next"]) == "[[],[]]"
        run("no navigation without seed", packet(change, descriptors=[inline], location=location))
    # Escaped strings can exceed the ordinary HTML response budget.
    large = run("snapshot above 32 KiB", document(r"""
        localStorage.text = "\u0001".repeat(5500);
        location.assign("/next");
    """), True, messages=[b"KLN1/next"], limit=200*1024)
    assert len(large) > 32768 and json.loads(large) == [[["text", "\x01"*5500]], []]
    read = r'if (localStorage.text !== "\u0001".repeat(5500)) throw Error();'
    assert run("restore escaped snapshot", document(read + SCRIPT, large.encode(), "/next"), True) == html
    # Exercise both caps with non-Latin data and the production seed frame.
    wide = json.dumps([[["k", "读"*16383]], [["s", "书"*16383]]]).encode()
    check = 'if (localStorage.k.length !== 16383 || sessionStorage.s.length !== 16383) throw Error();'
    assert run("restore two full CJK areas", document(check + SCRIPT, wide), True) == html
    for name, seed, code in (("escaped", large.encode(), read), ("two full CJK", wide, check)):
        final = run(name + " final window", window(code + SCRIPT, seed), True,
                    messages=[html.encode()], limit=200*1024)
        assert json.loads(final) == [json.loads(seed)[0], []]
    for path in ("//other.invalid/next", "https://other.invalid/next",
                 location["origin"] + ":8443/next", "http://books.example.invalid/next",
                 "/next?a=b", "/next#part", "/reader/login", "relative"):
        run("invalid navigation " + path, document("location.assign(" + json.dumps(path) + ")"))
    run("two destinations", document("location.assign('/next'); location.replace('/last')"))
    run("form and navigation", document(SCRIPT + "\nlocation.href = '/next'"))
    run("seed without metadata", b"KLW1" + frame(b"[[],[]]") + packet(SCRIPT, location=location))
    run("seed in panel", b"KLW1" + frame(b"[[],[]]") + packet("1", location=location, panel=True))
    for seed in (b"not JSON", b"null", b"[[],{}]", b'[[["key",1]],[]]',
                 b'[[["key","a"],["key","b"]],[]]', b'[[["key","' + b"x"*16384 + b'"]],[]]'):
        run("reject malformed storage", document(SCRIPT, seed))
        run("reject malformed window storage", window(SCRIPT, seed))


def replay(binary, *, aot=False):
    replay_canvas(binary)
    def run(case, payload, success=False, paths=(), messages=(), limit=32768):
        result = subprocess.run([binary], input=payload, capture_output=True, timeout=8)
        assert result.returncode == (0 if success else 1), (case, result.returncode)
        assert not result.stderr and MARKER.encode() not in result.stdout, case
        requests = b"".join(frame(b"KLF1" + path.encode()) for path in paths)
        requests += b"".join(frame(data) for data in messages)
        assert result.stdout.startswith(requests), case
        reply = result.stdout[len(requests):]
        if not success:
            assert not reply, case
            return
        body = reply[4:]
        assert 0 < len(body) <= limit and reply == frame(body), case
        return body.decode("utf-8")

    html = run("dynamic login", packet(SCRIPT), True)
    assert html.startswith('<form action="/signin" method="post" autocomplete="off">')
    assert '<input name="csrf" type="hidden" value="csrf-only-in-worker">' in html
    assert '<input name="email" type="email" placeholder="邮箱"' in html
    assert '<input name="password" type="password" placeholder="密码"' in html
    assert html.count("<input ") == 3 and html.endswith('<button type="submit">登录</button></form>')

    # Use the complete synthetic page. Resolve each URL from the in-memory
    # fixture map only; the helper never contacts any of these origins.
    page, assets = _browser_login()
    scripts, deferred = [], []
    for attrs, text in re.findall(r'<script([^>]*)>([^<]*)</script>', page):
        source = re.search(r' src="([^"]+)"', attrs)
        if source:
            url = urlsplit(source[1])
            text = assets[url.hostname, url.path].decode()
        (deferred if ' defer' in attrs else scripts).append(text)
    assert len(scripts) == 6 and len(deferred) == 2
    assert run("seven shared scripts", packet(*scripts, *deferred, defer=[len(scripts)]), True) == html
    run("missing shared stage", packet(*scripts[:-1], *deferred, defer=[len(scripts)-1]))
    _, dynamic = _browser_login(dynamic=True)
    parts = [body.decode() for body in dynamic.values()]
    requests = packet(scripts[0], *parts, defer=[len(scripts)])
    config = frame(b'{"fields":"/api/fields"}') + frame(b'{"ready":true}')
    assert run("deferred JSON login", requests + config, True, ["/api/config", "/api/fields"]) == html

    # Combine the static tag checks and the measured *sizes*, without
    # embedding or running any third-party code. One shared budget covers
    # script evaluation, promises, two JSON replies and form serialization.
    inline = ["", False, False, ""]
    descriptors = [inline]
    bundle = [scripts[0]]
    sizes = _PADDED_LENGTHS["classic-dynamic-large"]
    for i, ((host, path), body) in enumerate(dynamic.items()):
        code = _bootstrap_script((host, path), body)
        padding = sizes[i] - len(code) - 4
        assert padding >= 0
        bundle.append(code.decode() + "/*" + " " * padding + "*/")
        descriptors.append(["https://" + host + path, i >= 5, i == 4, "local-reader" if i == 2 else ""])
    large = packet(*bundle, defer=[6], descriptors=descriptors, runtime=[1704067200000, [1] * 64])
    assert run("large startup", large + config, True, ["/api/config", "/api/fields"]) == html

    # Dense code has a very different cost profile from comments.
    dense = packet(_widget_bundle(2048).decode(), SCRIPT, descriptors=[descriptors[1], inline])
    assert run("dense widget module", dense, True) == html
    # Wasmi rejects this dense script at its per-script parser ceiling.
    # AOT can now execute it, but a late syntax error must still discard
    # the entire form, even in an uncalled nested function.
    heavy = _widget_bundle(5000).decode()
    result = run("dense compilation", packet(SCRIPT, heavy,
                 descriptors=[inline, descriptors[1]]), aot)
    if aot:
        assert result == html
    run("invalid dense compilation", packet(SCRIPT, heavy + ";function cold(){ let x = ; }",
                                           descriptors=[inline, descriptors[1]]))

    # A lazy classic script can request JSON and enqueue a second script.
    # The last script is the only one containing the native form.
    first = packet("""
        const app = document.createElement('script');
        app.src = '/a.js';
        app.onload = () => {
            if (document.currentScript !== null || !window.stageOne) throw Error();
            fetch('/config').then(r => r.json()).then(meta => {
                const next = document.createElement('script');
                next.src = meta.path;
                document.head.appendChild(next);
            });
        };
        document.head.appendChild(app);
    """)
    a = frame(b"if(document.currentScript !== app) throw Error(); window.stageOne=true;")
    order = [b'KLS1["/a.js","",false]', b'KLF1/config', b'KLS1["/b.js","",false]']
    chain = first + a + frame(b'{"path":"/b.js"}')
    assert run("late classic scripts", chain + frame(SCRIPT.encode()), True, messages=order) == html
    all_static = packet(*(["1;"] * 15), """const app=document.createElement('script');
        app.src='/a.js';document.head.appendChild(app);""", descriptors=[inline] * 16)
    late = frame(b"const b=document.createElement('script');b.src='/b.js';document.head.appendChild(b)")
    assert run("16 static + 2 late", all_static + late + frame(SCRIPT.encode()), True,
               messages=[order[0], order[2]]) == html
    # The two late scripts have a single parser allowance between them and
    # the initial document. Neither creates new execution credit.
    chunk = b"(()=>{" + _widget_bundle(1910) + b"})();"
    dense_late = frame(chunk + late[4:])
    assert run("dense lazy chunks", all_static + dense_late + frame(chunk + SCRIPT.encode()),
               True, messages=[order[0], order[2]]) == html
    run("late infinite loop", all_static + dense_late + frame(chunk + b'for(;;){}'),
        messages=[order[0], order[2]])
    for broken in (b"", b"throw Error()", b"// bad\\0", b"// invalid\\xff", b" " * 65537):
        run("invalid script response", first + frame(broken), messages=order[:1])
    run("no dynamic script from panel", packet(
        "document.head.appendChild(document.createElement('script'))", panel=True))

    view = ["/main/writer/login", [["ui", "pw", "/"]]]
    snapshot = frame(json.dumps(view).encode())
    _, interactive = _browser_login(interactive=True)
    parts = [body.decode() for body in interactive.values()]
    payload = packet(scripts[0], *parts, defer=[len(scripts)], cookies=view)
    replies = frame(b'{"fields":"/api/fields"}') + snapshot + frame(b'{"ready":true}') + snapshot
    messages = [b"KLCWpref=touch; Path=/api; Secure; SameSite=Lax",
                b"KLF1/api/config", b"KLCR", b"KLF1/api/fields", b"KLCR"]
    assert run("cookie-scoped custom form", payload + replies, True, messages=messages) == html
    _, events = _browser_login(interactive=True, events=True)
    logical = """
        (() => {
            window.addEventListener("error", () => {}, true);
            const meta = document.querySelector("meta[name='viewport']");
            if (meta.content !== "width=device-width" || innerHeight !== 720) throw Error();
            meta.setAttribute("content", "initial-scale=" + document.documentElement.clientWidth / 1200);
            if (meta.content !== "initial-scale=0.5") throw Error();
        })();
    """
    runtime = [1704067200000, [0, 2**53-1]]
    event_page = packet(logical, scripts[0], *(s.decode() for s in events.values()),
                        defer=[len(scripts)+1], cookies=view, viewport="width=device-width",
                        runtime=runtime, mounts=['app'])
    expiry = b"; Expires=Mon, 01 Jan 2024 01:00:00 GMT"
    assert run("dynamic component and XHR events", event_page + replies, True,
               messages=[messages[0]+expiry, *messages[1:]]) == html
    api = """
        if (window.Date !== Date || new Date().getTime() !== 1704067200000 ||
            Date.parse(new Date().toUTCString()) !== performance.timeOrigin ||
            typeof __loginRuntime !== "undefined" || Math.random() !== 0 ||
            !(window.Math.random() < 1)) throw Error();
        const id = requestAnimationFrame(() => {throw Error()});
        cancelAnimationFrame(id);
        setTimeout(() => {
            if (performance.now() !== 25 || Date.now() !== 1704067200025) throw Error();
        },25);
    """
    assert run("bounded clock and random", packet(api, SCRIPT, runtime=runtime), True) == html
    run("exhausted samples", packet(api, "Math.random()", SCRIPT, runtime=runtime))
    run("repeating frames", packet("requestAnimationFrame(function cb(){requestAnimationFrame(cb)})",
                                   SCRIPT, runtime=runtime))
    passive = "document.body.innerHTML='<img src=\"/picture.png\">';"
    assert run("passive panel", packet(passive, panel=True), True) == '<img src="/picture.png">'
    run("no clock in a panel", packet(passive, "Date.now()", panel=True, runtime=runtime))
    run("no random in a panel", packet(passive, "Math.random()", panel=True, runtime=runtime))
    run("cannot replace runtime", packet(SCRIPT, "globalThis.__loginRuntime=[0,[1]]; Math.random()"))
    run("cannot import bytecode", packet(SCRIPT, "install_dom(10)"))
    retired = "view=; expires=Mon, 20 Sep 2010 00:00:00 UTC; path=/;"
    assert run("legacy UTC expiry", packet(
        f"document.cookie='{retired}'; if (document.cookie.includes('view=')) throw Error();",
        SCRIPT, cookies=view, runtime=runtime), True,
        messages=[b"KLCWview=; expires=Mon, 20 Sep 2010 00:00:00 GMT; path=/"]) == html
    for bad_date in ["Wed, 20 Sep 2010 00:00:00 UTC", "Mon, 20 Sep 2010 00:00:00 PST"]:
        run("invalid legacy expiry", packet(SCRIPT, f"document.cookie='a=b; Expires={bad_date};'",
                                           cookies=view, runtime=runtime))
    run("invalid expires", packet(SCRIPT, "document.cookie='a=b; Expires=invalid'", cookies=view,
                                  runtime=runtime))
    point = '<form method="post"><input type="image" src="/verify.png" name="point"></form>'
    assert run("manual point input", packet("document.write(" + json.dumps(point) + ")"), True) == point
    for bad in [point.replace("/verify", "//other.invalid/verify"), point.replace("image", "text")]:
        run("unsafe image", packet("document.write(" + json.dumps(bad) + ")"))
    changed = frame(b'["/main/writer/login",[["ui","updated","/"]]]')
    cookie_script = """
        document.cookie='path=test';
        if (!document.cookie.includes('path=test')) throw Error();
        document.cookie='path=; Max-Age=0';
        document.cookie='hidden=yes; Path=/main/writ';
        if (document.cookie !== 'ui=pw') throw Error();
        fetch('/config').then(() => { if (document.cookie !== 'ui=updated') throw Error(); });"""
    payload = packet(SCRIPT, cookie_script, cookies=view)
    messages = [b"KLCWpath=test", b"KLCWpath=; Max-Age=0", b"KLCWhidden=yes; Path=/main/writ",
                b"KLF1/config", b"KLCR"]
    assert run("cookie update", payload + frame(b"{}") + changed, True, messages=messages) == html
    run("wrong view after JSON", payload + frame(b"{}") + frame(b'["/other",[]]'), messages=messages)
    for invalid in ["x=1; HttpOnly", "x=2; Domain=other.invalid", "__Host-x=3",
                    "x=1; SameSite=Other", "x=1; Path=x", "x=y\\z", "x=y\r\n", "x=" + "a"*4095]:
        run("invalid cookie", packet(SCRIPT, "document.cookie=" + json.dumps(invalid), cookies=view))
    run("write budget", packet(SCRIPT, "for (let i=0; i<9; i++) document.cookie='x='+i", cookies=view))
    for script in ["e.preventDefault();fetch('//other.invalid/',{method:'POST',body:new URLSearchParams(new FormData(form))})",
                   "e.preventDefault();document.cookie='late=1'",
                   "e.preventDefault();fetch('/signin',{method:'POST',body:form.value})"]:
        run("unsafe submit plan", packet(SCRIPT, "form.onsubmit=e=>{" + script + "}", cookies=view))

    simple = '<form method="post"><input name="account"><button>确认</button></form>'
    data = [["page-data", json.dumps({"route":"/reader/login","label":"a\n'中文"})]]
    read = """
        const node = document.getElementById('page-data');
        if (typeof __loginData !== 'undefined' || node !== document.querySelector('#page-data') ||
            node.type !== 'application/json' || node.text !== node.textContent ||
            JSON.parse(node.textContent).route !== '/reader/login') throw Error();
    """
    assert run("inert page data", packet(read, SCRIPT, data=data), True) == html
    run("immutable page data", packet(read, "node.text='changed';", SCRIPT, data=data))
    setup = f"const markup = {json.dumps(simple)}; const secret = '{MARKER}';"
    render = """document.addEventListener('DOMContentLoaded', () =>
        Promise.resolve(markup).then(s => { document.getElementById('app').innerHTML = s; }));"""
    assert run("two scripts and promise", packet(setup, render, mounts=["app"]), True) == simple
    load = 'if(document.readyState !== "loading") throw Error();'
    ready = '"use strict";if(document.readyState !== "interactive") throw Error();'
    by_id = render.replace("document.getElementById('app')", "document.querySelector('#app')")
    assert run("deferred script", packet(load, setup, ready, by_id, mounts=["app"], defer=[2]), True) == simple
    assert run("all deferred", packet(ready, setup, by_id, mounts=["app"], defer=[0]), True) == simple
    run("deferred flag on initial mounts", packet(SCRIPT, defer=[-1]))
    run("duplicate deferred flags", packet(setup, SCRIPT, defer=[0, 1]))
    mount = SCRIPT.replace("document.body.appendChild(form);",
                           "Promise.resolve().then(() => document.body.appendChild(form));")
    assert run("promise returns DOM node", packet(mount), True) == html
    assert run("handled rejection", packet(setup, "Promise.reject(secret).catch(() => "
                                            "document.write(markup));"), True) == simple

    location = dict(origin="https://books.example.invalid", protocol="https:", host="books.example.invalid",
                    hostname="books.example.invalid", port="", pathname="/reader/login",
                    search="", hash="", href="https://books.example.invalid/reader/login")
    replay_navigation(run, location, inline, html)

    # Configuration is asynchronous. The script watchdog stays pending
    # across the host round trip and must be cleared by the load handler.
    _, chunks = _browser_login(chunked=True)
    lazy = packet(scripts[0], *(body.decode() for body in chunks.values()), defer=[6],
                  runtime=runtime, descriptors=descriptors, location=location)
    config = frame(json.dumps(dict(fields="/api/fields", module=LAZY_URL, integrity=LAZY_INTEGRITY)).encode())
    request = b'KLS1' + json.dumps([LAZY_URL, LAZY_INTEGRITY, True], separators=(",", ":")).encode()
    assert run("asynchronous chunk registration",
               lazy + config + frame(LAZY_BODY) + frame(b'{"ready":true}'), True,
               messages=[b'KLF1/api/config', request, b'KLF1/api/fields']) == html

    # A full parser plan still leaves exactly two slots. Neither finishing a
    # prior script nor an empty inline script refunds part of the ceiling.
    def full_plan(n):
        create = """
            for(let i=0; i<COUNT; i++){
                const tag=document.createElement('script');
                tag.src='/extra'+i+'.js';
                document.head.appendChild(tag);
            }
        """.replace('COUNT', str(n))
        return packet(*(['void 0'] * 14), create, SCRIPT, descriptors=[inline] * 16,
                      location=location, runtime=runtime)
    requests = [b'KLS1["/extra0.js","",false]', b'KLS1["/extra1.js","",false]']
    assert run('16 static + 2 dynamic', full_plan(2) + frame(b'void 0') * 2,
               True, messages=requests) == html
    run('16 static + 3 dynamic', full_plan(3))

    def bundled(*parts):
        return packet(*parts, SCRIPT, descriptors=[inline] * (len(parts) + 1), runtime=runtime,
                      location=location, cookies=view, data=[["modules", '{"app":true}']])

    register = """
        if (window._optionalSdk || self !== window || self.window !== self ||
            self.Uint8Array !== Uint8Array || window.Promise !== Promise ||
            self.navigator !== navigator || !navigator.userAgent.includes("Kindle-Legado")) throw Error();
        console.warn({toString() { throw Error(); }});
        const queue = window['chunk_@reader/demo'] = window['chunk_@reader/demo'] || [];
        queue.push([['home'], {42() { return 7; }}]);
    """
    start = """
        const records = self['chunk_@reader/demo'], modules = Object.create(null);
        function install([ids, table, start]) { Object.assign(modules, table); if (start) start(); }
        records.forEach(install);
        records.push = install;
        if (modules[42]() !== 7) throw Error();
        const config = document.querySelector('script[id="modules"]');
        if (config.nodeName !== 'SCRIPT' || !JSON.parse(config.innerHTML).app) throw Error();
    """
    assert run("classic bundle registration", bundled(register, start,
        "self['chunk_@reader/demo'].push([[2],{43(){return 1}},()=>{if(!modules[43]())throw Error()}])"
    ), True) == html
    assert run("ignore unsupported list cookie", bundled(
        "document.cookie='ui=one,two; Path=/; Secure'; if(document.cookie!=='ui=pw')throw Error();"
    ), True) == html
    assert run("hidden module namespace", bundled("""
        Object.defineProperty(window,"moduleNS",{value:{}});
        moduleNS.version = 4;
    """, """
        if (window.moduleNS !== moduleNS || moduleNS.version !== 4 ||
            Object.keys(window).includes("moduleNS")) throw Error();
    """), True) == html
    assert run("local SDK registry", bundled("""
        const handlers = [{name:"onReady", version:"0.1", apply:()=>7}];
        window.sdk = {events:{handlers}};
        const timer = setTimeout(() => {throw Error()}, 300000);
        clearTimeout(timer);
        function watch() {}
        window.addEventListener("unhandledrejection",watch,true);
        window.removeEventListener("unhandledrejection",watch,true);
    """, """
        if (window.sdk.events.handlers[0].apply() !== 7) throw Error();
    """), True) == html
    run("unhandled rejection still fails", bundled("""
        window.addEventListener("unhandledrejection", () => {}, true);
        Promise.reject(Error("rejected"));
    """))
    assert run("inert JSON listed as script", bundled("""
        const meta = document.querySelector('script#modules');
        if (!Array.from(document.scripts).includes(meta) ||
            !document.contains(meta) || document.currentScript.id !== "") throw Error();
        meta.setAttribute("data-seen","true");
        if (meta.getAttribute("data-seen") !== "true" || !JSON.parse(meta.innerHTML).app) throw Error();
    """), True) == html
    assert run("observed event queue", bundled("""
        if (navigator.connection || navigator.webkitConnection || navigator.mozConnection ||
            "connection" in navigator) throw Error();
        const events = [];
        window.registry = {module:{events}};
        const callbacks = [];
        events.observe = fn => callbacks.push(fn);
        events.push = x => { Array.prototype.push.call(events, x); callbacks.forEach(fn=>fn(x)); };
    """, """
        let hit = 0;
        window.registry.module.events.observe(x => hit += x);
        registry.module.events.push(7);
        if (hit !== 7 || registry.module.events[0] !== 7) throw Error();
    """), True) == html
    for invalid in [
        "Object.defineProperty(window,'hidden',{value:{}});hidden.bad=document.body",
        "Object.defineProperty(window,'__formHTML',{value:{}})",
        "Object.defineProperty(window,'location',{value:{}})",
        "Object.defineProperty(window,'mod',{get:()=>({})})",
        "Object.defineProperty(window,'top',{value:{}})",
        "Object.defineProperty(window,'ctor',{value:()=>1})",
        "for(let i=0;i<17;i++)Object.defineProperty(window,'ns'+i,{value:{}})",
        "document.querySelector('script#modules').setAttribute('src','/bad')",
        "document.querySelector('script#modules').setAttribute('onload','anything')",
        "document.querySelector('script#modules').setAttribute('data-seen','x'.repeat(129))",
        "window.bad={m:{p:[{name:'X',version:'1',apply(){},more(){}}]}}",
        "window.bad={m:{p:[{name:'X',version:'1',apply(){},then(){}}]}}",
        "window.bad={m:{p:[{name:'X',get version(){return '1'},apply(){}}]}}",
        "window.bad={m:{p:[{name:'X',version:'1',unrelated(){}}]}}",
        "window.bad={m:{p:Array(25).fill({name:'X',version:'1',apply(){}})}}",
        "window.bad=Object.assign([()=>0],{push(){},observe(){}})",
        "window.bad=Object.assign([,],{push(){},observe(){}})",
        "window.bad=Object.assign([],{push(){},observe(){},extra(){}})",
        "window.bad=Object.assign([],{observe(){}})",
        "window.bad=Object.assign([],{push(){},observe:1})",
        "queue.push([['s'],{a:document.body}])",
        "queue.push([['s'],{get a(){return ()=>0}}])",
        "queue.push([['s'],{then(){}}])",
        "queue.push([[1],{},'entry'])", "queue.length=33", "queue.length=2",
        "queue.push=[[1]]", "queue.push([[1],Object.fromEntries(Array.from({length:257},(_,i)=>[i,()=>0]))])",
        "window['@bad/name']=[]", "window.top", "window.self=1", "window.__formHTML",
        "navigator.sendBeacon", "window.navigator={}", "window.any=[()=>1]", "window.unrelated=()=>1", "window.JSON={}",
        "document.createElement('script');setTimeout(()=>{},120000)",
        "setTimeout(()=>{},300000)", "clearTimeout(setTimeout(()=>{},300001))",
        "setTimeout(()=>{},120000)", "document.cookie='a=b,c; Domain=other.invalid'",
        "document.cookie='a=b,c; HttpOnly'", "for(let i=0;i<9;i++) document.cookie='a=b,c'",
    ]:
        run("invalid module or watchdog", bundled(register, "try{" + invalid + "}catch(_){}"))

    # Cover the exact Wasm helper and real RPC sequencing, not just Node's
    # VM. A storage value must never appear in the outgoing request stream.
    for variant in ("quota", "dense"):
        code = [body.decode() for body in dynamic.values()]
        if variant == "quota":
            code[0] += _STORAGE_QUOTA.decode()
        else:
            code[0] += _STORAGE_START.decode() + _widget_bundle(3800).decode()
            code[-1] += _STORAGE_READ.decode()
        refresh = frame(json.dumps([location["pathname"], []]).encode())
        fixture = packet(scripts[0], *code, defer=[6], descriptors=descriptors, location=location,
                         runtime=runtime, cookies=[location["pathname"], []])
        fixture += (frame(b'{"fields":"/api/fields"}') + refresh +
                    frame(b'{"ready":true}') + refresh)
        for prefix in (b"", b"KLW1" + frame(b"[[],[]]")):
            assert run("storage " + variant + (" seeded" if prefix else ""), prefix + fixture,
                       True, messages=[b"KLF1/api/config", b"KLCR", b"KLF1/api/fields", b"KLCR"]) == html

    stored = """
        if (localStorage.length || sessionStorage.length) throw Error();
        localStorage.setItem("__proto__", "row");
        localStorage.test = "MARKER";
        sessionStorage.test = "one";
        if (localStorage.getItem('__proto__') !== "row" ||
            localStorage.getItem("test") !== "MARKER" || sessionStorage.test !== "one" ||
            Object.keys(localStorage).length !== 2) throw Error();
        delete localStorage.test;
        if ("test" in localStorage || localStorage.length !== 1) throw Error();
    """.replace("MARKER", MARKER)
    for _ in range(2):
        assert run("fresh document", packet(stored, SCRIPT, location=location), True) == html
    for area in ("localStorage", "sessionStorage"):
        run("no storage in panel", packet(passive, area + ".getItem('x')", panel=True,
                                           location=location))
        run("uncaught quota", packet(SCRIPT, area + ".setItem('x','x'.repeat(16384))",
                                     location=location))

    prepare = """
        if (typeof __loginLocation !== 'undefined' || document.location !== window.location ||
            location !== window.location || location.protocol !== 'https:' || location.port ||
            location.host !== 'books.example.invalid' || location.hostname !== location.host ||
            location.pathname !== '/reader/login' || String(location) !== document.URL ||
            location.href !== window.origin + location.pathname || location.hash || location.search)
            throw Error();
        const events = [];
        window.queueMicrotask(() => events.push('a'));
        clearTimeout(window.setTimeout(() => { throw Error(); }, 0));
    """
    activate = """
        if (events.join('') !== 'a') throw Error();
        document.addEventListener('DOMContentLoaded', () => {
            events.push('b');
            window.onload = function(e) {
                if (document.readyState !== 'complete' || e.type !== 'load' || this !== window) throw Error();
                queueMicrotask(() => events.push('c'));
            };
        }, {once:true});
        setTimeout((url) => {
            if (events.join('') !== 'abc') throw Error();
            fetch(url).then(r => r.json()).then(data => {
                setTimeout(() => document.querySelector('#app').innerHTML = data.markup, 0);
            });
        }, 50, location.pathname + '/settings');
    """
    volume = ('<form method="post"><input name="volume" type="range" min="0" max="100" step="5" value="50">'
              '<button>确认</button></form>')
    payload = packet(prepare, activate, mounts=["app"], defer=[1], location=location)
    assert run("location and queued startup", payload + frame(json.dumps(dict(markup=volume)).encode()),
               True, ["/reader/login/settings"]) == volume
    for invalid in ["location.href = '/go'", "document.location = '/go'", "location.assign('/go')",
                    "window.location.replace('/go')", "window.location.hash = '#private'"]:
        run("location is read-only", packet(SCRIPT, "try {" + invalid + "} catch (_) {}", location=location))
    for bad in [volume.replace("range", "text"), volume.replace("100", "1.5"), volume.replace("5", "any")]:
        run("invalid range", packet("document.write(" + json.dumps(bad) + ")"))

    # A separate image-only VM receives public component data and emits
    # descriptors for the reader's manually movable bookmark, never a form.
    panel_location = dict(origin="https://art.example.invalid", host="art.example.invalid",
                          protocol="https:", hostname="art.example.invalid", port="", pathname="/panel")
    gallery = """
        if (location.href !== 'https://art.example.invalid/panel' || typeof __loginPanel !== 'undefined')
            throw Error();
        const paths = JSON.parse(document.querySelector('#assets').textContent);
        const gallery = document.getElementById('gallery');
        gallery.innerHTML = '<section><img alt="书页" src="' + paths[0] + '"></section>';
    """
    bookmark = """
        window.onload = () => setTimeout(() => {
            const mark = new Image();
            mark.src = paths[1];
            gallery.appendChild(mark);
        }, 1);
    """
    options = dict(panel=True, mounts=["gallery"], location=panel_location,
                   data=[["assets", '["/page.png","/bookmark.png"]']])
    base = '<img src="/page.png" alt="书页">'
    assert run("image panel", packet(gallery, **options), True) == base
    configured = dict(options, config=True, parent='https://login.example.invalid')
    config = """
        if (typeof __panelConfig !== "undefined") throw Error();
        fetch('/config').then(r => r.json()).then(obj => {
            const xhr = new XMLHttpRequest();
            xhr.open('GET', obj.path);
            xhr.responseType = 'json';
            xhr.addEventListener('load', () => {
                if (xhr.readyState !== XMLHttpRequest.DONE) throw Error();
                document.getElementById('gallery').innerHTML = '<img src="' + xhr.response.src + '">';
            });
            xhr.send();
        });
    """
    replies = frame(b'{"path":"/style"}') + frame(b'{"src":"/page.png"}')
    messages = [b"KLJ1/config", b"KLJ1/style"]
    assert run("scoped panel config", packet(config, **configured) + replies, True,
               messages=messages) == '<img src="/page.png">'
    run("panel config budget", packet(config.replace('xhr.send();', "xhr.send(); fetch('/third');"),
                                      **configured) + replies, messages=messages[:1])
    for blocked in ["fetch('//other.invalid/path')", "fetch('/p',{method:'POST'})",
                    "void document.cookie", "document.cookie='x=y'", "new FormData()"]:
        run("restricted config " + blocked, packet(gallery, blocked, **configured))
    assert run("layered panel", packet(gallery, bookmark, defer=[1], **options), True) == (
        base + '<img src="/bookmark.png">')
    run("panel without images", packet("void 0", **options))
    run("form in panel", packet(SCRIPT, **options))
    run("no cookie view in panel", packet(gallery, "void document.cookie", cookies=view, **options))
    for item in ["fetch('/json')", "new XMLHttpRequest()", "document.cookie='x=y'",
                 "window.parent.postMessage('x','*')", "gallery.append('text')",
                 """document.write('<img src="/a"><img src="/b">')""",
                 """document.write('<img src="//other.invalid/a">')""",
                 """document.write('<img src="/img" onload="bad()">')"""]:
        run("restricted panel", packet(gallery, "try {" + item + "} catch (_) {}", **options))

    # Simulated parent replies are fed through stdin. Verify each framed GET,
    # the order of nested requests and that JSON data cannot become JS source.
    challenge = simple.replace("<input", '<img src="/challenge.png" alt="验证码"><input')
    probe = '"\'); throw Error(); // \\\u2028\u2029\x00𠮷'
    script = """
        fetch('/config').then(r=>r.json()).then(config=>{
            const xhr = new XMLHttpRequest();
            xhr.open('GET',config.path,true);
            xhr.responseType='json';
            xhr.onload=()=>{
                if (xhr.status===200 && xhr.response.ready) {
                    fetch('/fields').then(r=>r.json()).then(obj=>{
                        if (obj.probe===PROBE) document.body.innerHTML=obj.markup;
                    });
                }
            };
            xhr.send();
        });""".replace("PROBE", json.dumps(probe))
    payload = packet(script) + frame(b'{"path":"/api/config?view=login"}') + frame(b'{"ready":true}')
    paths = ["/config", "/api/config?view=login", "/fields"]
    fields = json.dumps(dict(markup=challenge, probe=probe), ensure_ascii=False).encode()
    assert run("nested JSON", payload + frame(fields), True, paths) == challenge
    assert run("exact response limit", payload + frame(fields.ljust(16384)), True, paths) == challenge
    for bad in [b"", frame(b""), frame(b"{"), frame(fields + b"\\0"), frame(b"\xff"), frame(b"{}")[:-1],
                frame(b" " * 16383 + b"{}")]:
        run("invalid JSON reply", payload + bad, paths=paths)
    fourth = script.replace("document.body.innerHTML=obj.markup;", "fetch('/four');")
    run("nested GET limit", packet(fourth) + payload[len(packet(script)):] + frame(fields),
        paths=paths)
    for url in ["https://other.invalid/a", "//other.invalid", "/a\\b", "/first#section",
                "/a\nb", "/a\0b", "/" + ("界" * 342)]:
        run("unsafe path", packet(SCRIPT, "fetch(" + json.dumps(url) + ");"))

    # Install a usable form first. An unsupported operation must invalidate
    # the entire result, even if the page catches the exception.
    for case, code in {
        "random": "Math.random()",
        "clock": "Date.now()",
        "cookies": "try { document.cookie = secret; } catch (_) {}",
        "storage": "try { localStorage.getItem(secret); } catch (_) {}",
        "reserved window name": "try { window.location = secret; } catch (_) {}",
        "navigation without location context": "try { void location.href; } catch (_) {}",
        "timer script": "try { setTimeout(secret, 1); } catch (_) {}",
        "delayed submit": "setTimeout(() => form.submit(), 0)",
        "timer limit": "function again(){ setTimeout(again, 1); } again()",
        "microtask limit": "for (let i=0; i<33; i++) queueMicrotask(() => {})",
        "load failure": "window.addEventListener('load', () => { throw Error(secret); })",
        "field reference": "try { window.app = {form}; } catch (_) {}",
        "state mutation": "const state = []; window.app = state; state.push(form)",
        "state slots": "try { for(let i=0;i<17;i++) window['chunk'+i]=i; } catch (_) {}",
        "fetch": "try { fetch(secret); } catch (_) {}",
        "GET with headers": "try { fetch('/api',{headers:{}}); } catch (_) {}",
        "sync XHR": "try { new XMLHttpRequest().open('GET','/api',false); } catch (_) {}",
        "XHR POST": "try { new XMLHttpRequest().open('POST','/api'); } catch (_) {}",
        "listener": "form.addEventListener('submit', () => {})",
        "automatic submission": "try { form.submit(); } catch (_) {}",
        "click": "button.click()",
        "module": "import(secret).catch(() => {})",
        "exception": "throw new Error(secret)",
        "unhandled rejection": "Promise.resolve().then(() => { throw new Error(secret); })",
        "late rejection": "document.addEventListener('DOMContentLoaded', () => Promise.reject(secret))",
        "job limit": "function next(){ Promise.resolve().then(next); } next()",
        "fuel limit": "for (;;) {}",
        "heap limit": "new ArrayBuffer(16 * 1024 * 1024)",
        "output limit": "button.append('x'.repeat(33000))",
    }.items():
        run(case, packet(setup, SCRIPT, code))

    valid = packet(SCRIPT)
    full = "/*" + " " * (768 * 1024 - 4) + "*/"
    # Cheap block comments exercise wire limits independently of execution
    # fuel. A valid-sized, expensive program still has to stop.
    end = SCRIPT + "/*" + " " * (512 * 1024 - len(SCRIPT.encode()) - 4) + "*/"
    assert run("exact static limit", packet(full, full, end, descriptors=[inline] * 3), True) == html
    for case, payload in {
        "empty": b"",
        "short prefix": valid[:3],
        "empty frame": frame(b""),
        "oversized": struct.pack(">I", 2 * 1024 * 1024 + 65536 + 4 * 17 + 1),
        "bounded script budget": packet(SCRIPT, full, "for(;;){}", descriptors=[inline] * 3),
        "oversized init": frame(frame(b" " * 65537) + frame(SCRIPT.encode())),
        "oversized source": packet(SCRIPT, full + " "),
        "oversized total": packet(full, full, end + " ", descriptors=[inline] * 3),
        "invalid source encoding": frame(valid[4:] + frame(b"//\xff")),
        "truncated outer frame": valid[:-1],
        "truncated script": frame(valid[4:-1]),
        "truncated segment length": frame(valid[4:] + b"\x00"),
        "huge segment": frame(struct.pack(">I", 0xffffffff)),
        "missing script": packet(),
        "zero segment": packet(SCRIPT, ""),
        "embedded NUL": packet(SCRIPT, "1;\0"),
        "too many scripts": packet(SCRIPT, *(["1;"] * 16)),
    }.items():
        run(case, payload)
    print("Form helper passed location, queued startup, range, cookies, explicit submit, image panels, "
          "canvas gestures, frame updates, origin checks, image input, JSON GET, response cloning, "
          "XHR events, isolated panel configuration, timed component mounting, static metadata, large script streaming, navigation and window storage, mutation observers, direct calls and limits")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, nargs="?", default=DEFAULT)
    engine = parser.add_mutually_exclusive_group()
    engine.add_argument("--aot", dest="backend", action="store_const", const="1",
                        help="check the accelerated parser ceiling")
    engine.add_argument("--wasmi", dest="backend", action="store_const", const="0",
                        help="check the Wasmi parser ceiling")
    parser.add_argument("--write-sample", type=Path, metavar="PATH",
                        help="write only the framed ENGINE_LOGIN request to a new file")
    args = parser.parse_args()
    if args.write_sample:
        with args.write_sample.open("xb") as out:
            out.write(packet(SCRIPT))
        return
    backend = args.backend or os.environ.get("KL_FORM_AOT", "auto")
    if backend == "auto":
        tools = Path(os.environ.get("KL_FORM_WABT", DEFAULT.parents[3] / "form-aot"))
        backend = "1" if args.binary == DEFAULT and os.access(tools / "tools/wasm2c", os.X_OK) else "0"
    replay(args.binary.resolve(strict=True), aot=backend == "1")


if __name__ == "__main__":
    main()
