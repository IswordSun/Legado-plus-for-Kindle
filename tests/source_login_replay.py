"""Offline login contract. Optional local source uses a stub instead of its login endpoint."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

from login_headers_replay import replay, Pages
from source_replay import request, make_sources


class Site(Pages):
    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path == '/otp':
            self.send_response(200)
            self.send_header('Set-Cookie', 'auth=otp; HttpOnly; Path=/')
            data = b'{}'
        elif self.path == '/text' and (self.headers.get('X-Reader') == 'demo' or
                                      self.headers.get('Cookie') == 'auth=otp'):
            self.send_response(200)
            data = b'{"body":"welcome"}'
        else:
            self.send_response(401)
            data = b'{}'
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def sample(path):
    source = json.loads(path.read_text(encoding='utf-8-sig'))
    if isinstance(source, list):
        source, = source
    # Preserve loginUi, loginUrl and the shared library. Intercept login before
    # any network call, even if the selected source host changes.
    source['jsLib'] = '''
    java.ajax = function(target) {
        if (target.indexOf('/api/login,') < 0) throw Error('unexpected endpoint');
        var body = JSON.parse(JSON.parse(target.substring(target.indexOf(',')+1)).body);
        if(body.email !== 'demo@example.invalid' || body.password !== 'only-local') return '{"code":1}';
        return JSON.stringify({code:0, data:{token:'offline-token', user:{nickname:'tester'}}});
    };
    ''' + source['jsLib']
    return source


def spec(origin):
    row = make_sources(origin)[1]
    row.update(bookSourceName='灯塔书库', loginUi=[
        dict(name='邮箱', type='text'), dict(name='口令', type='password'),
        dict(name='登录', type='button', action='login()'),
        dict(name='验证码登录', type='button', action='otp()'),
        dict(name='网页登录', type='button', action='java.startBrowserAwait("https://example.invalid")'),
    ], loginUrl='''@js:
        function login() {
            if (result.get('邮箱') !== 'demo' || source.getLoginInfoMap().get('口令') !== 'only-local') {
                source.putLoginHeader({'X-Reader':'wrong'});
                throw Error(result.get('口令'));
            }
            source.putLoginHeader({'X-Reader':'demo'});
        }
        function otp() {
            if (java.getVerificationCode('验证码') !== '3569') return false;
            java.ajax(baseUrl.replace('/json','/otp'));
            return true;
        }
    ''')
    return row


def submit(file, ui, index, form):
    return dict(source=file, action='submit', revision=ui['revision'], layout=ui['layout'],
                index=index, form=form)


def challenge(command, fields, answer=b'3569\n', op='source_login'):
    a, b = socket.socketpair()
    with a, b:
        a.settimeout(10)
        with subprocess.Popen(['/bin/sh', '-c', 'exec 3<&' + str(b.fileno()) + '; exec "$@"',
                               'challenge', *command, '--interactive'], pass_fds=[b.fileno()],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            child.stdin.write(json.dumps(dict(op=op, **fields)).encode())
            child.stdin.close()
            assert a.recv(4, socket.MSG_WAITALL) == bytes(4)
            if answer:
                a.sendall(answer)
            else:
                a.shutdown(socket.SHUT_WR)
            return json.load(child.stdout)


def verify(command, origin, sample_path):
    def run(op, **fields):
        reply = request(command, op, **fields)
        assert reply['ok'], (op, reply.get('error'))
        return reply['result']

    def login(**fields):
        return run('source_login', **fields)

    def add(row):
        file, = run('import', sources=row)['files']
        return file, login(source=file, action='open')

    row = spec(origin)
    file, ui = add(row)
    assert 'loginForm' in run('source_view')[0]['capabilities']
    assert ui['status'] == 'signedOut' and ui['items'][1]['type'] == 'password'
    assert 'action' not in ui['items'][2]
    params = submit(file, ui, 2, {'邮箱':'demo','口令':'only-local'})
    assert login(**params)['outcome'] == 'success'
    cmd = [*command]
    os.environ['KL_SOURCE_SESSION'] += '-restart'
    assert login(source=file, action='status')['status'] == 'signedIn'
    bad = request(cmd, 'source_login', **dict(params, form={'口令':'secret-invalid'}))
    assert not bad['ok'] and 'secret-invalid' not in str(bad)
    assert login(**submit(file, ui, 4, {}))['outcome'] == 'browser'
    assert 'welcome' in str(run('content', source=file, url=origin+'/text'))
    assert request(cmd,'content',source=file,url=origin+'/expire')['errorCode'] == 'SOURCE_LOGIN_REQUIRED'
    assert login(source=file, action='status')['status'] == 'expired'
    assert not challenge(command, submit(file, ui, 3, {}), None)['ok']
    assert login(source=file, action='status')['status'] == 'expired'
    assert challenge(command, submit(file, ui, 3, {}))['result']['outcome'] == 'success'
    assert 'welcome' in str(run('content', source=file, url=origin+'/text', refresh=True))
    assert login(source=file, action='logout')['status'] == 'signedOut'
    assert not request(cmd,'content',source=file,url=origin+'/text',refresh=True)['ok']
    assert login(**params)['outcome'] == 'success'
    row['loginUi'] = "@js:[{name:'用户',type:'text'},{name:'提交',type:'button',action:'login()'}]"
    new_file, dynamic = add(row)
    assert new_file == file and dynamic['status'] == 'signedOut' and len(dynamic['items']) == 2
    assert not request(cmd,'source_login', **params)['ok']
    print('forms, isolation, restart, HTTP 401, OTP, cookie, logout and rule replacement passed')
    row['loginUi'] = [dict(name='线路', type='toggle', chars=['甲', '乙']),
                      dict(name='方式', type='select', chars=['一', '二'], default='二')]
    _, options = add(row)
    assert [item['value'] for item in options['items'][:2]] == ['甲', '二']
    row['loginUi'] = {'version': 2}
    row['loginUrl'] = '''@js:
        function loginUi(state) {
            return JSON.stringify({rows:[{name:'账号',key:'user',type:'text'},
                {name:'确认',type:'button',action:'validate'}]});
        }
        function loginAction(action, state, form) {
            if(action !== 'validate' || form.user !== 'demo') return false;
            source.putLoginHeader({'X-Reader':'demo'});
            return true;
        }'''
    file, ui = add(row)
    assert login(**submit(file, ui, 1, {'账号': 'demo'}))['status'] == 'signedIn'
    assert login(source=file, action='logout')['status'] == 'signedOut'
    print('select, toggle and single-step loginAction passed')
    # Some login pages return a CSRF cookie even when credentials are rejected.
    # A script ending in return java.toast(...) is not proof of authentication.
    failure = dict(row, loginUi=[dict(name='提交', type='button', action='login()')],
                   loginUrl="""@js:function login() {
                       java.ajax(baseUrl.replace('/json','/otp'));
                       return java.toast('incorrect password');
                   }""")
    file, ui = add(failure)
    answer = login(**submit(file, ui, 0, {}))
    assert answer['status'] == 'signedOut' and answer['outcome'] == 'unchanged'
    assert not request(command, 'content', source=file, url=origin+'/text', refresh=True)['ok']
    print('failure toast with a cookie did not sign in or change page access')
    row['loginCheckJs'] = '''
        if (result.code() === 401 && java.getVerificationCode('输入验证码') === '3569') {
            source.putLoginHeader({'X-Reader':'demo'});
            result = java.getStrResponse(null, null);
        }
        result
    '''
    file, _ = add(row)
    check = dict(source=file, url=origin+'/text', refresh=True)
    assert request(command, 'content', **check)['errorCode'] == 'SOURCE_VERIFICATION_REQUIRED'
    assert challenge(command, check, op='content')['result']['body'] == 'welcome'
    print('interactive chapter challenge and noninteractive fallback passed')
    if sample_path:
        row = sample(sample_path)
        file, ui = add(row)
        assert len(ui['items']) == 29
        raw = row['loginUi']
        controls = json.loads(raw) if isinstance(raw, str) else raw
        toggle = next(i for i, item in enumerate(controls) if item.get('action') == 'toggleRefresh()')
        for expected in ('on', 'off'):
            result = login(**submit(file, ui, toggle, {}))
            assert result['outcome'] == 'updated' and result['status'] == 'signedOut'
            settings = [json.loads(path.read_bytes())['default'] for path in
                        Path(os.environ['KL_SOURCE_CACHE']).glob('variables-*.json')]
            assert any(v and json.loads(v)[0]['chapter_refresh_force'] == expected for v in settings)
        result = login(**submit(file, ui, 2, {'邮箱':'demo@example.invalid','密码':'only-local'}))
        assert result['status'] == 'signedIn', result
        assert login(**submit(file, ui, 4, {}))['status'] == 'signedOut'
        print('local sample: 29 controls, settings toggle, login(true), offline token and logout passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    parser.add_argument('--sample', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, replay(Site) as (_, origin):
        os.environ.update(KL_SOURCE_SESSION=tmp+'/runtime', KL_SOURCE_AUTH=tmp+'/private',
                          KL_SOURCE_CACHE=tmp+'/cache', KL_SOURCE_MEMORY=tmp+'/memory')
        verify([str(args.worker.resolve()), tmp+'/state'], origin, args.sample)
        for f in Path(tmp).rglob('*'):
            if f.is_file():
                assert b'secret-invalid' not in f.read_bytes(), f.name
