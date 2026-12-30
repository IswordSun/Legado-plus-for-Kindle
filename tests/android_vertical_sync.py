"""Round trip two exact reader positions in a local vertical EPUB over loopback DAV.

Pass the directory from vertical_epub_trace and two --point SPINE BYTE QUOTE
triples. For --endnote-tap X Y supply two markers in the same chapter. The
first is tapped from the page containing the second. The Kindle workers use
temporary reader files as in android_webdav_guest.
No user book, extracts, network account or emulator keys are bundled.
"""
import argparse
import json
import re
import time
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path

from android_companion_replay import PACKAGE, adb, reader_reverse
from android_formats_replay import check_kindle, check_phone
from android_groups_replay import initialize, phone
from android_webdav_guest import Kindle, LIBRARY, device, server
from source_illustrations_replay import document_id
from webdav_replay import binding_id


def cloud_anchor(dav, key, point, body, timeout=25):
    """Require a single current revision, in the original UTF-8 coordinates."""
    chapter, offset, _ = point
    identity = binding_id(dict(source='local-book', bookUrl=key))
    deadline = time.monotonic() + timeout
    while True:
        books = json.loads(dav.files[LIBRARY])['books']
        positions = list(books[identity]['positions'].values())
        if len(positions) == 1:
            anchor = positions[0]
            if anchor['chapter'] == f'{key}/{chapter}' and anchor['offset'] == offset:
                assert anchor['document'] == document_id(body)
                context = anchor.get('context', '')
                assert context and body.encode()[offset:].startswith(context.encode())
                return
        if time.monotonic() >= deadline:
            raise AssertionError(('unexpected cloud offsets', [p['offset'] for p in positions], offset))
        time.sleep(.2)


def visit_endnote(dav, mobile, key, title, points, page, tap, output):
    """Start from a different marker, then leave the reader while the note is visible."""
    from android_groups_ui import launch, press
    from android_reader_find_ui import text, wait_for
    a, b = points
    refs = {row['start']: row['target'] for row in page['endnotes']}
    assert refs[a[1]] != refs[b[1]]
    mobile('edit', index=b[0], quote=b[2])
    cloud_anchor(dav, key, b, page['text'])
    launch()
    press(title)
    footer = re.compile(r'章\s*·\s*(\d+) / (\d+) 页')
    source = wait_for('vertical chapter', lambda ui: footer.search(text(ui)), 45)
    current = int(footer.search(text(source))[1])
    adb('shell', 'input', 'tap', *map(str, tap))
    wait_for('chapter endnote', lambda ui: (m := footer.search(text(ui))) and int(m[1]) > current, 25)
    if output:
        output.mkdir(parents=True, exist_ok=True)
        (output / 'android-note.png').write_bytes(adb('exec-out', 'screencap', '-p'))
    adb('shell', 'input', 'keyevent', 'KEYCODE_HOME')
    # No manual sync here. Only the actual reader can publish the touched marker.
    cloud_anchor(dav, key, a, page['text'])
    print('PASS Android endnote', refs[a[1]], 'background sync at', a[1], flush=True)
    adb('shell', 'am', 'force-stop', PACKAGE)


class VerticalBook(Kindle):
    def __init__(self, guest, key, name, chapters, points):
        self.root, self.run = guest.root, guest.run
        self.progress, self.config = guest.progress, guest.config
        self.url, self.name, self.chapters = key, name, chapters
        self.spine, self.offsets, self.quotes = zip(*points)

    def inspect(self, toc):
        assert len(toc['chapters']) == len(self.chapters)
        for n in self.spine:
            assert toc['chapters'][n]['url'] == f'{self.url}/{n}'


def run(args):
    anchors = (args.trace / 'anchors.tsv').read_text(encoding='ascii').splitlines()
    points = [(int(n), int(at), text) for n, at, text in args.point]
    assert len(points) == 2 and points[0][:2] != points[1][:2]
    if args.endnote_tap:
        assert points[0][0] == points[1][0]
    assert 0 < args.book.stat().st_size <= 8 * 1024 * 1024
    data = args.book.read_bytes()
    key = 'local://' + sha256(data).hexdigest()
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        dav.body_limit = max(1024 * 1024, len(data))
        stack.enter_context(reader_reverse(dav.server_port))

        def mobile(op, **values):
            return phone(dav, op, id=key, **values)

        phone(dav, 'connect')
        adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=data)
        shelf = mobile('file', format='epub')
        assert shelf['count'] == len(anchors)
        chapters = [''] * len(anchors)
        pages = {}
        for n, at, quote in points:
            assert 0 <= n < len(anchors)
            index, size, digest = anchors[n].split()
            if n not in pages:
                pages[n] = mobile('probe', index=n)['page']
            text = chapters[n] = pages[n]['text']
            assert int(index) == n and len(text.encode()) == int(size)
            assert digest == pages[n]['document'] == document_id(text)
            assert quote and text.encode().index(quote.encode()) == at
        books = []
        for port, worker in args.guest:
            guest = stack.enter_context(device(int(port), args.key, worker, dav))
            books.append(VerticalBook(guest, key, shelf['name'], chapters, points))
        a, b = points
        if args.endnote_tap:
            marks = [(0, '')]
            mobile('edit', index=a[0], quote=a[2], bookmarkOnly=True)
            visit_endnote(dav, mobile, key, shelf['name'], points, pages[a[0]], args.endnote_tap, args.evidence)
            edit = mobile('snapshot')
        else:
            marks = [(0, ''), (0, '手机批注')]
            edit = mobile('edit', index=a[0], quote=a[2], note=marks[1][1])
        check_phone(books[0], edit, 0, marks)
        assert data in dav.files.values()
        for book in books:
            book.receive()
            check_kindle(book, 0, marks)
        print('PASS Android ->', len(books), 'Kindle workers', a[:2], flush=True)
        origin = books[-1]
        origin.set_position(1)
        origin.add_mark(1, bookmark=True)
        origin.add_mark(1, note='墨水屏批注')
        origin.sync()
        marks.extend([(1, ''), (1, '墨水屏批注')])
        for op in ('open', 'sync'):
            reply = mobile(op)
            check_phone(origin, reply, 1, marks)
            assert any(m['quote'] == b[2] and m['note'] == marks[-1][1] for m in reply['marks'])
        for book in books:
            book.sync()
            check_kindle(book, 1, marks)
        if args.endnote_tap:
            cloud_anchor(dav, key, b, chapters[b[0]])
        print('PASS Kindle -> Android and repeat sync', b[:2], 'bookmarks, notes, UTF-8 positions')


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('This test requires assertions')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('book', type=Path)
    parser.add_argument('trace', type=Path)
    parser.add_argument('--point', nargs=3, action='append', required=True)
    parser.add_argument('--endnote-tap', type=int, nargs=2, metavar=('X', 'Y'))
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--guest', nargs=2, action='append', required=True, metavar=('PORT', 'WORKER'))
    parser.add_argument('--key', type=Path, required=True)
    run(parser.parse_args())
