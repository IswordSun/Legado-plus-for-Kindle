"""Device authorization contract. Test-only worker and isolated fictional HTTPS sites."""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import tempfile
from urllib.parse import urlsplit

from site_cookie_replay import Account, generic_site, site_replay
from source_login_flow import interactive
from source_phone_replay import PhoneSite, replay, request, submit

CONFIG = dict(start='/device/start', exchange='/device/exchange')


class Catalog(PhoneSite):
    def do_GET(self):
        assert not self.headers.get('Cookie') and not self.headers.get('Authorization')
        if self.path == '/catalog':
            result = dict(items=[dict(title=n, url='/read?chapterId='+n) for n in ('one', 'two')])
        elif self.path == '/read?chapterId=one':
            result = dict(body='chapter one')
        else:
            return self.send_error(404)
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Provider(Account):
    def do_POST(self):
        server = self.server
        server.calls.append(self.path)
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        if self.path == '/reading':
            assert self.headers.get_all('Cookie') == ['sid=' + server.session]
            assert json.loads(body) == dict(bookId='novel-1', chapterId='one')
            server.position = 'one'
            return self.page('{}')
        assert not self.headers.get('Cookie') and not self.headers.get('Authorization')
        if self.path == CONFIG['start'] and not body:
            server.code = secrets.token_hex(16)
            url = server.verify
            if server.case == 'foreign':
                url = server.other + '/approve'
            if server.case == 'private':
                url += '?device_code=' + server.code
            result = dict(device_code=server.code, verification_uri_complete=url, expires_in=180)
            if server.case == 'oversize':
                result['blob'] = 'x' * 8193
            return self.page(json.dumps(result))
        assert self.path == CONFIG['exchange'] and json.loads(body) == {'device_code': server.code}
        if server.case in ('authorization_pending', 'access_denied', 'expired_token'):
            return self.page(json.dumps(dict(error=server.case)), 400)
        if server.case == 'redirect':
            return self.page('', 307, location=server.other + '/redirect')
        server.session = secrets.token_hex(16)
        attributes = 'Path=/; Secure; HttpOnly; Max-Age=3600'
        if server.case == 'expired':
            attributes = attributes.replace('3600', '0')
        if server.case == 'domain':
            attributes += '; Domain=example.invalid'
        if server.case == 'weak':
            attributes = attributes.replace('Secure;', '')
        cookies = ['sid=' + server.session + '; ' + attributes]
        if server.case == 'absent':
            cookies.clear()
        if server.case == 'duplicate':
            cookies *= 2
        self.page('{"authorized":true}', cookies=cookies)

    def do_GET(self):
        self.server.calls.append(self.path)
        valid = self.headers.get_all('Cookie') == ['sid=' + self.server.session]
        if self.path == '/reading?bookId=novel-1':
            assert valid
            return self.page(json.dumps(dict(chapterId=self.server.position)))
        if self.path.startswith('/discussion/'):
            assert valid and not self.headers.get('Authorization') and not self.headers.get('Referer')
            if self.path == '/discussion/2':
                return self.page('', 302, location=self.server.other + '/discussion/2')
            text = self.server.session if self.path == '/discussion/3' else 'fictional comment'
            return self.page(json.dumps(dict(rows=[dict(author='reader', text=text)])))
        assert self.path == '/me'
        self.page(json.dumps(dict(data=dict(name='reader' if valid and self.server.case != 'no-user' else ''))))


def exercise(cmd, root, origin, server, secure, other):
    server.verify, server.other = secure + '/approve?user_code=example', other

    def run(op, **fields):
        answer = request(cmd, op, **fields)
        assert answer['ok'], answer.get('errorCode')
        return answer['result']

    def authorize(case, expected, *, index=0, prompt=True, cancel=False, during=None):
        server.calls.clear()
        server.case = case
        fields = submit(source, form, index, {})
        with interactive(cmd, source, fields) as (child, ui, stream):
            header = stream.read(4)
            if prompt:
                assert header, (case, server.calls, child.stdout.read()[:128])
                size, = struct.unpack('>I', header)
                assert 0x40000000 < size <= 0x40000600
                data = stream.read(size & 0x3fffffff)
                assert json.loads(data) == dict(mode='web', deviceGrant=True,
                                                host=urlsplit(secure).netloc, url=server.verify)
                if during:
                    during()
                if cancel:
                    ui.shutdown(socket.SHUT_WR)
                else:
                    ui.sendall(b'confirmed\n')
            else:
                assert not header
            assert child.wait(timeout=10) == 0
            reply, log = child.stdout.read(), child.stderr.read()
            for secret in (server.code, getattr(server, 'session', 'placeholder-private')):
                assert secret.encode() not in reply + log
            result = json.loads(reply)
            if expected:
                assert result.get('result', {}).get('outcome') == expected, (case, result, server.calls)
            else:
                assert not result.get('ok')
        return server.calls

    row = generic_site(origin, secure, other)
    for index in (0, 3):
        row['loginUi'][index]['deviceAuthorization'] = CONFIG
    row['loginUi'][0]['deviceProgress'] = dict(origin=secure, path='/reading')
    row['ruleReview'] = dict(deviceOrigin=secure, chapterReviewUrl=secure+'/discussion/{{page}}',
                             reviewList='$.rows', authorRule='$.author', contentRule='$.text')
    source, = run('import', sources=row)['files']
    form = run('source_login', source=source, action='open')
    assert 'deviceAuthorization' not in str(form)
    def state():
        return run('source_login', source=source, action='status')['status']

    assert authorize('valid', 'authorized') == [CONFIG['start'], CONFIG['exchange'], '/me']
    assert state() == 'signedIn'
    saved = server.session
    server.calls.clear()
    run('source_login', **submit(source, form, 1, {}))
    assert server.calls == ['/me']
    private, = (root / 'private').glob('authorization-*.json')
    snapshot = private.read_bytes()
    assert saved.encode() in snapshot and server.code.encode() not in snapshot
    assert not any(saved.encode() in p.read_bytes() for p in root.rglob('*') if p.is_file() and p != private)
    print('Standalone site authorization, masked reference, private persistence and fresh worker passed')

    review = dict(source=source, url=origin+'/public/chapter/1', paragraph=0)
    assert run('reviews', **review, page=1)['items'][0]['body'] == 'fictional comment'
    for page in (2, 3):
        denied = request(cmd, 'reviews', **review, page=page)
        assert not denied['ok'] and saved not in json.dumps(denied)
    assert server.calls == ['/me', '/discussion/1', '/discussion/2', '/discussion/3']
    print('Independent review retrieval, blocked redirects and reflected secrets passed')

    server.calls.clear()
    server.position = 'two'
    book = origin+'/book?bookId=novel-1&extra=ignored'
    catalog = origin+'/catalog'
    def resume(book):
        chapters = run('toc', source=source, url=catalog, book_url=book, include_updates=True)
        return [row['name'] for row in chapters if row.get('deviceResume')]

    assert resume(book) == ['two']
    run('content', source=source, book_url=book, toc_url=catalog, url=origin+'/read?chapterId=one',
        mark_read=True)
    assert resume(book) == ['one']
    assert not resume(book+'&book_id=other')
    assert server.calls == ['/reading?bookId=novel-1', '/reading', '/reading?bookId=novel-1']
    print('Generic URL progress and rejection of conflicting identifiers passed')

    for case in ['foreign', 'private', 'oversize']:
        assert authorize(case, 'deviceGrantUnavailable', prompt=False) == [CONFIG['start']]
    assert authorize('cancel', 'close', cancel=True) == [CONFIG['start']]
    for case, outcome in [('authorization_pending', 'Pending'), ('access_denied', 'Denied'),
                          ('expired_token', 'Expired')]:
        assert authorize(case, 'deviceGrant' + outcome) == list(CONFIG.values())
    for case in ['redirect', 'absent', 'duplicate', 'expired', 'weak', 'domain']:
        assert authorize(case, 'deviceGrantUnavailable') == list(CONFIG.values())
    assert authorize('skip', 'unverified', index=3) == list(CONFIG.values())
    assert authorize('no-user', 'unverified') == [*CONFIG.values(), '/me']
    assert private.read_bytes() == snapshot and state() == 'signedIn'
    print('Pending, denial, expiry, cancellation, no user, redirect and invalid sessions preserve prior login')

    def logout():
        assert run('source_login', source=source, action='logout')['status'] == 'signedOut'

    authorize('valid', None, during=logout)
    assert not private.exists() and state() == 'signedOut'
    row['loginUi'][0]['deviceAuthorization'] = dict(CONFIG, exchange=other+'/exchange')
    source, = run('import', sources=row)['files']
    form = run('source_login', source=source, action='open')
    assert not authorize('foreign-path', 'deviceGrantUnavailable', prompt=False)
    print('Concurrent logout and cross-origin configuration blocked')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    parser.add_argument('--certs', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, replay(Catalog) as (_, base), \
            site_replay(args.certs, Provider) as (site, url), site_replay(args.certs) as (second, other):
        os.environ.update(KL_SOURCE_SESSION=tmp+'/runtime', KL_SOURCE_AUTH=tmp+'/private',
                          KL_SOURCE_CACHE=tmp+'/cache', KL_SOURCE_MEMORY=tmp+'/memory')
        exercise([str(args.worker.resolve()), tmp+'/state'], Path(tmp), base, site, url, other)
        assert not second.calls
