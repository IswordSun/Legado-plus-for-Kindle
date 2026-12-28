"""Check read-only search actions across login expiry and shelf changes."""
from argparse import ArgumentParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from library_replay import binding
from login_response_replay import replay
from source_replay import BOOK, make_sources, request


def exercise(worker, state, server, origin):
    def run(op, **fields):
        reply = request([str(worker), str(state)], op, **fields)
        assert reply['ok'], (op, reply)
        return reply['result']

    html, spec = make_sources(origin)
    spec['ruleBookInfo']['intro'] = '$.intro'
    source, other = run('import', sources=[spec, html])['files']
    page = {'title': BOOK, 'writer': '青禾', 'intro': '海岛上的灯塔', 'toc': '/list'}
    server.pages['/book'] = server.pages['/book?site=2'] = (200, page)
    lookup = dict(source=source, url=origin + '/book')
    detail = run('detail', **lookup, shelf_first=True)
    assert not detail.get('onShelf') and detail['name'] == BOOK
    book = dict(source=source, name=BOOK, author='青禾', bookUrl=lookup['url'], tocUrl=origin + '/list')
    saved = run('add_book', book=book)
    ref = dict(id=saved['id'], binding=saved['bindingId'])
    assert not run('detail', **lookup, shelf_first=True)['opened']
    alternate = run('detail', source=source, url=origin + '/book?site=2', shelf_first=True)
    assert alternate['name'] == BOOK and alternate['author'] == '青禾' and not alternate.get('onShelf')
    assert run('detail', source=other, url=lookup['url'], existing=ref) == {'shelfChanged': True}

    run('mark_book_opened', **ref)
    assert run('shelf_intro', **ref, full=True)['intro'] == page['intro']
    cover = state / 'covers' / (saved['id'] + '.img')
    cover.parent.mkdir(exist_ok=True)
    cover.write_bytes(b'fixture')
    server.pages['/book'] = (401, {})
    server.calls.clear()
    shelf = state / 'kindle-shelf.json'
    before = shelf.read_bytes()
    row = run('detail', **lookup, from_search=True, shelf_first=True)
    assert row['opened'] and row['onShelf'] and row['intro'] == page['intro']
    assert row['coverFile'] == cover.name and row['name'] == BOOK and binding(row) == binding(book)
    assert not run('detail', **lookup, existing=ref)['syncConflict']
    for key in ('binding', 'id'):
        assert run('detail', **lookup, existing={**ref, key: '0' * 32}) == {'shelfChanged': True}

    log = state / 'kindle-webdav.json'
    positions = {k: dict(chapter='one', document='text', offset=i, context='灯塔')
                 for i, k in enumerate(('phone', 'kindle'))}
    observed = {'positions': positions}
    for resolved in (False, True):
        observed['resolved'] = resolved
        log.write_text(json.dumps(dict(account='lab', books={ref['binding']: observed})))
        snapshot = log.read_bytes()
        assert run('detail', **lookup, existing=ref)['syncConflict'] != resolved
        assert log.read_bytes() == snapshot
    assert not server.calls and shelf.read_bytes() == before

    # A cloud placeholder cannot silently be treated as a ready local copy.
    raw = json.loads(before)
    raw[0]['cloudOnly'] = True
    shelf.write_text(json.dumps(raw))
    assert run('detail', **lookup, existing=ref) == {'shelfChanged': True}
    shelf.write_bytes(before)
    target = binding(dict(book, source=other, bookUrl=origin + '/other'))
    switched = run('switch_book', id=ref['id'], current=binding(book), target=target)
    assert run('detail', **lookup, existing=ref) == {'shelfChanged': True}
    new_lookup = dict(source=other, url=target['bookUrl'])
    active = run('detail', **new_lookup, shelf_first=True)
    assert active['id'] == ref['id'] and active['bindingId'] == switched['bindingId']
    assert not server.calls
    server.pages['/book'] = (200, page)
    assert not run('detail', **lookup, shelf_first=True).get('onShelf')
    assert [call[0] for call in server.calls] == ['/book']
    server.calls.clear()
    updated = dict(id=ref['id'], binding=switched['bindingId'])
    run('remove_book', **updated)
    assert run('detail', **new_lookup, existing=updated) == {'shelfChanged': True}
    assert run('shelf') == [] and not server.calls
    print('Exact edition, cached metadata, no extra HTTP, position conflicts, switch and removal passed')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('worker', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as folder, replay() as (server, origin):
        exercise(args.worker.resolve(), Path(folder), server, origin)
