"""Local mixed EPUB for SVG typography and relative raster resources.

Use --fixture to write the books or --check IMAGE.png to inspect a page-only raster.
Run --ui (valid book) or --edges (bad references) on the isolated LegadoLab
Android emulator. No non-loopback URLs.
"""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import time
from zipfile import ZipFile, ZipInfo

from PIL import Image, ImageChops, ImageDraw

from android_webdav_replay import PACKAGE, adb, phone, verify_emulator
from android_companion_replay import control, reverse
from android_formats_edges import reset
from android_layout_guest import FONT_CSS, NAMES, make_book
from android_webdav_guest import server

OUT = Path('.build/lifecycle-evidence/android-svg')
TITLE = '海上潮汐'
PROBE = '/dav/forbidden.png'


def raster_source(png):
    # Both rasters are independent archive resources. A transparent wing
    # leaves the gradient visible, while the sunset JPG is clipped by the SVG.
    buffer = BytesIO()
    if png:
        patch = Image.new('RGBA', (224, 144))
        ink = ImageDraw.Draw(patch)
        ink.polygon(
            [(0, 32), (60, 42), (112, 73), (191, 37), (224, 35), (153, 79), (112, 113), (57, 72)],
            fill='#fff8d0',
        )
        patch.save(buffer, 'PNG')
    else:
        patch = Image.new('RGB', (200, 200), '#ff723b')
        ink = ImageDraw.Draw(patch)
        for i in range(3):
            y = 132 + 24 * i
            ink.rectangle((0, y, 199, y + 9), fill='#ffbc65')
        patch.save(buffer, 'JPEG', quality=95)
    return buffer.getvalue()


def svg(port):
    missing = outside = remote = ''
    if port:
        missing = '<image x="32" y="452" width="32" height="32" href="../Images/absent.png"/>'
        outside = '<image x="96" y="452" width="32" height="32" xlink:href="../../Images/sunset.jpg"/>'
        remote = f'<image x="160" y="452" width="32" height="32" href="http://127.0.0.1:{port}{PROBE}"/>'
    return f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
            width="480" height="640" viewBox="0 0 480 640">
      <style>{FONT_CSS}</style>
      <defs>
        <linearGradient id="sky">
          <stop offset="0%" stop-color="#4288a2"/>
          <stop offset="100%" stop-color="#ffda9a"/>
        </linearGradient>
        <clipPath id="disc"><circle cx="350" cy="240" r="48"/></clipPath>
      </defs>
      <rect width="480" height="640" fill="#123554"/>
      <g fill="#fff9e7" font-family="sans-serif">
        <text x="32" y="86" font-size="48">{TITLE}</text>
        <text x="32" y="126" font-size="20">OCEAN <tspan fill="#f3bb65">ATLAS</tspan></text>
      </g>
      <rect x="32" y="154" width="416" height="280" fill="url(#sky)"/>
      <image x="74" y="193" width="112" height="72" xlink:href="../Images/sea%20bird.png"/>
      <image x="300" y="190" width="100" height="100" href="../Images/sunset.jpg" clip-path="url(#disc)"/>
      <path d="M32 350 Q84 310 136 350 T240 350 T344 350 T448 350 V434 H32Z" fill="#286d85"/>
      <path d="M32 379 Q84 413 136 379 T240 379 T344 379 T448 379 V434 H32Z" fill="#154769"/>
      {missing}
      {outside}
      {remote}
      <text x="32" y="568" font-family="Signal" font-size="80" fill="#f3bb65">TIDE</text>
      <path d="M32 596 H448" stroke="#fff9e7" stroke-width="2"/>
    </svg>"""


def atlas(port=None, wrapper=None):
    """The first leaf and the reflowable illustration reuse exactly the same SVG."""
    stream = BytesIO()
    with ZipFile(BytesIO(make_book('font'))) as source, ZipFile(stream, 'w') as out:
        for path in source.namelist():
            data = source.read(path)
            if path == 'Text/fixed.xhtml':
                continue
            if path == 'Text/flow.xhtml':
                data = (
                    '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>潮汐表</title></head>'
                    '<body><p>第一幅　落日与海鸟</p><p><img src="../Art/plate.svg" alt="海图"/></p>'
                    '<p>海水退去，石阶上留下潮汐的刻度。</p></body></html>'
                )
            if path == 'Styles/type.css':
                data = 'body {margin: 16px;}'
            if path == 'book.opf':
                data = (
                    data.decode()
                    .replace(NAMES['font'], TITLE)
                    .replace('urn:layout:font', 'urn:layout:svg')
                    .replace(
                        'Text/fixed.xhtml" media-type="application/xhtml+xml',
                        'Art/plate.svg" media-type="image/svg+xml',
                    )
                    .replace(
                        '</manifest>',
                        '<item id="bird" href="Images/sea%20bird.png" media-type="image/png"/>'
                        '<item id="sun" href="Images/sunset.jpg" media-type="image/jpeg"/></manifest>',
                    )
                )
            if path == 'nav.xhtml':
                data = data.replace(b'Text/fixed.xhtml', b'Art/plate.svg')
            out.writestr(ZipInfo(path), data)
        out.writestr(ZipInfo('Art/plate.svg'), svg(port))
        out.writestr(ZipInfo('Images/sea bird.png'), raster_source(True))
        out.writestr(ZipInfo('Images/sunset.jpg'), raster_source(False))
    if not wrapper:
        return stream.getvalue()
    # Use a different base directory to catch resolving <image> relative
    # to the containing XHTML rather than to the SVG file.
    wrapped = BytesIO()
    with ZipFile(stream) as source, ZipFile(wrapped, 'w') as out:
        for path in source.namelist():
            data = source.read(path)
            if path == 'book.opf':
                data = data.replace(
                    b'<item id="p0" href="Art/plate.svg"',
                    b'<item id="p0" href="fixed.xhtml" media-type="application/xhtml+xml" properties="svg"/>'
                    b'<item id="art" href="Art/plate.svg"',
                )
            if path == 'nav.xhtml':
                data = data.replace(b'Art/plate.svg', b'fixed.xhtml')
            out.writestr(ZipInfo(path), data)
        content = '<img src="Art/plate.svg" width="480" height="640"/>'
        if wrapper == 'inline':
            content = svg(port).replace('../', '').replace(' xmlns:xlink="http://www.w3.org/1999/xlink"', '')
        out.writestr(ZipInfo('fixed.xhtml'),
                     '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:xlink="http://www.w3.org/1999/xlink">'
                     '<head><meta name="viewport" content="width=480,height=640"/>'
                     '<style>body,html{margin:0;padding:0}svg,img{display:block}</style></head>'
                     '<body>' + content + '</body></html>')
    return wrapped.getvalue()


def wrappers():
    verify_emulator()
    if not __debug__ or PACKAGE != 'org.legado.plus.lab':
        raise RuntimeError('requires disposable app')
    with server() as dav, reverse(dav.server_port):
        reset(dav)
        for kind in ('inline', 'referenced'):
            raw = atlas(wrapper=kind)
            uid = 'local://' + sha256(raw).hexdigest()
            adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=raw)
            phone(dav, 'file', id=uid, format='epub')
            page = phone(dav, 'probe', id=uid, index=0, width=480, height=640)['page']
            assert page['fixed']
            (image,) = page['images']
            data = adb('exec-out', 'run-as', PACKAGE, 'cat', image['file'])
            (OUT / (kind + '.png')).write_bytes(data)
            print('Checking', kind)
            check_plate(Image.open(BytesIO(data)))


def check_plate(im):
    """Probe content, not just a nonempty bitmap. Shared by preview, illustration and UI."""
    assert abs(im.width * 4 - im.height * 3) <= 8, im.size
    page = im.convert('RGB').resize((480, 640))

    def near(x, y, expected, tolerance=16):
        actual = page.getpixel((x, y))
        assert max(abs(a - b) for a, b in zip(actual, expected)) < tolerance, (x, y, actual, expected)

    navy = (18, 53, 84)
    gold = (243, 187, 101)
    near(52, 292, (75, 140, 162))
    near(428, 292, (246, 214, 154))
    near(130, 238, (255, 248, 208))  # PNG wing
    near(86, 245, (91, 147, 161))  # transparent corner
    near(350, 240, (255, 114, 59))  # JPEG
    near(307, 195, (191, 190, 157))  # clip excludes the corner
    for x in (32, 96, 160):  # missing, above archive root, network
        tile = page.crop((x + 3, 455, x + 29, 481))
        assert all(abs(a - b) <= 10 for band, b in zip(tile.getextrema(), navy) for a in band), x

    # Four different CJK shapes, not a row of identical placeholder boxes.
    red, _, blue = page.split()
    glyphs = []
    for x in range(32, 224, 48):
        glyph = red.crop((x + 5, 43, x + 43, 88)).point(lambda r: 255 if r > 155 else 0)
        assert glyph.histogram()[255] > 55, ('missing CJK', x)
        for other in glyphs:
            assert ImageChops.difference(glyph, other).histogram()[255] > 90, 'repeated CJK placeholders'
        glyphs.append(glyph)
    assert sum(blue.crop((32, 98, 194, 132)).histogram()[180:]) > 90, 'missing Latin title'
    assert (
        sum(
            n
            for n, (r, g, b) in page.crop((78, 98, 220, 132)).getcolors(10000)
            if r > 190 and 135 < g < 210 and b < 135
        )
        > 60
    ), 'missing colored tspan'

    # Signal has a diamond I and triangular D, unlike system sans-serif TIDE.
    for x, y in ((45, 516), (130, 537), (112, 537), (219, 537), (289, 514)):
        near(x, y, gold)
    for x, y in ((112, 515), (195, 537), (222, 516)):
        near(x, y, navy)
    near(440, 596, (255, 249, 231), 80)  # vector stroke following the broken references
    print('PASS gradient, PNG alpha, clipped JPEG, CJK, tspan and book TTF')


def screenshot(tag):
    # The asynchronous Android image loader can finish after the footer updates.
    end = time.monotonic() + 6
    while True:
        data = adb('exec-out', 'screencap', '-p')
        im = Image.open(BytesIO(data)).convert('RGB')
        channels = [
            band.point(lambda v: 255 if abs(v - c) <= 10 else 0)
            for band, c in zip(im.split(), (18, 53, 84))
        ]
        mask = ImageChops.darker(channels[0], ImageChops.darker(*channels[1:]))
        if mask.histogram()[255] > im.width * im.height // 15 or time.monotonic() > end:
            break
        time.sleep(0.25)
    (OUT / (tag + '.png')).write_bytes(data)
    box = mask.getbbox()
    assert box, ('blank UI', tag)
    return im.crop(box)


def ui(edges):
    if not __debug__ or PACKAGE != 'org.legado.plus.lab':
        raise RuntimeError('only the isolated lab app with assertions enabled is allowed')
    verify_emulator()
    with server() as dav, reverse(dav.server_port):
        reset(dav)
        raw = atlas(dav.server_port if edges else None)
        prefix = 'edges-' if edges else ''
        uid = 'local://' + sha256(raw).hexdigest()
        adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=raw)
        result = phone(dav, 'file', id=uid, format='epub')
        assert result['name'] == TITLE and result['count'] == 2 and raw in dav.files.values()
        images = {}
        for index, tag in enumerate(('fixed', 'flow')):
            page = phone(dav, 'probe', id=uid, index=index, width=480, height=640)['page']
            assert bool(page.get('fixed')) == (index == 0)
            if index:
                assert '落日与海鸟' in page['text'] and '潮汐的刻度' in page['text']
            (image,) = page['images']
            data = adb('exec-out', 'run-as', PACKAGE, 'cat', image['file'])
            (OUT / (prefix + tag + '.png')).write_bytes(data)
            images[tag] = Image.open(BytesIO(data))

        before = adb('shell', 'wm', 'user-rotation').decode().split()
        assert before == ['free'] or before[0] == 'lock'
        try:
            adb('shell', 'wm', 'user-rotation', 'lock', '0')
            control(TITLE, tap=True)
            control('1 / 2')
            images['reader-fixed'] = screenshot(prefix + 'reader-fixed')
            control('下一页', tap=True)
            control('2 / 2')
            images['reader-flow'] = screenshot(prefix + 'reader-flow')
            control('上一章', tap=True)
            control('1 / 2')
            adb('shell', 'input', 'keyevent', 'BACK')
            control('书架')
        finally:
            adb('shell', 'wm', 'user-rotation', *before)
        assert not any(path == PROBE for _, path, _ in dav.calls), 'SVG requested external image'
        for tag, image in images.items():
            print('Checking', tag, image.size, flush=True)
            check_plate(image)
        print(
            'PASS SVG in fixed and reflowable UI, local-only resources,', len(dav.calls), 'DAV operations'
        )


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--fixture', action='store_true')
    mode.add_argument('--check', type=Path, metavar='IMAGE')
    mode.add_argument('--ui', action='store_true')
    mode.add_argument('--edges', action='store_true')
    mode.add_argument('--wrappers', action='store_true')
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    if args.fixture:
        (OUT / 'atlas.epub').write_bytes(atlas())
        (OUT / 'atlas-edges.epub').write_bytes(atlas(1))
    elif args.check:
        check_plate(Image.open(args.check))
    elif args.wrappers:
        wrappers()
    else:
        ui(args.edges)
