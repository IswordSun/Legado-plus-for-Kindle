"""Drive the native login form protocol with one worker per flow."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import tempfile

from source_login_replay import Site, make_sources, replay, request, submit


def flow_spec(origin):
    """Two offline steps shared with the Kindle UI replay. No HTTP calls."""
    row = make_sources(origin)[1]
    row.update(bookSourceName='两步登录', bookSourceUrl=origin + '/flow',
               loginUi={'version': 2}, loginUrl="""@js:
        function temporary(step) {
            // Split so the imported source itself never contains the sentinel.
            return 'flow-' + 'private-' + step;
        }
        function stage(step) {
            source.putLoginHeader({'X-Reader': temporary(step)});
            source.setVariable('flow', temporary(step));
        }
        function loginUi(state) {
            if (!state.account) {
                stage('open');
                return JSON.stringify({rows:[
                    {name:'账号', type:'text', key:'user'},
                    {name:'下一步', type:'button', action:'next'}
                ]});
            }
            if (state.account !== 'demo') throw Error('invalid account');
            return JSON.stringify({rows:[
                {name:'验证码', type:'text', key:'code'},
                {name:'登录', type:'button', action:'login'}
            ]});
        }
        function loginAction(action, state, form) {
            if (action === 'next' && form.user === 'demo' && !state.account) {
                stage('pending');
                return JSON.stringify({state:{account:form.user, ticket:temporary('ticket')}});
            }
            if (action !== 'login' || state.account !== 'demo' ||
                state.ticket !== temporary('ticket') ||
                source.getLoginHeaderMap().get('X-Reader') !== temporary('pending'))
                throw Error('lost login state');
            if (form.code !== '3569') {
                stage('failed');
                return JSON.stringify({error:{code:'验证码有误'}});
            }
            source.setVariable('flow', 'accepted');
            source.putLoginHeader({'X-Reader':'demo'});
            return true;
        }
    """)
    return row


def cookie_spec(origin):
    row = flow_spec(origin)
    row.update(bookSourceName='会话测试', bookSourceUrl=origin + '/cookie-flow')
    # /text requires the HttpOnly cookie. The header is still temporary at
    # this point, and the final 'demo' header is only set after this check.
    row['loginUrl'] += """
        var offlineAction = loginAction;
        loginAction = function(action, state, form) {
            if (action === 'next') java.ajax(baseUrl.replace('/cookie-flow','/otp'));
            if (action === 'login' && form.code === '3569') {
                if (source.getVariable('flow') !== temporary('pending'))
                    throw Error('lost variable');
                var response = java.ajax(baseUrl.replace('/cookie-flow','/text'));
                if (JSON.parse(response).body !== 'welcome') throw Error('lost cookie');
            }
            return offlineAction(action, state, form);
        };
    """
    return row


@contextmanager
def interactive(command, source, fields=None):
    ui, worker = socket.socketpair()
    with ui, worker:
        ui.settimeout(10)
        argv = ['/bin/sh', '-c', f'exec 3<&{worker.fileno()}; exec "$@"',
                'login-form', *command, '--interactive']
        with subprocess.Popen(argv, pass_fds=[worker.fileno()], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            worker.close()
            try:
                child.stdin.write(json.dumps(dict(op='source_login', **(fields or dict(
                    source=source, action='open')))).encode())
                child.stdin.close()
                with ui.makefile('rb') as stream:
                    yield child, ui, stream
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)


def read_form(stream, names, retry=False, types=None):
    header = stream.read(4)
    assert len(header) == 4, ('missing form', names)
    length, = struct.unpack('>I', header)
    assert 0x80000000 < length <= 0x80000000 + 192 * 1024, hex(length)
    data = stream.read(length & 0x7fffffff)
    assert b'flow-private-' not in data
    form = json.loads(data)['result']
    assert form['outcome'] == 'form' and form.get('retry', False) is retry
    assert [item['name'] for item in form['items']] == names
    assert [item['type'] for item in form['items']] == (types or ['text', 'button'])
    assert 'state' not in form and all('action' not in item for item in form['items'])
    return form


def send(ui, source, form, value, index=1):
    fields = submit(source, form, index, {form['items'][0]['name']: value})
    data = json.dumps(dict(op='source_login', **fields), ensure_ascii=False).encode()
    ui.sendall(struct.pack('>I', len(data)) + data)


def finish(child):
    assert child.wait(timeout=10) == 0
    reply = child.stdout.read()
    assert b'flow-private-' not in reply + child.stderr.read()
    return json.loads(reply)


def exercise(command, source, stop, check):
    with interactive(command, source) as (child, ui, stream):
        account = read_form(stream, ['账号', '下一步'])
        check()
        if stop == 'open':
            ui.shutdown(socket.SHUT_WR)
            assert not finish(child)['ok']
            return
        send(ui, source, account, 'demo')
        code = read_form(stream, ['验证码', '登录'])
        assert account['revision'] == code['revision'] and account['layout'] != code['layout']
        check()
        if stop == 'kill':
            child.kill()
            assert child.wait(timeout=10) == -signal.SIGKILL
            return
        if stop == 'forged':
            send(ui, source, dict(code, layout=account['layout']), '3569')
            assert not finish(child)['ok']
            return
        send(ui, source, code, '0000')
        retry = read_form(stream, ['验证码', '登录'], retry=True)
        assert retry['items'] == code['items'] and retry['revision'] == code['revision']
        check()
        if stop == 'cancel':
            ui.shutdown(socket.SHUT_WR)
            assert not finish(child)['ok']
            return
        send(ui, source, retry, '3569')
        result = finish(child)['result']
        assert result['outcome'] == 'success' and result['status'] == 'signedIn'


def verify(command, root, server, origin):
    def run(op, **fields):
        reply = request(command, op, **fields)
        assert reply['ok'], (op, reply.get('error'))
        return reply['result']

    def clean():
        for path in root.rglob('*'):
            if path.is_file():
                assert b'flow-private-' not in path.read_bytes(), path.name

    source, = run('import', sources=flow_spec(origin))['files']
    exercise(command, source, None, clean)
    assert not server.calls, server.calls
    clean()
    for stop in ('open', 'kill', 'forged', 'cancel'):
        exercise(command, source, stop, clean)
        clean()
        assert run('source_login', source=source, action='status')['status'] == 'signedIn'
        assert run('content', source=source, url=origin+'/text', refresh=True)['body'] == 'welcome'
    print('Two steps, retry, cancellation, SIGKILL, stale layout and prior login passed')

    with interactive(command, source) as (child, ui, stream):
        send(ui, source, read_form(stream, ['账号', '下一步']), 'demo')
        code = read_form(stream, ['验证码', '登录'])
        # A second foreground operation revoked the old account during input.
        assert run('source_login', source=source, action='logout')['status'] == 'signedOut'
        send(ui, source, code, '3569')
        assert not finish(child)['ok']
    assert run('source_login', source=source, action='status')['status'] == 'signedOut'
    clean()
    print('An older multi-step login cannot restore a revoked session')

    server.calls.clear()
    source, = run('import', sources=cookie_spec(origin))['files']
    exercise(command, source, None, clean)
    assert server.calls == ['/otp', '/text'], server.calls
    clean()
    print('Intermediate HttpOnly cookie and variable survived retry without repeating step one')

    row = flow_spec(origin)
    row.update(bookSourceUrl=origin+'/toggle', loginUrl="""@js:
        function loginUi(state) {
            return {rows: [
                {type:'toggle', key:'useOtp', name:'短信验证', value:state.sms || 'false', action:'switch'},
                {type:'button', name:'取消', action:'cancel'}
            ]};
        }
        function loginAction(action, state, input) {
            if (action === 'switch') return {state:{sms:input.useOtp}};
            if (action !== 'cancel' || state.sms !== 'true') throw Error('wrong toggle');
            source.putLoginHeader({'X-Reader':'flow-'+'private-'+'cancel'});
            return {close:true};
        }
    """)
    source, = run('import', sources=row)['files']
    with interactive(command, source) as (child, ui, stream):
        for index, value in enumerate(('false', 'true')):
            form = read_form(stream, ['短信验证', '取消'], types=['toggle', 'button'])
            assert form['items'][0]['trigger'] and form['items'][0]['value'] == value
            send(ui, source, form, 'true', index=index)
        assert finish(child)['result']['outcome'] == 'close'
    assert run('source_login', source=source, action='status')['status'] == 'signedOut'
    clean()
    print('Toggle action, object return values and explicit close passed')

    row.update(bookSourceUrl=origin+'/handoff', loginUrl="""@js:
        function loginUi(state) {
            return {rows:[{name:'账号', type:'text', key:'user'},
                {name:'确认', type:'button', action:'confirm'}]};
        }
        function loginAction(action, state, input) {
            if (action !== 'confirm') throw Error('unexpected action');
            return {login:{username:input.user}, close:true};
        }
        function login() {
            if (source.getLoginInfoMap().get('username') !== 'demo') return false;
            source.putLoginHeader({'X-Reader':'demo'});
        }
    """)
    source, = run('import', sources=row)['files']
    with interactive(command, source) as (child, ui, stream):
        form = read_form(stream, ['账号', '确认'])
        send(ui, source, form, 'demo')
        assert finish(child)['result']['status'] == 'signedIn'
    assert run('content', source=source, url=origin+'/text', refresh=True)['body'] == 'welcome'
    row['loginUrl'] = row['loginUrl'].replace("return {rows:[", "return {rows:[{name:'其他',type:'password',key:'user'},")
    source, = run('import', sources=row)['files']
    assert not request(command, 'source_login', source=source, action='open')['ok']
    print('Login field handoff and ambiguous input rejection passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, replay(Site) as (server, origin):
        os.environ.update(KL_SOURCE_SESSION=tmp+'/runtime', KL_SOURCE_AUTH=tmp+'/private',
                          KL_SOURCE_CACHE=tmp+'/cache', KL_SOURCE_MEMORY=tmp+'/memory')
        verify([str(args.worker.resolve()), tmp+'/state'], Path(tmp), server, origin)
