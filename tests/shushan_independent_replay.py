"""One aggregate login, then independent search, detail, TOC and reading.

Usage: python3 -B tests/shushan_independent_replay.py <worker> <sample.json>
No website or Android process is needed. Only synthetic fixture data is used.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from source_login_replay import request, sample, submit


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def row(sample_path, *, public_search=False):
    spec = sample(Path(sample_path))
    # Keep all fixture destinations on loopback, including optional features
    # of the shared library. Never write to the sample.
    def localize(text):
        return re.sub(r'https?://[A-Za-z0-9.-]+(?::[0-9]+)?', 'https://127.0.0.1:1', text)

    for key in ('jsLib', 'loginUrl', 'loginUi', 'exploreUrl'):
        spec[key] = localize(spec[key])
    spec['jsLib'] += """
    var fixtureLogin = java.ajax;
    function fixtureAuth(headers) {
        if (!headers || headers['x-novel-token'] !== 'offline-token' ||
            headers.Cookie || headers.cookie || getSessionId.call(this))
            throw Error('expected aggregate authorization only');
    }
    function fixtureBook() {
        return {source:'番茄小说', title:'海岛来信', author:'测试作者', book_id:'island',
                tab:'novel', sing:'synthetic', desc:'灯塔上的来信', tags:'故事'};
    }
    java.ajax = function(url) {
        var split = url.indexOf(',');
        var path = url.slice(0, split);
        if (path === 'https://127.0.0.1:1/api/login') return fixtureLogin(url);
        var opts = JSON.parse(url.slice(split+1));
        fixtureAuth(opts.headers);
        var args = JSON.parse(opts.body);
        if (opts.method !== 'POST' || args.book_id !== 'island' || args.source !== '番茄小说')
            throw Error('unexpected book');
        var data;
        if (path === 'https://127.0.0.1:1/api/detail') {
            data = fixtureBook();
        } else if (path === 'https://127.0.0.1:1/api/catalog' && args.title === '海岛来信') {
            data = [1,2].map(function(n) {
                return {title:'第'+n+'章', source:'番茄小说', book_id:'island',
                        item_id:'letter'+n, chapter_index:n, sing:'chapter'+n};
            });
        } else if (path === 'https://127.0.0.1:1/api/content' &&
                   args.item_id === 'letter'+args.chapter_index &&
                   args.sing === 'chapter'+args.chapter_index) {
            data = {content:'海岛来信第'+args.chapter_index+'章。海风吹过灯塔。'};
        } else throw Error('unexpected aggregate request');
        return JSON.stringify({code:0, data:data});
    };
    """
    # Search normally returns a URL for the native fetcher. Intercept the
    # constructed request before returning it to the worker, using a data URI.
    script = spec['searchUrl'].strip()
    check(script.endswith('</js>'), 'unexpected search script')
    spec['searchUrl'] = script[:-5] + """
    if (result.indexOf('https://127.0.0.1:1/api/search?keyword=') !== 0 ||
        result.indexOf('&tab=novel') === -1)
        throw Error('unexpected search');
    %s
    result = 'data:application/json;base64,' +
        java.base64Encode(JSON.stringify({code:0, data:{list:[fixtureBook()]}}));
    </js>""" % ("" if public_search else "fixtureAuth(buildHeaders.call(this));")
    return spec


def run(command, op, **fields):
    reply = request(command, op, **fields)
    check(reply.get('ok'), f"{op} failed: {reply.get('errorCode')}")
    return reply['result']


def check_url(url, kind, **expected):
    check(url.startswith('data:' + kind + 'Url;base64,'), 'invalid ' + kind + ' URL')
    fields = json.loads(base64.b64decode(url.split(',', 2)[1], validate=True))
    for key, value in dict(expected, source='番茄小说', book_id='island').items():
        check(fields.get(key) == value, kind + ' URL lost field ' + key)


def verify(command, file, *, key=None, discovery=False, download=False, mixed=False):
    status = run(command, 'source_login', source=file, action='status')
    check(status['status'] == 'signedIn', 'no persistent aggregate login')
    if discovery:
        result = run(command, 'personal_shelf', source=file, page=1)
        check(result['total'] == result['successful'] == 1, f'failed discovery {result}')
        hits = result['books']
    elif key is None:
        hits = run(command, 'search', source=file, key='海岛', page=1)
    else:
        result = run(command, 'search_sources', source=file, key=key, page=1)
        check(result['total'] == 1 and not result['failed'], 'failed scoped shelf')
        hits = result['books']
    if mixed:
        check(len(hits) == 2 and hits[0]['bookUrl'] != hits[1]['bookUrl'] and
              all((hit['name'], hit['author']) == ('海岛来信', '测试作者') for hit in hits) and
              [hit.get('lastChapter') for hit in hits] == ['灯塔书库 · 第1章 港湾', '番茄小说 · 第2章 灯塔'],
              'indistinguishable multi-site results')
    else:
        check(len(hits) == 1 and hits[0]['name'] == '海岛来信', 'missing search result')
    url = hits[-1]['bookUrl']
    check_url(url, 'details', tab='novel', sing='synthetic')
    detail = run(command, 'detail', source=file, url=url, from_search=True)
    check(detail['name'] == '海岛来信' and detail['author'] == '测试作者', 'wrong detail')
    toc = detail['tocUrl']
    check_url(toc, 'catalog', title='海岛来信', sing='synthetic')
    chapters = run(command, 'toc', source=file, url=toc, book_url=url, refresh=True)
    check([c['name'] for c in chapters] == ['第1章', '第2章'], 'wrong catalog')
    for number, chapter in enumerate(chapters, 1):
        check_url(chapter['url'], 'content', item_id='letter'+str(number), chapter_index=number)
        fields = dict(source=file, url=chapter['url'], book_url=url, toc_url=toc,
                      book_name=detail['name'], chapter_name=chapter['name'])
        if download and number == 2:
            check(run(command, 'content', **fields, offline_open=True).get('missing'),
                  'unread chapter already cached')
            check(run(command, 'content', **fields, cache_only=True).get('cached'), 'download failed')
            content = run(command, 'content', **fields, offline_open=True)
        else:
            content = run(command, 'content', **fields, refresh=True)
        check(f'海岛来信第{number}章。海风吹过灯塔。' in content['body'], 'wrong chapter')
    print('Independent', 'shelf' if discovery else 'search', 'detail, catalog and two chapters passed',
          '(online, uncached, download and offline open)' if download else '')
    return url, toc, chapters, content


def verify_json_rows(command):
    # Other sources can mix first-stage JS with old string methods and
    # selector-prefixed scripts, even when a selected field contains JSON.
    rows = [{'title':'甲', 'writer':'海风', 'label':'{"tag":"文集"}',
             'nested':{'kind':'小说'}, 'url':'https://127.0.0.1:1/one'},
            {'title':'乙', 'writer':'灯塔', 'label':'{"tag":"游记"}',
             'nested':{'kind':'随笔'}, 'url':'https://127.0.0.1:1/two'}]
    payload = base64.b64encode(json.dumps({'items':rows}).encode()).decode()
    source = dict(bookSourceName='独立行回放', bookSourceUrl='https://127.0.0.1:1/fixture',
                  bookSourceType=0, searchUrl='data:application/json;base64,'+payload,
                  ruleSearch={
                      'bookList':'$.items[*]',
                      'name':'@js:result.title + result.nested.kind',
                      'author':'@js:JSON.parse(result).writer',
                      'intro':'@json:$.label@js:typeof result + "-" + JSON.parse(result).tag',
                      'lastChapter':'##title##alias@js:typeof result + "-" + JSON.parse(result).alias',
                      'kind':'@js:result.includes("title") && String(result) === src ? "旧规则" : "异常"',
                      'bookUrl':'<js>result.url</js>',
                  })
    file, = run(command, 'import', sources=source)['files']
    hits = run(command, 'search', source=file, key='甲', page=1)
    check(len(hits) == len(rows), 'wrong JSON row count')
    for hit, item in zip(hits, rows):
        check(hit['name'] == item['title']+item['nested']['kind'], 'nested JSON field')
        check(hit['author'] == item['writer'], 'legacy JSON.parse(result)')
        check(hit['intro'] == 'string-'+json.loads(item['label'])['tag'], 'selector input type')
        check(hit['lastChapter'] == 'string-'+item['title'], 'replacement input type')
        check(hit['kind'] == '旧规则', 'string operation or raw document')
        check(hit['bookUrl'] == item['url'], 'row URL')
    print('JSON row access, legacy string rules and selector output passed')


def check_signed_out(command, file):
    reply = request(command, 'search', source=file, key='海岛', page=1)
    check(not reply.get('ok') and reply.get('errorCode') == 'SOURCE_SCRIPT_FAILED',
          'fixture accepted search without an aggregate login')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('worker', type=Path)
    parser.add_argument('sample', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        for name in ('AUTH', 'SESSION', 'MEMORY', 'CACHE'):
            os.environ['KL_SOURCE_'+name] = tmp+'/'+name.lower()
        command = [str(args.worker.resolve()), tmp+'/state']
        file, = run(command, 'import', sources=row(args.sample))['files']
        check_signed_out(command, file)
        ui = run(command, 'source_login', source=file, action='open')
        form = {'邮箱':'demo@example.invalid', '密码':'only-local'}
        run(command, 'source_login', **submit(file, ui, 2, form))
        verify(command, file)
        run(command, 'source_login', source=file, action='logout')
        check_signed_out(command, file)
        print('Missing and revoked aggregate sessions rejected')
        verify_json_rows(command)


if __name__ == '__main__':
    main()
