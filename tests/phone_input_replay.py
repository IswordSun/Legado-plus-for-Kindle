"""Log in once from Android and stop Android before searching, reading and downloading.

Only the network-restricted Kindle guests and disposable LegadoLab emulator
are supported. All account data and books in this test are fictional.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import os
import re
import shlex
import time
from urllib.parse import parse_qs, urlsplit

import aggregate_http
from android_companion_replay import PACKAGE, adb, control, reverse, start_pair, verify_emulator, verify_stopped
from browser_authorize_simulator import arguments, check, forward, guest, SCREENS
from source_login_replay import Site, spec, replay, submit
from source_replay import make_sources, request
from shushan_independent_replay import row, run, verify, check_signed_out, verify_json_rows


def wait_for(shell, path, job, marker):
    until = time.monotonic()+55
    while time.monotonic()<until:
        if job.done():
            job.result()
            raise AssertionError('login exited before '+marker)
        if shell(f'cd {path}; if test -s {marker}; then echo ready; fi'):
            return
        time.sleep(.2)
    raise AssertionError('missing Kindle marker '+marker)


def input_once(client, shell, path, job, evidence, generic, review, reject, challenge):
    wait_for(shell, path, job, 'portal.txt')
    qr = shell(f'cd {path}; cat portal.txt; rm portal.txt').decode('ascii').strip()
    check(re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/#input1\.[A-Za-z0-9_-]{43}', qr),
          'not a loopback input channel')
    port = urlsplit(qr).port
    with forward(client, port), reverse(port):
        scoped = os.getenv('KL_TEST_SCOPED_LOGIN') == '1'
        check(not scoped or generic, 'scoped login expects the local generic rule')
        start_pair(qr, source='灯塔书库' if scoped else None)
        control('手机填表' if review else '登录 Kindle 书源')
        if evidence:
            (evidence/'phone-empty.png').write_bytes(adb('exec-out','screencap','-p'))
        control('请输入书源账号', tap=True)
        adb('shell', 'input', 'text', 'demo' if generic else 'demo@example.invalid')
        adb('shell', 'input', 'keyevent', 'KEYCODE_TAB')
        adb('shell', 'input', 'text', 'invalid-demo' if reject else 'only-local')
        ime = adb('shell', 'dumpsys', 'input_method')
        if b'mInputShown=true' in ime or b'mIsInputViewShown=true' in ime:
            adb('shell', 'input', 'keyevent', 'KEYCODE_BACK')
        control('填入 Kindle' if review else '登录到 Kindle', tap=True)
        if challenge:
            control('请在 Kindle 上继续验证')
        else:
            control('请在 Kindle 上确认登录' if review else '未能登录' if reject else 'Kindle 已登录')
            if scoped:
                control('返回书源管理')
        if evidence:
            (evidence/'phone-result.png').write_bytes(adb('exec-out','screencap','-p'))
        adb('shell','am','force-stop',PACKAGE)
        verify_stopped()
    if review:
        wait_for(shell, path, job, 'input-review.pgm')


def check_download(worker, source):
    # Do not refresh the catalog or chapters before checking the UI download.
    books = run(worker, 'shelf')
    check(len(books) == 1 and books[0]['name'] == '海岛来信' and books[0]['source'] == source,
          'missing or duplicate shelf entry')
    book = books[0]
    chapters = run(worker, 'toc', source=source, url=book['tocUrl'], book_url=book['bookUrl'])
    check([chapter['name'] for chapter in chapters] == ['第1章', '第2章'], 'wrong saved catalog')
    for index, chapter in enumerate(chapters, 1):
        content = run(worker, 'content', source=source, url=chapter['url'], book_url=book['bookUrl'],
                      toc_url=book['tocUrl'], book_name=book['name'], chapter_name=chapter['name'],
                      offline_open=True)
        check(f'海岛来信第{index}章。海风吹过灯塔。' in content.get('body', ''), 'missing offline chapter')
    print('Single shelf entry and fresh offline open of both chapters passed')


class BookSite(Site):
    def answer(self, status, data):
        reader = self.headers.get('X-Reader')
        self.server.calls.append((self.path, reader, status))
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def toc(self):
        self.answer(200, dict(items=[dict(title=f'第{i}章', url=f'part{i}') for i in (1, 2)]))


class CatalogSite(BookSite):
    def do_GET(self):
        if self.path.endswith('/book'):
            return self.answer(200, dict(title='灯塔', toc='toc'))
        if not self.path.endswith('/toc'):
            return self.answer(404, {})
        if not getattr(self.server, 'live', False):
            return self.answer(200, dict(items=[dict(title='第1章', url='part1')]))
        slug = self.path.split('/')[1]
        if slug in ('busy', 'down'):
            return self.answer(429 if slug == 'busy' else 503, {})
        if slug == 'public' or self.headers.get('X-Reader') == 'demo':
            return self.toc()
        self.answer(401, {})


def prepare_catalog(worker, server, origin, files, single):
    primary, secondary, anonymous, limited = files[1:]
    slugs = {'a':primary, 'b':primary, 'public':primary, 'skip':primary, 'gone':primary,
             'other':secondary, 'anon':anonymous, 'down':secondary, 'busy':limited}
    books = {}
    for slug, source in slugs.items():
        base = origin+'/'+slug
        book = run(worker,'add_book',book=dict(name='临海小记' if slug=='a' else '连载 '+slug,
                   author='青禾',source=source,bookUrl=base+'/book',tocUrl=base+'/toc'))
        books[slug] = book
        ref = dict(id=book['id'],binding=book['bindingId'])
        check(run(worker,'refresh_shelf_catalog',**ref)['total']==1,'missing original catalog')
        if slug=='skip' or (single and slug=='a'):
            check(run(worker,'set_shelf_refresh',skip=True,**ref)['status']=='saved','cannot set participation')
    server.live = True
    server.calls.clear()
    return books


def switch_pending_catalog(worker, books, origin):
    old = books['gone']
    current = {k:old[k] for k in ('source','bookUrl','tocUrl')}
    target = dict(source=books['other']['source'],bookUrl=origin+'/changed/book',tocUrl=origin+'/changed/toc')
    switched = run(worker,'switch_book',id=old['id'],current=current,target=target)
    check(switched['bindingId']!=old['bindingId'],'source did not change while login was open')


def check_before_catalog_login(server, single):
    calls = [call for call in server.calls if call[0].endswith('/toc')]
    expected = [('/a/toc',None,401)]
    if not single:
        expected += [('/'+key+'/toc',None,401) for key in ('b','gone','other','anon')]
        # The catalog loader makes three attempts on 503. All must predate login.
        expected += [('/down/toc',None,503)] * 3
        expected += [('/public/toc',None,200),('/busy/toc',None,429)]
    check(Counter(calls)==Counter(expected),'unexpected initial catalog requests: '+repr(calls))
    server.calls.clear()


def check_catalog(worker, server, books, single):
    server.shutdown()
    server.server_close()
    calls = [(url,reader,status) for url,reader,status in server.calls if url.endswith('/toc')]
    expected = [('/a/toc','demo',200)]
    if not single:
        expected.append(('/b/toc','demo',200))
    check(Counter(calls)==Counter(expected),'unexpected catalog requests: '+repr(calls))
    rows = {r['id']:r for r in run(worker,'shelf')}
    for slug, book in books.items():
        row = rows[book['id']]
        if not single and slug=='gone':
            check(row['bookUrl'].endswith('/changed/book'),'stale retry reverted a source switch')
            continue
        added = int(slug in (('a',) if single else ('a','b','public')))
        check(row.get('unreadChapters',0)==added,'wrong new-chapter badge: '+slug)
        check(bool(row.get('skipShelfRefresh'))==(slug=='skip' or (single and slug=='a')),'skip setting lost')
        chapters = run(worker,'toc',source=row['source'],url=row['tocUrl'],book_url=row['bookUrl'])
        check(len(chapters)==1+added,'missing offline catalog: '+slug)
    print('Catalog retry, request counts, unread badges, skip settings and offline catalogs passed')


class ExpiringSite(BookSite):
    def do_GET(self):
        reader = self.headers.get('X-Reader')
        stage = self.server.read_stage
        repeated = any(path == self.path for path, _, _ in self.server.calls)
        if self.path == '/json/toc':
            if reader != 'demo' and (stage == 'toc' or (stage == 'update' and repeated)):
                return self.answer(401, {})
            if stage == 'window' or (stage == 'update' and reader == 'demo'):
                return self.answer(200, dict(items=[dict(title=f'第{i}章', url=f'part{i}') for i in (1, 2, 3)]))
            self.toc()
        elif self.path == '/json/part1':
            if reader != 'demo' and (stage in ('first', 'toc') or (stage == 'refresh' and repeated)):
                return self.answer(401, {})
            body = ['临海第一章。'] + [
                f'第{i}段，沿着堤岸往前走，山脚的灯塔逐渐清晰。' for i in range(1, 51)]
            if stage == 'refresh' and reader == 'demo':
                body.append('本章已修订。')
            self.answer(200, dict(body='\n'.join(body)))
        elif self.server.script_chapter and self.path == '/json/part2':
            self.answer(200, dict(fetch=True))
        elif self.server.script_chapter and self.path == '/json/fulltext':
            if reader != 'demo':
                return self.answer(200, dict(code=401, msg='请登录', data=None))
            self.answer(200, dict(body='临海第二章。'))
        elif self.path == '/json/part2' and reader == 'demo':
            self.answer(200, dict(body='临海第二章。'))
        else:
            self.answer(401, {})


class DetailSite(BookSite):
    def do_GET(self):
        if self.path.startswith('/json/search?'):
            if getattr(self.server, 'paged_search', False):
                query = parse_qs(urlsplit(self.path).query)
                first = [dict(title=f'海岛纪事{i}',writer='测试作者',url=f'volume{i}') for i in range(1,9)]
                if query == dict(q=['海岛'], page=['1']):
                    return self.answer(200, dict(items=first))
                if query != dict(q=['海岛'], page=['2']):
                    return self.answer(400, {})
                if self.headers.get('X-Reader') != 'demo':
                    return self.answer(401, {})
                book = dict(title='海岛来信',writer='另一作者',url='book')
                return self.answer(200, dict(items=[first[-1],book]))
            if getattr(self.server, 'protected_search', False) and self.headers.get('X-Reader') != 'demo':
                return self.answer(401, {})
            self.answer(200, dict(items=[dict(title='海岛来信', writer='另一作者', url='book')]))
        elif self.path == '/json/unavailable':
            self.answer(503, {})
        elif self.path == '/json/limited':
            self.answer(429, {})
        elif self.path == '/json/toc-only':
            self.answer(200, dict(toc='toc'))
        elif self.headers.get('X-Reader') != 'demo':
            self.answer(401, {})
        elif self.path == '/json/book':
            self.answer(200, dict(title='海岛来信', writer='另一作者', toc='toc', intro='灯塔书库的版本'))
        elif self.path == '/json/toc':
            self.toc()
        elif self.path in ('/json/part1','/json/part2'):
            self.answer(200, dict(body=f'海岛来信第{self.path[-1]}章。海风吹过灯塔。'))
        else:
            self.answer(404, {})


def check_detail_controls(worker, source, origin):
    problem = request(worker,'detail',source=source,url=origin+'/json/unavailable',from_search=True)
    check(problem.get('errorCode')=='SOURCE_HTTP_FAILED' and not problem.get('offerLogin'),
          'ordinary HTTP error offered login')
    valid = run(worker,'detail',source=source,url=origin+'/json/toc-only',from_search=True)
    check(valid['tocUrl']==origin+'/json/toc', 'title from search and valid TOC must be supported')


def check_search_controls(worker, server, origin):
    # All requests in this separate state fail. Only the source with a login
    # form and an authentication failure may appear in the picker.
    sources = []
    for path in ('protected', 'unavailable', 'limited', 'anonymous'):
        item = make_sources(origin)[1] if path == 'anonymous' else spec(origin)
        item.update(bookSourceName=path, bookSourceUrl=f'{origin}/{path}', searchUrl=f'{origin}/json/{path}')
        sources.append(item)
    protected, unavailable, limited, anonymous = run(worker, 'import', sources=sources)['files']
    fields = dict(key='海岛',page=3)
    failed = run(worker,'search_sources',preview=True,**fields)
    check(failed['failed']==4 and failed['loginCount']==1 and
          failed['loginSources']==[dict(source=protected,name='protected',script=False)],
          'unexpected login candidates: '+repr(failed.get('loginSources')))
    start = len(server.calls)
    fields.update(sourceResume=failed['sourceResume'],retryLogin=protected)
    for override in (dict(page=2),dict(key='山川'),dict(sourceResume='stale'),dict(retryLogin=anonymous),
                     dict(retryLogin=unavailable),dict(retryLogin=limited),dict(loginOffset=0)):
        check(run(worker,'search_sources',**(fields|override))==dict(staleSearch=True), 'stale or invalid retry accepted')
    check(len(server.calls)==start,'invalid retry sent a request')
    repeated = run(worker,'search_sources',**fields)
    check(repeated['failed']==4 and repeated['loginCount']==1 and
          server.calls[start:]==[('/json/protected',None,401)], 'failed login retried unrelated sources')
    run(worker,'set_source',source=limited,enabled=False)
    check(run(worker,'search_sources',**fields)==dict(staleSearch=True) and len(server.calls)==start+1,
          'a changed source list started a new search')
    print('401 without login, 429, 503, page 3, stale keyword, cursor and changed sources passed')


def check_paged_download(worker, server, source):
    server.shutdown()
    server.server_close()
    searches = [(parse_qs(urlsplit(url).query),who,status) for url,who,status in server.calls
                if url.startswith('/json/search?')]
    check(searches == [(dict(q=['海岛'], page=[page]),who,status) for page,who,status in
                       [('1',None,200),('2',None,401),('2','demo',200)]],
          'login must resume only the failed page with the original keyword')
    for path in ('/json/book','/json/toc','/json/part1','/json/part2'):
        check((path,'demo',200) in server.calls, 'missing authenticated request for '+path)
    check_download(worker,source)
    print('Page 1 retained, page 2 retried once after login, offline download passed')


def check_online_read(worker, server, source, generic, origin, multi=False, many=False):
    # Import only after the UI has completed the two-source search.
    plain = make_sources(origin)[1]
    plain.update(bookSourceName='无登录入口', bookSourceUrl=origin+'/plain')
    ordinary, = run(worker, 'import', sources=[plain])['files']
    denied = request(worker, 'detail', source=ordinary, url=origin+'/plain/book', from_search=True)
    check(denied.get('errorCode') == 'SOURCE_LOGIN_REQUIRED' and not denied.get('offerLogin'),
          'a 401 alone must not create a login action')
    check(('/plain/book', None, 401) in server.calls, 'unexpected authorization on a different source')
    server.shutdown()
    server.server_close()
    calls = [(url.split('?')[0], reader, status) for url,reader,status in server.calls
             if url.startswith('/json/') and url not in ('/json/unavailable','/json/toc-only')]
    expected = [('/json/search',None,200)]
    if generic:
        if multi:
            expected = [('/json/search',None,401), ('/json/search','demo',200)]
        else:
            expected += [('/json/book',None,401)]*2
        expected += [('/json/'+path,'demo',200) for path in ('book','toc','part1','part2')]
    check(calls==expected, 'unexpected detail or online requests: '+repr(calls))
    if many:
        others = sorted((url.split('?')[0], reader, status) for url,reader,status in server.calls
                        if url.startswith('/blocked'))
        check(others == [(f'/blocked{i}/search',None,401) for i in range(8)], 'repeated or missing requests: '+repr(others))
        print('9 login candidates, second page, no repeated requests to the other 8 sources passed')
    check_download(worker,source)
    print('Same-title results, retry, correct source login, phone stopped, online reading and offline reopen passed')


def prepare_expiry(worker, source, origin):
    ui = run(worker, 'source_login', source=source, action='open')
    login = submit(source, ui, 2, {'邮箱': 'previous', '口令': 'only-local'})
    check(run(worker, 'source_login', **login)['status'] == 'signedIn', 'initial fixture login failed')
    for slug, title in [('book', '临海小记'), ('other', '海岛来信')]:
        run(worker, 'add_book', book=dict(source=source, bookUrl=origin+'/json/'+slug,
                                         tocUrl=origin+'/json/toc', name=title, author='青禾'))


def check_renewal(worker, server, origin, source, reader_login):
    server.shutdown()
    server.server_close()
    stage = server.read_stage
    if stage and stage not in ('download','window'):
        before = [('toc', 'previous', 200), ('part1', 'previous', 200)]
        where = dict(toc='toc', first='part1', update='toc', refresh='part1')[stage]
        expected = before[:dict(toc=0, first=1, update=2, refresh=2)[stage]]
        expected += [(where, 'previous', 401), (where, 'demo', 200)]
        if stage == 'toc':
            expected.append(('part1', 'demo', 200))
        check(server.calls == [('/json/'+p, who, code) for p, who, code in expected],
              'unexpected reader requests: '+repr(server.calls))
        saved = run(worker, 'toc', source=source, url=origin+'/json/toc', book_url=origin+'/json/book')
        check(len(saved) == (3 if stage == 'update' else 2), 'offline catalog mismatch')
        data = run(worker, 'content', source=source, book_url=origin+'/json/book', toc_url=origin+'/json/toc',
                   url=saved[0]['url'], book_name='临海小记', chapter_name='第1章', offline_open=True)
        check('临海第一章。' in data['body'] and ('已修订' in data['body']) == (stage == 'refresh'),
              'offline content mismatch')
        print('Reader',stage,'401, cancel, phone stopped, single retry, saved location and offline read passed')
        return
    calls = [call for call in server.calls if call[0] != '/json/toc']
    expected = [('/json/part1','previous',200)]
    for who in ('previous', 'demo'):
        if server.script_chapter:
            expected.extend([('/json/part2', who, 200), ('/json/fulltext', who, 200)])
        else:
            expected.append(('/json/part2', who, 401 if who == 'previous' else 200))
    check(calls == expected, 'unexpected chapter requests: '+repr(calls))
    if stage == 'window':
        catalog = run(worker,'toc',source=source,url=origin+'/json/toc',book_url=origin+'/json/book')
        check(len(catalog)==3, 'download window must be smaller than the book')
        print('Requested two chapters out of three, no request for the third')
    for i, expected in enumerate(('临海第一章。', '临海第二章。'), 1):
        data = run(worker, 'content', source=source, book_url=origin+'/json/book', toc_url=origin+'/json/toc',
                   url=origin+f'/json/part{i}', book_name='临海小记', chapter_name=f'第{i}章', offline_open=True)
        check(expected in data.get('body', ''), 'offline chapter missing after login')
    context = 'Last page and saved position preserved' if reader_login else 'Restored download queue'
    if stage in ('download','window'):
        context = 'Reader '+stage+' resumed in place'
    denial = 'nested JSON 401' if server.script_chapter else 'HTTP 401'
    print(context + ', ' + denial + ' on chapter 2, cancel, phone login, only chapter 2 fetched again, offline 2/2 passed')


def exercise(args):
    verify_emulator()
    detail = os.getenv('KL_TEST_DETAIL_LOGIN') == '1'
    reader_login = os.getenv('KL_TEST_READ_LOGIN') == '1'
    read_stage = os.getenv('KL_TEST_READ_STAGE')
    script_chapter = os.getenv('KL_TEST_READ_SCRIPT') == '1'
    check(not script_chapter or (reader_login and read_stage in (None, 'download', 'window')),
          'scripted chapter needs a reader retry at chapter 2')
    check(read_stage is None or (reader_login and read_stage in ('toc','first','update','refresh','download','window')),
          'invalid reader login stage')
    download_login = os.getenv('KL_TEST_DOWNLOAD_LOGIN') == '1'
    check(not (reader_login and download_login), 'test only one login location at a time')
    renew = reader_login or download_login
    catalog = os.getenv('KL_TEST_CATALOG_LOGIN') == '1'
    single = os.getenv('KL_TEST_CATALOG_SINGLE') == '1'
    paged = os.getenv('KL_TEST_PAGE_LOGIN') == '1'
    picker = os.getenv('KL_TEST_SOURCE_PICKER') == '1'
    scope = os.getenv('KL_TEST_SEARCH_SCOPE') == '1'
    generic = renew or catalog or paged or os.getenv('KL_TEST_INPUT_GENERIC') == '1'
    cancel = os.getenv('KL_TEST_CANCEL_INPUT') == '1'
    review = cancel or os.getenv('KL_TEST_INPUT_REVIEW') == '1'
    confirm = review or script_chapter
    reject = os.getenv('KL_TEST_INPUT_REJECT') == '1'
    download = paged or os.getenv('KL_TEST_PHONE_DOWNLOAD') == '1'
    network = os.getenv('KL_TEST_AGGREGATE_HTTP') == '1'
    mixed = os.getenv('KL_TEST_MIXED_SITES') == '1'
    check(os.getenv('KL_TEST_SHELF_EDITION') != '1' or (mixed and download),
          'existing edition needs mixed sites and a completed download')
    expiry = os.getenv('KL_TEST_AGGREGATE_EXPIRY') == '1'
    relogin = os.getenv('KL_TEST_AGGREGATE_RELOGIN') == '1'
    check(not relogin or (network and download and os.getenv('KL_TEST_SEARCH_LOGIN') == '1'),
          'aggregate JSON login retry needs search and download')
    check(not expiry or (network and not download and not reject), 'expiry needs online aggregate login')
    check(not mixed or (network and not reject), 'mixed sites require successful aggregate HTTP login')
    multi = os.getenv('KL_TEST_MULTI_LOGIN') == '1'
    many = os.getenv('KL_TEST_MULTI_MANY') == '1'
    challenge = os.getenv('KL_TEST_INPUT_CHALLENGE')
    check(not network or not (generic or detail or multi or review or challenge),
          'use a separate aggregate HTTP test')
    check(challenge in (None,'ok','wrong','cancel'), 'unsupported challenge mode')
    check(not challenge or not (confirm or reject), 'interactive login needs a valid form')
    check(challenge not in ('wrong','cancel') or not (renew or detail or download or multi),
          'failed verification needs a separate form')
    check(not many or multi, 'multiple candidates require global search')
    check(not multi or not (review or reject or renew or download or detail), 'global search needs its own login')
    check(not detail or not (review or reject or renew or download), 'detail requires a separate successful login')
    check(not renew or not (review or reject), 'renewal requires successful phone login')
    check(not single or catalog, 'single book requires catalog login')
    check(not catalog or not (review or reject or renew or download or detail or multi or challenge in ('wrong','cancel')),
          'catalog retry requires its own successful login')
    check(not download or not ((generic and not paged) or review or reject), 'download requires a successful login')
    check(download or os.getenv('KL_TEST_SEARCH_LOGIN') != '1', 'search retry requires download replay')
    check(not (picker or scope) or (download and not generic and os.getenv('KL_TEST_SEARCH_LOGIN') != '1'),
          'source selection requires a direct aggregate download')
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    site = CatalogSite if catalog else DetailSite if detail or multi or paged else ExpiringSite if renew else Site
    if network:
        site = aggregate_http.AggregateSite
    with (replay(site) if generic or detail or multi or network else nullcontext((None,'http://127.0.0.1:1'))) as (server, origin), \
            guest(args.port, args.key, [(server.server_port,server.server_port)] if server else []) as (client,shell):
        if network:
            server.mixed_sites = mixed
            server.anonymous_status = 200 if relogin else 401
        print(shell('uname -r; cat /etc/prettyversion.txt').decode().strip(), flush=True)
        path = shell('umask 077; mktemp -d /dev/shm/kl-input-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-input-[A-Za-z0-9]+',path), 'unexpected directory')
        try:
            for name, file in [('ui',args.ui),('worker',args.worker),('font',args.font)]:
                shell(f'cd {path}; cat >{name}; chmod 700 {name}',file.read_bytes())
            if args.layouts:
                for width,height,ppi in SCREENS:
                    for w,h in [(width,height),(height,width)]:
                        out = shell(f'cd {path}; ulimit -c 0; KL_TEST_ASSIST_LAYOUT=1 '
                                    f'./ui font unused unused {w} {h} {ppi} unused unused')
                        check(f'layout {w}x{h} passed'.encode() in out, 'missing layout result')
                print(2*len(SCREENS), 'portrait and landscape layouts passed', flush=True)
            env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
                   f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
            worker = client+[f'{env} {path}/worker {path}/state']
            if multi:
                check_search_controls(client+[f'{env} {path}/worker {path}/controls'],server,origin)
                server.calls.clear()
            aggregate = (aggregate_http.network_sample(args.sample, origin) if network else
                         row(args.sample,public_search=detail or (multi and generic)))
            sources = [aggregate, spec(origin)]
            if picker:
                for i in range(10):
                    extra = make_sources(origin)[1]
                    extra.update(bookSourceName=f'海岛书库 {i+1:02}',bookSourceGroup='海边',
                                 bookSourceUrl=f'{origin}/coast{i}')
                    sources.append(extra)
            if catalog:
                for slug,name in [('other','远方书库'),('anon','无登录入口'),('busy','繁忙书库')]:
                    extra = make_sources(origin)[1] if slug=='anon' else spec(origin)
                    extra.update(bookSourceUrl=origin+'/'+slug,bookSourceName=name)
                    sources.append(extra)
            if detail or multi or paged:
                sources[1]['ruleBookInfo']['intro'] = '$.intro'
                server.protected_search = multi and generic
                server.paged_search = paged
            if many:
                for i in range(8):
                    extra = spec(origin)
                    extra.update(bookSourceName=f'00 测试书库 {i+1}',bookSourceUrl=origin+f'/blocked{i}',
                                 searchUrl=extra['searchUrl'].replace('/json/',f'/blocked{i}/'))
                    sources.append(extra)
            if renew:
                server.script_chapter = script_chapter
                if script_chapter:
                    sources[1]['ruleContent']['content'] = """@js:(function() {
                        var page = JSON.parse(result);
                        if (page.fetch) page = JSON.parse(java.ajax(baseUrl.replace('/part2', '/fulltext')));
                        return page.body || '';
                    })()"""
                sources[1]['loginUrl'] = """@js:function login() {
                    if (result.get('口令') !== 'only-local') return false;
                    source.putLoginHeader({'X-Reader':result.get('邮箱')});
                }"""
            if challenge:
                # Add a manual challenge only to the synthetic account login,
                # never to search or to the expired session used for setup.
                if generic:
                    key = 'loginUrl'
                    needle = "source.putLoginHeader({'X-Reader':" + ("result.get('邮箱')" if renew else "'demo'") + "});"
                    guard = "if (result.get('邮箱') === 'demo' && java.getVerificationCode('验证码') !== '3569') return false;"
                else:
                    key = 'jsLib'
                    needle = "return JSON.stringify({code:0, data:{token:'offline-token'"
                    guard = """if (java.getVerificationCode('验证码') !== '3569') return '{"code":1}';"""
                target = sources[1 if generic else 0]
                check(target[key].count(needle)==1, 'unexpected fixture login action')
                target[key] = target[key].replace(needle, guard + '\n' + needle)
            # The login stubs normally contain the literal test password.
            # Keep it out of the imported JSON so it cannot mask a leak.
            for source in sources:
                for key in ('loginUrl','jsLib'):
                    if source.get(key):
                        source[key] = source[key].replace("'only-local'", "('only-'+'local')")
            files = run(worker,'import',sources=sources)['files']
            primary,other = files[:2][::-1] if generic else files[:2]
            if catalog:
                books = prepare_catalog(worker, server, origin, files, single)
            if renew:
                server.read_stage = read_stage
                prepare_expiry(worker, primary, origin)
                if reader_login:
                    book, = (item for item in run(worker, 'shelf') if item['bookUrl'] == origin+'/json/book')
                    shell(f'cd {path}; printf %s {shlex.quote(json.dumps(book))} >book.json')
            if detail:
                check_detail_controls(worker, files[1], origin)
            elif network:
                aggregate_http.signed_out(worker, primary, server)
            elif not generic and not multi:
                check_signed_out(worker,primary)
            size = ' '.join(map(str,args.screen))
            flags = ' '.join(key+'=1' for key in ('KL_TEST_CANCEL_INPUT', 'KL_TEST_INPUT_REVIEW',
                             'KL_TEST_INPUT_REJECT', 'KL_TEST_PHONE_DOWNLOAD', 'KL_TEST_SEARCH_LOGIN','KL_TEST_PAGE_LOGIN',
                             'KL_TEST_SOURCE_PICKER','KL_TEST_SEARCH_SCOPE','KL_TEST_MIXED_SITES','KL_TEST_DOWNLOAD_LOGIN', 'KL_TEST_DETAIL_LOGIN', 'KL_TEST_READ_LOGIN',
                             'KL_TEST_MULTI_LOGIN','KL_TEST_MULTI_MANY','KL_TEST_CATALOG_LOGIN','KL_TEST_CATALOG_SINGLE',
                             'KL_TEST_READ_SCRIPT','KL_TEST_SHELF_EDITION')
                     if os.getenv(key) == '1' or (paged and key in ('KL_TEST_PHONE_DOWNLOAD','KL_TEST_SEARCH_LOGIN')))
            if challenge:
                flags += ' KL_TEST_INPUT_CHALLENGE=' + challenge
            if read_stage:
                flags += ' KL_TEST_READ_STAGE=' + read_stage
            ui = f'{path}/ui {path}/font {path}/worker {path}/state {size} {shlex.quote(primary)} unused'
            command = (f'cd {path}; ulimit -c 0; unset KL_UPLOAD_FIREWALL; echo $$ > ui.pid; '
                       f'exec env {env} {flags} KL_TEST_PHONE_INPUT=1 {ui}')

            def restart(mode):
                verify_stopped()
                out = shell(f'cd {path}; ulimit -c 0; exec env {env} KL_TEST_RESTORE_SEARCH={mode} {ui}', timeout=120)
                check(b'search scope checked' in out, 'failed scope check: '+mode)
                return out
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(shell,command,timeout=180)
                try:
                    input_once(client,shell,path,job,args.evidence,generic,confirm,reject,challenge)
                    if challenge:
                        wait_for(shell,path,job,'input-challenge.pgm')
                    if confirm:
                        expected = 'signedIn' if script_chapter else 'signedOut'
                        check(run(worker,'source_login',source=primary,action='status')['status']==expected,
                              'filling a form must not change the current account')
                    if catalog:
                        check_before_catalog_login(server,single)
                        if not single:
                            switch_pending_catalog(worker,books,origin)
                    if network:
                        server.phone_stopped = True
                    if review or download or renew or detail or multi or challenge or catalog:
                        shell(f'touch {path}/phone-stopped')
                    marker = b'one-time phone input passed' if confirm else b'phone login result passed'
                    output = job.result()
                    check(marker in output, 'failed native confirmation')
                    if challenge:
                        check(b'Kindle challenge after disconnect passed' in output,'missing Kindle challenge confirmation')
                        print('Manual verification after phone stopped:',challenge)
                    if multi:
                        check(b'multi login and online reading passed' in output, 'missing search or reading confirmation')
                    if detail:
                        check(b'detail login and online reading passed' in output, 'missing online reading confirmation')
                    if reader_login:
                        check(b'reader login and chapter resume passed' in output, 'missing reader resume confirmation')
                        if read_stage in ('download','window'):
                            check(b'reader download resumed without moving' in output, 'missing in-reader download retry')
                    if download_login:
                        check(b'download login and resume passed' in output, 'missing resume confirmation')
                    if catalog:
                        check(b'catalog login and retry passed' in output,'missing catalog retry confirmation')
                    if scope:
                        check(b'source kept across tabs' in output, 'source lost on shelf')
                        check(shell(f'cat {path}/state/search-source') == primary.encode(),
                              'only the selected source filename should persist')
                        output += restart('ready')
                        print('Source restored across tabs and fresh process with phone stopped')
                    if download:
                        check(b'phone search, download and restart passed' in output, 'missing download confirmation')
                    if picker:
                        check(b'signed-in search after phone stopped passed' in output,'missing filtered search')
                        print('12 sources, isolated batch selection, group, name and login filters passed')
                finally:
                    if not job.done():
                        shell(f'cd {path}; if test -s ui.pid; then pid=$(cat ui.pid); '
                              'if test "$(readlink /proc/$pid/exe)" = "$PWD/ui"; then '
                              'kill -TERM "$pid" || true; fi; fi')
            # All following requests are new Kindle workers. No phone, no UI.
            check(run(worker,'source_login',source=other,action='status')['status']=='signedOut',
                  'authorization escaped its source')
            if cancel or reject or challenge in ('wrong','cancel'):
                if network:
                    check(server.calls == [('anonymous',401),('rejected',401)], 'unexpected rejection requests')
                    aggregate_http.signed_out(worker, primary, server)
                check(run(worker,'source_login',source=primary,action='status')['status']=='signedOut',
                      'cancel changed session')
                print('Rejection or cancellation left both sources signed out')
                return
            if network:
                if not download:
                    saved = verify(worker, primary, key='海岛' if mixed else None, download=True, mixed=mixed)
                aggregate_http.verify_requests(server, os.getenv('KL_TEST_SEARCH_LOGIN') == '1')
                if download:
                    server.shutdown()
                    server.server_close()
                    check_download(worker, primary)
                else:
                    aggregate_http.verify_title(worker, primary, server)
                    if expiry:
                        aggregate_http.verify_expiry(worker, primary, server, saved)
            elif catalog:
                check_catalog(worker,server,books,single)
            elif paged:
                check_paged_download(worker,server,primary)
            elif detail or multi:
                check_online_read(worker,server,primary,generic,origin,multi,many)
            elif renew:
                check_renewal(worker, server, origin, primary, reader_login)
            elif generic:
                answer = run(worker,'content',source=primary,url=origin+'/text',refresh=True)
                check('welcome' in answer['body'], 'missing protected body')
                check(run(worker,'content',source=primary,url=origin+'/text',cache_only=True)['cached'],
                      'generic download failed')
                server.shutdown()
                server.server_close()
                check('welcome' in run(worker,'content',source=primary,url=origin+'/text',offline_open=True)['body'],
                      'offline open after stopping the source failed')
                print('Second source read and download passed, reopened after HTTP server stopped')
            else:
                if download:
                    check_download(worker,primary)
                verify(worker,primary,download=not download)
                verify_json_rows(worker)
            persisted = shell(f'cd {path}; test -d private; test -d state; '
                              'for dir in state private cache mem runtime; do test -d "$dir" || continue; '
                              'if grep -rq only-local "$dir"; then echo found; '
                              'else test $? -eq 1; fi; done; echo clean')
            check(persisted.strip()==b'clean', 'raw fixture password persisted or state unreadable')
            check(run(worker,'source_login',source=primary,action='logout')['status']=='signedOut',
                  'logout failed')
            if network:
                if not download:
                    aggregate_http.signed_out(worker, primary, server)
            elif not generic and not detail and not multi:
                check_signed_out(worker,primary)
            if scope:
                run(worker,'set_source',source=primary,enabled=False)
                restart('disabled')
                removed = run(worker,'delete_sources',sources=[primary])
                check(removed['removed']==1, 'failed to delete fixture')
                restart('missing')
                restart('cancel')
                restart('all')
                shell(f'printf %s ../invalid.legado.json > {path}/state/search-source')
                restart('broken')
                restart('all')
                print('Disabled, missing, cancelled, malformed and explicit all-sources scope passed')
            print('Phone stopped before reading, source isolation and logout passed')
        finally:
            if args.evidence:
                for filename in ('input-form.pgm','input-review.pgm','input-search.pgm','input-challenge.pgm',
                                 'input-filters.pgm','input-accounts.pgm','input-name.pgm','input-signed-in.pgm',
                                 'input-restored.pgm','input-disabled.pgm',
                                 'input-download-menu.pgm','input-same-page.pgm',
                                 'input-retry.pgm','input-results.pgm','input-detail.pgm','input-expired.pgm','input-resumed.pgm',
                                 'input-detail-login.pgm','input-online-1.pgm','input-online-2.pgm',
                                 'input-multi.pgm','input-choices.pgm','input-last-source.pgm',
                                 'input-existing-list.pgm','input-existing-detail.pgm',
                                 'input-download.pgm','input-added.pgm','input-offline-1.pgm','input-offline-2.pgm'):
                    data = shell(f'cd {path}; if test -s {filename}; then cat {filename}; fi')
                    if data:
                        (args.evidence/filename).write_bytes(data)
            shell(f'rm -rf {path}')


if __name__=='__main__':
    exercise(arguments(__doc__,companion=True))
