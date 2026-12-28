"""One isolated HTTPS test site and fresh browser profile per local Kindle test."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import select
import ssl
import subprocess
from threading import Thread

from site_cookie_replay import LOGIN


class FixturePage(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def show(self, title, description, form='', marker='', consent=False):
        content = f"""<!doctype html><html lang="zh"><meta charset="utf-8">{marker}
          <link rel="icon" href="data:,">
          <title>灯塔书房 · 本机测试</title><style>
          body{{margin:0;background:#f4f4ef;color:#20362e;font:18px system-ui;display:grid;place-items:center;min-height:100vh}}
          main{{width:min(82vw,420px);background:white;padding:44px;border-radius:20px;border:1px solid #dadfd6}}
          h1{{font-size:29px;margin:36px 0 8px}}p{{line-height:1.7;color:#5c665e;font-size:16px}}
          button,a{{display:block;box-sizing:border-box;text-align:center;text-decoration:none;cursor:pointer;width:100%;border:0;padding:15px;background:#184c39;color:white;font:inherit;border-radius:10px}}
          form{{margin:32px 0 0}}</style><main>灯塔书房　 /　 本机模拟
          <h1>{title}</h1><p>虚构账号 · 林舟</p>
          <p>{description}</p>{form}</main></html>""".encode()
        self.send_response(200)
        if consent:
            self.send_header('Set-Cookie', 'demo=fictional; HttpOnly; Secure; SameSite=Strict; Path=/device/')
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'same-origin')
        self.end_headers()
        self.wfile.write(content)


class PlainPage(FixturePage):
    """The fictional website has no device approval or callback endpoint."""
    def do_GET(self):
        if self.headers.get('Host') != self.server.host:
            return self.send_error(403)
        if self.path == LOGIN:
            return self.show('登录模拟书源', '本次登录仅在当前浏览器中有效。',
                             '<form method="post" action="/signin"><button id="login">使用虚构账号登录</button></form>')
        if self.path not in ('/account', '/library'):
            return self.send_error(404)
        if self.headers.get('Cookie') != 'demo=fictional':
            return self.send_error(401)
        if self.path == '/account':
            return self.show('浏览器已登录', '打开书架来验证本次登录。',
                             '<a href="/library" id="revisit">打开书架</a>')
        self.server.revisited = True
        self.show('林舟的书架', '<span id="reader">浏览器已登录</span>。此网站不提供 Kindle 设备授权。')

    def do_POST(self):
        if (self.headers.get('Host') != self.server.host or
                self.headers.get('Origin') != 'https://' + self.server.host or self.path != '/signin'):
            return self.send_error(403)
        self.send_response(303)
        self.send_header('Location', '/account')
        self.send_header('Set-Cookie', 'demo=fictional; HttpOnly; Secure; SameSite=Lax; Path=/')
        self.end_headers()


class ConsentPage(FixturePage):
    def page(self, title, action='', button='', approved=False):
        marker = '<meta name="device-approval" content="approved">' if approved else ''
        form = f'<form method="post" action="/device/{action}{self.server.query}"><button id="{action}">{button}</button></form>' if action else ''
        self.show(title, '仅允许本次配对的 Kindle 访问模拟书源。关闭此页可以取消尚未确认的授权。',
                  form, marker, consent=action == 'allow')

    def do_GET(self):
        if self.headers.get('Host') != self.server.host:
            return self.send_error(403)
        if self.path == '/device/authorize' + self.server.query:
            self.page('登录模拟书源', 'login', '使用虚构账号登录')
        elif self.path == '/device/complete' + self.server.query and self.server.allowed:
            self.page('已授权，请查看 Kindle', approved=True)
        else:
            self.send_error(404)

    def do_POST(self):
        if (self.headers.get('Host') != self.server.host or
                self.headers.get('Origin') != 'https://' + self.server.host or self.server.allowed):
            return self.send_error(403)
        if self.path == '/device/login' + self.server.query:
            self.page('允许 Kindle 登录吗？', 'allow', '允许这台 Kindle')
        elif (self.path == '/device/allow' + self.server.query and
              self.headers.get('Cookie') == 'demo=fictional'):
            self.server.allowed = True
            self.server.device.approved = True
            self.send_response(303)
            self.send_header('Location', '/device/complete' + self.server.query)
            self.end_headers()
        else:
            self.send_error(403)


@contextmanager
def extension_fixture(device, evidence, *, plain=False):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain('.build/site-cookie/site.crt', '.build/site-cookie/site.key')
    with ThreadingHTTPServer(('127.0.0.1', 0), PlainPage if plain else ConsentPage) as site:
        site.socket = tls.wrap_socket(site.socket, server_side=True)
        site.host = f'login.example.invalid:{site.server_port}'
        site.origin = 'https://' + site.host
        if plain:
            site.revisited = False
            site.url = site.origin + LOGIN
        else:
            site.query = '?request=' + secrets.token_hex(16)
            site.allowed = False
            site.device = device
            site.url = site.origin + '/device/authorize' + site.query
        if evidence:
            evidence = Path(evidence).resolve()
            evidence.mkdir(parents=True, exist_ok=True)
        driver = subprocess.Popen(['node', 'tests/browser_extension_driver.mjs', *(['--plain'] if plain else [])],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        def reply():
            if not select.select([driver.stdout], [], [], 29)[0]:
                raise TimeoutError('local Firefox test timed out')
            return driver.stdout.readline().strip()

        def visit(address, code):
            if getattr(device, 'approved', False) or (not plain and site.allowed):
                raise AssertionError('device already approved before website consent')
            driver.stdin.write(json.dumps(dict(address=address, code=code, target=site.url,
                                               evidence=str(evidence) if evidence else None)) + '\n')
            driver.stdin.flush()
            outcome = reply()
            if plain:
                if outcome != 'revisited' or not site.revisited or getattr(device, 'approved', False):
                    raise AssertionError('site login must stay in the browser')
                print('plain Firefox: first-party login and protected revisit passed; no device grant', flush=True)
            elif outcome != 'verified' or not site.allowed:
                raise AssertionError('no website confirmation')
            else:
                print('browser approval notified paired portal', flush=True)

        if plain:
            site.visit = visit
        else:
            site.approve = visit
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            version = reply()
            if not version.startswith('ready firefox '):
                raise AssertionError('Firefox test failed to start')
            print(version, flush=True)
            yield site
        finally:
            driver.stdin.close()
            site.shutdown()
            thread.join(3)
            try:
                driver.wait(timeout=15)
            except subprocess.TimeoutExpired:
                driver.terminate()
                driver.wait(timeout=4)
                raise
            driver.stdout.close()
