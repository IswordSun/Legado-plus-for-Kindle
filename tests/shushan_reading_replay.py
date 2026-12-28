"""Verify the aggregation source's own text path without a mobile site session.

Use a disposable restricted QEMU guest. No external site, account or handset.
Usage: python3 -B tests/shushan_reading_replay.py 4872 <sample.json>
"""
import base64
import json
import re

from browser_authorize_simulator import arguments, check, guest, request
from source_login_replay import sample, submit
from source_replay import make_sources


def verify(command, source):
    # Keep the source's original content rule and JavaScript library. Replace
    # the aggregation server at its network boundary, including account setup.
    row = sample(source)
    row['jsLib'] += """
        var fakeSignIn = java.ajax;
        java.ajax = function(url) {
            if (url.indexOf('/api/login,') >= 0) return fakeSignIn(url);
            if (url.indexOf('/api/content,') < 0) throw Error('unexpected route');
            var params = JSON.parse(JSON.parse(url.slice(url.indexOf(',')+1)).body);
            if (params.source !== '番茄小说') throw Error('unexpected channel');
            return JSON.stringify({code:0, data:{content: '海岛来信第' + params.chapter_id +
                 '章。海风吹过小岛，远处的灯塔亮起了灯，海鸟掠过白色的浪花。'}});
        };
    """
    def run(op, **kwargs):
        reply = request(command, op, **kwargs)
        check(reply.get('ok'), f"{op} failed: {reply.get('errorCode')}")
        return reply['result']

    file, = run('import', sources=row)['files']
    ui = run('source_login', source=file, action='open')
    signed = run('source_login', **submit(file, ui, 2, {'邮箱':'demo@example.invalid','密码':'only-local'}))
    check(signed['status'] == 'signedIn', 'fixture account unavailable')
    for number in ('1', '2'):
        chapter = dict(source='番茄小说', chapter_id=number, book_id='island')
        payload = base64.b64encode(json.dumps(chapter,ensure_ascii=False).encode()).decode()
        url = 'data:contentUrl;base64,' + payload + ',{"type":"susan"}'
        result = run('content', source=file, url=url, book_name='海岛来信',
                     chapter_name='第'+number+'章', refresh=True)
        check('海岛来信第'+number+'章' in result.get('body',''), 'missing sample chapter '+number)
    print('Aggregate login and two chapters passed without a mobile site session')


def verify_chapter_results(command):
    cases = (
        ("result='改写正文'; if (false) {result='其他';}", '改写正文'),
        ("result='初稿'; if (true) {result='定稿';}", '定稿'),
        ("result='中间态'; '直接返回'", '直接返回'),
        ("if(false){result='忽略';}", None),
        ("result='忽略'; null", None),
        ("result='忽略'; ''", None),
        ("result='忽略'; undefined", None),
        ("result=''; if(false){result='忽略';}", None),
    )
    sources = []
    for i, (script, _) in enumerate(cases):
        row = make_sources(f'https://site{i}.example.invalid')[0]
        row.update(bookSourceName=f'正文回放 {i}', ruleContent={'content': '@js:' + script})
        sources.append(row)
    files = request(command, 'import', sources=sources)['result']['files']
    check(len(files) == len(cases), 'missing script case')
    for file, (_, expected) in zip(files, cases):
        response = request(command, 'content', source=file, url='data:text/plain;base64,aW5wdXQ=',
                           refresh=True)
        if expected is None:
            check(not response.get('ok') and response.get('error') == 'empty chapter content',
                  'empty script result was replaced or raised an unexpected error')
        else:
            check(response.get('result', {}).get('body') == expected, 'wrong JavaScript completion')
    print('Eight chapter completion and explicit empty-result controls passed')


def exercise(args):
    with guest(args.port, args.key, []) as (client, run):
        path = run('umask 077; mktemp -d /dev/shm/kl-aggregate-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-aggregate-[A-Za-z0-9]+', path), 'invalid temporary directory')
        try:
            run(f'cd {path}; cat >worker; chmod 700 worker', args.worker.read_bytes())
            env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
                   f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
            cmd = client + [f'{env} {path}/worker {path}/state']
            verify(cmd, args.sample)
            verify_chapter_results(cmd)
        finally:
            run(f'rm -rf {path}')


if __name__ == '__main__':
    exercise(arguments(__doc__, companion=True))
