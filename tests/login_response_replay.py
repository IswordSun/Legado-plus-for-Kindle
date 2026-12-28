"""Exercise loginCheckJs with synthetic pages, interstitials and offline reads."""
from argparse import ArgumentParser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from source_replay import BOOK, KEYWORD, make_sources, request


class Pages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        payload = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        self.server.calls.append((self.path, self.command, self.headers.get('X-Edition'), payload))
        self.server.sessions.append(self.headers.get_all('X-Session', []))
        status, page = self.server.pages.get(self.path, (404, {}))
        if self.path == '/retry' and self.server.replay:
            self.server.replay = False
            page = {'body': '重取'}
        data = json.dumps(page, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('X-Page', 'one')
        self.send_header('X-Page', 'two')
        self.send_header('Set-Cookie', 'hidden=private; HttpOnly')
        self.send_header('Set-Cookie', 'visible=yes')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


@contextmanager
def replay():
    with ThreadingHTTPServer(('127.0.0.1', 0), Pages) as server:
        server.calls = []
        server.sessions = []
        server.replay = True
        server.pages = {
            '/find': (200, {'items': [{'title': BOOK, 'url': '/book'}]}),
            '/book': (200, {'title': BOOK, 'toc': '/list'}),
            '/list': (200, {'items': [{'title': '第一章', 'url': '/read'}]}),
            '/read': (200, {'body': '海风吹来。'}),
            '/retry': (200, {'body': '重取成功。'}),
            '/prepare': (200, {'body': '准备'}),
            '/mirror/read': (200, {'body': '后半章。'}),
            '/read?page=2': (200, {'body': '登录提示'}),
        }
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


CHECK = """
    if (result.code() === 401) throw Error("login required");
    if (result.url() !== baseUrl || !result.isSuccessful() || result.code() !== 200 ||
        result.headers().values("X-Page").join(",") !== "one,two" ||
        result.cookie("visible") !== "yes" || result.cookie("hidden") !== null ||
        result.headers().values("set-cookie").length !== 1) throw Error("bad metadata");
    var page = JSON.parse(result.body());
    if (page.body === "登录提示") throw Error("private login detail");
    if (page.body === "验证码") {
        try { java.getVerificationCode(baseUrl + "/private"); } catch (_) {}
    }
    if (page.body === "浏览器") java.startBrowserAwait(baseUrl);
    if (page.body === "准备") source.putLoginHeader({"X-Session":"first", "X-Edition":"green"});
    if (page.body === "重取") {
        source.putLoginHeader({"X-Session":"second", "X-Edition":"red"});
        result = java.getStrResponse(null, null);
    }
    if (page.body === "镜像") result = java.connect(java.toURL(baseUrl).origin + "/mirror/read");
    result
"""


def verify_denied_requests(command, server, origin):
    spec = make_sources(origin)[1]
    spec.update(loginUi=[dict(name='登录', type='button', action='login()')],
                loginUrl='@js:function login() { return false; }')
    source, = request(command, 'import', sources=spec)['result']['files']
    fields = dict(source=source, url=origin + '/read', refresh=True)
    denial = dict(code='401', msg='private rejection', data=[])
    server.pages['/read'] = 200, denial
    reply = request(command, 'content', **fields)
    assert reply.get('errorCode') == 'SOURCE_LOGIN_REQUIRED' and reply['offerLogin'], reply
    assert 'private rejection' not in str(reply)

    # Neither a chapter containing the text nor an ambiguous code is an auth signal.
    server.pages['/read'] = 200, dict(denial, body='请重新登录的故事。')
    assert request(command, 'content', **fields)['result']['body'] == '请重新登录的故事。'
    for data in (dict(denial, data=['第一章']), dict(code=401), dict(denial, code=403),
                 dict(denial, msg='x' * 8193), dict(denial, items=['第一章'])):
        server.pages['/read'] = 200, data
        assert request(command, 'content', **fields).get('errorCode') != 'SOURCE_LOGIN_REQUIRED'

    spec['ruleContent']['content'] = """@js:(function() {
        var page = JSON.parse(result);
        var more = JSON.parse(java.ajax(baseUrl.replace('/read', '/extra')));
        return more.body || page.body || '';
    })()"""
    request(command, 'import', sources=spec)
    for status in (401, 200):
        server.pages['/extra'] = status, denial
        server.pages['/read'] = 200, dict(body='可用的正文。')
        before = len(server.calls)
        assert request(command, 'content', **fields)['result']['body'] == '可用的正文。'
        assert [r[0] for r in server.calls[before:]] == ['/read', '/extra']
        server.pages['/read'] = 200, {}
        reply = request(command, 'content', **fields)
        assert reply.get('errorCode') == 'SOURCE_LOGIN_REQUIRED' and reply['offerLogin'], reply
        assert 'private rejection' not in str(reply)
        cached = request(command, 'content', source=source, url=fields['url'], cached_read=True)
        assert cached['result']['body'] == '可用的正文。', cached
        server.pages['/extra'] = 200, dict(body='重试成功。')
        assert request(command, 'content', **fields)['result']['body'] == '重试成功。'
    spec['ruleContent']['content'] = "@js:java.ajax(baseUrl.replace('/read', '/extra'))"
    request(command, 'import', sources=spec)
    for status, data in ((401, {'message': 'private rejection'}), (200, denial)):
        server.pages['/extra'] = status, data
        reply = request(command, 'content', **fields)
        assert reply.get('errorCode') == 'SOURCE_LOGIN_REQUIRED' and reply['offerLogin'], reply
        assert 'private rejection' not in str(reply)
        cached = request(command, 'content', source=source, url=fields['url'], cached_read=True)
        assert cached['result']['body'] == '重试成功。', cached
    spec['ruleContent']['content'] = """@js:(function() {
        var first = java.connect(baseUrl.replace('/read', '/extra'));
        if (first.code() === 401) return JSON.parse(java.ajax(baseUrl.replace('/read', '/retry2'))).body;
        return '';
    })()"""
    request(command, 'import', sources=spec)
    server.pages['/extra'] = 401, denial
    server.pages['/retry2'] = 200, dict(body='脚本已自行重试。')
    assert request(command, 'content', **fields)['result']['body'] == '脚本已自行重试。'
    spec.pop('loginUi')
    spec.pop('loginUrl')
    request(command, 'import', sources=spec)
    server.pages['/extra'] = 200, denial
    assert request(command, 'content', **fields).get('errorCode') != 'SOURCE_LOGIN_REQUIRED'
    print('Scoped login errors, optional requests, ambiguous JSON, cached chapter and retry passed')


def verify_reader_login(command, server, origin):
    for kind in ('form', 'web', 'none'):
        spec = make_sources(origin)[1]
        if kind == 'form':
            spec.update(loginUi=[dict(name='登录',type='button',action='login()')],
                        loginUrl='@js:function login() { return false; }')
        elif kind == 'web':
            spec.update(loginUrl='https://example.invalid/login')
        for interstitial in (False, True):
            if interstitial:
                spec.update(loginCheckJs=CHECK)
            source, = request(command,'import',sources=spec)['result']['files']
            for op, opts in [('toc', {}), ('toc', {'refresh': True}), ('content', {}),
                             ('content', {'refresh': True}), ('content', {'cache_only': True})]:
                server.pages['/protected'] = (200, {'body':'登录提示'}) if interstitial else (401, {})
                reply = request(command, op, source=source, url=origin+'/protected', **opts)
                assert reply['errorCode'] == ('SOURCE_LOGIN_CHECK_FAILED' if interstitial else 'SOURCE_LOGIN_REQUIRED'), reply
                assert reply['offerLogin'] == (kind != 'none') and 'private login detail' not in str(reply), reply
                assert ('sourceName' in reply) == (kind != 'none'), reply
            if not interstitial:
                for op in ('toc','content'):
                    for status in (403, 503):
                        server.pages['/protected'] = status, {}
                        reply = request(command, op, source=source, url=origin+'/protected', refresh=True)
                        assert reply['errorCode']=='SOURCE_HTTP_FAILED' and 'offerLogin' not in reply, reply
    print('Form, web and no-login: first read, refresh, background fetch, 401, interstitial, 403 and 503 passed')


def verify_shelf_login(command, server, origin):
    spec = make_sources(origin)[1]
    spec.update(loginCheckJs=CHECK, loginUi=[dict(name='登录',type='button',action='login()')],
                loginUrl='@js:function login() { return false; }')
    source, = request(command,'import',sources=spec)['result']['files']
    book = request(command,'add_book',book=dict(name=BOOK,author='青禾',source=source,
                   bookUrl=origin+'/book',tocUrl=origin+'/list'))['result']
    ref = dict(id=book['id'],binding=book['bindingId'])
    assert request(command,'refresh_shelf_catalog',**ref)['result']['total']==1
    server.pages['/list'] = 200, {'body':'登录提示'}
    for batch in (False,True):
        reply = request(command,'refresh_shelf_catalog',batch=batch,**ref)
        assert reply['errorCode']=='SOURCE_LOGIN_CHECK_FAILED' and reply['offerLogin'], reply
        assert reply['sourceName']==spec['bookSourceName'] and 'private login detail' not in str(reply)
    assert request(command,'update_settings',hours=1)['ok']
    scheduled = request(command,'update_tick')['result']
    assert scheduled['status']=='failed' and 'offerLogin' not in scheduled, scheduled
    spec.pop('loginUi')
    spec.pop('loginUrl')
    assert request(command,'import',sources=spec)['result']['files']==[source]
    reply = request(command,'refresh_shelf_catalog',**ref)
    assert reply['errorCode']=='SOURCE_LOGIN_CHECK_FAILED' and not reply['offerLogin'], reply
    cached = request(command,'toc',source=source,url=book['tocUrl'],book_url=book['bookUrl'])
    assert len(cached['result'])==1 and cached['result'][0]['url']==origin+'/read', cached
    print('Manual catalog login capability, silent scheduled failure and preserved catalog passed')


def verify(command, server, origin):
    def run(op, **params):
        reply = request(command, op, **params)
        assert reply['ok'], (op, reply, server.calls[-3:])
        return reply['result']

    spec = make_sources(origin)[1]
    spec.update(searchUrl=origin + '/find', loginCheckJs=CHECK)
    source, = run('import', sources=spec)['files']
    fields = dict(source=source, url=origin + '/read')
    expected = {'body': '海风吹来。'}
    assert run('content', **fields) == expected
    server.pages['/read'] = 200, {'body': '登录提示'}
    failure = request(command, 'content', refresh=True, **fields)
    cached = run('content', cached_read=True, **fields)
    assert failure.get('errorCode') == 'SOURCE_LOGIN_CHECK_FAILED' and cached == expected, (failure, cached)
    assert 'private login detail' not in str(failure)
    print('Failed login check blocked the interstitial and preserved the cached chapter')

    spec['ruleContent']['nextContentUrl'] = '$.next'
    run('import', sources=spec)
    server.pages['/read'] = 200, {'body': '前半章。', 'next': '/read?page=2'}
    failed = request(command, 'content', refresh=True, **fields)
    assert failed.get('errorCode') == 'SOURCE_LOGIN_CHECK_FAILED', failed
    assert [path for path, *_ in server.calls[-2:]] == ['/read', '/read?page=2']
    assert run('content', cached_read=True, **fields) == expected
    server.pages['/read'] = 200, expected
    print('A login failure on page two did not cache a partial chapter')

    for index, path in enumerate(('/find', '/book', '/list', '/read')):
        previous = server.pages[path]
        server.pages[path] = 200, {'body': '验证码'}
        result = run('test_source', source=source, key=KEYWORD)
        assert (result['passed'], result['failure']) == (index, 'SOURCE_VERIFICATION_REQUIRED'), result
        server.pages[path] = previous
    assert not any('/private' in path for path, *_ in server.calls)
    print('Interactive checks reported at search, detail, catalog and chapter stages')

    previous = server.pages['/find']
    for status, body, key in [(401, '', 'loginRequired'), (200, '验证码', 'verificationRequired'),
                              (200, '浏览器', 'webViewRequired'), (200, '登录提示', 'loginCheckFailed')]:
        server.pages['/find'] = status, {'body': body}
        summary = run('search_sources', source=source, key=KEYWORD, page=1)
        assert summary.get(key) == summary['failed'] == 1 and summary['books'] == [], summary
    server.pages['/find'] = previous
    print('Aggregated search distinguishes HTTP login, verification, browser and check failures')

    server.pages['/read'] = 200, {'body': '镜像'}
    assert run('content', refresh=True, **fields) == {'body': '后半章。'}
    assert [path for path, *_ in server.calls[-2:]] == ['/read', '/mirror/read']
    server.pages['/mirror/read'] = 401, {'body': '不可用'}
    denied = request(command, 'content', refresh=True, **fields)
    assert denied.get('errorCode') == 'SOURCE_LOGIN_REQUIRED', denied
    print('Replacement responses retained their own HTTP status and body')

    run('content', source=source, url=origin + '/prepare', refresh=True)
    options = {'method': 'POST', 'headers': {'X-Edition': 'blue'}, 'body': 'id=123'}
    retry = origin + '/retry,' + json.dumps(options)
    assert run('content', source=source, url=retry, refresh=True) == {'body': '重取成功。'}
    assert server.calls[-2:] == [('/retry', 'POST', 'blue', b'id=123')] * 2, server.calls[-2:]
    assert server.sessions[-2:] == [['first'], ['second']], server.sessions[-2:]
    print('Explicit getStrResponse kept request overrides and POST body, refreshed login headers')

    server.pages['/read'] = 200, expected
    result = run('test_source', source=source, key=KEYWORD)
    assert result['passed'] == 4, result
    assert run('content', refresh=True, **fields) == expected
    return fields, expected


def verify_variants(command, server, origin):
    spec = make_sources(origin)[1]
    spec['bookSourceUrl'] = origin + '/variants'
    spec['loginCheckJs'] = 'Promise.resolve(java.connect(source.key + "/detail"))'
    server.pages['/variants/detail'] = 200, {'title': BOOK, 'toc': 'index'}
    source, = request(command, 'import', sources=spec)['result']['files']
    detail = request(command, 'detail', source=source, url=origin + '/book')
    assert detail['result']['tocUrl'] == origin + '/variants/index', detail
    for script in ('result.body()', 'Promise.resolve(result)'):
        spec['loginCheckJs'] = script
        request(command, 'import', sources=spec)
        page = request(command, 'content', source=source, url=origin + '/read', refresh=True)
        assert page['result'] == server.pages['/read'][1], page
    print('Replacement URL, async responses and plain JSON body text passed')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('worker', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        os.environ['KL_SOURCE_CACHE'] = tmp + '/private'
        os.environ['KL_SOURCE_SESSION'] = tmp + '/session'
        command = [str(args.worker.resolve()), tmp]
        with replay() as (server, origin):
            verify_denied_requests([command[0], tmp+'/denial'], server, origin)
        with replay() as (server, origin):
            verify_reader_login([command[0], tmp+'/reader'],server,origin)
        with replay() as (server, origin):
            verify_shelf_login([command[0], tmp+'/catalog'],server,origin)
        with replay() as (server, origin):
            fields, expected = verify(command, server, origin)
            verify_variants(command, server, origin)
        assert request(command, 'content', cached_read=True, **fields)['result'] == expected
        print('Offline reopening passed')
