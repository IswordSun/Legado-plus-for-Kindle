"""Site-scoped login replay. Use only an isolated worker built with the fixture CA."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import tempfile
from threading import Thread
from time import sleep
from urllib.parse import parse_qs, urlsplit

from source_phone_replay import PhoneSite, handoff, interactive, make_sources, phone_sample, replay, request, submit


LOGIN = '/main/writer/login'
PRIVATE = (b'local-secret', b'test@example.invalid', b'csrf-only-in-worker', b'preflight-ticket',
           b'step-two-hidden', b'challenge-step-two', b'05769128')
PROFILE = b'profile-for-me-only'

# Only a JavaScript-capable navigator can create these controls. The source
# button and its identity check are unchanged from the form-mode fixture.
ENGINE_LOGIN = '''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>书源登录测试</title>
<style>
body { margin:0; background:white; color:black; font:24px sans-serif; }
h1 { margin:60px 0 0; text-align:center; font-size:34px; }
input,button { position:absolute; left:80px; width:440px; height:64px;
               box-sizing:border-box; padding:0 16px; border:2px solid #555;
               border-radius:10px; font:24px sans-serif; background:white; color:black; }
input[type=email] { top:148px; }
input[type=password] { top:228px; }
button { top:308px; color:white; background:black; border-color:black; }
input:focus { outline:3px solid black; }
</style></head><body><h1>书源登录测试</h1><script>
const form = document.createElement('form');
form.action = '/signin';
form.method = 'post';
form.autocomplete = 'off';
function field(name, type, label) {
    const node = document.createElement('input');
    node.name = name;
    node.type = type;
    if (type === 'hidden') node.value = label;
    else {
        node.placeholder = label;
        node.setAttribute('aria-label', label);
        node.required = true;
    }
    form.appendChild(node);
}
field('csrf', 'hidden', 'csrf-only-in-worker');
field('email', 'email', '邮箱');
field('password', 'password', '密码');
const button = document.createElement('button');
button.type = 'submit';
button.textContent = '登录';
form.appendChild(button);
document.body.appendChild(form);
</script></body></html>'''

ENGINE_WELCOME = '''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>登录完成</title></head>
<body style="margin:0;background:white;text-align:center;font:24px sans-serif">
<h1 style="background:black;color:white;font-size:40px;margin:188px 80px 32px;padding:24px">
登录完成</h1><p>请点击下方「已登录」</p></body></html>'''


class Account(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def page(self, html, status=200, cookies=(), location=None):
        body = html.encode()
        self.send_response(status)
        for value in cookies:
            self.send_header('Set-Cookie', value)
        if location:
            self.send_header('Location', location)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.server.calls.append(self.path)
        fields = parse_qs(self.rfile.read(int(self.headers.get('Content-Length', 0))).decode())
        if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
            return self.page('拒绝登录', 415)
        if self.path == '/verify' and self.server.case == 'otp':
            # The second form has a new hidden value. Do not resubmit the
            # username, password, first challenge or the unclicked button.
            if (fields != {'csrf': ['step-two-hidden&next'], 'code': ['05769128'], 'confirm': ['login']}
                    or self.headers.get_all('Cookie') != ['step=challenge-step-two']):
                return self.page('拒绝验证', 401)
            return self.page('', 303, [
                'step=; Path=/verify; Max-Age=0; Secure; HttpOnly',
                'sid=other-value==; Path=/; Secure; HttpOnly',
                'profile=profile-for-me-only; Path=/me; Secure; HttpOnly',
            ], '/welcome')
        if (self.path != '/signin'
                or fields.get('csrf') != ['csrf-only-in-worker']
                or fields.get('email') != ['test@example.invalid']
                or fields.get('password') != ['local-secret']
                or 'challenge=preflight-ticket' not in self.headers.get('Cookie', '')):
            return self.page('拒绝登录', 401)
        case = self.server.case
        if case == 'otp':
            return self.page('''<!doctype html><title>两步验证</title>
                <form method="post" action="verify">
                <input type="hidden" name="csrf" value="step-two-hidden&amp;next">
                <input type="number" name="code" aria-label="验证码" required>
                <button name="confirm" value="login">确认</button>
                <button name="resend" value="again">重新发送</button>
                </form>''', cookies=['challenge=; Path=/signin; Max-Age=0; Secure; HttpOnly',
                                     'step=challenge-step-two; Path=/verify; Secure; HttpOnly'])
        key, value = ('sessionid', 'fake-pair-01') if self.server.sample else ('sid', 'other-value==')
        if case == 'empty':
            value = 'empty-user'
        cookies = ['challenge=; Path=/signin; Max-Age=0; Secure; HttpOnly']
        if case != 'missing':
            age = '; Max-Age=0' if case == 'expired' else ''
            cookies.append(f'{key}={value}; Path=/; Secure; HttpOnly{age}')
        location = self.server.other+'/escape' if case == 'redirect' else '/welcome'
        self.page('', 303, cookies, location)

    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path in (LOGIN, '/connect'):
            self.server.sample = self.path == LOGIN
            if self.server.case == 'public-shell':
                return self.page(self.server.public_shell)
            if self.server.case in ('engine', 'engine-cross', 'engine-submit', 'engine-async'):
                login = ENGINE_LOGIN
                if self.server.case == 'engine-cross':
                    login = login.replace("'/signin'", "'https://other.invalid/signin'")
                if self.server.case == 'engine-submit':
                    login = login.replace('</script>', "form.addEventListener('submit', () => {});</script>")
                if self.server.case == 'engine-async':
                    login = login.replace('<script>', '<main id="root"></main><script>').replace(
                        'document.body.appendChild(form);',
                        '''</script><script>
                        document.addEventListener("DOMContentLoaded", () => Promise.resolve().then(() =>
                            document.getElementById("root").appendChild(form)));''')
                return self.page(login, cookies=[
                    # This persistent page cookie must never enter the saved
                    # login jar or the subsequent worker identity request.
                    'visit=preflight-ticket; Path=' + ('/api' if self.server.sample else '/me') +
                    '; Secure; HttpOnly',
                    'challenge=preflight-ticket; Path=/signin; Secure; HttpOnly'])
            if self.server.case == 'script':
                return self.page('<html><body><div id="app"></div><script src="/app.js"></script></body></html>')
            if self.server.case == 'dense':
                return self.page('<i></i>' * 5000 + '<form method="post"><input name="skip"></form>')
            alt = self.server.case in ('noscript', 'noscript-other')
            action = self.server.other+'/escape' if self.server.case in ('form', 'noscript-other') else '/signin'
            return self.page(f'''<!doctype html><html><head><title>网页登录</title></head>
                <body>{'<script src="/app.js"></script><noscript>' if alt else ''}
                <form method="post" action="{action}">
                <input type="hidden" name="csrf" value="csrf-only-in-worker">
                <label for="email">邮箱</label><input id="email" type="email" name="email" placeholder="邮箱" required>
                <label for="password">密码</label><input id="password" type="password" name="password" placeholder="密码" required>
                <button type="submit">登录</button>
                </form>{'</noscript>' if alt else ''}</body></html>''',
                cookies=['challenge=preflight-ticket; Path=/signin; Secure; HttpOnly'])
        if self.path == '/welcome':
            if self.server.case == 'engine':
                expected = 'sessionid=fake-pair-01' if self.server.sample else 'sid=other-value=='
                if self.headers.get_all('Cookie') != [expected]:
                    return self.page('错误的会话范围', 403)
                return self.page(ENGINE_WELCOME)
            if self.server.case == 'otp' and self.headers.get_all('Cookie') != ['sid=other-value==']:
                return self.page('错误的会话范围', 403)
            return self.page('<html><head><title>我的账户</title></head><body>欢迎</body></html>')
        values = self.headers.get_all('Cookie')
        status, data = 401, {}
        if self.path == '/api/user/info/v2' and values == ['sessionid=fake-pair-01']:
            status, data = 200, {'name': 'fixture'}
        elif self.server.case == 'otp':
            if self.path == '/me' and values == ['profile=profile-for-me-only; sid=other-value==']:
                status, data = 200, {'name': 'reader'}
            # Path=/me is not a match for /member, even though it is a prefix.
            if self.path == '/member' and values == ['sid=other-value==']:
                status, data = 200, {'name': 'public'}
        elif self.path == '/me':
            if values == ['sid=other-value==']:
                status, data = 200, {'name': 'reader'}
            elif values == ['sid=empty-user']:
                status = 200
            elif values == ['sid=redirect']:
                status = 302
            elif values == ['sid=echo-test']:
                status, data = 200, {'name': 'reader', 'debug': 'echo-test'}
        body = json.dumps({'data': data}).encode()
        self.send_response(status)
        if status == 302:
            self.send_header('Location', '/unexpected')
        self.send_header('Set-Cookie', 'sid=do-not-store; Path=/; Secure')
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def site_replay(certs, handler=Account):
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(certs/'site.crt', certs/'site.key')
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        server.calls = []
        server.case = 'valid'
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, f'https://login.example.invalid:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


def site_sample(path, origin, secure):
    row = phone_sample(path, origin)
    for key in ['loginUrl', 'jsLib']:
        row[key] = row[key].replace('fanqienovel.com', secure.split('//')[1])
    row['jsLib'] += '''
    var accountAndScan = java.ajax;
    java.ajax = function(target) {
        if (target.indexOf(''' + json.dumps(secure+'/api/user/info/v2,') + ''') === 0) {
            var opts = JSON.parse(target.substring(target.indexOf(',')+1));
            if (opts.headers.Cookie !== 'sessionid=KL_BOUND_SESSION') throw Error('bad reference');
            return localSend(target);
        }
        return accountAndScan(target);
    };
    '''
    return row


def device(command, fields, url, cancel=False, otp=False):
    # The application sees a native form and submits the visible fields only.
    # The worker keeps the hidden field, temporary cookie and session private.
    host = urlsplit(url).netloc
    with interactive(command, fields['source'], fields) as (child, ui, stream):
        size, = struct.unpack('>I', stream.read(4))
        assert 0x40000000 < size <= 0x40000000 + 1536
        prompt = json.loads(stream.read(size & 0x3fffffff))
        assert (prompt['mode'], prompt['host'], prompt['url']) == ('web', host, url)
        ui.sendall(b'device\n')
        count = 0
        while header := stream.read(4):
            size, = struct.unpack('>I', header)
            assert 0xc0000000 < size <= 0xc0000000 + 16 * 1024
            data = stream.read(size & 0x3fffffff)
            assert all(x not in data for x in PRIVATE)
            form = json.loads(data)
            assert form['host'] == host
            types = [item['type'] for item in form['items']]
            if count == 0:
                assert types == ['email', 'password', 'submit']
                answer = dict(index=2, values=['test@example.invalid', 'local-secret', ''])
            else:
                assert otp and count == 1
                assert types == ['number', 'submit', 'submit']
                assert [item['name'] for item in form['items']] == ['验证码', '确认', '重新发送']
                answer = dict(index=1, values=['05769128', '', ''])
            count += 1
            if cancel:
                ui.shutdown(socket.SHUT_WR)
                break
            packet = json.dumps(answer).encode()
            ui.sendall(struct.pack('>I', len(packet)) + packet)
        assert child.wait(timeout=10) == 0
        out, err = child.stdout.read(), child.stderr.read()
        assert all(value not in out + err for value in PRIVATE + (b'fake-pair-01', b'other-value==', PROFILE))
        if cancel:
            assert count == 1
        result = json.loads(out).get('result', {}).get('outcome')
        if result == 'authorized':
            assert count == (2 if otp else 1) and not cancel
        return result


def engine(command, fields, url):
    """Exercise the real browser side channel only against the isolated fixture."""
    site = urlsplit(url)
    assert site.scheme == 'https' and site.hostname == 'login.example.invalid'
    assert site.path in (LOGIN, '/connect') and not site.query and not site.fragment
    with interactive(command, fields['source'], fields) as (child, ui, stream):
        ui.settimeout(80)
        size, = struct.unpack('>I', stream.read(4))
        assert 0x40000000 < size <= 0x40000000 + 1536
        prompt = json.loads(stream.read(size & 0x3fffffff))
        assert prompt == {'mode': 'web', 'host': site.netloc, 'url': url}
        ui.sendall(b'device\n')

        def snapshot(first=False):
            header = stream.read(4)
            assert len(header) == 4, 'expected browser frame'
            size, = struct.unpack('>I', header)
            assert size in (0xc0000000 + 8, 0xc0000000 + 8 + 600 * 720)
            data = stream.read(size & 0x3fffffff)
            assert len(data) == size & 0x3fffffff
            magic, w, h = struct.unpack_from('>4sHH', data)
            assert magic == b'KLB1' and len(data) == 8 + w * h
            assert (w, h) == (600, 720) or (not first and (w, h) == (0, 0))
            return data[8:]

        def send(packet):
            ui.sendall(struct.pack('>I', len(packet)) + packet)

        page = snapshot(first=True)
        for packet in (b'poll', b'tap 300 180', b'text test@example.invalid',
                       b'tap 300 260', b'text local-secret', b'tap 300 340', b'poll'):
            if packet == b'poll':
                sleep(1.5)
            send(packet)
            page = snapshot() or page
        assert min(page) < 80 and max(page) > 180, 'blank login result'
        send(b'done')
        assert child.wait(timeout=35) == 0
        out, err = child.stdout.read(), child.stderr.read()
        assert all(value not in out + err for value in PRIVATE + (b'fake-pair-01', b'other-value=='))
        return json.loads(out)['result']['outcome']


def generic_site(origin, secure, other):
    row = make_sources(origin)[1]
    row.update(bookSourceUrl=origin+'/site-login', bookSourceName='独立站',
               loginUi=[dict(name=n, type='button', action=f+'()') for n, f in [
                   ('登录', 'connect'), ('检查', 'check'), ('其他端口', 'other'), ('未验证', 'skip'),
                   ('检查路径', 'scope')]],
               loginUrl='''@js:
        var site = ''' + json.dumps(secure) + ''';
        function connect() {
            cache.put('pending','temporary-'+'login-cache');
            cache.putMemory('private','temporary-'+'login-cache');
            cache.putFile('file','temporary-'+'login-cache');
            java.startBrowserAwait(site+'/connect','登录');
            return check();
        }
        function skip() { java.startBrowserAwait(site+'/connect','登录'); return true; }
        function check() {
            if (cookie.getCookie('unrelated.invalid')) return false;
            var pair = cookie.getCookie(site);
            if (pair !== 'sid=KL_BOUND_SESSION') return false;
            var body = java.ajax(site+'/me,'+JSON.stringify({headers:{Cookie:pair}}));
            if (JSON.parse(body).data.name !== 'reader') return false;
            source.setVariable('checked','yes');
            return true;
        }
        function other() {
            var pair = cookie.getCookie(site);
            if (pair !== 'sid=KL_BOUND_SESSION') throw Error('missing reference');
            var body = java.ajax(''' + json.dumps(other+'/other,') + '''+
                JSON.stringify({headers:{Cookie:pair}}));
            if (!body) return false;
            source.setVariable('unexpected','yes');
            return true;
        }
        function scope() {
            if (cookie.getCookie(site+'/me','profile') !== 'KL_BOUND_SESSION') return false;
            var pair = cookie.getCookie(site+'/member');
            if (pair !== 'sid=KL_BOUND_SESSION') return false;
            var body = java.ajax(site+'/member,'+JSON.stringify({headers:{Cookie:pair}}));
            if (JSON.parse(body).data.name !== 'public') return false;
            source.setVariable('scopeChecked','yes');
            return true;
        }
    ''')
    return row


def verify(cmd, root, origin, server, secure, sample, other, engine_only=False):
    server.other = other

    def run(op, **fields):
        reply = request(cmd, op, **fields)
        assert reply['ok'], (op, reply.get('error'))
        return reply['result']

    def add(row):
        source, = run('import', sources=row)['files']
        return source, run('source_login', source=source, action='open')

    auth = root/'private'

    def check_storage(value, copies):
        found = []
        for file in root.rglob('*'):
            if file.is_file():
                data = file.read_bytes()
                assert b'do-not-store' not in data
                assert all(secret not in data for secret in PRIVATE)
                if value in data:
                    assert file.parent == auth and file.name.startswith('authorization-')
                    assert data.count(value) == 1
                    found.append(file)
        assert len(found) == copies
        return found

    if engine_only:
        server.case = 'engine'
        cases = [(generic_site(origin, secure, other), 0, '/connect', '/me', b'other-value==')]
        if sample:
            cases.insert(0, (site_sample(sample, origin, secure), 18, LOGIN, '/api/user/info/v2',
                             b'fake-pair-01'))
        for row, index, path, identity, value in cases:
            source, form = add(row)
            if path == LOGIN:
                login = submit(source, form, 2, {'邮箱': 'demo@example.invalid', '密码': 'only-local'})
                assert run('source_login', **login)['status'] == 'signedIn'
            server.calls.clear()
            result = engine(cmd, submit(source, form, index, {}), secure+path)
            assert result == 'authorized', (result, server.calls)
            # The first GET checks for a server-rendered form. The second
            # loads the dynamic page inside the browser's temporary context.
            assert server.calls == [path, path, '/signin', '/welcome', identity], server.calls
            assert run('source_login', source=source, action='status')['status'] == 'signedIn'
            private, = check_storage(value, 1)
            assert b'KL_BOUND_SESSION' in private.read_bytes() or path == '/connect'
            if path == LOGIN:
                assert run('source_login', **submit(source, form, 19, {}))['outcome'] == 'updated'
                check_storage(value, 0)
                assert run('source_login', source=source, action='status')['status'] == 'signedIn'
            else:
                server.calls.clear()
                run('source_login', **submit(source, form, 1, {}))
                assert server.calls == [identity]
            assert run('source_login', source=source, action='logout')['status'] == 'signedOut'
            check_storage(value, 0)
            print(path, 'dynamic page, browser input, HTTPS identity, restart and logout passed')
        return

    if sample:
        source, form = add(site_sample(sample, origin, secure))
        login = submit(source, form, 2, {'邮箱': 'demo@example.invalid', '密码': 'only-local'})
        assert run('source_login', **login)['status'] == 'signedIn'
        original = {p: p.read_bytes() for p in auth.glob('*.json')}
        action = submit(source, form, 18, {})
        url = secure+'/main/writer/login'
        assert handoff(cmd, action, 'web', url) == 'siteSessionRequired'
        assert handoff(cmd, action, 'web', url, None) != 'authorized'
        assert not server.calls
        result = handoff(cmd, action, 'web', url, 'cookie sessionid=fake-pair-01')
        assert result == 'authorized', (result, server.calls)
        assert server.calls == ['/api/user/info/v2']
        private, = check_storage(b'fake-pair-01', 1)
        prior = private.read_bytes()
        assert b'KL_BOUND_SESSION' in prior
        assert handoff(cmd, action, 'web', url, 'cookie sessionid=expired') != 'authorized'
        assert server.calls == ['/api/user/info/v2'] * 2
        assert private.read_bytes() == prior
        assert all(p.read_bytes() == data for p, data in original.items())
        assert run('source_login', **submit(source, form, 19, {}))['outcome'] == 'updated'
        check_storage(b'fake-pair-01', 0)
        assert run('source_login', source=source, action='status')['status'] == 'signedIn'
        server.calls.clear()
        result = device(cmd, action, url)
        assert result == 'authorized', (result, server.calls)
        assert server.calls == [LOGIN, '/signin', '/welcome', '/api/user/info/v2']
        private, = check_storage(b'fake-pair-01', 1)
        prior = private.read_bytes()
        assert b'KL_BOUND_SESSION' in prior
        # Seed a prior dynamic login in this disposable profile. Failed
        # replacements must preserve the entire record, while switching to
        # a static form must not carry the old page's data into a new login.
        previous = json.loads(prior)
        entry = previous['sites'][secure]
        assert entry.get('cookies') and 'local' not in entry
        entry['local'] = [['layout', 'fixture-previous-window']]
        prior = json.dumps(previous, ensure_ascii=False, separators=(',', ':')).encode()
        private.write_bytes(prior)
        # The sample falls back to its saved configuration. A new session
        # without a cookie must not reuse a previous authorization as proof.
        for case in ('cancel', 'script', 'missing', 'expired'):
            server.calls.clear()
            server.case = case
            outcome = device(cmd, action, url, cancel=case == 'cancel')
            assert outcome == ('deviceUnsupported' if case == 'script' else 'unverified'), (case, outcome)
            assert server.calls[0] == LOGIN and '/api/user/info/v2' not in server.calls
            assert private.read_bytes() == prior
        server.case = 'valid'
        server.calls.clear()
        assert device(cmd, action, url) == 'authorized'
        assert server.calls == [LOGIN, '/signin', '/welcome', '/api/user/info/v2']
        check_storage(b'fixture-previous-window', 0)
        check_storage(b'fake-pair-01', 1)
        assert all(p.read_bytes() == data for p, data in original.items())
        assert run('source_login', **submit(source, form, 19, {}))['outcome'] == 'updated'
        check_storage(b'fake-pair-01', 0)
        assert run('source_login', source=source, action='status')['status'] == 'signedIn'
        assert run('source_login', source=source, action='logout')['status'] == 'signedOut'
        print('sample: device POST, manual login, local HTTPS identity, failed replacement and subsite logout passed')

    row = generic_site(origin, secure, other)
    source, form = add(row)
    server.calls.clear()

    def login(pair, index=0):
        return handoff(cmd, submit(source, form, index, {}), 'web', secure+'/connect', 'cookie '+pair)

    for pair in ['password=invalid', 'sid=', 'sid=x;sid=y', 'sid='+'x'*509]:
        assert login(pair) != 'authorized'
    assert login('sid=other-value==', 3) != 'authorized'
    assert not server.calls
    for i, value in enumerate(['expired', 'redirect', 'empty-user', 'echo-test'], 1):
        assert login('sid='+value) != 'authorized'
        assert server.calls == ['/me'] * i, server.calls
    assert login('sid=other-value==') == 'authorized'
    assert run('source_login', source=source, action='status')['status'] == 'signedIn'
    check_storage(b'other-value==', 1)
    check_storage(b'temporary-login-cache', 0)
    before = len(server.calls)
    run('source_login', **submit(source, form, 1, {}))
    assert server.calls[before:] == ['/me']
    result = request(cmd, 'source_login', **submit(source, form, 2, {}))
    assert result['result']['outcome'] == 'rejected'
    assert server.calls[before:] == ['/me']
    # A second book source at the same origin cannot reuse this binding.
    row['bookSourceUrl'] = origin+'/another-site'
    another, another_form = add(row)
    assert run('source_login', **submit(another, another_form, 1, {}))['outcome'] == 'rejected'
    assert server.calls[before:] == ['/me']

    def sign_out():
        assert run('source_login', source=source, action='logout')['status'] == 'signedOut'

    assert handoff(cmd, submit(source, form, 0, {}), 'web', secure+'/connect',
                   'cookie sid=other-value==', before_answer=sign_out) != 'authorized'
    assert run('source_login', source=source, action='status')['status'] == 'signedOut'
    check_storage(b'other-value==', 0)
    print('generic site: validation, redirects, echo, origin isolation, restart and logout passed')

    action = submit(source, form, 0, {})
    url = secure + '/connect'
    unsupported = ('script', 'form', 'dense', 'noscript-other')
    for case in (*unsupported, 'cancel', 'redirect', 'expired', 'missing', 'empty'):
        server.case = case
        server.calls.clear()
        result = device(cmd, action, url, cancel=case == 'cancel')
        if case in unsupported:
            assert result == 'deviceUnsupported', (case, result)
        else:
            assert result == 'unverified', (case, result)
        assert server.calls[0] == '/connect'
        if case in unsupported or case == 'cancel':
            assert server.calls == ['/connect'], (case, server.calls)
        elif case == 'redirect':
            assert server.calls == ['/connect', '/signin'], server.calls
        elif case == 'empty':
            assert server.calls == ['/connect', '/signin', '/welcome', '/me'], server.calls
        else:
            assert '/signin' in server.calls and '/me' not in server.calls
        assert run('source_login', source=source, action='status')['status'] == 'signedOut'
        check_storage(b'other-value==', 0)
        check_storage(b'empty-user', 0)
    server.case = 'valid'
    server.calls.clear()
    result = device(cmd, action, url)
    assert result == 'authorized', (result, server.calls)
    assert server.calls == ['/connect', '/signin', '/welcome', '/me']
    assert run('source_login', source=source, action='status')['status'] == 'signedIn'
    check_storage(b'other-value==', 1)
    check_storage(b'temporary-login-cache', 0)
    # A new worker must find the persisted binding.
    server.calls.clear()
    run('source_login', **submit(source, form, 1, {}))
    assert server.calls == ['/me']
    sign_out()
    check_storage(b'other-value==', 0)
    print('generic device: CSRF, 303, cancellation, unsupported pages, origin checks, expiry and restart passed')

    server.case = 'noscript'
    server.calls.clear()
    assert device(cmd, action, url) == 'authorized', server.calls
    assert server.calls == ['/connect', '/signin', '/welcome', '/me']
    assert run('source_login', source=source, action='status')['status'] == 'signedIn'
    sign_out()
    check_storage(b'other-value==', 0)
    print('no-script fallback: same-origin form, identity, logout and origin rejection passed')

    server.case = 'otp'
    server.calls.clear()
    result = device(cmd, action, url, otp=True)
    assert result == 'authorized', (result, server.calls)
    assert server.calls == ['/connect', '/signin', '/verify', '/welcome', '/me']
    assert run('source_login', source=source, action='status')['status'] == 'signedIn'
    assert check_storage(b'other-value==', 1) == check_storage(PROFILE, 1)
    server.calls.clear()
    run('source_login', **submit(source, form, 1, {}))
    assert run('source_login', **submit(source, form, 4, {}))['outcome'] == 'updated'
    assert server.calls == ['/me', '/member']
    sign_out()
    check_storage(b'other-value==', 0)
    check_storage(PROFILE, 0)
    print('generic device: two POST steps, hidden state, OTP, cookie paths, restart and logout passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    parser.add_argument('--certs', type=Path, required=True)
    parser.add_argument('--sample', type=Path)
    parser.add_argument('--engine', action='store_true',
                        help='only run JS pages with the isolated local TLS browser and worker')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, replay(PhoneSite) as (_, base), site_replay(args.certs) as (server, url):
        os.environ.update(KL_SOURCE_SESSION=tmp+'/runtime', KL_SOURCE_AUTH=tmp+'/private',
                          KL_SOURCE_CACHE=tmp+'/cache', KL_SOURCE_MEMORY=tmp+'/memory')
        with site_replay(args.certs) as (second, other):
            verify([str(args.worker.resolve()), tmp+'/state'], Path(tmp), base, server, url,
                   args.sample, other, args.engine)
            assert not second.calls
