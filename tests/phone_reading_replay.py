"""Phone-only sessions and two explicit chapter transfers on disposable emulators.

Use ../Legado-plus-for-Android/assistant/check.sh --lab and the site-cookie fixture worker.
KL_PLUS_LAB=1 KL_TEST_PHONE_SHELF=1 checks public references and independent reading.
KL_TEST_READING_GENERIC=1 uses a direct HTTPS source, manual link entry
and leaving the app instead of following a link and tapping stop.
No real devices, real accounts, or external websites. Never save a pairing QR.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler
from io import BytesIO
import json
import os
import re
import secrets
import shlex
import ssl
import time
from urllib.parse import urlsplit

from PIL import Image

from android_companion_replay import (LAB, PACKAGE, adb, check_companion_activity, control, reverse,
                                      start_pair, verify_emulator, verify_stopped, website)
import phone_shelf_replay as shelf
from browser_authorize_simulator import (LOGIN, SCREENS, ApprovalSite, arguments, check, code_spec,
                                         forward, guest, polling_spec, replay, request, site_sample)


class Chapters(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def page(self, body, status=200, *, cookie=None):
        html = ('''<!doctype html><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <link rel="icon" href="data:,"><style>
            body{margin:16px;color:#15221e;font:18px/1.7 sans-serif}
            h1{font-size:25px}a,button{display:block;border:0;border-radius:10px;text-align:center;
            width:100%;font-size:18px;line-height:64px;color:white;text-decoration:none}
            button{background:#184c39}a{background:#195249}</style>''' + body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(html)))
        self.send_header('Cache-Control', 'no-store')
        if cookie:
            self.send_header('Set-Cookie', cookie + '; Secure; HttpOnly; SameSite=Lax; Path=/read/')
        if status == 303:
            self.send_header('Location', '/read/1')
        self.end_headers()
        self.wfile.write(html)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        if (self.path != '/signin' or self.headers.get('Host') != self.server.host
                or body != b'account=fake-reader' or self.server.allowed):
            return self.page('拒绝登录', 403)
        self.server.allowed = True
        self.page('', 303, cookie='reading=' + self.server.token + '; Max-Age=120')

    def do_GET(self):
        if self.headers.get('Host') != self.server.host:
            return self.page('', 403)
        if self.path == ('/standalone' if self.server.generic else LOGIN):
            return self.page('''<main><h1>海岛书库</h1>
                <form method="post" action="/signin">
                <p>登录表单内容不可发送</p>
                <button name="account" value="fake-reader">使用虚构账号登录</button>
                </form></main>''')
        if self.path not in ('/read/1', '/read/2'):
            return self.page('', 404)
        if not self.server.allowed or self.headers.get('Cookie') != 'reading=' + self.server.token:
            return self.page('请先登录', 401)
        self.server.reads.append(self.path)
        if self.server.shelf:
            return self.page(f'''<main id="shelf"><h1>我的书架</h1>
                <button onclick="openPage('detail', '/page/{shelf.BOOK}')">查看详情</button>
                <ul><li><a href="/page/{shelf.BOOK}?secret=private-query">{shelf.TITLE}</a>
                <a href="/reader/{shelf.CHAPTER}2#ignored">继续阅读</a></li>
                <li><a href="/page/{shelf.OTHER}">{shelf.TITLE}</a>
                <a href="/reader/123">第一章</a></li></ul>
                <a href="https://other.invalid/page/8899">其他站点</a>
                <div hidden><a href="/page/999">隐藏内容</a></div></main>
                <main hidden id="detail"><h1>{shelf.TITLE}</h1>
                <button onclick="openPage('chapter', '/reader/{shelf.CHAPTER}2')">进入阅读</button>
                <a href="/reader/123">第一章</a></main>
                <main hidden id="chapter"><header>
                <a href="/page/{shelf.BOOK}">{shelf.TITLE}</a></header>
                <button onclick="openPage('shelf', '/read/1')">回书架</button>
                <aside><a href="/page/999">推荐书</a></aside></main>
                <script>function openPage(id, path) {{
                    history.replaceState(null, '', path);
                    document.querySelectorAll('main').forEach(m => m.hidden = m.id !== id);
                }}</script>''')
        first = self.path == '/read/1'
        chapter = '第一章' if first else '第二章'
        # Test both semantic and class-based layouts, including a chapter
        # created dynamically and another using line breaks instead of <p>.
        root = 'article' if first else 'main'
        attrs = ''
        if self.server.generic:
            root = 'div'
            attrs = ' itemprop="articleBody"' if first else ' class="chapter-content"'
        if first:
            body = ''.join(
                f'<p>第一章正文 第{i}段。海风吹过小岛，远处的灯塔亮起了灯。</p>' for i in range(1, 81))
            if not self.server.generic:
                body = '<a href="/read/2" rel="next">阅读下一章</a>' + body
        elif self.server.generic:
            body = '<br>'.join(f'第二章正文 第{i}段。清晨潮水退去，白帆驶向天边。' for i in range(1, 81))
        else:
            body = '''<script>for (let i = 1; i <= 80; ++i) {
                const p = document.createElement('p');
                p.textContent = '第二章正文 第' + i + '段。清晨潮水退去，白帆驶向天边。';
                document.querySelector('main').appendChild(p);
            }</script>'''
        content = f'''<{root}{attrs}><h1>海岛来信 {chapter}</h1>
            <span hidden>不可见内容</span><div style="display:none">不可见内容</div>
            {body}</{root}>'''
        if self.server.generic and not first:
            content = f'<div class="reader-content">{content}</div>'
        self.page(content, cookie=None if first else 'reading=; Max-Age=0')


def check_activity():
    check_companion_activity('ReadingActivity')


def site_button(color, *, tap):
    """Guard against stale frames and WebView's incomplete accessibility tree."""
    until = time.monotonic() + 10
    while time.monotonic() < until:
        frame = Image.open(BytesIO(adb('exec-out', 'screencap', '-p')))
        width, height = frame.size
        pixels = frame.load()
        rows = [y for y in range(height)
                if all(pixels[width*x//10, y][:3] == color for x in (2, 3, 7, 8))]
        if len(rows) >= height//30:
            check_activity()
            if tap:
                adb('shell', 'input', 'tap', str(width//2), str((rows[0]+rows[-1])//2))
            return
        time.sleep(.2)
    raise AssertionError('missing local reading site button')


def open_second_chapter(site):
    control('打开链接', tap=True)
    control('打开')
    check_activity()
    wrong = 'https://other.invalid/read/2'
    adb('shell', 'input', 'text', wrong)
    control('打开', tap=True)
    control('请使用已核对网站的 HTTPS 链接')
    check(site.reads == ['/read/1'], 'cross-site URL not rejected')
    check_activity()
    adb('shell', 'input', 'keyevent', 'KEYCODE_MOVE_END', *(['KEYCODE_DEL'] * len(wrong)))
    adb('shell', 'input', 'text', site.origin + '/read/2')
    control('打开', tap=True)


def wait_for_page(site, number):
    until = time.monotonic() + 8
    while len(site.reads) < number and time.monotonic() < until:
        time.sleep(.12)
    check(site.reads == ['/read/1', '/read/2'][:number], 'missing protected page')
    time.sleep(.45)


def pair(client, run, path, job, site, evidence, heartbeat):
    def wait_for(name, timeout):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if job.done():
                job.result()
                raise AssertionError('Kindle UI exited early')
            if run(f'cd {path}; if test -f {name}; then echo ready; fi'):
                return
            time.sleep(.25)
        raise AssertionError('missing Kindle marker ' + name)

    def capture(name):
        if evidence:
            (evidence / (name+'.png')).write_bytes(adb('exec-out', 'screencap', '-p'))

    wait_for('portal.txt', 60)
    qr = run(f'cd {path}; cat portal.txt; rm portal.txt').decode('ascii').strip()
    check(re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/#read1\.[A-Za-z0-9_-]{43}', qr),
          'expected loopback QR for reading')
    port = urlsplit(qr).port
    with forward(client, port), reverse(port):
        with closing(HTTPConnection('127.0.0.1', port, timeout=6)) as conn:
            conn.request('POST', '/reading', b'{"op":"start","seq":1}',
                         {'Origin': f'http://127.0.0.1:{port}', 'Content-Type': 'application/octet-stream'})
            check(400 <= conn.getresponse().status < 500, 'accepted a plaintext reading request')
        start_pair(qr)
        control('打开阅读网站', tap=True)
        site_button((24, 76, 57), tap=False)
        if site.shelf:
            control('同步书目', tap=True)
            control('补填书目')
            if heartbeat:
                # Browser.webTarget maps only the lab's HTTPS guest to localhost.
                rendered = f'https://localhost:{site.server_port}'
                for field, value in [('完整书名', 'ManualBook'),
                                     ('书籍详情链接', rendered + '/page/123456'),
                                     ('读到的章节链接（选填）', rendered + '/reader/234567')]:
                    control(field, tap=True)
                    check_activity()
                    adb('shell', 'input', 'text', value)
                capture('manual')
                control('核对书目', tap=True)
                time.sleep(.45)
                capture('manual-check')
                control('ManualBook\n书号尾号 23456  ·  含章节位置')
            control('取消', tap=True)
            site_button((24, 76, 57), tap=True)
            wait_for_page(site, 1)
            if os.environ.get('KL_TEST_PHONE_PAGES') == '1':
                for mode in ('仅书目','含章节位置'):
                    site_button((24, 76, 57), tap=True)
                    time.sleep(.5)
                    control('同步书目', tap=True)
                    time.sleep(.45)
                    capture('detail' if mode=='仅书目' else 'chapter')
                    control('海岛来信\n书号尾号 67890  ·  '+mode)
                    control('取消', tap=True)
                site_button((24, 76, 57), tap=True)
                time.sleep(.5)
            control('同步书目', tap=True)
            control('选择书目 · 最多 8 本')
            control('取消', tap=True)
            run(f'cd {path}; test ! -e review.ready && test ! -e state/kindle-shelf.json')
            control('同步书目', tap=True)
            control('海岛来信\n书号尾号 67890  ·  含章节位置', tap=True)
            control('海岛来信\n书号尾号 67891  ·  仅书目', tap=True)
            time.sleep(.3)
            capture('preview')
            control('发送到 Kindle', tap=True)
            control('请在 Kindle 上确认')
            capture('sent')
            wait_for('review.ready', 20)
            adb('shell', 'am', 'force-stop', PACKAGE)
            verify_stopped()
            run(f'cd {path}; test ! -e state/kindle-shelf.json && touch phone.stopped')
            check(b'phone reading passed' in job.result(timeout=75), 'native import failed')
            verify_stopped()
            state = run(f'cd {path}; for item in state private runtime mem cache progress; do '
                        'if test -e "$item"; then find "$item" -type f -exec cat {} \\;; fi; done')
            for private in (site.token, qr.split('.')[-1], 'private-query', '隐藏内容', '其他站点'):
                check(private.encode() not in state, 'unexpected private data')
            return
        control('发送本章', tap=True)
        control('本页未找到可发送的正文')
        check(not site.allowed and not site.reads, 'unexpected login before user action')
        site_button((24, 76, 57), tap=True)
        wait_for_page(site, 1)
        for number in (1, 2):
            if number == 2:
                if heartbeat:
                    # Longer than the server's 35 s idle timeout. Android must
                    # keep the session alive without repeating the scan.
                    print('Checking 37 s of foreground reading without a transfer', flush=True)
                    time.sleep(37)
                if site.generic:
                    open_second_chapter(site)
                else:
                    site_button((25, 82, 73), tap=True)
                wait_for_page(site, 2)
            control('发送本章', tap=True)
            control('确认发送')
            capture(f'phone-review-{number}')
            check(not run(f'cd {path}; if test -f chapter{number}.ok; then echo early; fi'),
                  'chapter sent without approval')
            control('确认发送', tap=True)
            control('已发送本章')
            wait_for(f'chapter{number}.ok', 18)
            capture(f'phone-sent-{number}')
        if site.generic:
            check_activity()
            adb('shell', 'input', 'keyevent', 'KEYCODE_HOME')
        else:
            control('停止辅助', tap=True)
        check(b'phone reading passed' in job.result(timeout=18), 'missing native reading assertions')
        with closing(HTTPConnection('127.0.0.1', port, timeout=4)) as conn:
            try:
                conn.request('POST', '/reading')
                conn.getresponse()
            except ConnectionError:
                pass
            else:
                raise AssertionError('reading listener still running after stop')
    # Scan only this fixture's isolated guest state. Neither its data nor
    # the session secret is sent to a process argument, log or evidence file.
    state = run(f'cd {path}; for item in state private runtime mem cache; do '
                'if test -e "$item"; then find "$item" -type f -exec cat {} \\;; fi; done')
    for private in (site.token, qr.split('.')[-1], '第一章正文', '第二章正文'):
        check(private.encode() not in state, 'reading data persisted after stop')


def exercise(args):
    verify_emulator()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with replay(ApprovalSite) as (server, origin), website(Chapters, server) as site, \
            guest(args.port, args.key, [(server.server_port, server.server_port)]) as (client, run):
        site.token = secrets.token_hex(16)
        site.reads = []
        site.generic = os.environ.get('KL_TEST_READING_GENERIC') == '1'
        site.shelf = os.environ.get('KL_TEST_PHONE_SHELF') == '1'
        check(not site.shelf or (not site.generic and PACKAGE=='org.legado.plus.lab'), 'use the isolated Plus lab')
        context = ssl.create_default_context(cafile=str(LAB / 'ca.crt'))
        with closing(HTTPSConnection('localhost', site.server_port, context=context, timeout=5)) as conn:
            conn.request('GET', '/read/1')
            check(conn.getresponse().status == 401, 'fixture served chapter without authentication')
        print(run('uname -r; cat /etc/prettyversion.txt').decode().strip(), flush=True)
        path = run('umask 077; mktemp -d /dev/shm/kl-reading-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-reading-[A-Za-z0-9]+', path), 'unexpected guest directory')
        try:
            for name, file in [('ui', args.ui), ('worker', args.worker), ('font', args.font)]:
                run(f'cd {path}; cat >{name}; chmod 700 {name}', file.read_bytes())
            if args.layouts:
                for width, height, ppi in SCREENS:
                    for w, h in [(width, height), (height, width)]:
                        out = run(f'cd {path}; ulimit -c 0; KL_TEST_ASSIST_LAYOUT=1 '
                                  f'./ui font unused unused {w} {h} {ppi} unused unused')
                        check(f'layout {w}x{h} passed'.encode() in out, 'layout check missing')
                print(2 * len(SCREENS), 'portrait and landscape layouts passed', flush=True)
            env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
                   f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
            cmd = client + [f'{env} {path}/worker {path}/state']
            rows = [site_sample(args.sample, origin, site.origin), code_spec(origin), polling_spec(origin)]
            if site.shelf:
                rows[0] = shelf.fixture(args.sample, site.origin)
                env += ' KL_TEST_PHONE_SHELF=1'
            if site.generic:
                row = code_spec(origin)
                row.pop('loginUi')
                row.update(bookSourceName='海岛书库', bookSourceUrl=origin + '/island',
                           loginUrl=site.origin + '/standalone')
                rows.append(row)
                env += ' KL_TEST_READING_GENERIC=1'
            names = request(cmd, 'import', sources=rows)['result']['files']
            check(len(names) == len(rows), 'missing test sources')
            primary = names[3] if site.generic else names[0]
            size = ' '.join(map(str, args.screen))
            command = (f'cd {path}; ulimit -c 0; unset KL_UPLOAD_FIREWALL; echo $$ > ui.pid; '
                       f'exec env {env} KL_TEST_READING=1 '
                       f'{path}/ui {path}/font {path}/worker {path}/state {size} '
                       f'{shlex.quote(primary)} {shlex.quote(names[2])} unused {shlex.quote(names[1])}')
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(run, command, timeout=180)
                try:
                    pair(client, run, path, job, site, args.evidence, args.layouts)
                finally:
                    if not job.done():
                        # Avoid waiting for the native test's full pairing timeout
                        # when the phone emulator has already failed an assertion.
                        run(f'cd {path}; if test -s ui.pid; then pid=$(cat ui.pid); '
                            'if test "$(readlink /proc/$pid/exe)" = "$PWD/ui"; then '
                            'kill -TERM "$pid" || true; fi; fi')
            check(not server.calls, 'unexpected website verification or authorization exchange')
            if site.shelf:
                saved = json.loads(run(f'cat {path}/state/kindle-shelf.json'))
                toc = shelf.verify(cmd, primary, saved)
                ident = saved[0]['id']
                check(re.fullmatch('[0-9a-f]{32}', ident), 'invalid shelf key')
                position = json.loads(run(f'cat {path}/progress/{ident}.json'))
                assert position['chapter']==toc[1]['url'] and position['offset']==0
                verify_stopped()
                check(site.reads==['/read/1'], 'phone fetched other chapters')
                print('PASS phone closed before approval, correct edition and chapter, next chapter on Kindle alone')
                return
            mode = 'direct link, background stop' if site.generic else 'sample, manual stop'
            print(f'Phone-only fixture ({mode}): login, blocked form, two approved chapters, native paging passed')
        finally:
            if args.evidence:
                for frame in ('connected', 'first', 'second', 'stopped', 'review', 'import'):
                    file = f'reading-{frame}.pgm'
                    pgm = run(f'cd {path}; if test -s {file}; then cat {file}; fi')
                    if pgm:
                        (args.evidence / file).write_bytes(pgm)
            run(f'rm -rf {path}')


if __name__ == '__main__':
    exercise(arguments(__doc__, companion=True))
