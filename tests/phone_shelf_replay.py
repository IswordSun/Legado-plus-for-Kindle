"""A public reference is a locator, never authority to access the book.
Exercise ShuShan's original search, detail and TOC parsers with fake pages.
Run with <worker> <sample> on the host or from phone_reading_replay on ARM.
"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from shushan_independent_replay import row, run
from source_login_replay import request, submit

BOOK = '7345678901234567890'
OTHER = '7345678901234567891'
CHAPTER = '744567890123456789'
TITLE = '海岛来信'


def fixture(path, mobile='https://login.example.invalid'):
    rule = row(path)
    rule['loginUrl'] = rule['loginUrl'].replace(
        'https://127.0.0.1:1/main/writer/login', mobile+'/main/writer/login')
    js = rule['jsLib'].replace("'island'", repr(BOOK)).replace("'letter'", repr(CHAPTER))
    js = js.replace('[1,2].map', '[1,2,3,4].map').replace(
        "data = {content:", "if (args.chapter_index === 4) throw Error('denied'); data = {content:")
    rule['jsLib'] = js
    return rule


def selection(chapter=1, book=BOOK):
    return dict(title=TITLE, bookId=book, chapterId=CHAPTER+str(chapter) if chapter else '')


def verify(command, file, saved):
    one, = saved
    assert one['name'] == TITLE
    toc = run(command, 'toc', source=file, url=one['tocUrl'], book_url=one['bookUrl'], refresh=True)
    assert [c['name'] for c in toc] == ['第1章', '第2章', '第3章', '第4章']
    body = run(command, 'content', source=file, url=toc[2]['url'], book_url=one['bookUrl'],
               toc_url=one['tocUrl'], book_name=TITLE, chapter_name='第3章', refresh=True)
    assert '海岛来信第3章' in body['body']
    return toc


def exercise(worker, sample):
    with TemporaryDirectory() as tmp:
        for key in ('AUTH', 'SESSION', 'MEMORY', 'CACHE'):
            os.environ['KL_SOURCE_'+key] = tmp+'/'+key.lower()
        state = Path(tmp) / 'state'
        cmd = [str(Path(worker).resolve()), str(state)]
        file, = run(cmd, 'import', sources=fixture(sample))['files']
        ui = run(cmd, 'source_login', source=file, action='open')
        auth = submit(file, ui, 2, {'邮箱': 'demo@example.invalid', '密码': 'only-local'})
        run(cmd, 'source_login', **auth)
        revision = ui['revision']

        def send(books, bad=False, version=revision):
            result = request(cmd, 'phone_shelf', source=file, revision=version, books=books)
            if bad:
                assert not result.get('ok')
                return
            assert result.get('ok'), result.get('errorCode')
            return [item['status'] for item in result['result']['books']]

        item = selection()
        send([item], True, '0'*64)
        send([dict(item, url='https://other.invalid/')], True)
        send([item, item], True)
        assert send([selection(5)]) == ['missing']
        assert send([selection(4)]) == ['unreadable']
        shelf = state / 'kindle-shelf.json'
        assert not shelf.exists() or not json.loads(shelf.read_bytes())
        assert send([selection(None)]) == ['added']
        original, = json.loads(shelf.read_bytes())
        assert not (Path(tmp)/'progress'/(original['id']+'.json')).exists()
        assert send([selection(None)]) == ['kept']
        assert send([dict(item, title='同号不同书')]) == ['unmatched']
        results = send([item, selection(1, OTHER)])
        assert results == ['located', 'unmatched'], results
        saved = json.loads(shelf.read_bytes())
        toc = verify(cmd, file, saved)
        pos = Path(tmp)/'progress'/(saved[0]['id']+'.json')
        old = json.loads(pos.read_bytes())
        assert old['chapter'] == toc[0]['url']
        assert send([selection(2)]) == ['located']
        old = json.loads(pos.read_bytes())
        assert old['chapter'] == toc[1]['url']
        old.update(offset=17, px=46)
        pos.write_text(json.dumps(old))
        before = (shelf.read_bytes(), pos.read_bytes())
        for value in (1, 2, None):
            assert send([selection(value)]) == ['kept']
        assert send([selection(4)]) == ['unreadable']
        assert send([selection(5)]) == ['missing']
        assert before == (shelf.read_bytes(), pos.read_bytes())
        book, = run(cmd, 'shelf')
        run(cmd, 'remove_book', id=book['id'], binding=book['bindingId'])
        assert send([selection(3)]) == ['kept']
        assert not run(cmd, 'shelf')
        run(cmd, 'set_source', source=file, enabled=False)
        send([item], True)
        print('PASS identity, revision, duplicate, partial success, restart, next chapter, '
              'forward-only, denied, title-only, removal and disabled source')


if __name__ == '__main__':
    exercise(*sys.argv[1:])
