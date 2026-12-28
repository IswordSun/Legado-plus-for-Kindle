"""Test opt-in device grants on disposable Kindle guests with LegadoLab.

The extra loginUi field and the protected test library belong to a fictional
provider. The sample itself is never edited and has no device grant service.
"""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
import json
import re
import secrets
import shlex
from urllib.parse import urlsplit

from android_companion_replay import PACKAGE, adb, android_fixture, verify_stopped
from browser_authorize_simulator import ROOT, SCREENS, arguments, check, forward, guest
from phone_input_replay import wait_for
from shushan_independent_replay import run, verify
from site_cookie_replay import site_sample, site_replay
from source_login_replay import request, spec, submit

ORIGIN = 'http://127.0.0.1:1'
PROFILE = '/api/user/info/v2'
SHELF = '我的书架'
PROGRESS = '/progress?bookId=island'
BOOK = dict(source='番茄小说', title='海岛来信', author='测试作者', book_id='island',
            tab='novel', sing='synthetic', desc='灯塔上的来信', tags='故事')
PROTECTED = {
    PROFILE: {'name': 'fictional-reader'},
    '/library': {'list': [BOOK]},
    '/detail': BOOK,
    '/catalog': [dict(title=f'第{i}章', source='番茄小说', book_id='island',
                      item_id=f'letter{i}', chapter_index=i, sing=f'chapter{i}') for i in (1, 2)],
    **{f'/chapter/{i}': {'content': f'海岛来信第{i}章。海风吹过灯塔。'} for i in (1, 2)}
}
DISCUSSION = {
    '/reviews/2/marks': [{'index': 1, 'count': 1}],
    '/reviews/2/paragraph/1': [{'author': '阿青', 'text': '听见了海风。'}],
    '/reviews/2/chapter': [{'author': '小满', 'text': '下一章会有回信吗？'}],
}


class DeviceSite(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, *, issued=False):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        if issued:
            self.send_header('Set-Cookie', f'sessionid={self.server.session}; '
                             'Path=/; HttpOnly; Secure; Max-Age=3600')
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self):
        return (self.server.issued and not self.headers.get('x-novel-token')
                and not self.headers.get('Authorization')
                and self.headers.get_all('Cookie') == ['sessionid=' + self.server.session])

    def do_POST(self):
        site = self.server
        site.calls.append(self.path)
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        if self.path == '/progress':
            if not self.authorized() or json.loads(body) != dict(bookId='island', chapterId='letter1'):
                return self.send_error(403)
            site.progress = 'letter1'
            return self.reply({})
        if self.headers.get('Cookie') or self.headers.get('Authorization'):
            return self.send_error(403)
        if site.calls == ['/device/start'] and not body:
            return self.reply(dict(device_code=site.code, verification_uri_complete=site.verification,
                                   expires_in=180))
        if (site.calls == ['/device/start', '/device/exchange'] and site.approved
                and json.loads(body) == {'device_code': site.code}):
            site.issued = True
            return self.reply({'authorized': True}, issued=True)
        self.send_error(403)

    def do_GET(self):
        site = self.server
        site.calls.append(self.path)
        if not self.authorized():
            return self.send_error(403)
        if self.path == PROGRESS:
            return self.reply({'chapterId': site.progress})
        entry = PROTECTED.get(self.path, DISCUSSION.get(self.path))
        if entry is None:
            return self.send_error(404)
        self.reply({'code': 0, 'data': entry})


def personal_source(path, secure):
    row = site_sample(path, ORIGIN, secure)
    buttons = json.loads(row['loginUi'])
    check(buttons[18]['action'] == 'fq_login()', 'sample changed')
    buttons[18]['deviceAuthorization'] = {'start': '/device/start', 'exchange': '/device/exchange'}
    buttons[18]['personalShelf'] = True
    buttons[18]['deviceProgress'] = dict(origin=secure, path='/progress')
    row['loginUi'] = json.dumps(buttons, ensure_ascii=False)
    row['ruleReview'] = dict(
        deviceOrigin=secure,
        reviewSummaryUrl=secure+'/reviews/2/marks',
        summaryListRule='$.data', summaryParagraphIndexRule='$.index', summaryCountRule='$.count',
        reviewDetailUrl=secure+'/reviews/2/paragraph/{{paraIndex}}',
        detailListRule='$.data', detailNameRule='$.author', detailContentRule='$.text',
        chapterReviewUrl=secure+'/reviews/2/chapter',
        reviewList='$.data', authorRule='$.author', contentRule='$.text',
    )
    protected_books(row, secure)
    script = row['searchUrl'].strip()
    check(script.endswith('</js>'), 'unexpected search script')
    row['searchUrl'] = script[:-5] + '''
    if (key !== '我的书架' || result.indexOf('/api/search?keyword=') === -1)
        throw Error('unexpected search');
    result = 'data:application/json;base64,' +
        java.base64Encode(privateBook.call(this, '/library', buildHeaders.call(this)));
    </js>'''
    return row


def protected_books(row, secure):
    # Preserve the sample's sign-in and data parsers. Route all book data to
    # the synthetic personal library. The aggregate header is checked here
    # but never sent to that library.
    row['jsLib'] += '''
    var fixtureSite = ''' + json.dumps(secure) + ''';
    function privateBook(path, headers) {
        if (!headers || headers['x-novel-token'] !== 'offline-token' || headers.Cookie)
            throw Error('missing aggregate account');
        var ref = getSessionId.call(this);
        if (ref !== 'KL_BOUND_SESSION') throw Error('missing private account');
        return localSend(fixtureSite + path + ',' +
            JSON.stringify({method:'GET', headers:{Cookie:'sessionid=' + ref}}));
    }
    var fixtureLogin = java.ajax;
    java.ajax = function(url) {
        var route = url.split(',')[0];
        if (route.endsWith('/api/login') || route === fixtureSite + '/api/user/info/v2')
            return fixtureLogin(url);
        var opts = JSON.parse(url.slice(url.indexOf(',')+1));
        var data = JSON.parse(opts.body);
        if (data.book_id !== 'island' || data.source !== '番茄小说') throw Error('bad book');
        if (route.endsWith('/api/detail')) return privateBook('/detail', opts.headers);
        if (route.endsWith('/api/catalog')) return privateBook('/catalog', opts.headers);
        if (route.endsWith('/api/content') && data.item_id === 'letter'+data.chapter_index)
            return privateBook('/chapter/'+data.chapter_index, opts.headers);
        throw Error('unhandled route');
    };
    '''


def verify_discussion(worker, source, site, book, toc, chapters, content):
    check(content.get('reviewFlags') == 3, 'missing paragraph or chapter capability')
    fields = dict(source=source, book_url=book, url=chapters[1]['url'])
    marks = run(worker, 'review_marks', **fields, toc_url=toc,
                book_name=BOOK['title'], chapter_name=chapters[1]['name'])
    end = len(content['body'].splitlines()[0].rstrip().encode())
    check(marks['marks'] == [dict(id=1, count=1, end=end)], 'wrong paragraph marker')
    for paragraph, path in [(1, '/reviews/2/paragraph/1'), (0, '/reviews/2/chapter')]:
        items = run(worker, 'reviews', **fields, paragraph=paragraph, page=1)['items']
        check([dict(author=i['author'], text=i['body']) for i in items] == DISCUSSION[path],
              'wrong protected discussion')
    check(site.calls[-3:] == list(DISCUSSION), 'unexpected protected discussion requests')
    print('Protected paragraph marker, paragraph and chapter discussions passed', flush=True)
    return fields


def verify_progress(worker, source, site, book, toc, chapters):
    fields = dict(source=source, book_url=book)
    first = dict(fields, toc_url=toc, url=chapters[0]['url'], chapter_name=chapters[0]['name'])

    def resume_at(index):
        rows = run(worker, 'toc', **fields, url=toc, include_updates=True)
        check([r['url'] for r in rows if r.get('deviceResume') is True] == [chapters[index]['url']],
              'wrong personal reading position')
        return rows[0].get('catalogHash')

    original_hash = resume_at(1)
    run(worker, 'content', **first, cache_only=True, mark_read=True)
    check(site.progress == 'letter2', 'background caching changed personal progress')
    run(worker, 'content', **first, mark_read=True)
    check(site.progress == 'letter1', 'active reading did not update personal progress')
    check(original_hash and original_hash == resume_at(0), 'reading progress changed the catalog hash')
    check([path for path in site.calls if path.startswith('/progress')] ==
          [PROGRESS, '/progress', PROGRESS], 'extra or missing progress requests')
    site.progress = 'missing-chapter'
    rows = run(worker, 'toc', **fields, url=toc, include_updates=True)
    check(not any(r.get('deviceResume') for r in rows) and len(rows) == 2,
          'missing chapter must not hide the catalog or override local progress')
    print('Personal progress, passive cache, stable catalog, restart and missing chapter passed', flush=True)


def test_guest(args, site, phone, client, shell, path):
    for name, file in [('ui', args.ui), ('worker', args.worker), ('font', args.font)]:
        shell(f'cd {path}; cat >{name}; chmod 700 {name}', file.read_bytes())
    if args.layouts:
        for width, height, ppi in SCREENS:
            for w, h in [(width, height), (height, width)]:
                out = shell(f'cd {path}; ulimit -c 0; KL_TEST_ASSIST_LAYOUT=1 '
                            f'./ui font unused unused {w} {h} {ppi} unused unused')
                check(f'layout {w}x{h} passed'.encode() in out, 'missing layout result')
        print(2*len(SCREENS), 'portrait and landscape layouts passed', flush=True)
    env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
           f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
    worker = client + [f'{env} {path}/worker {path}/state']
    origin = 'https://' + urlsplit(phone.url).netloc
    primary, other = run(worker, 'import', sources=[personal_source(args.sample, origin), spec(ORIGIN)])['files']
    caps = {s['source']: s['capabilities'] for s in run(worker, 'source_view')}
    check({'personalShelf', 'paragraphReview', 'chapterReview'} <= set(caps[primary])
          and 'personalShelf' not in caps[other], 'wrong source capabilities')
    size = ' '.join(map(str, args.screen))
    command = (f'cd {path}; ulimit -c 0; unset KL_UPLOAD_FIREWALL; echo $$ >ui.pid; exec env {env} '
               f'KL_TEST_PERSONAL_DEVICE=1 KL_TEST_CAPTURE=device-authorized.pgm '
               f'{path}/ui {path}/font {path}/worker {path}/state {size} {shlex.quote(primary)} unused')
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(shell, command, timeout=180)
        try:
            # Only the test website talks to Android. /confirm is an empty
            # notification; the Kindle exchanges its own one-use code.
            wait_for(shell, path, job, 'portal.txt')
            mode, address, code = shell(f'cd {path}; cat portal.txt; rm portal.txt').decode('ascii').split()
            check(mode == 'personal' and re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}', address)
                  and re.fullmatch('[0-9]{8}', code), 'invalid guest challenge')
            with forward(client, urlsplit(address).port):
                phone.approve(address, code)
            check(b'independent site authorization passed' in job.result(), 'missing device result')
        finally:
            adb('shell', 'am', 'force-stop', PACKAGE)
            if not job.done():
                shell(f'cd {path}; if test -s ui.pid; then pid=$(cat ui.pid); '
                      'if test "$(readlink /proc/$pid/exe)" = "$PWD/ui"; then '
                      'kill -TERM "$pid" || true; fi; fi')
    verify_stopped()
    check(site.calls == ['/device/start', '/device/exchange', PROFILE], 'unexpected login sequence')
    check(run(worker, 'source_login', source=other, action='status')['status'] == 'signedOut',
          'other source gained authorization')
    # Every operation launches a fresh process. Only the website and
    # Kindle remain; no chapter is delivered by Android.
    book, toc, chapters, content = verify(worker, primary, key=SHELF)
    check(site.calls[3:] == list(PROTECTED)[1:], 'unexpected reading sequence')
    fields = verify_discussion(worker, primary, site, book, toc, chapters, content)
    verify_progress(worker, primary, site, book, toc, chapters)
    out = shell(f'cd {path}; ulimit -c 0; {env} KL_TEST_PERSONAL_SHELF=1 '
                f'{path}/ui {path}/font {path}/worker {path}/state {size} {shlex.quote(primary)} unused')
    check(b'Authorized shelf on Kindle passed' in out, 'missing personal shelf result')
    print('Kindle personal shelf opened from selected source', flush=True)
    if args.evidence:
        for name in ('personal-shelf.pgm', 'shelf-entry.pgm'):
            (args.evidence/name).write_bytes(shell(f'cd {path}; cat {name}'))
    form = run(worker, 'source_login', source=primary, action='open')
    result = run(worker, 'source_login', **submit(primary, form, 19, {}))
    check(result['outcome'] == 'updated' and result['status'] == 'signedIn',
          'personal logout disrupted main account')
    before = list(site.calls)
    shelf = run(worker, 'personal_shelf', source=primary, page=1)
    check(shelf.get('loginRequired') == 1 and not shelf['books'] and site.calls == before,
          'aggregate login alone still opened a personal shelf')
    denied = request(worker, 'search', source=primary, key=SHELF, page=1)
    check(denied.get('errorCode') == 'SOURCE_SCRIPT_FAILED' and site.calls == before,
          'personal library still accessible after personal logout')
    for paragraph in (0, 1):
        denied = request(worker, 'reviews', **fields, paragraph=paragraph, page=1)
        check(not denied['ok'] and site.calls == before, 'personal logout left review access')
    denied = request(worker, 'review_marks', **fields, toc_url=toc)
    check(not denied['ok'] and site.calls == before, 'personal logout left marker access')
    rows = run(worker, 'toc', source=primary, book_url=book, url=toc, include_updates=True)
    check(not any(r.get('deviceResume') for r in rows) and site.calls == before,
          'personal logout left progress access')
    check(run(worker, 'source_login', source=primary, action='logout')['status'] == 'signedOut',
          'primary logout failed')
    print('Device consent, profile, Android stop, protected library and isolated logout passed', flush=True)


def exercise(args):
    # Two separate loopback certs for the same synthetic authority. Only the
    # authorization decision is shared between the website and its API.
    with site_replay(ROOT/'.build/site-cookie', DeviceSite) as (site, _), \
            android_fixture(site, args.evidence) as phone:
        site.approved = site.issued = False
        site.progress = 'letter2'
        site.verification = phone.url
        site.code, site.session = secrets.token_hex(16), secrets.token_hex(24)
        with guest(args.port, args.key, [(urlsplit(phone.url).port, site.server_port)]) as (client, shell):
            print(shell('uname -r; cat /etc/prettyversion.txt').decode().strip(), flush=True)
            path = shell('umask 077; mktemp -d /dev/shm/kl-personal-XXXXXX').decode().strip()
            check(re.fullmatch('/dev/shm/kl-personal-[A-Za-z0-9]+', path), 'unexpected directory')
            try:
                test_guest(args, site, phone, client, shell, path)
            finally:
                print('Mock site calls', [urlsplit(p).path for p in site.calls], flush=True)
                if args.evidence:
                    pgm = shell(f'cd {path}; if test -s device-authorized.pgm; then cat device-authorized.pgm; fi')
                    if pgm:
                        (args.evidence/'kindle-authorized.pgm').write_bytes(pgm)
                shell(f'rm -rf {path}')


if __name__ == '__main__':
    exercise(arguments(__doc__, companion=True))
