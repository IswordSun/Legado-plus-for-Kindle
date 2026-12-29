"""EPUB rendering checks on a disposable LegadoLab, optionally with three Kindle guests.
Use only a private, loopback DAV with synthetic artwork, fonts and accounts.
"""

from argparse import ArgumentParser
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import time
from zipfile import ZipFile

from PIL import Image, ImageChops
from android_companion_replay import control, reverse
from android_webdav_replay import adb, phone, verify_emulator, PACKAGE
from android_webdav_guest import device, server
from android_formats_edges import reset
from android_layout_guest import CASES, NAMES, LayoutSample, make_book, spread, flow_text
from android_svg_replay import TITLE, atlas, check_plate
from source_illustrations_replay import document_id

OUT = Path('.build/lifecycle-evidence/android-layout')


def capture(tag):
    time.sleep(0.8)
    data = adb('exec-out', 'screencap', '-p')
    (OUT / (tag + '.png')).write_bytes(data)
    return Image.open(BytesIO(data)).convert('RGB')


def add(dav, case, raw=None):
    raw = raw or make_book(case)
    uid = 'local://' + sha256(raw).hexdigest()
    adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=raw)
    result = phone(dav, 'file', id=uid, format='epub')
    assert result['name'] == NAMES[case] and raw in dav.files.values()
    return uid


def raster(doc, tag):
    (image,) = doc['images']
    data = adb('exec-out', 'run-as', PACKAGE, 'cat', image['file'])
    (OUT / (tag + '.png')).write_bytes(data)
    im = Image.open(BytesIO(data)).convert('RGB')
    assert im.size == (image['width'], image['height'])
    return im


def check_art(page):
    # Regression: MuPDF alone paints the sky black and leaves the clipped corners opaque.
    assert page.getpixel((50, 150)) == page.getpixel((15, 15))
    assert page.getpixel((370, 300))[0] - page.getpixel((110, 300))[0] > 100
    assert min(page.getpixel((160, 246))) > 245
    assert page.getpixel((240, 296)) == (255, 233, 175)


def projections(dav):
    fonts = {}
    for case in CASES:
        uid = add(dav, case)

        def probe(index, width=480, height=640, single=False):
            result = phone(dav, 'probe', id=uid, index=index, width=width, height=height, single=single)
            assert result['position']['document'] == document_id(uid)
            page = result['page']
            if flow_text(case, index):
                assert page['text'] == flow_text(case, index)
                assert page['document'] == document_id(page['text'])
                if case == 'font':
                    assert result['loaded'] and result['defaultWidth'] != result['embeddedWidth']
                    (style,) = [s for s in page['styles'] if s['family'] >= 32]
                    assert page['text'].encode()[style['start'] : style['end']] == b'TIDE'
                    assert style['start'] == page['text'].encode().index(b'TIDE')
                else:
                    assert not page.get('fonts')
            else:
                slots = spread(case, index, width > height and not single)
                assert (page['first'], page['last']) == (min(slots), max(slots)), page
                assert tuple(i for i in (page['left'], page['right']) if i >= 0) == slots
                assert page['rtl'] == (case == 'rtl') and page['spread'] == (len(slots) == 2)
            return page

        if case in ('font', 'fallback'):
            fonts[case] = raster(probe(0), case + '-fixed')
            probe(1)
        else:
            a = raster(probe(0), case + '-first')
            b = raster(probe(1), case + '-second')
            for leaf in a, b:
                check_art(leaf)
            left = probe(0, 960)
            right = probe(1, 960)
            if case != 'none':
                assert left['images'] == right['images']
                pair = raster(right, case + '-pair')
                for side, slot in enumerate(spread(case, 1, True)):
                    leaf = pair.crop((480 * side, 0, 480 * (side + 1), 640))
                    check_art(leaf)
                    assert not ImageChops.difference(leaf, (a, b)[slot]).getbbox()
            probe(2, 960)
            probe(4, 960)
            probe(1, 960, single=True)
        print('PASS', case, flush=True)
    bounds = ImageChops.difference(fonts['font'], fonts['fallback']).getbbox()
    assert bounds and bounds[3] < 180, bounds
    print('PASS embedded TTF in fixed and reflowable chapters and missing-font fallback')
    linked_images(dav)


def linked_book():
    # A link in the right leaf must follow its own directory and viewport offset.
    stream = BytesIO()
    with ZipFile(BytesIO(make_book('mixed'))) as src, ZipFile(stream, 'w') as dest:
        for name in src.namelist():
            data = src.read(name)
            if name == 'Art/p1.svg':
                data = data.replace(
                    b'</svg>',
                    b'<a xlink:href="../Text/flow.xhtml#landing">'
                    b'<rect x="60" y="90" width="120" height="50"/></a></svg>',
                )
            if name == 'Text/flow.xhtml':
                data = data.replace(b'</body>', b'<p id="landing"><img src="../Art/p0.svg"/></p></body>')
            dest.writestr(name, data)
    return stream.getvalue()


def linked_images(dav, tap=False):
    uid = add(dav, 'mixed', linked_book())
    fixed = phone(dav, 'probe', id=uid, index=1, width=960, height=640)['page']
    (target,) = fixed['hotspots']
    assert target['spine'] == 2 and target['fragment'].lstrip('#') == 'landing', target
    assert 480 <= target['x0'] < target['x1'] <= 960
    flow = phone(dav, 'probe', id=uid, index=2)['page']
    (image,) = flow['images']
    data = adb('exec-out', 'run-as', PACKAGE, 'cat', image['file'])
    illustration = Image.open(BytesIO(data)).convert('RGB')
    assert illustration.width * 4 == illustration.height * 3
    check_art(illustration.resize((480, 640)))
    print('PASS right-page link and reflowable SVG illustration')
    if tap:
        before = adb('shell', 'wm', 'user-rotation').decode().split()
        assert before == ['free'] or before[0] == 'lock'
        try:
            adb('shell', 'wm', 'user-rotation', 'lock', '0')
            time.sleep(1)
            control(NAMES['mixed'], tap=True)
            control('1 / 5')
            adb('shell', 'wm', 'user-rotation', 'lock', '1')
            time.sleep(1)
            control('1–2 / 5')
            im = capture('link-spread')
            # The synthetic link is a solid black rectangle on the yellow leaf.
            w, h = im.size
            points = [
                (x, y)
                for x in range(w // 2, w * 4 // 5, 3)
                for y in range(h // 5, h // 2, 3)
                if max(im.getpixel((x, y))) < 8
            ]
            assert len(points) > 40
            x, y = (sum(a) // len(a) for a in zip(*points))
            adb('shell', 'input', 'tap', str(x), str(y))
            control('3 / 5')
            capture('link-flow')
            adb('shell', 'input', 'keyevent', 'BACK')
            control('1–2 / 5')
            adb('shell', 'input', 'keyevent', 'BACK')
            control('书架')
        finally:
            adb('shell', 'wm', 'user-rotation', *before)


def font_ui(dav):
    add(dav, 'font')
    control(NAMES['font'], tap=True)
    control('1 / 2')
    capture('font-reader-fixed')
    control('下一页', tap=True)
    control('2 / 2')
    capture('font-reader-flow')
    control('上一章', tap=True)
    control('1 / 2')
    adb('shell', 'input', 'keyevent', 'BACK')
    control('书架')


def ui(case):
    def rotate(n):
        adb('shell', 'wm', 'user-rotation', 'lock', str(n))
        time.sleep(1.1)

    before = adb('shell', 'wm', 'user-rotation').decode().split()
    assert before == ['free'] or before[0] == 'lock'
    try:
        rotate(0)
        control(NAMES[case], tap=True)
        control('1 / 5')
        capture(case + '-portrait')
        rotate(1)
        control('1–2 / 5')
        screen = capture(case + '-landscape')
        w, h = screen.size
        assert w > h
        # A clipped illustration should include both navy and yellow backgrounds.
        colors = screen.getcolors(w * h)
        for color in [(16, 57, 94), (236, 179, 86)]:
            assert (
                sum(n for n, c in colors if max(abs(x - y) for x, y in zip(c, color)) < 5) > w * h // 40
            )
        side = '左' if case == 'rtl' else '右'
        control('添加书签', tap=True)
        control(side + '页 · 第 2 页　添加书签', tap=True)
        control('已标')
        control('1–2 / 5', tap=True)
        control(side + '页 · 第 2 页', tap=True)
        control('2 / 5')
        capture(case + '-single')
        control('2 / 5', tap=True)
        control('自动跨页', tap=True)
        control('1–2 / 5')
        start, end = (w // 4, w * 3 // 4) if case == 'rtl' else (w * 3 // 4, w // 4)
        adb('shell', 'input', 'swipe', str(start), str(h // 2), str(end), str(h // 2), '240')
        control('3 / 5')
        control('上一页', tap=True)
        control('1–2 / 5')
        rotate(0)
        control('2 / 5')
        control('已标')
        adb('shell', 'input', 'keyevent', 'BACK')
        control('书架')
    finally:
        adb('shell', 'wm', 'user-rotation', *before)


def cross_device(dav, guests, helper):
    for case, start, dest in [('atlas', 0, 1), ('rtl', 1, 3), ('mixed', 1, 2), ('font', 0, 1)]:
        # The caption follows the same image on all devices. Its byte offset
        # must not depend on the raster size or on font fallback.
        fixture = None
        if case == 'atlas':
            prose = '第一幅　落日与海鸟\n【图片：海图】\n海水退去，石阶上留下潮汐的刻度。'
            fixture = TITLE, atlas(), prose, '潮汐的刻度'
        a, b, c = [LayoutSample(g, case, helper, fixture) for g in guests]
        a.seed(start)

        def mobile(op, **kw):
            return phone(dav, op, id=a.url, **kw)

        assert mobile('sync')['cloud']
        initial = mobile('open')
        assert initial['position']['chapter'] == a.chapter_url(start), initial
        assert initial['position']['document'] == a.document(start)
        view = mobile('probe', index=start, width=960, height=640)
        assert view['position'] == initial['position']
        assert view['page']['first'] == 0
        # Record a bookmark on the second leaf of the final RTL spread, or
        # an annotation within prose after an astral code point.
        if case == 'atlas':
            flow = mobile('probe', index=dest)['page']
            assert flow['text'] == a.chapters[dest], repr(flow['text'])
            # Only fixed pages declare the decoded pixel size. An illustration
            # has a CSS display box and a separate higher-resolution bitmap.
            (image,) = flow['images']
            data = adb('exec-out', 'run-as', PACKAGE, 'cat', image['file'])
            check_plate(Image.open(BytesIO(data)))
        fields = dict(bookmarkOnly=True) if dest in a.fixed else dict(note='航标旁注')
        edit = mobile('edit', index=dest, quote=a.quotes[dest], **fields)
        assert edit['position']['document'] == a.document(dest), edit
        assert edit['position']['offset'] == a.offsets[dest]
        assert edit['conflicts'] == 0
        b.receive()
        c.receive()
        a.sync()
        for k in (a, b, c):
            k.assert_position(dest)
            rows = k.marks()
            assert len(rows) == len(edit['marks']) > 0, rows
            for row in rows:
                assert row['chapter'] == a.chapter_url(dest) and row['document'] == a.document(dest)
                if dest in a.fixed:
                    assert row['quote'] == '' and row['start'] == row['end'] == 0
                elif case == 'atlas':
                    assert row['start'] == a.offsets[dest], row
                    # A bookmark previews some text but spans zero bytes.
                    length = len(a.quotes[dest].encode()) if row['note'] else 0
                    assert row['end'] == row['start'] + length, row
            if case == 'atlas':
                assert len(rows) == 2 and any(m['start'] == m['end'] for m in rows)
                assert any(m.get('note') == '航标旁注' and m['quote'] == a.quotes[dest] for m in rows)
            if dest in a.fixed:
                k.render(dest, width=960, height=640)
        c.set_position(0)
        c.sync()
        again = mobile('open')
        assert again['position']['chapter'] == a.chapter_url(0), again
        assert again['position']['document'] == a.document(0)
        print('PASS PW2 -> Android -> PW2/KPW3/KV -> Android', case, flush=True)


def run(args):
    verify_emulator()
    assert __debug__ and PACKAGE == 'org.legado.plus.lab'
    OUT.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        dav = stack.enter_context(server())
        stack.enter_context(reverse(dav.server_port))
        reset(dav)
        if args.projections:
            projections(dav)
        if args.ports:
            guests = [
                stack.enter_context(device(port, args.key, args.worker, dav)) for port in args.ports
            ]
            cross_device(dav, guests, args.pages_helper)
        if args.ui:
            font_ui(dav)
            linked_images(dav, tap=True)
            for case in ['ltr', 'rtl']:
                uid = add(dav, case)
                ui(case)
                record = phone(dav, 'sync', id=uid)
                assert record['position']['chapter'] == uid + '/1', record
                assert [m['index'] for m in record['marks']] == [1], record
        print('PASS', len(dav.calls), 'local DAV operations')


if __name__ == '__main__':
    args = ArgumentParser()
    modes = args.add_mutually_exclusive_group(required=True)
    modes.add_argument('--projections', action='store_true')
    modes.add_argument('--ui', action='store_true')
    modes.add_argument('--ports', type=int, nargs=3, metavar=('PW2', 'KPW3', 'KV'))
    args.add_argument('--worker', type=Path)
    args.add_argument('--key', type=Path)
    args.add_argument('--pages-helper', type=Path)
    options = args.parse_args()
    if options.ports:
        if not all((options.worker, options.key, options.pages_helper)):
            args.error('specify the key and both Kindle executables')
    run(options)
