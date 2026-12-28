"""No-network regression for java.deviceID() and java.androidId()."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from shushan_independent_replay import check, run


def source(label):
    items = base64.b64encode(b'{"items":[{}]}').decode()
    return dict(bookSourceName=label, bookSourceUrl='https://example.invalid/'+label,
                bookSourceType=0, searchUrl='data:application/json;base64,'+items,
                ruleSearch=dict(bookList='$.items[*]', name='<js>java.deviceID()</js>',
                                author='<js>java.androidId()</js>',
                                bookUrl='<js>"https://example.invalid/book"</js>'))


def verify(worker, root):
    session = root/'runtime'
    private = root/'private'
    command = ['env', f'KL_SOURCE_SESSION={session}', f'KL_SOURCE_AUTH={private}',
               str(worker), str(root/'state')]
    first, second = run(command, 'import', sources=[source('one'), source('two')])['files']
    check(not list(private.glob('device-*')), 'unused APIs created device state')

    def read(which=first, directory=private, runtime=session):
        cmd = ['env', f'KL_SOURCE_SESSION={runtime}', f'KL_SOURCE_AUTH={directory}', *command[-2:]]
        hit, = run(cmd, 'search', source=which, key='海岛', page=1)
        check(hit['name'] == hit['author'], 'deviceID and androidId returned different values')
        return UUID(hit['name'])

    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(read, [first, second] * 4))
    one, two = ids[:2]
    check(one != two and ids == [one, two] * 4, 'first-use race or two sources shared an ID')
    check(read(runtime=root/'new-session') == one, 'app restart lost device ID')
    check(read(directory=root/'other-device') not in (one, two), 'two devices shared an ID')
    seed, = private.glob('device-*.json')
    check(UUID(json.loads(seed.read_text())) not in (one, two), 'raw installation seed returned to script')
    check(not (seed.stat().st_mode & 0o077 or private.stat().st_mode & 0o077), 'nonprivate seed')
    for directory in (root/'state', session):
        for path in directory.rglob('*'):
            if path.is_file():
                check(seed.read_bytes().strip(b'"') not in path.read_bytes(), 'seed escaped private storage')
    print('Concurrent first use, both APIs, source isolation, restart and separate installations passed')

    bad = root/'not-private'
    bad.mkdir()
    bad.chmod(0o755)
    check(read(directory=bad) != read(directory=bad) and not list(bad.iterdir()),
          'shared directory should use only a process-local identity')
    seed.write_bytes(b'partial')
    replacement = read()
    check(replacement != one and read() == replacement, 'damaged identity was not repaired')
    print('Nonprivate directory fallback and damaged file recovery passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('worker', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        for key in ('CACHE', 'MEMORY'):
            os.environ['KL_SOURCE_'+key] = str(Path(tmp)/key)
        verify(args.worker.resolve(), Path(tmp))
