"""Compare vertical EPUB layout streams with clean XHTML in spine order.

Use a local Calibre-style book with vertical prose, no hidden text and no
note replacement. The cover can be a horizontal image-only document.
Check Android's attached image files by digest and Kindle's optional paint
trace by target and source dimensions. Neither depends on alt text.
Use --kindle-worker with a host worker for an isolated import and render,
or --android with a local lab AVD. No book or account is included.
"""
import argparse
import base64
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import zipfile


def compact(text):
    return ''.join(text.split())


def content(node):
    if node.tag.split('}')[-1] in ('img', 'image'):
        yield '\ufffc'
        return
    if node.text:
        yield node.text
    for child in node:
        yield from content(child)
        if child.tail:
            yield child.tail


def short_glosses(body, text):
    positions = iter(i for i,c in enumerate(text) if c == '\ufffc')
    images = {node: next(positions) for node in body.iter() if node.tag.split('}')[-1] in ('img','image')}
    for node in body.findall('.//{*}span'):
        if len(node) != 2 or node[0] not in images or node[1] not in images:
            continue
        if compact(node.text or '') or compact(node[0].tail or ''):
            continue
        note = compact(node[1].tail or '')
        if 2 <= len(note) <= 8 and note[-1] in '。？！':
            start = images[node[0]]
            end = start + 2 + len(note)
            assert text[start:end] == '\ufffc\ufffc' + note
            yield start, end


def note_labels(body):
    refs = [compact(''.join(content(e))) for e in body.findall('.//{*}sup')]
    definitions = []
    label = r'〔[一二三四五六七八九十]+〕'
    for p in body.findall('.//{*}p'):
        group = re.match(f'(?:{label})+', compact(''.join(content(p))))
        if group:
            definitions.extend((n, group[0]) for n in re.findall(label, group[0]))
    assert refs == [n for n, _ in definitions], 'expected consecutive numbered endnotes'
    return definitions


def spine(path, glosses=None, notes=None):
    with zipfile.ZipFile(path) as archive:
        files = {}
        xml = ET.fromstring(archive.read('META-INF/container.xml'))
        package = xml.find('.//{*}rootfile').attrib['full-path']
        opf = ET.fromstring(archive.read(package))
        names = {it.get('id'): it.attrib['href'] for it in opf.findall('.//{*}item')}
        for ref in opf.findall('.//{*}spine/{*}itemref'):
            href = unquote(names[ref.attrib['idref']])
            name = posixpath.normpath(posixpath.join(posixpath.dirname(package), href))
            body = ET.fromstring(archive.read(name)).find('.//{*}body')
            text = ''.join(content(body))
            targets = []
            artwork = hashlib.sha256()
            for tag in body.iter():
                if tag.tag.split('}')[-1] not in ('img', 'image'):
                    continue
                src = tag.get('src') or tag.get('href') or tag.attrib['{http://www.w3.org/1999/xlink}href']
                targets.append(src)
                asset = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(src)))
                if asset not in files:
                    with archive.open(asset) as image:
                        files[asset] = hashlib.file_digest(image, 'sha256').digest()
                artwork.update(files[asset])
            # Two legacy private-use spaces at a paragraph start, never body glyphs.
            text = compact(re.sub(r'(?m)^([ \t　]*)\ue5e5\ue5e5', r'\1', text))
            if glosses is not None:
                glosses.append(list(short_glosses(body, text)))
            if notes is not None:
                notes.append(note_labels(body))
            yield text, targets, base64.b64encode(artwork.digest()).decode()


def fingerprint(text):
    digest = hashlib.sha256(text.encode()).digest()
    return base64.b64encode(digest).decode()


def kindle(trace, images=None):
    # Host layout trace columns: spine, page, source start/end, x, fragment.
    groups = {}
    pages = defaultdict(set)
    breaks = defaultdict(list)
    turns = defaultdict(set)
    lengths = defaultdict(int)
    previous = None
    painted = defaultdict(list)
    if images:
        with images.open(encoding='utf-8') as stream:
            for row in stream:
                index, page, target, x, y, w, h, sw, sh, _ = row.rstrip('\n').split('\t')
                assert min(int(x), int(y)) >= 0 and min(map(int, (w,h,sw,sh))) > 0
                # Allow for integer truncation of one axis in layout.
                assert abs(int(w)*int(sh)-int(h)*int(sw)) <= max(int(sw), int(sh)), row
                painted[int(index)].append(target)
    with trace.open(encoding='utf-8') as stream:
        for row in stream:
            index, page, start, end, continuation, text = row.rstrip('\n').split('\t', 5)
            index, page = int(index), int(page)
            # Images and their neighbours are separate fragments of the
            # same column. Check only consecutive source positions that wrap.
            if previous and (index, start) == previous[:2] and (int(continuation) == 0 or page != previous[2]):
                turns[index].add(lengths[index])
                if text.startswith(tuple('，。！？；：、」』）》〉〕】”’')) or previous[3].endswith(tuple('「『（《〈〔【“‘')):
                    breaks[index].append(start)
            previous = index, end, page, text
            fragment = compact(re.sub('【图片(?:：[^】]*)?】', '\ufffc', text))
            lengths[index] += len(fragment)
            groups.setdefault(index, []).append(fragment)
            pages[index].add(page)
    for index, parts in groups.items():
        text = ''.join(parts)
        pairs = list(re.finditer(r'\([㐀-鿿\ufffc]{1,6}\)\[[㐀-鿿\ufffc]{1,6}\]', text))
        split = sum(any(k in turns[index] for k in range(m.start()+1, m.end())) for m in pairs)
        works = list(re.finditer('《[㐀-鿿〇○]{1,8}》|〈[㐀-鿿〇○]{1,8}〉', text))
        split_works = sum(any(k in turns[index] for k in range(m.start()+1, m.end())) for m in works)
        yield dict(index=index, digest=fingerprint(text), length=len(text),
                   pairs=len(pairs), splitPairs=split, turns=turns[index],
                   workTitles=len(works), splitTitles=split_works,
                   targets=painted[index] if images else None,
                   pictures=text.count('\ufffc'), pages=len(pages[index]), breaks=breaks[index])


def kindle_book(book, worker, font, check_fonts, screen, px):
    tests = Path(__file__).resolve().parent
    font = font or tests.parent / '.build/native-deps/LXGWWenKai-Regular.ttf'
    font, worker = font.resolve(strict=True), worker.resolve(strict=True)
    with TemporaryDirectory(prefix='vertical-epub-') as directory:
        root = Path(directory).resolve()
        env = dict(os.environ, KL_LOCAL_BOOKS=str(root / 'books'))
        if env.get('KL_CORE_FONT_FALLBACK_DIR'):
            env['KL_CORE_FONT_FALLBACK_DIR'] = str(Path(env['KL_CORE_FONT_FALLBACK_DIR']).resolve(strict=True))
        subprocess.run(['bash', tests / 'vertical_epub_trace.sh', root / 'trace'], check=True)
        # The importer can move its input. Never pass the user's original.
        copy = root / 'inbox/books/fixture.epub'
        copy.parent.mkdir(parents=True)
        shutil.copyfile(book, copy)
        with copy.open('rb') as stream:
            key = 'local://' + hashlib.file_digest(stream, 'sha256').hexdigest()
        (root / 'manifest.json').write_text(json.dumps(dict(source='local-book', bookUrl=key, tocUrl=key)))
        request = dict(op='import_local_books', inbox=str(root / 'inbox'))
        result = subprocess.run([worker, root / 'state'], input=json.dumps(request), cwd=root, env=env,
                                capture_output=True, text=True, check=True, timeout=120)
        reply = json.loads(result.stdout)
        assert reply['ok'] and reply['result']['added'] == 1, reply
        rendered = subprocess.run([root / 'trace', worker, font, str(int(check_fonts)), root / 'state',
                                   *map(str, screen), str(px)],
                                  cwd=root, env=env, timeout=600)
        if rendered.returncode:
            raise SystemExit('Kindle rendering audit failed (status %d)' % rendered.returncode)
        yield from kindle(root / 'trace.tsv', root / 'images.tsv')


def android(path, count, check_fonts=False, check_glosses=False):
    from android_vertical_epub import initialize, server, reader_reverse, phone, adb
    from android_companion_replay import PACKAGE
    if check_fonts:
        # Keep the supplement(s) imported by android_vertical_supplement.py.
        from android_groups_replay import verify_emulator
        if not __debug__ or PACKAGE != 'org.legado.plus.lab':
            raise RuntimeError('Requires assertions and an isolated lab app')
        verify_emulator()
    else:
        initialize()
    with server() as dav, reader_reverse(dav.server_port):
        phone(dav, 'connect', auto=False)
        data = path.read_bytes()
        key = 'local://' + hashlib.sha256(data).hexdigest()
        adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=data)
        book = phone(dav, 'file', id=key, format='epub')
        assert book['count'] == count
        dav.offline = True
        calls = len(dav.calls)
        for first in range(0, count, 4):
            reply = phone(dav, 'columns', id=key, index=first, limit=min(count, first+4),
                          checkGlyphs=check_fonts, checkGlosses=check_glosses)
            if check_fonts:
                for row in reply['result']:
                    assert not row['missing'], (row['index'], [hex(cp) for cp in row['missing']])
            yield from reply['result']
        assert len(dav.calls) == calls


def check_endnotes(rows, directory, expected, compare_android):
    """Check unlinked superscripts against original XHTML and the rendered source bytes."""
    offsets = [[] for _ in expected]
    for line in (directory / 'endnotes.tsv').read_text(encoding='ascii').splitlines():
        index, *pair = map(int, line.split('\t'))
        offsets[index].append(pair)
    assert sum(map(len, expected)) > 0
    rendered = [bytearray() for _ in expected]
    with (directory / 'trace.tsv').open(encoding='utf-8') as trace:
        for line in trace:
            i, _, start, end, _, text = line.rstrip('\n').split('\t', 5)
            chapter = rendered[int(i)]
            a, b = int(start), int(end)
            assert len(chapter) <= a and len(text.encode()) == b - a
            chapter.extend(b' ' * (a - len(chapter)))
            chapter.extend(text.encode())
    for index, (row, pairs, labels, chapter) in enumerate(zip(rows, offsets, expected, rendered, strict=True)):
        assert len(pairs) == len(labels), (index, len(pairs), len(labels))
        previous = -1
        for (start, end, target, limit), (ref, group) in zip(pairs, labels):
            assert previous < start < end <= target < limit <= len(chapter)
            assert chapter[start:end] == ref.encode() and chapter[target:limit].strip() == group.encode(), index
            previous = start
        if compare_android:
            assert pairs == [[n[k] for k in ('start', 'end', 'target', 'targetEnd')]
                             for n in row.get('endnotes', [])], ('endnote mismatch', index)
        yield row
    print('PASS', sum(map(len, offsets)), 'endnote source and target labels')


def check_documents(rows, path):
    """Compare the unstripped UTF-8 text used for resume and annotations."""
    records = path.read_text(encoding='ascii').splitlines()
    for index, (row, line) in enumerate(zip(rows, records, strict=True)):
        chapter, size, digest = line.split('\t')
        assert index == int(chapter) == row['index']
        assert (int(size), digest) == (row['sourceBytes'], row['document']), (
            'chapter anchor mismatch', index, size, row['sourceBytes'], digest, row['document'])
        yield row
    print('PASS', len(records), 'chapter byte counts and resume fingerprints')


def comment_ranges(text):
    """In this edition ◇ starts a new gloss. The preface also quotes the symbol itself."""
    han = r'[\u3400-\u9fff\U00020000-\U000323af]'
    for match in re.finditer(f'◇[「『《〈]?{han}', text):
        start = match.start()
        short = re.match(f'◇(?:「{han}+」)?{han}+[。！？]', text[start:start+9])
        yield start, match.end(), start + short.end() if short else None


def verify(expected, rows, check_pairs=False, check_titles=False, glosses=None, check_terms=False,
           check_comments=False):
    failures = []
    edges = {}
    pages = images = seen = 0
    pairs = titles = split_titles = 0
    split_glosses = []
    terms, split_terms = 0, []
    markers, sentences, detached, split_comments = 0, 0, [], []
    han = r'[\u3400-\u9fff\U00020000-\U000323af〇○]{1,4}'
    quoted = re.compile(f'「{han}」|『{han}』')
    for row in rows:
        index = row['index']
        assert index == seen and row['pages'] > 0, (index, seen)
        text, targets, artwork = expected[index]
        if 'artwork' in row:
            assert row['artwork'] == artwork, ('wrong image data or order', index)
        if row.get('targets') is not None:
            assert row['targets'] == targets, ('wrong image reference or order', index)
        if (row['length'] != len(text) or row['pictures'] != text.count('\ufffc')
                or row['digest'] != fingerprint(text)):
            failures.append((index, row['length']-len(text), row['pictures']-text.count('\ufffc')))
        seen += 1
        if check_comments:
            turns = set(row['turns'])
            for start, first, end in comment_ranges(text):
                markers += 1
                if not turns.isdisjoint(range(start+1, first)):
                    detached.append((index, start))
                if end is not None:
                    sentences += 1
                    if not turns.isdisjoint(range(start+1, end)):
                        split_comments.append((index, start))
        if check_terms:
            turns = set(row['turns'])
            for match in quoted.finditer(text):
                terms += 1
                if not turns.isdisjoint(range(match.start()+1, match.end())):
                    split_terms.append((index, match.start(), match.end()))
        if glosses is not None:
            turns = set(row['turns'])
            split_glosses.extend((index, a, b) for a,b in glosses[index]
                                 if not turns.isdisjoint(range(a+1, b)))
        if check_pairs:
            pairs += row['pairs']
            assert not row['splitPairs'], ('split editorial pairs', index, row['splitPairs'])
        if check_titles:
            titles += row['workTitles']
            split_titles += row['splitTitles']
        pages += row['pages']
        images += row['pictures']
        if row['breaks']:
            edges[index] = row['breaks']
    assert seen == len(expected), (seen, len(expected))
    assert not failures, ('spine, length delta, image delta', failures)
    assert not edges, ('check punctuation at column edges', edges)
    if check_comments:
        assert markers and sentences, 'no matching glosses in test book'
        assert not (detached or split_comments), ('detached markers', detached, 'split comments', split_comments)
        print('PASS', markers, 'gloss separators and', sentences, 'short opening sentences')
    if check_terms:
        assert terms, 'no short quoted terms in test book'
        assert not split_terms, ('split terms', len(split_terms), split_terms[:10])
        print('PASS', terms, 'short quoted terms kept together')
    if glosses is not None:
        count = sum(map(len, glosses))
        assert count, 'no short glosses in test book'
        assert not split_glosses, ('split glosses', len(split_glosses), split_glosses[:10])
        print('PASS', count, 'short glosses kept with their seals')
    if check_pairs:
        assert pairs, 'no editorial pairs in test book'
        print('PASS', pairs, 'editorial pairs kept together')
    if check_titles:
        assert titles, 'no short titles in test book'
        assert not split_titles, ('short titles split', split_titles, 'of', titles)
        print('PASS', titles, 'short titles kept together')
    print('PASS', seen, 'documents,', pages, 'pages,', sum(len(t) for t, _, _ in expected),
          'positions including', images, 'images, no flagged column edges')


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('This audit requires assertions')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('book', type=Path)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument('--kindle-trace', type=Path)
    options.add_argument('--kindle-worker', type=Path)
    parser.add_argument('--font', type=Path, help='Kindle host body font, defaults to LXGW WenKai')
    parser.add_argument('--screen', type=int, nargs=3, metavar=('WIDTH', 'HEIGHT', 'PPI'),
                        help='Kindle viewport, defaults to 1072 1448 300')
    parser.add_argument('--px', type=int, help='Kindle font size at 300 PPI, defaults to 43')
    parser.add_argument('--kindle-images', type=Path)
    options.add_argument('--android', action='store_true')
    parser.add_argument('--compare-anchors', type=Path,
                        help='compare Android positions with anchors.tsv from the Kindle trace')
    parser.add_argument('--endnote-trace', type=Path,
                        help='directory with trace.tsv and endnotes.tsv for unlinked numbered superscripts')
    parser.add_argument('--check-glosses', action='store_true',
                        help='verify short sentences with two inline seals at normal reading sizes')
    parser.add_argument('--check-terms', action='store_true',
                        help='check one to four Han characters inside corner quotes')
    parser.add_argument('--check-comments', action='store_true',
                        help='check ◇ before consecutive glosses at normal reading sizes')
    parser.add_argument('--check-pairs', action='store_true',
                        help='verify short (original)[correction] pairs at normal reading sizes')
    parser.add_argument('--check-titles', action='store_true',
                        help='check short Han titles in book-title marks at normal reading sizes')
    parser.add_argument('--check-fonts', action='store_true',
                        help='check glyph coverage with current fonts, preserving Android lab data')
    args = parser.parse_args()
    if args.compare_anchors and not args.android:
        parser.error('--compare-anchors requires --android')
    if args.kindle_images and not args.kindle_trace:
        parser.error('--kindle-images requires --kindle-trace')
    if args.check_fonts and args.kindle_trace:
        parser.error('--check-fonts requires --android or --kindle-worker')
    if not args.kindle_worker and any(v is not None for v in (args.font, args.screen, args.px)):
        parser.error('--font, --screen and --px require --kindle-worker')
    if args.screen and (args.screen[2] not in (167, 212, 300) or
                        not all(600 <= n <= 2648 for n in args.screen[:2])):
        parser.error('invalid Kindle screen size or PPI')
    if args.px is not None and not 36 <= args.px <= 96:
        parser.error('use a font size between 36 and 96')
    glosses = [] if args.check_glosses else None
    notes = [] if args.endnote_trace else None
    expected = list(spine(args.book, glosses, notes))
    if args.android:
        rows = android(args.book, len(expected), args.check_fonts,
                       args.check_glosses or args.check_terms or args.check_comments)
        if args.compare_anchors:
            rows = check_documents(rows, args.compare_anchors)
    elif args.kindle_worker:
        rows = kindle_book(args.book, args.kindle_worker, args.font, args.check_fonts,
                           args.screen or (1072, 1448, 300), args.px or 43)
    else:
        rows = kindle(args.kindle_trace, args.kindle_images)
    if args.endnote_trace:
        rows = check_endnotes(rows, args.endnote_trace, notes, args.android)
    verify(expected, rows, args.check_pairs, args.check_titles, glosses, args.check_terms, args.check_comments)
