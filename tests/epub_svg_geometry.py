"""Compare actual SVG ink with chapter link hit areas. All books and accounts are local."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from subprocess import check_output
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image, ImageChops

from android_companion_replay import reverse
from android_formats_edges import reset
from android_svg_replay import atlas
from android_webdav_guest import server
from android_webdav_replay import PACKAGE, adb, phone, verify_emulator


def fixture(dimensions='width="400" height="200"'):
    # The spine uses the square viewBox. Drawing at the wider intrinsic
    # dimensions before stretching into that square displaces the tap area.
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" {dimensions} viewBox="0 0 200 200">
      <title>潮汐</title>
      <a href="../Text/flow.xhtml"><rect x="20" y="10" width="30" height="50" fill="black"/></a>
    </svg>'''
    out = BytesIO()
    with ZipFile(BytesIO(atlas())) as src, ZipFile(out, 'w') as dest:
        for item in src.infolist():
            dest.writestr(item, svg.encode() if item.filename == 'Art/plate.svg' else src.read(item))
    return out.getvalue()


def compare(image, hit):
    ink = ImageChops.invert(image.convert('L')).point(lambda x: 255 if x >= 128 else 0).getbbox()
    assert ink and max(abs(a - b) for a, b in zip(ink, hit)) <= 1, (ink, hit)
    return ink


def decoder_test(decoder, tmp):
    book = tmp / 'plate.epub'
    for dims in ('width="400" height="200"', 'height="100" width="100%"', 'width="440"', ''):
        book.write_bytes(fixture(dims))
        media = ['svg', 'Art/plate.svg', '200', '200']
        for width, height, scale, crop, x, y, spread in (
            (400, 400, 0, 0, 0, 0, False),
            (600, 800, 0, 0, 0, 0, False),
            (758, 1024, 200, 0, 94, 31, False),
            (1072, 1448, 300, 0, 260, 111, False),
            (1272, 1696, 0, 1, 0, 0, False),
            (1986, 2648, 0, 0, 0, 0, False),
            (1448, 1072, 0, 0, 0, 0, True),
        ):
            slots = media * (2 if spread else 1)
            args = [width, height, scale, crop, x, y]
            data = check_output([decoder, 'epub-render-links', book, 'spread' if spread else 'single',
                                 *map(str, args), *slots], timeout=30)
            header, pixels = data.split(b'\n\n', 1)
            assert len(pixels) == width * height
            im = Image.frombytes('L', (width, height), pixels)
            rows = header.splitlines()[1:]
            assert len(rows) == (2 if spread else 1)
            for i, row in enumerate(rows):
                rect, href = row.split(b'\t')
                slot, x0, y0, x1, y1 = map(int, rect.split())
                assert slot == i and href == b'../Text/flow.xhtml'
                step = width // len(rows)
                start = i * step
                ink = compare(im.crop((start, 0, start + step, height)),
                              (x0 - start, y0, x1 - start, y1))
                if width == 400:
                    assert ink == (40, 20, 100, 120)
    print('PASS 28 Kindle SVG viewport checks including crop, zoom and spread')


def mobile_test():
    verify_emulator()
    assert __debug__ and PACKAGE == 'org.legado.plus.lab'
    with server() as dav, reverse(dav.server_port):
        reset(dav)
        raw = fixture()
        uid = 'local://' + sha256(raw).hexdigest()
        adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=raw)
        phone(dav, 'file', id=uid, format='epub')
        page = phone(dav, 'probe', id=uid, index=0, width=400, height=400)['page']
        (image,) = page['images']
        (link,) = page['hotspots']
        assert link['spine'] == 1
        data = adb('exec-out', 'run-as', PACKAGE, 'cat', image['file'])
        box = compare(Image.open(BytesIO(data)), [link[k] for k in ['x0', 'y0', 'x1', 'y1']])
        assert box == (40, 20, 100, 120)
        print('PASS Android matched ink and link', box)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--decoder', type=Path)
    mode.add_argument('--android', action='store_true')
    opt = parser.parse_args()
    if opt.android:
        mobile_test()
    else:
        with TemporaryDirectory() as path:
            decoder_test(opt.decoder.resolve(), Path(path))
