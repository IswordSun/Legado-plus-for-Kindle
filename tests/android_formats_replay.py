"""Round-trip reflowable EPUB, PalmDOC and KF8 on four disposable emulators.

Requires the --plus-lab APK on LegadoLab and local SSH forwards for PW2,
KPW3 and KV. Imports on PW2 by default, or use --origin android to test the
reverse transfer. No real accounts, external services or pre-existing books.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
import re
import time

from android_webdav_replay import ENTRY, PACKAGE, PHONE_NOTE, adb, phone, verify_emulator
from android_companion_replay import reverse
from android_formats_guest import ART, FOOTNOTE, FORMATS, sample
from android_webdav_guest import NOTE, device, server
from browser_simulator import check
from source_illustrations_replay import document_id


def verify_image(image):
    digest = image.get('sha256')
    if digest is None:
        # Only read the generated image in the lab app's private directory.
        path = image['file']
        parent = rf'/data/(?:user/0|data)/{re.escape(PACKAGE)}/(?:files|cache|app_books)/'
        check(re.fullmatch(parent + r'[A-Za-z0-9_./-]+', path) and '..' not in path,
              'unexpected Android image location')
        digest = sha256(adb('exec-out', 'run-as', PACKAGE, 'cat', path)).hexdigest()
    assert digest == sha256(ART).hexdigest(), image


def check_page(book, n, reply):
    page = reply['page']
    assert page['text'] == book.chapters[n], (book.fmt, n, page['text'])
    assert page['document'] == document_id(book.chapters[n]), page['document']
    raw = page['text'].encode()

    def snippet(item):
        return raw[item['start']:item['end']].decode()

    def nav(entries):
        return [(row['name'], row['chapter'], row.get('fragment', '')) for row in entries]

    assert nav(reply['navigation']) == nav(book.toc['navigation']), reply['navigation']
    logical = [i for i, physical in enumerate(book.spine) if physical == n]
    bold = [(s['start'], snippet(s)) for s in page['styles'] if s['flags'] & 4]
    for i in logical:
        assert (book.offsets[i], book.quotes[i]) in bold, bold
    assert [snippet(s) for s in page['styles'] if s['flags'] & 2] == ['潮汐表'] * len(logical)
    assert [snippet(img) for img in page['images']] == ['【图片：航线图】'] * len(logical)
    for image in page['images']:
        verify_image(image)
    assert [(snippet(t), t['label'], t['text']) for t in page['notes']] == [
        ('[1]', '[1]', '[1] ' + FOOTNOTE) for _ in logical]
    assert [snippet(t) for t in page['hidden']] == [FOOTNOTE + '↩'] * len(logical)
    assert [(snippet(t), t['spine'], t['fragment']) for t in page['links']] == [
        ('↩', n, f'r{i}') for i in logical]
    for i in logical:
        anchor, = [a for a in page['anchors'] if a['id'] == f'chapter{i}']
        assert raw[anchor['start']:].startswith(book.toc['navigation'][i]['name'].encode())


def check_phone(book, reply, i, marks):
    pos = reply['position']
    assert pos['chapter'] == book.chapter_url(i) and pos['offset'] == book.offsets[i], pos
    assert pos['document'] == document_id(book.chapters[book.spine[i]]), pos
    actual = [(m['index'], m['start'], m['bookmark'], m['note']) for m in reply['marks']]
    expected = [(book.spine[j], book.offsets[j], not note, note) for j, note in marks]
    assert sorted(actual) == sorted(expected), (actual, expected)


def check_kindle(book, i, marks):
    book.assert_position(i)
    rows = book.marks()
    assert len(rows) == len(marks), rows
    for j, note in marks:
        entry, = [m for m in rows if m['chapter'] == book.chapter_url(j)
                  and m['start'] == book.offsets[j] and m['note'] == note]
        assert entry['document'] == document_id(book.chapters[book.spine[j]]), entry
        assert entry['end'] == entry['start'] + (len(book.quotes[j].encode()) if note else 0)
        assert entry['quote'].startswith(book.quotes[j]), entry


def roundtrip(dav, books, origin):
    pw2, pw3, kv = books

    def mobile(op, **fields):
        return phone(dav, op, id=pw2.url, **fields)

    marks = [(0, ''), (0, NOTE)]
    if origin == 'android':
        adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.' + pw2.fmt, data=pw2.raw)
        shelf = mobile('file', format=pw2.fmt)
        assert shelf['name'] == pw2.name and not shelf['cloud'] and not shelf['temporary'], shelf
        first = mobile('edit', index=pw2.spine[0], quote=pw2.quotes[0], note=NOTE)
        pw2.receive()
        check_kindle(pw2, 0, marks)
    else:
        pw2.seed()
        before = len(dav.calls)
        shelf = mobile('sync')
        assert shelf['name'] == pw2.name and shelf['cloud'], shelf
        assert not any(m == 'GET' and '/books/' in p.lower() for m, p, _ in dav.calls[before:])
        first = mobile('open')
        assert first['temporary'] and not first['cloud'], first
    assert pw2.raw in dav.files.values()
    assert first['format'] == pw2.fmt and first['count'] == len(pw2.chapters), first
    check_phone(pw2, first, 0, marks)
    for n in range(len(pw2.chapters)):
        check_page(pw2, n, mobile('probe', index=n))
    if origin == 'pw2':
        kept = mobile('keep')
        assert not kept['temporary']
    print(pw2.fmt, origin, 'import: navigation, text, images, styles, notes and anchors', flush=True)
    marks.extend([(1, ''), (1, PHONE_NOTE)])
    edited = mobile('edit', index=pw2.spine[1], quote=pw2.quotes[1], note=PHONE_NOTE)
    check_phone(pw2, edited, 1, marks)
    pw3.receive()
    kv.receive()
    pw2.sync()
    for book in books:
        check_kindle(book, 1, marks)
    kv.set_position(2)
    kv.delete_mark(next(m for m in kv.marks() if m['note'] == NOTE))
    kv.sync()
    marks.remove((0, NOTE))
    check_phone(pw2, mobile('open'), 2, marks)
    marks.remove((1, PHONE_NOTE))
    check_phone(pw2, mobile('delete', note=PHONE_NOTE), 2, marks)
    for book in books:
        book.sync()
        check_kindle(book, 2, marks)
    print(pw2.fmt, 'Android <-> three Kindles: UTF-8 positions, bookmarks, note edits and deletions', flush=True)


def exercise_ui(shelf):
    """The chapter bytes matching isn't enough. Verify actual pixels and taps."""
    from io import BytesIO
    from PIL import Image
    from android_companion_replay import control
    from android_formats_guest import HEADINGS
    evidence = Path('.build/lifecycle-evidence/android-formats')
    evidence.mkdir(parents=True, exist_ok=True)

    def screen(name):
        time.sleep(.45)
        data = adb('exec-out', 'screencap', '-p')
        (evidence / (name + '.png')).write_bytes(data)
        return Image.open(BytesIO(data)).convert('RGB')

    screen('shelf')
    for book in shelf:
        control(book.name, tap=True)
        control('3 / 3')
        screen(book.fmt + '-restored')
        control('目录', tap=True)
        screen(book.fmt + '-toc')
        control(HEADINGS[0], tap=True)
        control('1 / 3')
        im = screen(book.fmt + '-first')
        # ART is a black/gray split. Invalidate the cached TextView display
        # list when the bitmap arrives or this region stays a solid placeholder.
        w, h = im.size
        rows = [y for y in range(h//4, h*4//5)
                if max(im.getpixel((w//3, y))) < 60 and
                all(195 < c < 240 for c in im.getpixel((2*w//3, y)))]
        # Ignore isolated text pixels above the illustration.
        import itertools
        runs = (list(group) for _,group in itertools.groupby(enumerate(rows), lambda v:v[1]-v[0]))
        rows = [y for _,y in max(runs, key=len, default=[])]
        assert len(rows) > h//10, (book.fmt, 'illustration did not paint')
        # Find the outlined number immediately above the centered illustration.
        def green(x, y):
            r,g,b = im.getpixel((x,y))
            return g-r > 45 and b-r > 25 and r < 65
        corners = []
        for y in range(min(rows)-int(w*.13), min(rows)):
            for x in range(w//7, w//2):
                if green(x,y) and all(green(x+d,y) for d in range(w//42)):
                    corners.append((x,y))
        assert corners, 'footnote marker was not drawn'
        x = (min(c[0] for c in corners)+max(c[0] for c in corners)+w//42)//2
        y = (min(c[1] for c in corners)+max(c[1] for c in corners))//2
        adb('shell', 'input', 'tap', str(x), str(y))
        control('[1] '+FOOTNOTE)
        screen(book.fmt+'-note')
        control('关闭', tap=True)
        control('下一章', tap=True)
        control('2 / 3')
        screen(book.fmt + '-second')
        adb('shell','input','keyevent','BACK')
        control('书架')
        control(book.name, tap=True)
        control('2 / 3')
        adb('shell','input','keyevent','BACK')
        control('书架')
        print('PASS',book.fmt,'TOC, illustration, footnote, next and resume',flush=True)



def run(args):
    check(__debug__, 'assertions required for the replay')
    verify_emulator()
    check(PACKAGE == 'org.legado.plus.lab', 'lab APK required')
    adb('shell', 'run-as', PACKAGE, 'id')
    check(b'Success' in adb('shell', 'pm', 'clear', PACKAGE), 'cannot reset disposable lab package')
    adb('shell', 'am', 'start', '-W', '-n', f'{PACKAGE}/{ENTRY}')
    time.sleep(.8)
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        phone(dav, 'connect')
        shelf = []
        for fmt in args.formats:
            books = [sample(g, fmt, args.mobi_helper) for g in guests]
            roundtrip(dav, books, args.origin)
            shelf.append(books[0])
        # Cross-check after the final sync. Identical document IDs in different
        # EPUB/KF8 books must not make edits bleed between books.
        before = dict(dav.files)
        for book in shelf:
            result = phone(dav, 'sync', id=book.url)
            check_phone(book, result, 2, [(0, ''), (1, '')])
            assert book.raw in dav.files.values()
        assert before == dav.files, 'repeated sync changed WebDAV data'
        if args.ui:
            exercise_ui(shelf)
        print('PASS', len(dav.calls), 'loopback DAV operations', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--ports', type=int, nargs=3, required=True, metavar=('PW2', 'KPW3', 'KV'))
    parser.add_argument('--key', type=Path, required=True)
    parser.add_argument('--worker', type=Path, required=True)
    parser.add_argument('--mobi-helper', type=Path, required=True)
    parser.add_argument('--origin', choices=('pw2', 'android'), default='pw2')
    parser.add_argument('--formats', nargs='+', choices=FORMATS, default=FORMATS)
    parser.add_argument("--ui", action="store_true")
    run(parser.parse_args())
