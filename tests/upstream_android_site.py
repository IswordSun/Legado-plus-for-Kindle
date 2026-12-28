"""Manual upstream Android import fixture. No real login, cookies or third-party code.

With the upstream app installed on a disposable LegadoLab in airplane mode, run
python3 tests/upstream_android_site.py and confirm the source import via its UI.
Press Enter to re-open the link and check for "Exists". Stop at any first-run
agreement requiring user consent. In an already initialized lab, the two source
buttons exercise a localStorage display flag within the same WebView origin only.
Keep the fixture running during a restart to preserve the ephemeral origin.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import quote, urlsplit

from android_companion_replay import adb, reverse, verify_emulator

PACKAGE = 'com.legado.app.release'


def rule(base):
    buttons = [
        {'name': '番茄登录', 'type': 'button', 'action': 'fq_login()'},
        {'name': '个人书架', 'type': 'button', 'action': 'shelf()'},
    ]
    return dict(
        bookSourceUrl=base, bookSourceName='灯塔 · 虚构站点', bookSourceType=0,
        searchUrl=base + '/search',
        ruleSearch={'bookList': '$.items[*]', 'name': '$.title', 'bookUrl': '$.url'},
        loginUi=json.dumps(buttons, ensure_ascii=False),
        loginUrl=('@js:function fq_login(){java.startBrowserAwait("' + base +
                  '/account","本机模拟登录");}function shelf(){java.startBrowserAwait("' +
                  base + '/shelf","个人书架");}'),
    )


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/source.json':
            self.send(json.dumps([rule(self.server.base)], ensure_ascii=False), 'application/json')
        elif path == '/account':
            self.send('<form method="post" action="/demo"><button>登录虚构账号</button></form>')
        elif path == '/shelf':
            self.send('<p id="s">尚未登录</p><script>if(localStorage.getItem("demo-view")==="shown"){'
                      'document.querySelector("#s").textContent="林舟的个人书架 · 海岛来信"}</script>')
        elif path == '/search':
            self.send('{"items":[]}', 'application/json')
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != '/demo':
            return self.send_error(404)
        self.send('<p>虚构账号 · 林舟</p><a href="/shelf">查看书架</a>'
                  '<script>localStorage.setItem("demo-view","shown")</script>')

    def send(self, data, kind='text/html'):
        print(self.command, urlsplit(self.path).path, flush=True)
        if kind == 'text/html':
            data = ('<meta name=viewport content="width=device-width,initial-scale=1">'
                    '<style>body{padding:24px;font:20px sans-serif}button,a{display:block;'
                    'padding:18px;background:#1d5949;color:white;font-size:20px;border:none}'
                    '</style><h2>灯塔书房</h2>本机模拟 · 仅供演示<hr>' + data)
        body = data.encode()
        self.send_response(200)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    verify_emulator()
    with ThreadingHTTPServer(('127.0.0.1', 0), Site) as server, reverse(server.server_port):
        server.base = 'http://127.0.0.1:' + str(server.server_port)
        Thread(target=server.serve_forever, daemon=True).start()
        link = 'legado://import/bookSource?src=' + quote(server.base + '/source.json', safe='')
        while True:
            verify_emulator()
            adb('shell', 'am', 'start', '-a', 'android.intent.action.VIEW', '-d', link, PACKAGE)
            if input('Enter to import again, q to end: ').strip() == 'q':
                break
        server.shutdown()
