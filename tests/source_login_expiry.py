"""Hold a local chapter response while a second worker changes the login."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
from threading import Event

from login_headers_replay import Pages, replay
from source_login_replay import submit
from source_replay import make_sources, request


class Site(Pages):
    def do_GET(self):
        reader = self.headers.get('X-Reader')
        self.server.calls.append((self.path, reader))
        status, data = 401, b'{}'
        if self.path == '/pending' and reader == 'A':
            self.server.with_first = self.headers.get('Cookie') == 'old=first'
        if self.path == '/text' and self.headers.get('Cookie'):
            self.server.stale = True
        if self.path == '/pending':
            self.server.started.set()
            if not self.server.release.wait(10):
                status = 504
        elif self.path == '/text' and reader == 'B':
            status, data = 200, b'{"body":"welcome B"}'
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def verify(command, server, origin):
    def run(op, **fields):
        reply = request(command, op, **fields)
        assert reply['ok'], (op, reply.get('error'))
        return reply['result']

    row = make_sources(origin)[1]
    row.update(loginUi=[dict(name='账号', type='text'),
                        dict(name='登录', type='button', action='login()')],
               loginUrl="""@js:function login() {
                   if (result.get('账号') === 'A') cookie.setCookie(baseUrl, 'old=first');
                   source.putLoginHeader({'X-Reader':result.get('账号')});
                   return true;
               }""")
    source, = run('import', sources=row)['files']

    def login(action):
        return run('source_login', source=source, action=action)

    def pending(old, new):
        server.started, server.release = Event(), Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            chapter = pool.submit(request, command, 'content', source=source,
                                  url=origin + '/pending', refresh=True)
            try:
                assert server.started.wait(10), server.calls
                assert server.calls[-1] == ('/pending', old), server.calls
                if new is None:
                    assert login('logout')['status'] == 'signedOut'
                else:
                    form = submit(source, login('open'), 1, {'账号': new})
                    assert run('source_login', **form)['outcome'] == 'success'
            finally:
                server.release.set()
            assert chapter.result()['errorCode'] == 'SOURCE_LOGIN_REQUIRED'
        expected = 'signedOut' if new is None else 'signedIn'
        assert login('status')['status'] == expected, server.calls

    pending(None, 'A')
    server.stale = server.with_first = False
    pending('A', 'B')
    assert server.with_first, 'first account did not send its cookie'
    with replay(Site) as (external, other):
        error = request(command, 'content', source=source, url=other+'/external', refresh=True)
        assert error['errorCode'] == 'SOURCE_LOGIN_REQUIRED'
        assert external.calls == [('/external', None)]
        assert login('status')['status'] == 'signedIn'
    text = run('content', source=source, url=origin + '/text', refresh=True)
    assert text['body'] == 'welcome B' and not server.stale
    pending('B', None)
    pending(None, 'B')
    reply = request(command, 'content', source=source, url=origin + '/expire', refresh=True)
    assert server.calls[-1] == ('/expire', 'B')
    assert reply['errorCode'] == 'SOURCE_LOGIN_REQUIRED'
    assert login('status')['status'] == 'expired'
    print('Delayed 401, unrelated origin 401, account cookie replacement, logout and current 401 passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, replay(Site) as (server, origin):
        os.environ.update(KL_SOURCE_SESSION=tmp+'/runtime', KL_SOURCE_AUTH=tmp+'/private',
                          KL_SOURCE_CACHE=tmp+'/cache', KL_SOURCE_MEMORY=tmp+'/memory')
        verify([str(args.worker.resolve()), tmp+'/state'], server, origin)
