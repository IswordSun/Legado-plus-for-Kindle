"""Deterministic reflowable books for the Android / Kindle WebDAV replay."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from struct import pack, pack_into
from zipfile import ZipFile, ZipInfo

from android_webdav_guest import Kindle, QUOTES
from browser_simulator import check
from indexed_mobi_replay import index
from large_epub_replay import image

FORMATS = ('epub', 'mobi', 'azw3')
NAMES = dict(epub='海边的邮局', mobi='远航日记', azw3='岛上的钟楼')
HEADINGS = ('第一章：夜航', '第二章：钟楼', '第三章：归帆')
LEADS = ('岸边的水面映出一轮月亮🌙。', '背着书包🎒的小女孩跑过广场。', '黎明时分，一只海鸥飞过帆船⛵。')
TAILS = ('一盏接着一盏亮了，邮船刚刚靠岸。', '上，落着一封没有贴邮票的信。', '终于到了，信封里还夹着一张海图。')
FOOTNOTE = '退潮后才能走过堤岸。'
ART = image(96, 64)
SECTIONS = tuple(f'{heading}\n{lead}{word}{tail}\n潮汐表[1]\n【图片：航线图】\n'
                 f'旧地图上画着一座灯塔。\n{FOOTNOTE}↩'
                 for heading, lead, word, tail in zip(HEADINGS, LEADS, QUOTES, TAILS))


def section(fmt, i):
    pic = {'epub': 'src="map.png"', 'mobi': 'recindex="00001"',
           'azw3': 'src="kindle:embed:0001?mime=image/png"'}[fmt]
    return (f'<h2 id="chapter{i}">{HEADINGS[i]}</h2>'
            f'<p>{LEADS[i]}<strong>{QUOTES[i]}</strong>{TAILS[i]}</p>'
            f'<p><em>潮汐表</em><a href="#n{i}" epub:type="noteref" id="r{i}">[1]</a></p>'
            f'<p><img {pic} alt="航线图"/></p><p>旧地图上画着一座灯塔。</p>'
            f'<aside epub:type="footnote" id="n{i}"><p>{FOOTNOTE}<a href="#r{i}">↩</a></p></aside>')


def epub(name):
    book = BytesIO()
    with ZipFile(book, 'w') as out:
        def put(path, data):
            out.writestr(ZipInfo(path), data)
        put('mimetype', 'application/epub+zip')
        put('META-INF/container.xml', '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        put('map.png', ART)
        items, spine, links = [], [], []
        head = ('<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                f'<head><title>{name}</title></head><body>')
        for i, heading in enumerate(HEADINGS):
            items.append(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>')
            spine.append(f'<itemref idref="c{i}"/>')
            links.append(f'<li><a href="c{i}.xhtml">{heading}</a></li>')
            put(f'c{i}.xhtml', head + section('epub', i) + '</body></html>')
        put('nav.xhtml', head + '<nav epub:type="toc"><ol>' + ''.join(links) + '</ol></nav></body></html>')
        put('book.opf', '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">post</dc:identifier>'
            f'<dc:title>{name}</dc:title><dc:language>zh</dc:language></metadata><manifest>'
            '<item id="nav" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>'
            '<item id="map" href="map.png" media-type="image/png"/>' + ''.join(items)
            + '</manifest><spine>' + ''.join(spine) + '</spine></package>')
    return book.getvalue()


def palm(fmt, name):
    version = 6 if fmt == 'mobi' else 8
    head, tail = b'<html><head></head><body>', b'</body></html>'
    sections = [section(fmt, i).encode() for i in range(len(HEADINGS))]
    records = []
    if version == 6:
        text = head + b'<mbp:pagebreak/>'.join(sections) + tail
    else:
        text, frag, skel = bytearray(), [], []
        for i, body in enumerate(sections):
            skel.append((b'SKEL%010d' % i, (1, len(text), len(head + tail))))
            frag.append((b'%010d' % (len(text) + len(head)), (0, i, i, 0, len(body))))
            text.extend(head + tail + body)
        records = index([(2, 1), (3, 1), (4, 1), (6, 2)], frag, b'\x83aid')
        records.extend(index([(1, 1), (6, 2)], skel))
    title = name.encode()
    info = bytearray(280) + title
    info[40:80] = b'\xff' * 40
    for field in (168, 192, 200, 208, 224, 244, 248, 252, 260):
        pack_into('>I', info, field, 0xffffffff)
    pack_into('>HHIHH', info, 0, 1, 0, len(text), 1, 4096)
    pack_into('>4s5I', info, 16, b'MOBI', 264, 2, 65001, 54321, version)
    pack_into('>4I', info, 80, 2, 280, len(title), 9)
    pack_into('>II', info, 104, version, 2 + len(records))
    if version == 6:
        pack_into('>HH', info, 192, 1, 1)
    else:
        pack_into('>II', info, 248, 2, 5)
    parts = [info, text, *records, ART, b'\xe9\x8e\r\n']
    header = bytearray(78)
    header[:4] = b'Tide'
    header[60:68] = b'BOOKMOBI'
    pack_into('>H', header, 76, len(parts))
    offset = 80 + 8 * len(parts)
    for i, part in enumerate(parts):
        header.extend(pack('>II', offset, 2*i))
        offset += len(part)
    return bytes(header) + b'\0\0' + b''.join(parts)


def make_book(fmt):
    return epub(NAMES[fmt]) if fmt == 'epub' else palm(fmt, NAMES[fmt])


class FormatSample(Kindle):
    """Use the same worker and DAV state, but anchors belong to the projected document."""
    def __init__(self, guest, fmt, mobi_helper):
        self.root, self.run = guest.root, guest.run
        self.progress, self.config = guest.progress, guest.config
        self.fmt, self.name = fmt, NAMES[fmt]
        self.raw = make_book(fmt)
        self.url = 'local://' + sha256(self.raw).hexdigest()
        # PalmDOC has three navigation targets inside one physical document.
        self.spine = (0, 0, 0) if fmt == 'mobi' else (0, 1, 2)
        self.chapters = ('\n'.join(SECTIONS),) if fmt == 'mobi' else SECTIONS
        self.offsets = tuple(self.chapters[n].encode().index(q.encode())
                             for n, q in zip(self.spine, QUOTES))
        if fmt != 'epub':
            helper = Path(mobi_helper).read_bytes()
            check(helper[:6] == b'\x7fELF\x01\x01' and helper[18:20] == b'\x28\x00',
                  'expected ARM kindle-mobi')
            self.run(f'cd {self.root} && cat > kindle-mobi && chmod 500 kindle-mobi', helper)

    def inspect(self, toc):
        self.toc, self.content = toc, []
        chapters = toc['chapters']
        check(len(chapters) == len(self.chapters), toc)
        expected = [(name, n, '' if self.fmt == 'epub' else f'chapter{i}')
                    for i, (name, n) in enumerate(zip(HEADINGS, self.spine))]
        check([(t['name'], t['chapter'], t['fragment']) for t in toc['navigation']] == expected, toc)
        for n, item in enumerate(chapters):
            check(item['url'] == f'{self.url}/{n}', item)
            page = self.require('content', source='local-book', url=item['url'])
            self.content.append(page)
            html = b64decode(page['bodyBase64']).decode()
            pic, = page['images']
            directory = f'{self.root}/state/books/{sha256(self.raw).hexdigest()}/images/'
            check(re.fullmatch(re.escape(directory) + r'[0-9a-f]{32}\.png', pic['file']), pic)
            check(self.run('cat ' + pic['file']) == ART, 'image data changed')
            logical = [i for i, index in enumerate(self.spine) if index == n]
            check(html.count('<em>潮汐表</em>') == len(logical), 'missing italic')
            check(html.count(f'<img src="{pic["target"]}"') == len(logical), 'missing picture')
            for i in logical:
                check(f'{LEADS[i]}<strong>{QUOTES[i]}</strong>{TAILS[i]}' in html, 'wrong paragraph')
                check(any(note['target'] == f'#n{i}' and note['text'] == f'[1] {FOOTNOTE}'
                          and note['label'] == '[1]' for note in page['epubNotes']), 'wrong note')
                check(any(link['spine'] == n and link['fragment'] == f'r{i}'
                          for link in page['epubLinks']), 'wrong backlink')


def sample(guest, fmt, mobi_helper=None):
    return FormatSample(guest, fmt, mobi_helper)
