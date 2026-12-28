"""Synthetic HTTPS origins on loopback, using only the disposable site-replay CA."""
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
from threading import Thread
from urllib.parse import parse_qs

from browser_simulator import ASSET_HOSTS
from site_cookie_replay import Account, ENGINE_LOGIN, ENGINE_WELCOME, LOGIN


def _split_login():
    before, inline = ENGINE_LOGIN.split('<script>')
    code, after = inline.split('</script>')
    # form.js must see both the form and the field() function from base.js.
    split = code.index("field('csrf',")
    scripts = {
        ('assets.example.invalid', '/base.js'): code[:split].encode(),
        ('cdn.example.invalid', '/form.js'): code[split:].encode(),
    }
    tags = []
    for (host, path), body in scripts.items():
        digest = base64.b64encode(hashlib.sha256(body).digest()).decode('ascii')
        tags.append(f'<script defer src="https://{host}{path}" crossorigin="anonymous" '
                    f'integrity="sha256-{digest}"></script>')
    return before + ''.join(tags) + after, scripts


_LOGIN, _SCRIPTS = _split_login()

# This module, not the seven initial scripts, supplies the controls. A
# changed response still contains working JS so a missing SRI check fails
# the test. The data from /api/config must not select an undeclared URL.
LAZY_SCRIPT = ('app.example.invalid', '/lazy.js')
LAZY_URL = 'https://%s%s' % LAZY_SCRIPT
_MOUNT_FIELDS = b'''
    "use strict";
    if (document.currentScript.src !== "https://app.example.invalid/lazy.js") throw Error();
    function mountFields(path) {
        fetch(path).then(r => r.json()).then(fields => {
            if (fields.ready !== true) throw Error();
''' + _SCRIPTS['cdn.example.invalid', '/form.js'] + b'''
        });
    }
'''
LAZY_BODY = _MOUNT_FIELDS + b'''
    if (document.currentScript.getAttribute('data-rspack') !== '@reader/demo-ui:2') throw Error();
    if (document.defaultView.__READERS__ !== globalThis.__MODULES__ ||
        document.head.querySelector('script[data-rspack="@reader/demo-ui:2"]') !==
        document.currentScript) throw Error();
    self.__READERS__.pending.set('login', 'ready');
    window['chunk_@reader/demo-ui'].push([["2"], {456() { return mountFields; }}]);
'''
LAZY_INTEGRITY = 'sha256-' + base64.b64encode(hashlib.sha256(LAZY_BODY).digest()).decode('ascii')
LAZY_LINK = (f'<link rel="preload" as="script" href="{LAZY_URL}" crossorigin="anonymous" '
             f'integrity="{LAZY_INTEGRITY}">')
LAZY_SUCCESSES = ('classic-dynamic-lazy', 'classic-dynamic-lazy-truncated')
LAZY_FAILURES = ('classic-dynamic-lazy-unlisted', 'classic-dynamic-lazy-integrity',
                 'classic-dynamic-lazy-cors', 'classic-dynamic-lazy-exhausted')
LAZY_CASES = (*LAZY_SUCCESSES, *LAZY_FAILURES)

# Preserve the resource sizes without including any remote application code.
# Both rejection cases exceed one specific budget by exactly one byte.
BOOTSTRAP_SUCCESSES = ('classic-dynamic-bootstrap', 'classic-dynamic-large')
BOOTSTRAP_FAILURES = {'classic-dynamic-script-oversize': 1, 'classic-dynamic-total-oversize': 3}
_STAGES = 'window.stages = [];'
_MAX_CLASSIC = 768 * 1024
_PADDED_LENGTHS = {
    'classic-dynamic-large': (100296, 3143, 24000, 190693, 588345, 4206, 313285),
    'classic-dynamic-script-oversize': (_MAX_CLASSIC + 1,),
    'classic-dynamic-total-oversize': (
        _MAX_CLASSIC, _MAX_CLASSIC, 2 * 1024 * 1024 + 1 - len(_STAGES.encode()) - 2 * _MAX_CLASSIC),
}


def _widget_bundle(count):
    # Exercise real function compilation and a late call, independently
    # of transfer padding. No site JS or browser credentials are used.
    functions = ",".join(f"function(s){{return s+{i}}}" for i in range(count))
    return (f"const widgets=[{functions}];"
            f"if(widgets[{count - 1}](1)!=={count})throw Error();").encode()


def _bootstrap_script(key, body):
    # Check the ordinary, anonymous CORS and deferred cases independently.
    # The last two tags have scheme-relative src values in the fixture HTML.
    host, path = key
    stage = int(path.removeprefix('/part-').removesuffix('.js'))
    return f'''
        (() => {{
            const tag = document.currentScript;
            if (!tag || tag.src !== "https://{host}{path}" ||
                tag.defer !== {json.dumps(stage >= 5)} ||
                tag.crossOrigin !== {json.dumps('anonymous' if stage == 4 else None)} ||
                tag.nonce !== '' || tag.getAttribute('nonce')) throw Error();
            if ({stage} === 2 && tag.getAttribute('project-id') !== 'local-reader') throw Error();
            for (const tags of [document.scripts, document.getElementsByTagName('script')]) {{
                if (Array.prototype.indexOf.call(tags, tag) < 0) throw Error();
            }}
            Promise.resolve().then(() => {{
                if (document.currentScript !== null) throw Error();
            }});
        }})();
    '''.encode() + body


def _browser_login(dynamic=False, interactive=False, events=False, lazy=False, chunked=False):
    # Same loading pattern as the anonymous shell. No real URL, script,
    # account or token. Only the last script can produce a working form.
    before, inline = ENGINE_LOGIN.split('<script>')
    _, after = inline.split('</script>')
    base, fields = _SCRIPTS.values()
    if interactive:
        # A normal form submission goes to the wrong route. Only the
        # registered submit handler chooses the fixture's real endpoint.
        base = base.replace(b"form.action = '/signin';", b"form.action = '/wrong';")
        fields += b'''
        form.addEventListener('submit', e => {
            e.preventDefault();
            fetch('/signin', {method:'POST', body:new URLSearchParams(new FormData(e.target))});
        });
        '''
    if events:
        # An ordinary application module mounts a login widget only after
        # the last deferred script has received both JSON responses.
        fields = fields.replace(b'document.body.appendChild(form);', b'''
            const root = document.getElementById('app');
            root.append(document.createTextNode('Loading...'));
            const fragment = document.createDocumentFragment();
            fragment.appendChild(form);
            loginWidget.mount(root, fragment);
        ''')
        fields = b'''
        fetch('/api/config').then(response => {
            const copy = response.clone();
            if (response.bodyUsed || !response.headers.get('Content-Type').includes('application/json'))
                throw Error();
            const data = response.json();
            if (!response.bodyUsed || copy.bodyUsed) throw Error();
            return data;
        }).then(config => {
            const xhr = new XMLHttpRequest();
            xhr.open('GET', config.fields, true);
            xhr.responseType = 'json';
            xhr.addEventListener('load', () => {
                if (xhr.readyState !== XMLHttpRequest.DONE || xhr.status !== 200 ||
                    xhr.response.ready !== true) throw Error();
        ''' + fields + b'''
            });
            xhr.send();
        });
        '''
    elif lazy or chunked:
        fields = b'''
        fetch('/api/config').then(r => r.json()).then(config => {
            const script = document.createElement('script');
            script.src = config.module;
            script.crossOrigin = 'anonymous';
            script.integrity = config.integrity;
            script.async = false;
        '''
        if chunked:
            fields += b'''
            script.timeout = 120;
            script.setAttribute('data-rspack', '@reader/demo-ui:2');
            const fail = () => { throw Error(); };
            const watchdog = setTimeout(fail, 120000);
            script.onerror = fail;
            script.onload = () => {
                clearTimeout(watchdog);
                if (document.currentScript !== null || script.timeout !== 120 ||
                    script.onerror !== fail || typeof script.onload !== 'function') throw Error();
                script.onload = script.onerror = null;
                script.parentNode.removeChild(script);
                if (script.parentNode || script.onload !== null || script.onerror !== null) throw Error();
                if (modules[123]() !== config.fields ||
                    __MODULES__.pending.get('login') !== 'ready') throw Error();
                const tree = document.createDocumentFragment();
                const label = document.createElement('span');
                label.textContent = 'ready';
                tree.appendChild(label);
                const copy = tree.cloneNode(true);
                if (copy.firstChild === label || copy.firstChild.textContent !== 'ready') throw Error();
                modules[456]()(config.fields);
            };
            '''
        else:
            fields += b'''
            script.onload = () => {
                if (document.currentScript !== null) throw Error();
                mountFields(config.fields);
            };
            '''
        fields += b'''
            document.head.appendChild(script);
        });
        '''
    elif dynamic or interactive:
        # The first response supplies the second URL. Both requests complete
        # before the keyboard opens. Script code never sees a session cookie.
        fields = b'''
        fetch('/api/config').then(r => r.json()).then(config => {
            const xhr = new XMLHttpRequest();
            xhr.open('GET', config.fields, true);
            xhr.responseType = 'json';
            xhr.onload = () => {
                if (xhr.status !== 200 || xhr.response.ready !== true) throw Error();
        ''' + fields + b'''
            };
            xhr.send();
        });
        '''
    if interactive:
        fields = b'''
        if (document.cookie !== 'ui=pw') throw Error();
        document.cookie = 'pref=touch; Path=/api; Secure; SameSite=Lax';
        ''' + fields
        if events:
            fields = fields.replace(b"SameSite=Lax';", b"SameSite=Lax; Expires=' + new Date(Date.now()+3600000).toUTCString();")
    tags = [f'<script nonce="local-test">{_STAGES}</script>']
    scripts = {}
    for i, host in enumerate((*ASSET_HOSTS, ASSET_HOSTS[-1])):
        path = f'/part-{i}.js'
        attrs = ' crossorigin="anonymous"' if i == 4 else ' defer' if i >= 5 else ''
        tags.append(f'<script nonce="local-test" src="https://{host}{path}"{attrs}></script>')
        code = (f'if (!("stages" in window)) throw Error();\nwindow.stages.push({i});\n').encode()
        if events and i == 0:
            code += b'''
            window.loginWidget = {
                mount(root, content) {
                    const start = performance.now(), wall = new Date().getTime();
                    const random = window.Math.random();
                    if (!(random >= 0 && random < 1) || wall < Date.UTC(2000,0,1)) throw Error();
                    requestAnimationFrame(t => {
                        if (t <= start || t !== performance.now() ||
                            Date.now() - wall !== t - start) throw Error();
                        root.replaceChildren(content);
                    });
                }
            };
            '''
        # Register one chunk before the runtime installs its push handler.
        # The dynamically loaded second chunk supplies the actual form.
        if chunked and i == 0:
            code += b'''
            if (self !== window || window.MissingSDK !== undefined) throw Error();
            if ('__MODULES__' in window) throw Error();
            Object.defineProperty(globalThis, '__MODULES__', {writable:true, value:{
                pending:new Map(), __INSTANCES__:[], moduleInfo:{}
            }});
            window['chunk_@reader/demo-ui'] = [];
            window['chunk_@reader/demo-ui'].push([["1"], {123() { return '/api/fields'; }}]);
            '''
        if chunked and i == 5:
            code += b'''
            const page = document.defaultView;
            if (!Object.hasOwn(page, '__MODULES__')) throw Error();
            Object.defineProperty(page, '__READERS__', {value:page.__MODULES__,writable:true});
            page.__MODULES__.pending.set('login', 'loading');
            const modules = Object.create(null);
            const chunks = window['chunk_@reader/demo-ui'];
            const install = chunk => Object.assign(modules, chunk[1]);
            chunks.forEach(install);
            chunks.push = install;
            '''
        if i == 5:
            code += base
        if i == 6:
            code += b'if (window.stages.join("") === "0123456" && document.readyState !== "loading") {\n'
            code += fields + b'\n}'
        scripts[host, path] = code
    return before + ''.join(tags) + after, scripts


_SHELL, SHELL_SCRIPTS = _browser_login()
_, DYNAMIC_SCRIPTS = _browser_login(dynamic=True)
_, LAZY_SCRIPTS = _browser_login(chunked=True)
LAZY_SCRIPTS[LAZY_SCRIPT] = LAZY_BODY

# Two consecutive logins use the same origins and state directory. Leave
# both stores populated on purpose. Neither value enters the form or a URL.
STORAGE_LAZY = ('classic-dynamic-storage', 'classic-dynamic-storage-reopen')
STORAGE_SUCCESSES = (*STORAGE_LAZY, 'classic-dynamic-storage-quota', 'classic-dynamic-storage-bundle')
STORAGE_PANELS = ('classic-overlay-storage-local', 'classic-overlay-storage-session')
STORAGE_UNCAUGHT = 'classic-storage-uncaught'
NAV_SUCCESS = ('classic-dynamic-documents', 'classic-dynamic-documents-reopen')
NAV_FAILURE = ('classic-navigation-origin', 'classic-navigation-query', 'classic-navigation-loop')
NAV_CASES = NAV_SUCCESS + NAV_FAILURE

# A fresh reader process for each window. The server and test source keep
# the same origin, but no JS heap or in-memory session survives a transition.
WINDOW_STEPS = {
    'classic-dynamic-window-seed': (None, 'columns'),
    'classic-dynamic-window-cancel': ('columns', 'draft'),
    'classic-dynamic-window-reject': ('columns', 'rejected'),
    'classic-dynamic-window-rewrite': ('columns', 'rows'),
    'classic-dynamic-window-clear': ('rows', None),
    'classic-dynamic-window-signout': (None, 'shelf'),
    'classic-dynamic-window-reset': (None, None),
}


def _window_script(case):
    before, after = WINDOW_STEPS[case]
    return f'''
        (() => {{
            if (sessionStorage.length !== 0 ||
                localStorage.length !== {int(before is not None)} ||
                localStorage.getItem("layout") !== {json.dumps(before)}) throw Error();
            sessionStorage.setItem("temporary", "one-window");
            const value = {json.dumps(after)};
            if (value === null) localStorage.clear();
            else localStorage.setItem("layout", value);
            if (localStorage.getItem("layout") !== value ||
                sessionStorage.getItem("temporary") !== "one-window") throw Error();
        }})();
    '''.encode()


# Bootstrap, HTTP redirect, intermediate layout document, then the reviewed
# seven-script page. Only the last document gets any user input.
_NAV_START = """
if (localStorage.length || sessionStorage.length) throw Error();
localStorage.setItem("layout", "columns");
sessionStorage.layout = "list";
sessionStorage.old = "discard";
location.assign("/boot");
"""
_NAV_STEP = """
if (location.pathname !== "/settings" || localStorage.layout !== "columns" ||
    sessionStorage.layout !== "list" || sessionStorage.old !== "discard") throw Error();
sessionStorage.removeItem("old");
sessionStorage.step = "ready";
localStorage.layout = "rows";
location.replace(location.origin + "/main/writer/login");
"""
_NAV_CHECK = b"""
if (localStorage.layout !== "rows" || sessionStorage.layout !== "list" ||
    sessionStorage.step !== "ready" || "old" in sessionStorage) throw Error();
"""
_NAV_OBSERVER = b"""
(() => {
    const watch = new MutationObserver((changes, observer) => {
        if (changes.length !== 1 || changes[0].type !== 'childList' ||
            changes[0].target !== document.body || changes[0].addedNodes.length !== 1) throw Error();
        observer.disconnect();
        sessionStorage.step = "mounted";
    });
    watch.observe(document.body, {childList:true, subtree:true});
    document.body.appendChild(document.createElement("div"));
})();
"""
_STORAGE_START = b'''
    if (location !== document.location || location !== window.location ||
        localStorage !== window.localStorage || sessionStorage !== window.sessionStorage ||
        localStorage === sessionStorage || localStorage.length !== 0 || sessionStorage.length !== 0 ||
        localStorage.getItem("layout") !== null || sessionStorage.getItem("layout") !== null)
        throw Error();
    localStorage.setItem("layout", "columns");
    window.sessionStorage.setItem("layout", "list");
'''
_STORAGE_READ = b'''
    if (window.localStorage.getItem("layout") !== "columns" ||
        sessionStorage.getItem("layout") !== "list") throw Error();
'''
_STORAGE_QUOTA = b'''
    (() => {
        function expectFull(write) {
            try { write(); }
            catch (err) { if (err.name === "QuotaExceededError") return; throw err; }
            throw Error();
        }
        const stores = [localStorage, sessionStorage];
        for (const store of stores) {
            if (store.length !== 0) throw Error();
            for (let i = 0; i < 64; i++) store.setItem(String(i), "item");
            store.setItem("0", "updated");
            expectFull(() => store.setItem("extra", "item"));
            if (store.length !== 64 || store.getItem("0") !== "updated" ||
                store.getItem("extra") !== null || store.key(64) !== null) throw Error();
            store.removeItem("0");
            store.setItem("extra", "item");
        }
        const key = String.fromCodePoint(0x1f4d6);
        const full = "x".repeat(16384 - key.length);
        for (const store of stores) {
            store.clear();
            store.setItem(key, full);
            expectFull(() => store.setItem(key, full + "x"));
            if (store.length !== 1 || store.key(0) !== key || store.getItem(key) !== full) throw Error();
        }
    })();
'''


def _storage_scripts():
    _, scripts = _browser_login(lazy=True)
    scripts[LAZY_SCRIPT] = _MOUNT_FIELDS
    first, *_, last = SHELL_SCRIPTS
    scripts[first] += _STORAGE_START
    marker = b"const script = document.createElement('script');"
    assert scripts[last].count(marker) == 1
    scripts[last] = scripts[last].replace(marker, _STORAGE_READ + b'''
        localStorage.setItem("stage", "configured");
    ''' + marker)
    scripts[LAZY_SCRIPT] += _STORAGE_READ + b'''
        if (localStorage.getItem("stage") !== "configured" ||
            sessionStorage.getItem("stage") !== null) throw Error();
    '''
    return scripts


_STORAGE_SCRIPTS = _storage_scripts()
_STORAGE_INTEGRITY = 'sha256-' + base64.b64encode(hashlib.sha256(_STORAGE_SCRIPTS[LAZY_SCRIPT]).digest()).decode()

# Reopen immediately after logout on the same worker state directory and
# origins. The first request must never carry the previous panel cookie.
CONTINUE_BOOKMARK = 'classic-canvas-images-continue'
SWITCH_BOOKMARK = 'classic-canvas-images-switch'
SECOND_PANEL_CASES = (SWITCH_BOOKMARK, CONTINUE_BOOKMARK)
CONFIG_FAILURES = ('classic-canvas-images-config-mime', 'classic-canvas-images-config-origin',
                   'classic-canvas-images-config-path')
CONFIG_CASES = (*SECOND_PANEL_CASES, *CONFIG_FAILURES)
IMAGE_BOOKMARK_CASES = ('classic-canvas-images', *SECOND_PANEL_CASES, 'classic-canvas-images-reopen')
LIVE_BOOKMARK_CASES = ('classic-canvas', *IMAGE_BOOKMARK_CASES)
BOOKMARK_CASES = ('classic-overlay', *LIVE_BOOKMARK_CASES)
INTERACTIVE_CASES = ('classic-interactive', 'classic-interactive-xhr', 'classic-range', *BOOKMARK_CASES)
_, INTERACTIVE_SCRIPTS = _browser_login(interactive=True)
_, EVENT_SCRIPTS = _browser_login(interactive=True, events=True)
PANEL = ('guard.example.invalid', '/panel')
PANEL_IMAGE = ('guard.example.invalid', '/panel/image.png')
EMBED = ('<iframe title="图片" sandbox referrerpolicy="no-referrer" '
         'src="https://guard.example.invalid/panel"></iframe>')
PANEL_SCRIPT = ('guard.example.invalid', '/panel/preview.js')
PANEL_BOOKMARK = ('guard.example.invalid', '/panel/bookmark.png')
OVERLAY_ASSETS = (PANEL, PANEL_SCRIPT, PANEL_IMAGE, PANEL_BOOKMARK)
CANVAS_SCRIPT = ('guard.example.invalid', '/panel/bookmark.js')
CANVAS_ASSETS = (PANEL, CANVAS_SCRIPT)
CANVAS_IMAGE_ASSETS = (*CANVAS_ASSETS, PANEL_IMAGE, PANEL_BOOKMARK)
PANEL_CONFIG = (PANEL[0], '/panel/config')
CONFIG_ASSETS = (*CANVAS_ASSETS, PANEL_CONFIG, PANEL_IMAGE, PANEL_BOOKMARK)
SECOND_HOST = 'assets.example.invalid'
SWITCH_ASSETS = tuple((SECOND_HOST, path) for _, path in CONFIG_ASSETS)
BOOKMARK_CONTROLS = (
    '<iframe title="书签预览" sandbox="allow-scripts" referrerpolicy="no-referrer" '
    'src="https://guard.example.invalid/panel"></iframe>'
    '<input type="range" name="position" aria-label="书签位置" min="0" max="100" '
    'step="5" value="50"><button>确认</button>')
_OVERLAY_PAGE = b'''<!doctype html>
    <script type="application/json" id="art">["/panel/image.png","/panel/bookmark.png"]</script>
    <script defer src="/panel/preview.js"></script>
    <div id="preview"></div>'''
_OVERLAY_SCRIPT = b'''
    if (location.href !== 'https://guard.example.invalid/panel' ||
        document.readyState !== 'interactive' || 'stages' in window) throw Error();
    const paths = JSON.parse(document.getElementById('art').textContent);
    document.addEventListener('DOMContentLoaded', () => {
        const preview = document.querySelector('#preview');
        for (const path of paths) {
            const layer = new Image();
            layer.src = path;
            preview.appendChild(layer);
        }
    });
'''

# An ordinary book spread. The unprivileged child only draws the current
# ribbon position. The parent keeps the form, submit action and account.
_CANVAS_SCRIPT = b'''
    if (location.href !== 'https://guard.example.invalid/panel' ||
        document.readyState !== 'interactive' || 'stages' in window) throw Error();
    const expectedOrigin = JSON.parse(document.getElementById('config').textContent).origin;
    const canvas = document.createElement('canvas');
    canvas.width = 220;
    canvas.height = 72;
    document.getElementById('preview').appendChild(canvas);
    const ctx = canvas.getContext('2d');
    function rect(color, x, y, w, h) {
        ctx.fillStyle = color;
        ctx.fillRect(x, y, w, h);
    }
    function draw(value, dragging) {
        if (!Number.isInteger(value) || value < 0 || value > 100 || value % 5) throw Error();
        ctx.clearRect(0, 0, 220, 72);
        rect('#aaaaaa', 3, 6, 214, 64);
        rect('#555555', 3, 3, 214, 64);
        rect('#ffffff', 4, 4, 212, 62);
        rect('#dddddd', 108, 4, 4, 62);
        rect('#aaaaaa', 109, 4, 2, 62);
        for (const x of [13, 121]) {
            rect('#555555', x, 13, 32, 3);
            for (let y = 23; y <= 51; y += 7) {
                rect('#bbbbbb', x, y, y === 51 ? 57 : 86, 2);
            }
        }
        const center = 15 + Math.round(value * 1.9);
        const ink = dragging ? '#000000' : '#555555';
        rect(ink, center - 11, 0, 22, 46);
        for (let n = 0; n < 9; ++n) {
            rect(ink, center - 11, 46 + n, 10 - n, 1);
            rect(ink, center + 1 + n, 46 + n, 10 - n, 1);
        }
        for (const y of [21, 26, 31]) rect('#ffffff', center - 5, y, 10, 2);
    }
    let initialized = false;
    window.addEventListener('message', e => {
        if (initialized || e.origin !== expectedOrigin || e.source !== window.parent ||
            e.data.type !== 'init' || e.data.min !== 0 || e.data.max !== 100 ||
            e.data.step !== 5 || e.data.value !== 50) throw Error();
        initialized = true;
        window.requestAnimationFrame(() => draw(e.data.value, false));
    });
    for (const type of ['pointerdown', 'pointermove', 'pointerup', 'pointercancel', 'input']) {
        canvas.addEventListener(type, e => {
            if (!initialized || e.type !== type) throw Error();
            requestAnimationFrame(() => draw(e.value, type === 'pointerdown' || type === 'pointermove'));
        });
    }
    window.parent.postMessage({type:'ready'}, expectedOrigin);
'''

# Two public artwork files. Only a fixture-local, per-panel cookie grants
# access. The child receives slider state by subscription, never by reading
# fields from the parent. Neither the assets nor the script contain a login.
_CANVAS_IMAGES_SCRIPT = b'''
    if (location.href !== 'https://guard.example.invalid/panel' ||
        document.readyState !== 'interactive' || 'stages' in window) throw Error();
    const expectedOrigin = JSON.parse(document.getElementById('config').textContent).origin;
    const canvas = document.createElement('canvas');
    canvas.width = 220;
    canvas.height = 72;
    document.getElementById('preview').appendChild(canvas);
    const ctx = canvas.getContext('2d');
    const paper = new Image(), ribbons = new Image();
    let loaded = 0, initialized = false;
    paper.onload = () => {
        if (!paper.complete || paper.naturalWidth !== 220 || paper.naturalHeight !== 72) throw Error();
        loaded++;
    };
    ribbons.onload = () => {
        if (!ribbons.complete || ribbons.naturalWidth !== 88 || ribbons.naturalHeight !== 112) throw Error();
        loaded++;
    };
    paper.src = '/panel/image.png';
    ribbons.src = '/panel/bookmark.png';
    function draw(value, dragging) {
        if (loaded !== 2 || !Number.isInteger(value) || value < 0 || value > 100 || value % 5)
            throw Error();
        if (dragging) ctx.drawImage(paper, 0, 0, 220, 72);
        else ctx.drawImage(paper, 0, 0);
        const left = 4 + Math.round(value * 1.9);
        ctx.drawImage(ribbons, dragging ? 44 : 0, 0, 44, 112, left, 0, 22, 56);
    }
    const receiver = { handleEvent(e) {
        if (this !== receiver || !(e instanceof MessageEvent) || e.currentTarget !== window ||
            e.origin !== expectedOrigin || e.source !== window.parent ||
            e.ports.length || e.lastEventId !== '') throw Error();
        const data = e.data;
        if (!initialized) {
            if (data.type !== 'init' || data.value !== 50 || data.min !== 0 ||
                data.max !== 100 || data.step !== 5) throw Error();
            initialized = true;
            window.addEventListener('message', receiver, {passive:true});
        } else if (data.type !== 'update' ||
            !['pointerdown','pointermove','pointerup','pointercancel','input'].includes(data.action))
            throw Error();
        requestAnimationFrame(() => draw(data.value,
            data.action === 'pointerdown' || data.action === 'pointermove'));
    }};
    window.addEventListener('message', receiver, {capture:true, once:true});
    parent.postMessage({type:'ready',updates:true}, {targetOrigin:expectedOrigin});
'''


def _canvas_assets(case, origin, host=PANEL[0]):
    script = _CANVAS_SCRIPT
    if case.startswith('classic-canvas-images'):
        script = _CANVAS_IMAGES_SCRIPT
        if case in CONFIG_CASES:
            static = b"paper.src = '/panel/image.png';\n    ribbons.src = '/panel/bookmark.png';"
            assert script.count(static) == 1
            script = script.replace(static, b"""
                fetch('/panel/config').then(response => response.json()).then(paths => {
                    paper.src = paths.paper;
                    ribbons.src = paths.ribbons;
                });
            """)
        elif case == 'classic-canvas-images-origin':
            script = script.replace(b"'/panel/image.png'", b"'https://other.invalid/panel/image.png'")
        elif case == 'classic-canvas-images-bounds':
            script = script.replace(b'0, 44, 112, left', b'0, 44, 113, left')
    elif case == 'classic-canvas-origin':
        script = script.replace(b'}, expectedOrigin);', b"}, 'https://other.invalid');")
    elif case == 'classic-canvas-message':
        script = script.replace(b"{type:'ready'}", b"{type:'unknown'}")
    elif case == 'classic-canvas-size':
        script = script.replace(b'canvas.width = 220;', b'canvas.width = 513;')
    elif case == 'classic-canvas-budget':
        script = script.replace(b'window.requestAnimationFrame(() => draw(e.data.value, false));',
                                b'for (let i = 0; i < 129; i++) ctx.fillRect(i, 0, 1, 1);')
    if case == SWITCH_BOOKMARK:
        script = script.replace(PANEL[0].encode(), host.encode())
    digest = base64.b64encode(hashlib.sha256(script).digest()).decode('ascii')
    page = f'''<!doctype html>
        <script type="application/json" id="config">{json.dumps({'origin': origin})}</script>
        <script defer src="{CANVAS_SCRIPT[1]}" integrity="sha256-{digest}"></script>
        <div id="preview"></div>'''
    return page.encode(), script

# Same seven scripts as the full browser. Exercise equivalent HTML spellings
# used by classic loaders without changing the WPE fixture.
_CLASSIC = (_SHELL.replace('<head>', '''<head>
<meta http-equiv="X-UA-Compatible" content="IE=Edge">
<meta http-equiv="Content-Type" content="text/html;charset=utf-8">''')
            .replace(' crossorigin="anonymous"', ' crossorigin=""')
            .replace(f'https://{ASSET_HOSTS[-1]}/', f'//{ASSET_HOSTS[-1]}/'))


def _deferred_login():
    """Six synthetic CDN hosts, with seven opt-in classic scripts.

    The signed-in state only comes from the website's regular HTTPS form.
    This fixture is independent of the unsigned full-browser shell.
    """
    before, _, rest = ENGINE_LOGIN.partition('<script>')
    after = rest.split('</script>')[1]
    base, fields = _SCRIPTS.values()
    fields = fields.replace(b'document.body.appendChild(form);',
                            b'document.querySelector("#login-box").appendChild(form);')
    tags = ['<div id="login-box"></div><script>const order = [];</script>']
    scripts = {}
    for i, host in enumerate((*ASSET_HOSTS, ASSET_HOSTS[-1])):
        path = f'/deferred-{i}.js'
        expected = 'loading' if i < 5 else 'interactive'
        code = (f'if (document.readyState !== "{expected}") throw Error(); order.push({i});\n').encode()
        if i == 5:
            code += base
        if i == 6:
            code += b'''document.addEventListener("DOMContentLoaded", () => {
                if (document.readyState !== "interactive" || order.join("") !== "0123456") throw Error();
            ''' + fields + b'\n});'
        scripts[host, path] = code
        digest = base64.b64encode(hashlib.sha256(code).digest()).decode('ascii')
        defer = ' defer' if i >= 5 else ''
        tags.append(f'<script src="https://{host}{path}"{defer} crossorigin="anonymous" '
                    f'integrity="sha256-{digest}"></script>')
    return before + ''.join(tags) + after, scripts


_DEFERRED, DEFERRED_SCRIPTS = _deferred_login()


def _challenge_png():
    # Fixed artwork for the fixture's existing synthetic second-step input.
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new('L', (220, 72), 'white')
    ImageDraw.Draw(image).text((110, 36), '05769128', fill='black',
                               font=ImageFont.load_default(size=40), anchor='mm')
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def _point_png():
    # A plain touch surface. The fixed test coordinates are independent of
    # this artwork and are never inferred from the pixels.
    from PIL import Image, ImageDraw
    image = Image.new('L', (220, 72), 'white')
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 219, 71), outline='black')
    draw.line((110, 1, 110, 70), fill=144)
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def _point_fields(fields):
    if fields.get('csrf') != ['step-two-hidden&next'] or set(fields) != {'csrf', 'point.x', 'point.y'}:
        return False
    return all(len(fields[key]) == 1 and fields[key][0] in {str(v) for v in range(pos - 2, pos + 3)}
               for key, pos in [('point.x', 165), ('point.y', 36)])


def _bookmark_image(layer, wrong_height=False, *, jpeg=False):
    # Plain book page and an independent ribbon. Any position is meaningful.
    from PIL import Image, ImageDraw
    if layer:
        image = Image.new('RGBA', (36, 71 if wrong_height else 72), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.polygon([(4, 0), (31, 0), (31, 62), (18, 51), (4, 62)], fill='black')
        draw.line((10, 21, 25, 21), fill='white', width=2)
        draw.line((10, 27, 25, 27), fill='white', width=2)
    else:
        image = Image.new('L', (220, 72), 'white')
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 219, 71), outline=64)
        for y in range(12, 65, 10):
            draw.line((10, y, 209 if y < 62 else 141, y), fill=180, width=2)
    output = BytesIO()
    image.save(output, 'JPEG' if jpeg else 'PNG')
    return output.getvalue()


def _ribbons_png():
    # Two 2x ribbon sprites side-by-side. The UI checks the resulting shade
    # at the current thumb position before, during and after a manual drag.
    from PIL import Image, ImageDraw
    image = Image.new('RGBA', (88, 112), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    for x, gray in [(0, 85), (44, 0)]:
        draw.polygon([(x, 0), (x+43, 0), (x+43, 111), (x+22, 91), (x, 111)],
                     fill=(gray, gray, gray, 255))
        for y in [42, 52, 62]:
            draw.rectangle((x+12, y, x+31, y+3), fill='white')
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


class _MultiAccount(Account):
    def page(self, html, status=200, cookies=(), location=None):
        if self.server.replace and self.path == '/signin' and location == '/welcome':
            # This second session reaches a welcome screen, but /me returns
            # HTTP 200 with an empty identity. It must never replace the first.
            cookies = [c.replace('sid=other-value==;', 'sid=empty-user;') for c in cookies]
        if self.server.case == 'engine' and html == ENGINE_LOGIN:
            if self.server.classic in NAV_CASES and self.server.calls == [LOGIN]:
                start = {
                    'classic-navigation-origin': "location.assign('//elsewhere.invalid/next')",
                    'classic-navigation-query': "location.href = '/settings?invalid=1'",
                }.get(self.server.classic, _NAV_START)
                return super().page('<script>' + start + '</script>')
            if self.server.same_origin:
                before, _, after = html.partition('<script>')
                html = before + '<script src="/app.js"></script>' + after.split('</script>')[1]
                cookies = [*cookies, 'visit=fixture; Secure; HttpOnly; Path=/app.js']
            elif self.server.deferred:
                html = _DEFERRED
            elif (self.server.classic.startswith(('classic-overlay-', 'classic-canvas-'))
                  and self.server.classic not in BOOKMARK_CASES):
                # Reject unsafe components before opening any input surface.
                html = f'<form method="post" action="/verify">{BOOKMARK_CONTROLS}</form>'
                cookies = [*cookies, 'ui=pw; Path=/; Secure']
            elif self.server.classic.startswith('classic-panel-'):
                html = (f'<form method="post" action="/verify">{EMBED}'
                        '<input type="text" name="value"><button>确认</button></form>')
            elif self.server.classic.startswith('classic-image-'):
                path = '/invalid-image'
                if self.server.classic == 'classic-image-origin':
                    path = 'https://assets.example.invalid/invalid-image'
                html = (f'<form method="post" action="/verify"><img alt="验证码" src="{path}">'
                        '<input type="number" name="code"><button>确认</button></form>')
            elif self.server.classic:
                html = _CLASSIC
                if self.server.classic == 'classic-dynamic-bootstrap':
                    html = html.replace('/part-2.js"', '/part-2.js" project-id="local-reader"')
                    # Legacy UTC expiry before the first external tag.
                    html = html.replace(_STAGES, _STAGES + (
                        "document.cookie='retired=; expires=Mon, 20 Sep 2010 00:00:00 UTC; path=/;';"
                        "if (document.scripts.length !== 1) throw Error();"))
                    html = html.replace('crossorigin=""', 'crossorigin="anonymous"')
                if self.server.classic in SECOND_PANEL_CASES:
                    # Synthetic layout bootstrap. The page sees a logical
                    # viewport; it cannot change native scale or input geometry.
                    html = html.replace('<body>', '<body><div id="app"></div>')
                    html = html.replace('<head>', '''<head>
                        <meta name="viewport" content="width=device-width">
                        <script>
                        (() => {
                            window.addEventListener('error', () => {}, true);
                            const view = document.querySelector('meta[name="viewport"]');
                            const width = document.documentElement.clientWidth;
                            if (view.content !== 'width=device-width' || width !== innerWidth ||
                                width !== 600 || window.innerHeight !== 720) throw Error();
                            view.setAttribute('content', 'initial-scale=' + (width / 1200));
                            if (view.content !== 'initial-scale=0.5') throw Error();
                        })();
                        </script>''')
                if self.server.classic == 'classic-range':
                    # Bootstrapped JSON is text, not a new script or network request.
                    html = html.replace('<head>', '<head><script id="pageConfig" type="application/json">'
                                        '{"path":"/main/writer/login"}</script>')
                if self.server.classic == 'classic-path':
                    html = html.replace('/part-6.js', '/part-6x.js')
                if self.server.classic == 'classic-dynamic-reviewed':
                    # No extra network permission. The last reviewed script,
                    # absent from the static manifest, is loaded by the app.
                    late = f'//{ASSET_HOSTS[-1]}/part-6.js'
                    tag = f'<script nonce="local-test" src="{late}" defer></script>'
                    assert html.count(tag) == 1
                    html = html.replace(tag, f"""<script>
                        document.addEventListener("DOMContentLoaded", () => {{
                            const script = document.createElement('script');
                            script.src = '{late}';
                            document.head.appendChild(script);
                        }});
                    </script>""")
                if self.server.classic in LAZY_CASES:
                    html = html.replace('<head>', '<head>' + LAZY_LINK)
                if self.server.classic in STORAGE_LAZY:
                    html = html.replace('<head>', '<head>' + LAZY_LINK.replace(LAZY_INTEGRITY, _STORAGE_INTEGRITY))
                if self.server.classic in INTERACTIVE_CASES:
                    # Both paths match the document. Only ui is script-visible.
                    cookies = [*cookies, 'ui=pw; Path=/; Secure',
                               'scoped=hidden; Path=/main/writer; Secure; HttpOnly']
            else:
                html = _SHELL if self.server.shell else _LOGIN
        super().page(html, status, cookies, location)

    def _cookies_match(self, expected):
        # A single header with exactly the expected cookies, in any order.
        cookies = [expected]
        if self.server.classic in INTERACTIVE_CASES:
            cookies.append('ui=pw')
            if self.path.startswith('/api/'):
                cookies.append('pref=touch')
        values = self.headers.get_all('Cookie', [])
        return len(values) == 1 and sorted(values[0].split('; ')) == sorted(cookies)

    def _dynamic_resource(self):
        self.server.calls.append(self.path)
        image = self.path == '/verify/image.png'
        config = self.path == '/api/config'
        expected = ('step=challenge-start' if image else
                    'visit=preflight-ticket' if config else 'visit=configured')
        if (not self._cookies_match(expected) or 'Authorization' in self.headers
                or 'Transfer-Encoding' in self.headers or self.headers.get('Content-Length', '0') != '0'):
            self.server.errors.append('incorrect dynamic request credentials or body')
            return self.send_error(403)
        kind = 'application/json; charset=utf-8'
        if config:
            body = b'{"fields":"/api/fields"}'
            cookie = 'visit=configured; Path=/api'
            if self.server.classic == 'classic-dynamic-mime':
                kind = 'text/html'
            if self.server.classic in (*LAZY_CASES, *STORAGE_LAZY):
                path = LAZY_URL
                if self.server.classic == 'classic-dynamic-lazy-unlisted':
                    path += '?unlisted=1'
                integrity = _STORAGE_INTEGRITY if self.server.classic in STORAGE_LAZY else LAZY_INTEGRITY
                body = json.dumps({'fields': '/api/fields', 'module': path,
                                   'integrity': integrity}).encode()
        elif image:
            body = _point_png() if self.server.classic in INTERACTIVE_CASES else _challenge_png()
            kind = 'image/png'
            cookie = 'step=challenge-step-two; Path=/verify'
        else:
            if self.server.classic == 'classic-dynamic-redirect':
                return self.page('', 302, location='/unexpected')
            body = b'{"ready":true}'
            cookie = 'challenge=configured; Path=/signin'
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Set-Cookie', cookie + '; Secure; HttpOnly')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if config and self.server.classic == 'classic-dynamic-config-cut':
            # This GET carries a session. It must fail without retry or POST.
            body = body[:len(body) // 2]
            self.close_connection = True
        self.wfile.write(body)

    def do_POST(self):
        interactive = self.server.classic in INTERACTIVE_CASES
        if not interactive and not self.server.classic.startswith('classic-dynamic'):
            return super().do_POST()
        self.server.calls.append(self.path)
        fields = parse_qs(self.rfile.read(int(self.headers.get('Content-Length', 0))).decode(),
                          keep_blank_values=True)
        if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
            return self.page('拒绝登录', 415)
        if (self.path == '/signin' and self._cookies_match('challenge=configured')
                and fields == {'csrf': ['csrf-only-in-worker'], 'email': ['test@example.invalid'],
                               'password': ['local-secret']}):
            controls = ('''<input type="image" name="point" src="/verify/image.png" alt="确认选择">'''
                        if interactive else '''
                <img alt="验证码" src="/verify/image.png">
                <input type="number" name="code" aria-label="图片验证码" required>
                <button name="confirm" value="login">确认</button>
                <button name="resend" value="again">重新发送</button>''')
            if self.server.classic == 'classic-range':
                controls = ('<input type="range" name="volume" aria-label="音量" min="0" max="100" '
                            'step="5" value="50"><button>确认</button>')
            elif self.server.classic in BOOKMARK_CASES:
                controls = BOOKMARK_CONTROLS
            elif self.server.classic == 'classic-dynamic-panel':
                controls = controls.replace('<img alt="验证码" src="/verify/image.png">', EMBED)
            title = ('书签位置' if self.server.classic in BOOKMARK_CASES else
                     '音量设置' if self.server.classic == 'classic-range' else '两步验证')
            return self.page(f'''<!doctype html><title>{title}</title>
                <form method="post" action="/verify">
                <input type="hidden" name="csrf" value="step-two-hidden&amp;next">
                {controls}
                </form>''', cookies=['challenge=; Path=/signin; Max-Age=0; Secure; HttpOnly',
                                     'step=challenge-start; Path=/verify; Secure; HttpOnly'])
        valid = _point_fields(fields) if interactive else fields == {
            'csrf': ['step-two-hidden&next'], 'code': ['05769128'], 'confirm': ['login']}
        if self.server.classic == 'classic-range':
            valid = fields == {'csrf': ['step-two-hidden&next'], 'volume': ['75']}
        elif self.server.classic in BOOKMARK_CASES:
            valid = fields == {'csrf': ['step-two-hidden&next'], 'position': ['75']}
        expected = ('step=challenge-start' if self.server.classic in ('classic-range', *BOOKMARK_CASES, 'classic-dynamic-panel')
                    else 'step=challenge-step-two')
        if self.server.classic in SECOND_PANEL_CASES:
            if self.path == '/verify' and self._cookies_match(expected) and valid:
                controls = BOOKMARK_CONTROLS
                if self.server.classic == SWITCH_BOOKMARK:
                    controls = controls.replace(PANEL[0], SECOND_HOST)
                return self.page(f'''<!doctype html><title>第二张书签</title>
                    <form method="post" action="/verify/finish">
                    <input type="hidden" name="csrf" value="step-three-hidden">
                    {controls}
                    </form>''', cookies=['step=confirm-next; Path=/verify; Secure; HttpOnly'])
            valid = fields == {'csrf': ['step-three-hidden'], 'position': ['50']}
            expected = 'step=confirm-next'
        finish = '/verify/finish' if self.server.classic in SECOND_PANEL_CASES else '/verify'
        if self.path == finish and self._cookies_match(expected) and valid:
            cookies = [
                'step=; Path=/verify; Max-Age=0; Secure; HttpOnly',
                'sessionid=fake-pair-01; Path=/; Secure; HttpOnly',
            ]
            if interactive:
                cookies.append('ui=; Path=/; Max-Age=0; Secure')
            return self.page('', 303, cookies, '/welcome')
        self.server.errors.append('unexpected form fields or cookie scope')
        return self.page('拒绝验证', 401)

    def do_GET(self):
        if self.server.classic == 'classic-dynamic-window-reject' and self.path == '/api/user/info/v2':
            self.server.calls.append(self.path)
            if self.headers.get_all('Cookie') != ['sessionid=fake-pair-01']:
                self.server.errors.append('unexpected identity cookie')
            return self.page('{"data":{}}', 401)
        if self.server.classic in NAV_CASES and self.path in ('/boot', '/settings', '/loop'):
            self.server.calls.append(self.path)
            if self.path == '/boot':
                return self.page('', 303, location='/settings')
            if self.server.classic == 'classic-navigation-loop':
                dest = '/loop' if self.path == '/settings' else '/settings'
                return self.page(f'<script>location.href = "{dest}"</script>')
            return self.page('<script>' + _NAV_STEP + '</script>')
        if any(pair.strip().startswith('art=') for line in self.headers.get_all('Cookie', [])
               for pair in line.split(';')):
            self.server.errors.append('component cookie sent to login site')
            return self.send_error(403)
        if self.path == '/invalid-image':
            self.server.calls.append(self.path)
            return self.page('not an image')
        if (self.server.classic.startswith('classic-dynamic') or self.server.classic in INTERACTIVE_CASES) and self.path in (
                '/api/config', '/api/fields', '/verify/image.png'):
            return self._dynamic_resource()
        if self.path == '/connect' and self.server.calls.count('/connect') == 2:
            self.server.replace = True
        if self.server.replace and self.path == '/welcome':
            self.server.calls.append(self.path)
            if self.headers.get_all('Cookie') != ['sid=empty-user']:
                return self.page('会话错误', 403)
            return self.page(ENGINE_WELCOME)
        if self.path == '/me' and self.server.replace:
            expected = 'sid=other-value==' if self.server.rechecks else 'sid=empty-user'
            self.server.rechecks.append(self.headers.get_all('Cookie') == [expected])
        if self.path != '/app.js' or not self.server.same_origin:
            return super().do_GET()
        self.server.calls.append(self.path)
        if 'Cookie' in self.headers or 'Authorization' in self.headers:
            return self.send_error(403)
        body = b''.join(_SCRIPTS.values())
        self.send_response(200)
        self.send_header('Content-Type', 'text/javascript')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Assets(BaseHTTPRequestHandler):
    def session_headers(self, key, case, origin):
        wildcard = case == 'classic-canvas-images-wildcard' and key == PANEL
        if case == 'classic-canvas-images-config-origin' and key == PANEL_CONFIG:
            origin = 'https://other.example.invalid'
        self.send_header('Access-Control-Allow-Origin', '*' if wildcard else origin)
        if not (case == 'classic-canvas-images-credentials' and key == PANEL_BOOKMARK):
            self.send_header('Access-Control-Allow-Credentials', 'true')
        rotate = {PANEL: 'paper', PANEL_IMAGE: 'ribbon'}
        if case in CONFIG_CASES:
            rotate.update({CANVAS_SCRIPT: 'script', PANEL_CONFIG: 'config'})
        if key in rotate:
            cookie = f'art={rotate[key]}; Path=/; Secure; HttpOnly; SameSite=None'
            if case == 'classic-canvas-images-domain':
                cookie += '; Domain=example.invalid'
            self.send_header('Set-Cookie', cookie)

    def partial_chunk(self, body):
        # HTTP/1.1 stream closed partway through a chunk. No Content-Length.
        self.protocol_version = 'HTTP/1.1'
        self.send_response(200)
        self.send_header('Content-Type', 'application/javascript')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(f'{len(body):x}\r\n'.encode() + body[:len(body) // 2])
        self.close_connection = True

    def log_message(self, *args):
        pass

    def reject(self, reason):
        # Keep unexpected URLs, header values and request bodies out of diagnostics.
        self.server.errors.append(reason)
        self.send_error(403)

    def do_GET(self):
        host = self.headers.get('Host', '').lower().removesuffix(':443')
        key = (host, self.path)
        case = self.server.case
        classic = case.startswith('classic')
        shell = classic or case == 'shell'
        scripts = DEFERRED_SCRIPTS if case == 'deferred' else _SCRIPTS
        if case in SECOND_PANEL_CASES:
            scripts = EVENT_SCRIPTS
        elif case in STORAGE_LAZY:
            scripts = _STORAGE_SCRIPTS
        elif case in LAZY_CASES:
            scripts = LAZY_SCRIPTS
        elif case in INTERACTIVE_CASES:
            scripts = INTERACTIVE_SCRIPTS
        elif shell:
            scripts = DYNAMIC_SCRIPTS if case.startswith('classic-dynamic') else SHELL_SCRIPTS
        # Serve the same component from two origins, but always record the
        # actual host and require the new origin to start without a cookie.
        if case == SWITCH_BOOKMARK and key in SWITCH_ASSETS:
            key = (PANEL[0], self.path)
        overlay = case.startswith('classic-overlay') and key in OVERLAY_ASSETS
        image_paths = CONFIG_ASSETS if case in CONFIG_CASES else CANVAS_IMAGE_ASSETS
        image_session = case.startswith('classic-canvas-images') and key in image_paths
        canvas = image_session or (case.startswith('classic-canvas') and key in CANVAS_ASSETS)
        panel = overlay or canvas or (key in (PANEL, PANEL_IMAGE) and
                                     (case == 'classic-dynamic-panel' or case.startswith('classic-panel-')))
        if key not in scripts and not panel:
            return self.reject('unexpected asset request')
        if key == LAZY_SCRIPT and self.server.login_calls[-1:] != ['/api/config']:
            return self.reject('lazy script requested outside its configuration callback')
        self.server.calls.append((host, self.path))
        expected = []
        if image_session and case in CONFIG_CASES:
            # A new login starts empty. Only a subsequent page inside the
            # very same visit can present the previous page's final value.
            current = {CANVAS_SCRIPT: 'paper', PANEL_CONFIG: 'script',
                       PANEL_IMAGE: 'config', PANEL_BOOKMARK: 'ribbon'}
            if case == CONTINUE_BOOKMARK and self.server.calls.count(PANEL) == 2:
                current[PANEL] = 'ribbon'
            if key in current:
                expected = ['art=' + current[key]]
        elif image_session and key != PANEL:
            expected = ['art=ribbon' if key == PANEL_BOOKMARK else 'art=paper']
        if self.headers.get_all('Cookie', []) != expected:
            return self.reject('missing, stale or unexpected asset cookie')
        if any(name in self.headers for name in ('Cookie2', 'Authorization',
                                                 'Proxy-Authorization', 'Transfer-Encoding')) or (
                self.headers.get('Content-Length', '0') != '0'):
            return self.reject('credentials or body sent to asset origin')
        origin = self.server.origin
        if classic and 'Referer' in self.headers:
            return self.reject('referrer sent to asset origin')
        cors = panel or not shell or self.path == '/part-4.js' or key == LAZY_SCRIPT
        if self.headers.get_all('Origin', []) != ([origin] if cors else []):
            return self.reject('incorrect request origin')
        if panel:
            kind = 'text/html' if key == PANEL else 'image/png'
            if image_session and key == PANEL_CONFIG:
                kind = 'text/html' if case == 'classic-canvas-images-config-mime' else 'application/json'
                page_path = PANEL_IMAGE[1]
                if case == 'classic-canvas-images-config-path':
                    page_path = 'https://assets.example.invalid/panel/image.png'
                body = json.dumps({'paper': page_path, 'ribbons': PANEL_BOOKMARK[1]}).encode()
            elif image_session and key == PANEL_IMAGE:
                # A second visit gets a JPEG at the same URL. The decoder
                # must use the actual response rather than a cached suffix.
                jpeg = case == 'classic-canvas-images-reopen'
                if jpeg:
                    kind = 'image/jpeg'
                body = _bookmark_image(False, jpeg=jpeg)
                if case == 'classic-canvas-images-corrupt':
                    body = body[:32]
            elif image_session and key == PANEL_BOOKMARK:
                body = _ribbons_png()
            elif canvas:
                page, script = _canvas_assets(case, origin, host)
                if key == PANEL:
                    body = page
                else:
                    body = script
                    kind = 'application/javascript'
            elif overlay and key == PANEL:
                body = _OVERLAY_PAGE
                if case == 'classic-overlay-origin':
                    body = body.replace(b'/panel/bookmark.png', b'https://assets.example.invalid/panel/bookmark.png')
                if case in ('classic-overlay', 'classic-overlay-digest'):
                    digest = base64.b64encode(hashlib.sha256(_OVERLAY_SCRIPT).digest())
                    body = body.replace(b'<script defer', b'<script integrity="sha256-' + digest + b'" defer')
            elif overlay and key == PANEL_SCRIPT:
                body = _OVERLAY_SCRIPT
                if (getattr(self.server, 'cut_preview', False) and
                        self.server.calls.count(key) == 1):
                    return self.partial_chunk(body)
                kind = 'application/javascript'
                if case == 'classic-overlay-digest':
                    body += b'\n/* modified in transit */'
                if case == 'classic-overlay-parent':
                    body += b'\ntry { void window.parent.document.cookie; } catch (_) {}'
                elif case == 'classic-overlay-write':
                    body += b"\ntry { document.cookie='panel=attempt'; } catch (_) {}"
                elif case == 'classic-overlay-storage-local':
                    body += b"\nvoid window.localStorage.length;"
                elif case == 'classic-overlay-storage-session':
                    body += b"\nvoid sessionStorage.length;"
            elif overlay:
                body = _bookmark_image(key == PANEL_BOOKMARK, case == 'classic-overlay-size')
            elif key == PANEL:
                body = b'<img alt="test" src="/panel/image.png">'
                if case == 'classic-panel-active':
                    body += b'<script>throw Error()</script>'
            else:
                body = _challenge_png()
            self.send_response(200)
            self.send_header('Content-Type', kind)
            if image_session:
                self.session_headers(key, case, origin)
            else:
                self.send_header('Access-Control-Allow-Origin', 'https://other.invalid'
                                 if case == 'classic-panel-cors' else origin)
            if case == 'classic-panel-xfo':
                self.send_header('X-Frame-Options', 'DENY')
            if case == 'classic-overlay-cookie' and key == PANEL:
                self.send_header('Set-Cookie', 'panel=attempt; Secure; HttpOnly')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/part-0.js' and (case == 'classic-interrupted' or
                (case == 'classic-drop' and self.server.calls.count(key) == 1)):
            # Close before the status line, without serving any script.
            self.close_connection = True
            return
        body = scripts[key]
        if case in NAV_SUCCESS:
            if self.path == '/part-0.js':
                body += _NAV_CHECK + _NAV_OBSERVER
            if self.path == '/part-6.js':
                body = b'if (sessionStorage.step !== "mounted") throw Error();' + body
        if case == 'classic-dynamic-bootstrap':
            body = _bootstrap_script(key, body)
        if self.path == '/part-0.js':
            if case in WINDOW_STEPS:
                body += _window_script(case)
            elif case == 'classic-dynamic-storage-quota':
                body += _STORAGE_QUOTA
            elif case == 'classic-dynamic-storage-bundle':
                body += _STORAGE_START + _widget_bundle(3800)
        if self.path == '/part-6.js':
            if case == 'classic-dynamic-storage-bundle':
                body = _STORAGE_READ + body
            elif case == STORAGE_UNCAUGHT:
                # The form already exists. An unhandled quota error must
                # still discard it without submitting or changing accounts.
                body += b"\nlocalStorage.setItem('x', 'a'.repeat(16384));"
        if case in _PADDED_LENGTHS:
            index = list(DYNAMIC_SCRIPTS).index(key)
            if case == 'classic-dynamic-large' and index == 0:
                body = _widget_bundle(1024) + body
            sizes = _PADDED_LENGTHS[case]
            if index < len(sizes):
                padding = sizes[index] - len(body) - 4
                assert padding >= 0
                body += b'/*' + b' ' * padding + b'*/'
        if (case == 'classic-chunked' and self.path == '/part-6.js'
                and self.server.calls.count(key) == 1):
            return self.partial_chunk(body)
        if case == 'classic-range' and self.path == '/part-6.js':
            body = b'''
                const settings = JSON.parse(document.querySelector('#pageConfig').textContent);
                if (location !== window.location || location !== document.location ||
                    location.hostname !== "login.example.invalid" || location.protocol !== "https:" ||
                    location.host !== location.hostname + ":" + location.port ||
                    location.pathname !== settings.path || location.search || location.hash ||
                    location.href !== window.origin + location.pathname) throw Error();
                window.addEventListener("load", () => queueMicrotask(() => setTimeout(() => {
                    if (document.readyState !== "complete") throw Error();
            ''' + body + b'\n}, 5)), {once:true});'
        if case == 'classic-interactive-xhr' and self.path == '/part-6.js':
            original = b"fetch('/signin', {method:'POST', body:new URLSearchParams(new FormData(e.target))});"
            assert body.count(original) == 1
            body = body.replace(original, b'''
                const submit = new XMLHttpRequest();
                submit.open('POST', '/signin');
                submit.send(new URLSearchParams(new FormData(e.target)));''')
        if self.path == '/part-6.js':
            if case == 'classic-cookie-protected':
                # The original form is usable, but this write tries to
                # override the existing HttpOnly preflight ticket.
                body += b"\ndocument.cookie='visit=override; Path=/api; Secure';"
            elif case == 'classic-submit-origin':
                body += b"""
                form.onsubmit = e => {
                    e.preventDefault();
                    fetch('//other.invalid/submit', {method:'POST',
                        body:new URLSearchParams(new FormData(e.target))});
                };"""
        if self.path == '/form.js':
            if self.server.case == 'tampered':
                body += b'\n/* changed */\n'
            elif self.server.case == 'cors':
                origin = 'https://other.invalid'
        if case == 'classic-cors' and self.path == '/part-4.js':
            origin = 'https://other.invalid'
        if key == LAZY_SCRIPT:
            if case == 'classic-dynamic-lazy-cors':
                origin = 'https://other.invalid'
            elif case == 'classic-dynamic-lazy-integrity':
                body += b'\n/* changed */\n'
        self.send_response(200)
        if not classic or cors:
            self.send_header('Access-Control-Allow-Origin', origin)
        if case == 'classic-corp' and self.path == '/part-0.js':
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        elif classic and self.path == '/part-1.js':
            self.send_header('Cross-Origin-Resource-Policy', 'cross-origin')
        self.send_header('Content-Type', 'application/javascript; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        truncate = ((case == 'classic-truncated' and self.path == '/part-6.js') or
                    (case == 'classic-dynamic-lazy-truncated' and key == LAZY_SCRIPT) or
                    (case == 'classic-dynamic-lazy-exhausted' and self.path in ('/part-0.js', '/lazy.js')))
        if truncate and self.server.calls.count(key) == 1:
            body = body[:len(body) // 2]
            self.close_connection = True
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError):
            # The client can reject a declared length before reading its body.
            if case not in BOOTSTRAP_FAILURES or len(self.server.calls) != BOOTSTRAP_FAILURES[case]:
                raise

    def do_POST(self):
        self.reject('unexpected asset POST')


def _asset_context(certs):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        (directory / 'extensions.cnf').write_text(
            'subjectAltName=' + ','.join('DNS:' + host for host in ASSET_HOSTS) + '\n'
            'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n'
            'subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n')

        def openssl(*args):
            subprocess.run(['openssl', *args], cwd=directory, check=True, timeout=15,
                           stdin=subprocess.DEVNULL, capture_output=True)

        openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=assets.example.invalid',
                '-keyout', 'assets.key', '-out', 'assets.csr')
        # Under load the emulated 3.0 clocks can lag the host by a minute.
        # Allow for drift on this one disposable leaf, without changing the
        # guest clock, CA serial or any client's TLS validation.
        start = datetime.now(timezone.utc) - timedelta(minutes=15)
        (directory / 'index').touch()
        (directory / 'serial').write_text(secrets.token_hex(16) + '\n')
        (directory / 'ca.cnf').write_text(
            '[ca]\ndefault_ca=fixture\n[fixture]\ndatabase=index\nserial=serial\n'
            'new_certs_dir=.\ndefault_md=sha256\npolicy=subject\n[subject]\ncommonName=supplied\n')
        openssl('ca', '-config', 'ca.cnf', '-batch', '-notext', '-in', 'assets.csr',
                '-cert', certs / 'ca.crt', '-keyfile', certs / 'ca.key',
                '-startdate', start.strftime('%Y%m%d%H%M%SZ'), '-days', '1',
                '-extfile', 'extensions.cnf', '-out', 'assets.crt')
        ctx.load_cert_chain(directory / 'assets.crt', directory / 'assets.key')
    return ctx


@contextmanager
def _serve(handler, ctx):
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.calls = []
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def multi_site(certs: Path):
    """Forward guest port 443 to assets.server_port and the login port unchanged."""
    certs = certs.resolve(strict=True)
    primary = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    primary.load_cert_chain(certs / 'site.crt', certs / 'site.key')
    with _serve(_MultiAccount, primary) as tls, _serve(_Assets, _asset_context(certs)) as assets:
        tls.case = 'engine'
        tls.deferred = False
        tls.classic = ''
        tls.errors = []
        tls.replace = False
        tls.rechecks = []
        secure = f'https://login.example.invalid:{tls.server_port}'
        assets.origin = secure
        assets.login_calls = tls.calls
        assets.case = 'valid'
        assets.errors = []
        yield tls, secure, assets
