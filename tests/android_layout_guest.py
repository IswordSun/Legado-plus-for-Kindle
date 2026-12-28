"""Fictional EPUB layouts for the four-emulator replay. The font case uses fontTools."""
from base64 import b64decode
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo
from zlib import decompress

from android_webdav_guest import Kindle
from browser_simulator import check
from source_illustrations_replay import document_id

NAMES = dict(ltr='海上航标', rtl='逆向航标', none='独页航标', mixed='航标手记',
             font='信号字样', fallback='常规字样')
CASES = tuple(NAMES)
FONT_WORD = 'TIDE'
FLOW = '夜里，巡航船绕过暗礁。🌙 灯塔发出三次闪光。'
WIDTH, HEIGHT = 480, 640
SIDES = ('#10395e', '#ecb356')
FONT_CSS = '@font-face {font-family:"Signal"; src:url("../Fonts/signal.ttf") format("truetype");}'
BASE_CSS = ('body {margin: 24px;} .signal {font-family:"Signal", serif;} '
            '.banner { font-size:84px; line-height:1.15; margin:18px 0; }')


@lru_cache(maxsize=1)
def signal_font():
    """Draw a deliberately geometric, stencil-like TIDE with a triangular counter."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    contours = {
        '.notdef': [], 'space': [],
        'T': [[(20,760),(820,760),(690,510),(530,510),(530,0),(310,0),(310,510),(150,510)]],
        'I': [[(40,380),(420,760),(800,380),(420,0)]],
        'D': [[(60,0),(60,760),(810,380)],[(250,290),(440,380),(250,470)]],
        'E': [[(60,0),(60,760),(800,760),(700,560),(300,560),(300,475),
               (690,475),(590,275),(300,275),(300,200),(800,200),(700,0)]],
    }
    glyphs = {}
    for name, polygons in contours.items():
        pen = TTGlyphPen(None)
        for polygon in polygons:
            pen.moveTo(polygon[0])
            for point in polygon[1:]:
                pen.lineTo(point)
            pen.closePath()
        glyphs[name] = pen.glyph()
    builder = FontBuilder(1000, isTTF=True)
    builder.font.recalcTimestamp = False
    builder.setupGlyphOrder(list(glyphs))
    builder.setupCharacterMap({32: 'space', **{ord(c): c for c in FONT_WORD}})
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics({name: (860, getattr(glyph, 'xMin', 0)) for name, glyph in glyphs.items()})
    builder.setupHorizontalHeader(ascent=820, descent=-180)
    builder.setupNameTable(dict(familyName='Signal', styleName='Regular', uniqueFontIdentifier='SignalLab',
                                fullName='Signal Regular', psName='Signal-Regular'))
    builder.setupOS2(sTypoAscender=820, sTypoDescender=-180, usWinAscent=820, usWinDescent=180)
    builder.setupPost()
    builder.font['head'].created = builder.font['head'].modified = 3800000000
    out = BytesIO()
    builder.save(out)
    return out.getvalue()


def xhtml(content, fixed=False):
    viewport = f'<meta name="viewport" content="width={WIDTH},height={HEIGHT}"/>' if fixed else ''
    return ('<html xmlns="http://www.w3.org/1999/xhtml"><head><title>潮汐信号</title>' + viewport +
            '<link rel="stylesheet" type="text/css" href="../Styles/type.css"/></head>'
            f'<body>{content}</body></html>')


def make_book(case):
    name = NAMES[case]
    rtl = case == 'rtl'
    stream = BytesIO()
    with ZipFile(stream, 'w') as out:
        def put(path, value):
            out.writestr(ZipInfo(path), value)
        put('mimetype', 'application/epub+zip')
        put('META-INF/container.xml', '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        items, spine, links = [], [], []
        def item(key, path, media, content, props=''):
            put(path, content)
            items.append(f'<item id="{key}" href="{path}" media-type="{media}" properties="{props}"/>')
        def page(path, body, props):
            idx = len(spine)
            item(f'p{idx}', path, 'image/svg+xml' if path.endswith('.svg') else 'application/xhtml+xml', body)
            spine.append(f'<itemref idref="p{idx}" properties="{props}"/>')
            links.append(f'<li><a href="{path}">航标 {idx+1}</a></li>')
        item('css', 'Styles/type.css', 'text/css', (FONT_CSS if case == 'font' else '') + BASE_CSS)
        if case in ('font', 'fallback'):
            if case == 'font':
                item('signal', 'Fonts/signal.ttf', 'font/ttf', signal_font())
            rows = ('<p>Signal / 01</p><p class="banner"><span class="signal">TIDE</span></p>'
                    '<p>Standard / 02</p><p class="banner">TIDE</p>')
            page('Text/fixed.xhtml', xhtml(rows, True), 'rendition:spread-none')
            page('Text/flow.xhtml', xhtml('<p>' + FLOW + '</p><p>Signal · <span class="signal">TIDE</span></p>'
                                          '<p>Signal · TIDE</p>'), 'rendition:layout-reflowable')
        else:
            for idx in range(5):
                if idx == 2 and case == 'mixed':
                    page('Text/flow.xhtml', xhtml('<p>' + FLOW + '</p>'), 'rendition:layout-reflowable')
                    continue
                right = (idx in (1,4)) != rtl
                side = 'center' if idx == 2 else ('right' if right else 'left')
                page(f'Art/p{idx}.svg', artwork(idx, side), 'page-spread-' + side)
        item('nav', 'nav.xhtml', 'application/xhtml+xml',
             '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
             '<head><title>目录</title></head><body><nav epub:type="toc"><ol>'
             + ''.join(links) + '</ol></nav></body></html>', 'nav')
        spread = 'none' if case == 'none' else 'landscape'
        direction = 'rtl' if rtl else 'ltr'
        put('book.opf', '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="id">urn:layout:{case}</dc:identifier><dc:title>{name}</dc:title>'
            '<dc:language>zh</dc:language><meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
            '<meta property="rendition:layout">pre-paginated</meta>'
            f'<meta property="rendition:spread">{spread}</meta></metadata><manifest>' + ''.join(items)
            + f'</manifest><spine page-progression-direction="{direction}">' + ''.join(spine) + '</spine></package>')
    return stream.getvalue()


def artwork(index, side):
    """Different corner flags and page numerals distinguish reversal from mirroring."""
    color = '#3a7965' if side == 'center' else SIDES[side == 'right']
    ink = '#122b45' if side == 'right' else '#ffffff'
    digit = (
        'M46 0 H64 V94 H46 Z M25 12 L46 0 V18 L25 30 Z',
        'M0 0 H64 V55 H17 V77 H64 V94 H0 V38 H47 V17 H0 Z',
        'M0 0 H64 V94 H0 V77 H47 V55 H13 V38 H47 V17 H0 Z',
        'M0 0 H17 V38 H47 V0 H64 V94 H47 V55 H0 Z',
        'M0 0 H64 V17 H17 V38 H64 V94 H0 V77 H47 V55 H0 Z',
    )[index]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
         width="480" height="640" viewBox="0 0 480 640">
      <title>航标 {index+1}</title>
      <defs>
        <linearGradient id="sky" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#11284c"/>
          <stop offset="55%" stop-color="#4d98bb"/>
          <stop offset="100%" stop-color="#ffeabd"/>
        </linearGradient>
        <clipPath id="window"><circle cx="240" cy="323" r="166"/></clipPath>
        <g id="star"><path d="M0 -22 L6 -6 22 0 6 6 0 22 -6 6 -22 0 -6 -6 Z" fill="#ffffff"/></g>
      </defs>
      <rect width="480" height="640" fill="{color}"/>
      <path d="M32 32 H184 M32 46 H122" stroke="{ink}" stroke-width="5"/>
      <path transform="translate(382 32)" fill="{ink}" d="{digit}"/>
      <circle cx="240" cy="323" r="178" fill="#ffffff"/>
      <g clip-path="url(#window)">
        <rect x="40" y="123" width="400" height="400" fill="url(#sky)"/>
        <circle cx="321" cy="241" r="39" fill="#ffe9af"/>
        <use xlink:href="#star" x="160" y="246"/>
        <use xlink:href="#star" transform="translate(206 203) scale(.56)"/>
        <path d="M45 391 C96 341 175 423 230 378 S342 319 435 363 V525 H45 Z" fill="#267c95"/>
        <path d="M198 423 L220 314 H260 L282 423 Z" fill="#ffffff"/>
        <path d="M212 351 H268 L272 372 H208 Z" fill="#c84d35"/>
        <rect x="218" y="280" width="44" height="34" fill="#132843"/>
        <rect x="227" y="287" width="26" height="20" fill="#ffe9af"/>
        <path d="M205 281 L240 253 L275 281 Z M197 317 H283 V326 H197 Z" fill="#132843"/>
        <path d="M35 402 Q110 371 181 409 T333 401 T445 406 V536 H35 Z" fill="#102a47"/>
      </g>
      <circle cx="240" cy="323" r="166" fill="none" stroke="#ffffff" stroke-width="3"/>
      <path d="M0 552 C110 504 130 606 240 552 S370 600 480 552" fill="none" stroke="{ink}" stroke-width="7"/>
      <path d="M32 600 H448" stroke="{ink}" stroke-width="2"/>
    </svg>"""


def spread(case, index, landscape):
    """Expected slot order, left to right. A single centered page has one slot."""
    if not landscape or case in ('none', 'font', 'fallback') or index == 2:
        return (index,)
    pair = (0, 1) if index < 2 else (3, 4)
    return pair[::-1] if case == 'rtl' else pair


def flow_text(case, index):
    if case in ('font', 'fallback') and index == 1:
        return FLOW + '\nSignal · TIDE\nSignal · TIDE'
    return FLOW if case == 'mixed' and index == 2 else ''


class LayoutSample(Kindle):
    fmt = 'epub'

    def __init__(self, guest, case, pages_helper, illustrated=None):
        self.root, self.run = guest.root, guest.run
        self.config, self.progress = guest.config, guest.progress
        self.case = case
        if illustrated is not None:
            self.name, self.raw, prose, quote = illustrated
            self.chapters = ('', prose)
        else:
            self.name, self.raw, quote = NAMES[case], make_book(case), '灯塔'
            count = 2 if case in ('font', 'fallback') else 5
            self.chapters = tuple(flow_text(case, i) for i in range(count))
        self.url = 'local://' + sha256(self.raw).hexdigest()
        self.spine = tuple(range(len(self.chapters)))
        self.fixed = tuple(i for i in self.spine if not self.chapters[i])
        self.offsets = tuple(0 if i in self.fixed else self.chapters[i].encode().index(quote.encode())
                             for i in self.spine)
        self.quotes = tuple('' if i in self.fixed else quote for i in self.spine)
        helper = Path(pages_helper).read_bytes()
        check(helper[:6] == b'\x7fELF\x01\x01' and helper[18:20] == b'\x28\x00', 'expected ARM kindle-pages')
        if not self.run(f'test ! -x {self.root}/kindle-pages || echo present'):
            self.run(f'cd {self.root} && cat > kindle-pages && chmod 500 kindle-pages', helper)

    def inspect(self, toc):
        self.toc = toc
        check(toc['fixedEpub'] and toc['fixedRtl'] == (self.case == 'rtl'), toc)
        check(toc['fixedLayout'] == (self.fixed == self.spine), toc)
        check(len(toc['chapters']) == len(self.spine), toc)
        for i, row in enumerate(toc['chapters']):
            check(row['url'] == self.chapter_url(i) and bool(row.get('fixedPage')) == (i in self.fixed), row)
            if i not in self.fixed:
                result = self.require('content', source='local-book', url=row['url'])
                check(self.quotes[i] in b64decode(result['bodyBase64']).decode(), row)
                if self.case == 'atlas':
                    check([img['target'] for img in result['images']] == ['../Art/plate.svg'], row)
                else:
                    check(FLOW in b64decode(result['bodyBase64']).decode(), row)
                check(('@font-face' in result['publisherCss']) == (self.case == 'font'), row)

    def document(self, index):
        # native/fixed_pages.c hashes the TOC URL, not the page raster or its dimensions.
        return document_id(self.url if index in self.fixed else self.chapters[index])

    def set_position(self, index):
        if index not in self.fixed:
            return super().set_position(index)
        self.write(self.progress_file, dict(version=1, source='local-book', toc=self.url, px=42,
                                           chapter=self.chapter_url(index), document=self.document(index),
                                           offset=0, context=''))

    def assert_position(self, index):
        saved = self.position()
        check(saved['chapter'] == self.chapter_url(index) and saved['offset'] == self.offsets[index]
              and saved['document'] == self.document(index), saved)

    def seed(self, index=0):
        self.run(f'cat > {self.root}/inbox/books/{self.name}.epub', self.raw)
        result = self.require('import_local_books', inbox=self.root + '/inbox')
        check(result['added'] == 1, result)
        self.open_sample()
        self.set_position(index)
        self.sync()
        published = self.require('publish_webdav_books', config=self.config)
        check(published['uploaded'] == 1, published)
        return self.book

    def render(self, index, width=WIDTH, height=HEIGHT):
        check(index in self.fixed, 'cannot rasterize reflowable text')
        view = dict(width=width, height=height, scale=0, crop=False, x=0, y=0)
        result = self.require('fixed_page', url=self.url, index=index, view=view)
        pixels = decompress(b64decode(result['raster']))
        slots = spread(self.case, index, width > height)
        check((result['first'], result['last']) == (min(slots), max(slots)), slots)
        check(len(pixels) == width * height and min(pixels) < 100, 'missing or truncated raster')
        return pixels


def sample(guest, case, pages_helper):
    return LayoutSample(guest, case, pages_helper)
