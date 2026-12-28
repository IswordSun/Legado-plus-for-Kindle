"""Offline discovery regression. A fictional login can never authorize the real website.

The unchanged discovery menu is tested for refusal separately from an alternative
first-party library. Neither case adds deviceAuthorization or personalShelf.
Use port 0 and --worker .build/site-cookie/host/kindle-worker for the host run.
"""
import base64
import json
import os
import re
import shlex
import tempfile

from browser_authorize_simulator import ROOT, arguments, check, guest
from browser_simulator import RUNTIME, stage_form_helper
from personal_device_replay import BOOK, ORIGIN, PROTECTED, PROFILE, protected_books
from shushan_independent_replay import run, verify
from site_cookie_replay import Account, LOGIN, device, site_replay, site_sample
from source_login_replay import Site, challenge, replay, request, spec, submit


class LocalBooks(Account):
    def do_GET(self):
        if self.path == PROFILE or self.path not in PROTECTED:
            return super().do_GET()
        self.server.calls.append(self.path)
        if (self.headers.get_all('Cookie') != ['sessionid=fake-pair-01']
                or self.headers.get('x-novel-token') or self.headers.get('Authorization')):
            return self.send_error(403)
        value = [BOOK] if self.path == '/library' else PROTECTED[self.path]
        self.page(json.dumps(dict(code=0, data=value), ensure_ascii=False))


def fixture(sample, secure, direct):
    row = site_sample(sample, ORIGIN, secure)
    check('deviceAuthorization' not in row['loginUi'] and 'personalShelf' not in row['loginUi'],
          'sample must not supply a device grant')
    protected_books(row, secure)
    # Only localSend inside the TLS test fixture can reach the test website.
    # No untrusted discovery request has a physical upstream.
    row['exploreUrl'] = row['exploreUrl'].replace('fanqienovel.com', secure.split('//')[1])
    row['searchUrl'] = '@js:throw Error("discovery must not search")'
    if direct:
        # Same login and ruleExplore. Replace the aggregator-only shelf URL
        # with a fictional first-party book list for the positive control.
        row['exploreUrl'] += """
        sort.forEach(function(entry) {
            if (entry.title === '我的书架（全部）' && entry.url)
                entry.url = 'data:application/json;base64,' +
                    java.base64Encode(privateBook.call(this, '/library', buildHeaders.call(this)));
        });
        JSON.stringify(sort);
        """
    return row


def exercise(command, args, site, secure, ui=None):
    for direct in (False, True):
        site.calls.clear()
        row = fixture(args.sample, secure, direct)
        primary, other = run(command, 'import', sources=[row, spec(ORIGIN)])['files']
        caps = {s['source']: s['capabilities'] for s in run(command, 'source_view')}
        check('personalShelf' in caps[primary] and 'personalShelf' not in caps[other],
              'discovery detection failed')
        def shelf():
            return run(command, 'personal_shelf', source=primary, page=1)
        check(shelf().get('loginRequired') == 1 and not site.calls, 'anonymous shelf request')
        form = run(command, 'source_login', source=primary, action='open')
        if ui:
            ui(primary, direct, False)
        else:
            fields = {'邮箱':'demo@example.invalid', '密码':'only-local'}
            run(command, 'source_login', **submit(primary, form, 2, fields))
            before = shelf()
            check(before.get('shelfMissing') == 1 and not before['books'] and not site.calls,
                  f'aggregate login looked like site login {before}')
            outcome = device(command, submit(primary, form, 18, {}), secure+LOGIN)
            check(outcome == 'authorized', 'local website did not verify the login')
        check(site.calls[:4] == [LOGIN, '/signin', '/welcome', PROFILE], 'missing site profile check')
        if direct:
            verify(command, primary, discovery=True)
            check('/library' in site.calls and site.calls[-4:] == ['/detail','/catalog','/chapter/1','/chapter/2'],
                  'unexpected first-party reading sequence')
        else:
            result = shelf()
            check(result.get('shelfDelegation') == 1 and not result['books'],
                  f'expected third-party session refusal {result}')
            check('/library' not in site.calls, 'unexpected library request')
            print('Original discovery selected, third-party forwarding refused')
        if ui:
            ui(primary, direct, True)
        run(command, 'source_login', **submit(primary, form, 19, {}))
        calls = list(site.calls)
        result = shelf()
        check(result.get('shelfMissing') == 1 and not result['books'] and calls == site.calls,
              'site logout kept book access')
        run(command, 'source_login', source=primary, action='logout')
        check(shelf().get('loginRequired') == 1, 'primary logout retained shelf')
    print('Both account boundaries and logout passed')


def generic_cases(command):
    # Other authors can use plain title::URL lists or a JSON discovery menu.
    def url(title):
        data = json.dumps({'items': [dict(title=title, url='https://example.invalid/book')]}).encode()
        return 'data:application/json;base64,' + base64.b64encode(data).decode()

    mine, public = url('我的灯塔'), url('公开榜单')
    cases = [
        ('推荐::' + public + '&&📚 我的書架::' + mine, True),
        (json.dumps([dict(title='个人书架', url=''), dict(title='我的藏书', url=mine)],
                    ensure_ascii=False), True),
        ('我的书架::' + mine + '&&个人书架::' + public, False),
        ('我的书架推荐::' + public, False),
    ]
    for i, (menu, expected) in enumerate(cases):
        row = spec(ORIGIN)
        row.update(bookSourceUrl=ORIGIN+'/list'+str(i), exploreUrl=menu,
                   ruleExplore=dict(bookList='$.items', name='$.title', bookUrl='$.url'))
        name, = run(command, 'import', sources=row)['files']
        meta = next(s for s in run(command, 'source_view') if s['source'] == name)
        check(('personalShelf' in meta['capabilities']) == expected, 'wrong static shelf capability')
        form = run(command, 'source_login', source=name, action='open')
        run(command, 'source_login', **submit(name, form, 2, {'邮箱':'demo', '口令':'only-local'}))
        result = run(command, 'personal_shelf', source=name, page=1)
        if expected:
            check([book['name'] for book in result['books']] == ['我的灯塔'], f'wrong selection {result}')
        else:
            check(result.get('shelfMissing') == 1 and not result['books'], 'ambiguous menu selected')
        run(command, 'source_login', source=name, action='logout')
    check(not request(command, 'personal_shelf', page=1)['ok'], 'unscoped shelf accepted')
    check(not request(command, 'personal_shelf', source=name, page=0)['ok'], 'invalid page accepted')
    legacy = spec(ORIGIN)
    legacy['loginUi'][4].update(personalShelf=True, deviceAuthorization=dict(start='/a', exchange='/b'))
    legacy.update(bookSourceUrl=ORIGIN+'/legacy', searchUrl=public)
    name, = run(command, 'import', sources=legacy)['files']
    form = run(command, 'source_login', source=name, action='open')
    run(command, 'source_login', **submit(name, form, 2, {'邮箱':'demo', '口令':'only-local'}))
    check(run(command, 'search', source=name, key='我的书架', page=1)[0]['name'] == '公开榜单',
          'expected public fallback in ordinary search')
    result = run(command, 'personal_shelf', source=name, page=1)
    check(result.get('loginRequired') == 1 and not result['books'], 'public fallback shown as private')
    run(command, 'source_login', source=name, action='logout')
    with replay(Site) as (server, origin):
        row = spec(origin)
        row.update(enabledCookieJar=True, ruleExplore=dict(bookList='$.items', name='$.title', bookUrl='$.url'),
                   exploreUrl="""@js:
                   var result = JSON.parse(java.ajax(baseUrl.replace('/json','/text')));
                   if (result.body !== 'welcome') throw Error('missing session');
                   '我的书架::""" + mine + "';")
        name, = run(command, 'import', sources=row)['files']
        form = run(command, 'source_login', source=name, action='open')
        check(challenge(command, submit(name, form, 3, {}))['result']['outcome'] == 'success',
              'missing local session')
        result = run(command, 'personal_shelf', source=name, page=1)
        check([book['name'] for book in result['books']] == ['我的灯塔']
              and server.calls == ['/otp', '/text'], f'dynamic discovery did not reuse session {result}')
        run(command, 'source_login', source=name, action='logout')
    print('Static, JSON, ambiguous, mislabeled, unscoped and invalid discovery cases passed')


def simulate(args, site, secure):
    helper = ROOT/'.build/classic-js/target/armv7-unknown-linux-musleabi/release/kindle-form-js'
    with guest(args.port, args.key, [(site.server_port,site.server_port)], require_helper=True) as (remote,shell):
        print(shell('uname -r; cat /etc/prettyversion.txt').decode().strip())
        path = shell('umask 077; mktemp -d /dev/shm/kl-shelf-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-shelf-[a-zA-Z0-9]+',path), 'unexpected directory')
        try:
            stage_form_helper(shell, helper.read_bytes())
            try:
                for name, file in [('worker', args.worker), ('ui', args.ui), ('font', args.font)]:
                    shell(f'cd {path}; cat >{name}; chmod 700 {name}', file.read_bytes())
                env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
                       f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
                worker = remote + [f'{env} {path}/worker {path}/state']
                size = ' '.join(map(str, args.screen))
                def ui(source, direct, shelf):
                    mode = 'direct' if direct else 'blocked'
                    flag = 'KL_TEST_PERSONAL_SHELF='+mode
                    if not shelf:
                        flag += ' KL_TEST_DEVICE_WINDOW=seed KL_TEST_DEVICE_LOGIN=1'
                    output = shell(f'cd {path}; ulimit -c 0; {env} {flag} KL_TEST_CAPTURE=web-saved.pgm,personal-shelf.pgm,shelf-login.pgm '
                                   f'{path}/ui {path}/font {path}/worker {path}/state {size} '
                                   f'{shlex.quote(source)} unused')
                    check((b'shelf on Kindle passed' if shelf else b'Rechecked shelf') in output,
                          'missing UI result')
                    if args.evidence:
                        args.evidence.mkdir(exist_ok=True, parents=True)
                        name = 'personal-shelf.pgm' if shelf else 'web-saved.pgm'
                        (args.evidence/(mode+'-'+name)).write_bytes(shell(f'cd {path}; cat {name}'))
                        if not shelf:
                            (args.evidence/'shelf-login.pgm').write_bytes(shell(f'cd {path}; cat shelf-login.pgm'))
                site.case = 'engine'
                exercise(worker,args,site,secure,ui)
            finally:
                shell(f'rm -f {RUNTIME}/form-js; rmdir {RUNTIME}')
        finally:
            shell(f'rm -rf {path}')


if __name__ == '__main__':
    args = arguments(__doc__)
    with site_replay(ROOT/'.build/site-cookie', LocalBooks) as (site, secure):
        if args.port:
            simulate(args,site,secure)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                for key in ('AUTH','SESSION','MEMORY','CACHE'):
                    os.environ['KL_SOURCE_'+key] = tmp+'/'+key.lower()
                command = [str(args.worker.resolve()),tmp+'/state']
                exercise(command,args,site,secure)
                generic_cases(command)
