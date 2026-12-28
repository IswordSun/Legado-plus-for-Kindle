"""Replay a phone handoff with local site responses. Never contact the QR host."""
import argparse
import base64
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
from urllib.parse import quote, urlsplit

from source_login_flow import interactive, finish, read_form, send
from source_login_replay import Site, make_sources, replay, request, sample, submit

SCAN = 'https://www.jjwxc.net?action=scanCode&jjreader_key=test-reader&device_key=test-device'
WEB = 'https://fanqienovel.com/main/writer/login'
CODE = 'https://accounts.example.invalid/connect?scope=read%2Fbooks&client=reader'


class PhoneSite(Site):
    def do_GET(self):
        if self.path == '/public':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{}')
            return
        super().do_GET()

    def do_POST(self):
        self.server.calls.append(self.path)
        body = self.rfile.read(int(self.headers['Content-Length']))
        status = 200
        if self.path == '/check':
            assert self.headers['Content-Type'] == 'application/octet-stream'
            encrypted = base64.b64decode(body, validate=True)
            assert len(encrypted) >= 72 and len(encrypted) % 8 == 0
            result = ({'message': 'expired'} if getattr(self.server, 'expired', False)
                      else {'data': {'token': '123_local-test'}})
        elif self.path == '/exchange':
            if body != b'test-code':
                status = 403
            result = {'accepted': status == 200}
        else:
            raise AssertionError(self.path)
        data = json.dumps(result).encode()
        self.send_response(status)
        self.send_header('Set-Cookie', 'attempt=transient; HttpOnly; Path=/')
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def phone_sample(path, origin):
    row = sample(path)
    # Preserve the sample's UI, login functions, HTML template and request
    # encoder. Intercept both site calls; only POST to the local fixture.
    row['jsLib'] = 'var localSend = java.ajax.bind(java);\n' + row['jsLib'] + '''
    var localAccount = java.ajax;
    java.ajax = function(target) {
        if (target.indexOf('/scanCodeLogin?') >= 0)
            return JSON.stringify({data:{jjreader_key:'test-'+'reader',device_key:'test-'+'device'}});
        if (target.indexOf('/checkJjreaderLogin,') >= 0) {
            var opts = JSON.parse(target.substring(target.indexOf(',')+1));
            if (opts.method !== 'POST' || !opts.body) throw Error('missing request');
            return localSend(''' + json.dumps(origin + '/check,') + ''' + JSON.stringify({
                method:opts.method, body:opts.body,
                headers:{'Content-Type':opts.headers['Content-Type']}
            }));
        }
        return localAccount(target);
    };
    '''
    return row


def code_spec(origin):
    row = make_sources(origin)[1]
    row.update(bookSourceName='网页授权', bookSourceUrl=origin + '/authorize',
               loginUi=[dict(name='手机授权', type='button', action='connect()')],
               loginUrl="""@js:
        function connect() {
            var code = java.startBrowserAwait('""" + CODE + """','网页授权',false,'code').body();
            var result = java.ajax(baseUrl.replace('/authorize','/exchange,') +
                JSON.stringify({method:'POST',body:code}));
            if (!JSON.parse(result).accepted) return false;
            source.setVariable('access_token','pending-'+'local-'+'code-token'+(source.getVariable('access_token')?'2':'1'));
            source.putLoginHeader({'X-Reader':'demo'});
            return true;
        }
    """)
    return row


def handoff(command, fields, mode, url, answer='confirmed', v2=False, before_answer=None):
    with interactive(command, fields['source'], fields) as (child, ui, stream):
        if v2:
            form = read_form(stream, ['账号', '网页授权'])
            send(ui, fields['source'], form, 'demo')
        header = stream.read(4)
        assert len(header) == 4, ('no prompt', mode, finish(child))
        size, = struct.unpack('>I', header)
        assert 0x40000000 < size <= 0x40000000 + 1536
        data = json.loads(stream.read(size & 0x3fffffff))
        assert data == dict(mode=mode, url=url, host=urlsplit(url).netloc)
        if before_answer:
            before_answer()
        if answer is None:
            ui.shutdown(socket.SHUT_WR)
        else:
            ui.sendall(answer.encode() + b'\n')
        response = finish(child)
        assert url not in str(response) and 'test-code' not in str(response)
        return response.get('result', {}).get('outcome')


def verify(cmd, root, server, origin, sample_path):
    def run(op, **fields):
        reply = request(cmd, op, **fields)
        assert reply['ok'], (op, reply.get('error'))
        return reply['result']

    def add(row):
        source, = run('import', sources=row)['files']
        return source, run('source_login', source=source, action='open')

    def status():
        return run('source_login', source=source, action='status')['status']

    if sample_path:
        source, form = add(phone_sample(sample_path, origin))
        assert len(form['items']) == 29
        auth = root / 'private'
        credentials = {'邮箱': 'demo@example.invalid', '密码': 'only-local'}
        assert run('source_login', **submit(source, form, 2, credentials))['status'] == 'signedIn'
        def primary():
            return {p.name: p.read_bytes() for p in auth.glob('*.json')
                    if not p.name.startswith('authorization-')}
        original = primary()
        scan = submit(source, form, 21, {})
        assert run('source_login', **scan)['outcome'] == 'browser'
        assert handoff(cmd, scan, 'scan', SCAN, None) != 'authorized'
        assert not server.calls
        server.expired = True
        assert handoff(cmd, scan, 'scan', SCAN) == 'unverified'
        assert primary() == original and not list(auth.glob('authorization-*.json'))
        server.expired = False
        assert handoff(cmd, scan, 'scan', SCAN) == 'authorized'
        assert primary() == original and status() == 'signedIn'
        private, = auth.glob('authorization-*.json')
        assert b'123_local-test' in private.read_bytes()
        assert handoff(cmd, submit(source, form, 18, {}), 'web', WEB) == 'siteSessionRequired'
        assert primary() == original
        assert run('source_login', **submit(source, form, 22, {}))['outcome'] == 'updated'
        assert b'123_local-test' not in private.read_bytes()
        assert handoff(cmd, scan, 'scan', SCAN) == 'authorized'
        assert run('source_login', source=source, action='logout')['status'] == 'signedOut'
        assert not private.exists() and server.calls == ['/check'] * 3
        print('local sample: cancelled, expired, paired, browser-only, subsite logout and primary logout passed')

    row = code_spec(origin)
    source, form = add(row)
    fields = submit(source, form, 0, {})
    assert handoff(cmd, fields, 'code', CODE, None) != 'success'
    assert handoff(cmd, fields, 'code', CODE, 'wrong') != 'success'
    assert status() == 'signedOut'
    assert handoff(cmd, fields, 'code', CODE, 'test-code') == 'success'
    assert status() == 'signedIn'
    assert run('content', source=source, url=origin+'/text', refresh=True)['body'] == 'welcome'
    assert server.calls[-3:] == ['/exchange', '/exchange', '/text']
    assert any(b'pending-local-code-token' in p.read_bytes() for p in (root/'private').glob('*.json'))

    def sign_out():
        assert run('source_login', source=source, action='logout')['status'] == 'signedOut'

    # The user signs out in another worker while this phone is still waiting.
    assert handoff(cmd, fields, 'code', CODE, 'test-code', before_answer=sign_out) != 'success'
    assert status() == 'signedOut'
    assert server.calls[-1] == '/exchange'
    print('logout during exchange cleared both header and variable credentials')
    for path in root.rglob('*'):
        if path.is_file():
            data = path.read_bytes()
            assert all(value not in data for value in (b'123_local-test', b'test-code', b'test-reader', b'pending-local-code-token')), path.name

    def action(script):
        row['loginUrl'] = '@js:function connect(){' + script + '}'
        source, form = add(row)
        return submit(source, form, 0, {})

    fields = action('java.startBrowserAwait("' + CODE + '","授权");source.putLoginHeader({a:"b"});return true;')
    assert handoff(cmd, fields, 'web', CODE) == 'unverified' and status() == 'signedOut'
    # Only an actual missing lookup on the pending web origin qualifies.
    web = 'java.startBrowserAwait("' + CODE + '","授权");'
    settings = "source.setVariable('flow','accepted');return true;"
    fields = action(web + "java.ajax(baseUrl.replace('/authorize','/public'));" + settings)
    assert handoff(cmd, fields, 'web', CODE) == 'unverified' and status() == 'signedOut'
    read = 'cookie.getCookie("accounts.example.invalid");'
    assert handoff(cmd, action(web + read + 'return false;'), 'web', CODE) == 'siteSessionRequired'
    assert handoff(cmd, action(web + 'cookie.getKey("accounts.example.invalid","absent");'),
                   'web', CODE) == 'siteSessionRequired'
    assert handoff(cmd, action(read + web + 'return false;'), 'web', CODE) == 'unverified'
    for site in ('other.example.invalid', 'accounts.example.invalid:8443', 'http://accounts.example.invalid'):
        fields = action(web + 'java.getCookie("' + site + '");return false;')
        assert handoff(cmd, fields, 'web', CODE) == 'unverified'
    fields = action(web + 'cookie.setCookie("accounts.example.invalid","present=yes");' + read + 'return false;')
    assert handoff(cmd, fields, 'web', CODE) == 'unverified'
    fields = action(web.replace('授权', '扫码') + read + 'return false;')
    assert handoff(cmd, fields, 'scan', CODE) == 'unverified' and status() == 'signedOut'
    fields = action('java.startBrowser("' + CODE + '");return true;')
    assert handoff(cmd, fields, 'link', CODE) == 'opened' and status() == 'signedOut'
    # QR provider syntax varies across sources. Preserve the inner signed
    # query exactly, including '+' and already escaped separators.
    target_url = 'https://other.example.invalid/pair?nonce=1+2&state=a%26b%3Dc'
    def wrapper(html):
        return 'data:text/html;base64,' + base64.b64encode(html.encode()).decode()

    for key in ('data', 'url'):
        image = '<img src="https://qr.example.invalid/?' + key + '=' + quote(target_url, safe='') + '">'
        fields = action('java.startBrowserAwait(' + json.dumps(wrapper(image)) + ');return true;')
        assert handoff(cmd, fields, 'scan', target_url) == 'unverified'
    for target in ['http://example.invalid', 'https://a@b.invalid', 'https://127.0.0.1/',
                   'https://example.invalid/?access_token=secret', 'https://example.invalid/'+'a'*1024,
                   wrapper(image * 2), wrapper('<script>x()</script>' + image),
                   wrapper(image.replace('<img', '<img onload="go()"')),
                   wrapper(image.replace('url=', 'text=https%3A%2F%2Fa.invalid&amp;url='))]:
        fields = action('java.startBrowserAwait(' + json.dumps(target) + ');return true;')
        with interactive(cmd, fields['source'], fields) as (child, _, stream):
            assert not stream.read(4) and finish(child)['result']['outcome'] == 'browser'
    # A conventional web flow polls for authorization from the original JS
    # context. No cookies or HTML are sent from the user's phone.
    row['loginUi'] = {'version': 2}
    row['loginUrl'] = """@js:
        function loginUi(state) {
            return {rows:[{name:'账号',type:'text',key:'account'},
                          {name:'网页授权',type:'button',action:'pair'}]};
        }
        function loginAction(action, state, form) {
            if (action !== 'pair' || form.account !== 'demo') return false;
            var ok = java.startBrowserAwait('""" + CODE + """','网页授权').body();
            if (!ok) return false;
            cookie.getCookie('accounts.example.invalid');
            java.ajax(baseUrl.replace('/authorize','/otp'));
            source.setVariable('flow','accepted');
            return JSON.parse(java.ajax(baseUrl.replace('/authorize','/text'))).body === 'welcome';
        }
    """
    source, _ = add(row)
    assert handoff(cmd, dict(source=source, action='open'), 'web', CODE, v2=True) == 'success'
    assert status() == 'signedIn'
    assert run('content', source=source, url=origin+'/text', refresh=True)['body'] == 'welcome'
    assert server.calls[-3:] == ['/otp','/text','/text']
    print('multi-step web authorization and confirmed server cookie passed')

    del row['loginUi']
    row['loginUrl'] = CODE
    source, info = add(row)
    assert info['outcome'] == 'browser'
    assert handoff(cmd, dict(source=source, action='open'), 'link', CODE) == 'opened'
    assert status() == 'signedOut'
    print('code exchange, no false positives, standalone links and unsupported targets passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    parser.add_argument('--sample', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, replay(PhoneSite) as (server, origin):
        os.environ.update(KL_SOURCE_SESSION=tmp+'/runtime', KL_SOURCE_AUTH=tmp+'/private',
                          KL_SOURCE_CACHE=tmp+'/cache', KL_SOURCE_MEMORY=tmp+'/memory')
        verify([str(args.worker.resolve()), tmp+'/state'], Path(tmp), server, origin, args.sample)
