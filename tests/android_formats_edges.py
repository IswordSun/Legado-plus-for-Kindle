"""Android-only failure/legacy tests in an isolated WebDAV root and disposable lab app."""
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile, ZipInfo
import json
import time

from android_webdav_replay import adb, phone, verify_emulator, PACKAGE, ENTRY
from android_companion_replay import reader_reverse
from android_webdav_guest import server, BASE, RESOURCES, V1
from android_formats_guest import ART, FORMATS, make_book
from large_epub_replay import make_book as large_epub
from source_illustrations_replay import document_id


def fixed():
    parts = BytesIO()
    with ZipFile(parts, 'w') as out:
        def put(key, val):
            out.writestr(ZipInfo(key), val)
        put('mimetype', 'application/epub+zip')
        put('META-INF/container.xml', '<container><rootfiles><rootfile full-path="package.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>')
        put('map.png', ART)
        put('page.svg', '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'width="96" height="64"><image width="96" height="64" xlink:href="map.png"/></svg>')
        put('page.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
            '<meta name="viewport" content="width=96,height=64"/></head><body>'
            '<img src="map.png"/></body></html>')
        put('package.opf', '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">pic</dc:identifier>'
            '<dc:title>群岛画册</dc:title><meta property="rendition:layout">pre-paginated</meta></metadata>'
            '<manifest><item id="a" href="map.png" properties="cover-image" media-type="image/png"/>'
            '<item id="b" href="page.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="c" href="page.svg" media-type="image/svg+xml"/></manifest>'
            '<spine><itemref idref="a"/><itemref idref="b"/><itemref idref="c"/></spine></package>')
    return parts.getvalue()


def reset(http):
    assert PACKAGE == 'org.legado.plus.lab'
    assert b'Success' in adb('shell', 'pm', 'clear', PACKAGE)
    adb('shell', 'am', 'start', '-W', '-n', f'{PACKAGE}/{ENTRY}')
    time.sleep(.8)
    phone(http, 'connect')


def run():
    verify_emulator()
    with server() as dav, reader_reverse(dav.server_port):
        reset(dav)

        def add(raw, fmt, success):
            url = 'local://' + sha256(raw).hexdigest()
            adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.' + fmt, data=raw)
            result = phone(dav, 'file', id=url, format=fmt, expect=success)
            assert bool(result.get('name')) == success
            return url

        for fmt in FORMATS:
            before = dict(dav.files)
            add(make_book(fmt)[:80], fmt, False)
            assert before == dav.files
        print('PASS truncated EPUB, MOBI and AZW3 never published')
        ids = {fmt: add(make_book(fmt), fmt, True) for fmt in FORMATS}
        large = BytesIO()
        html = large_epub(large)
        assert len(html.encode()) > 2*1024*1024
        split = add(large.getvalue(), 'epub', True)
        assert phone(dav, 'state', id=split)['count'] > 2
        assert large.getvalue() in dav.files.values()
        print('PASS split oversized chapter, original EPUB preserved for upload')
        uid = add(fixed(), 'epub', True)
        for i in range(3):
            answer = phone(dav, 'probe', id=uid, index=i)
            page = answer['page']
            assert page['fixed'] and len(page['images']) == 1, page
            assert answer['position']['document'] == document_id(uid)
            assert not answer['position']['context'] and not answer['position']['offset']
        print('PASS fixed EPUB: PNG, XHTML, SVG raster wrapper and fixed page anchor')

        # Simulate an older server with no locator, a stale locator, and
        # a damaged shared copy for which a valid fallback must not be used.
        with dav.lock:
            dav.collections.update(("/dav/kindle-legado/", V1, V1 + "files_v1/"))
            index = json.loads(dav.files[RESOURCES])
            for fmt, url in ids.items():
                key = url[8:]
                shared = BASE + 'Books/' + index['books'][key]
                old = V1 + 'files_v1/' + key + '.' + fmt
                dav.files[old] = dav.files[shared]
                dav.etags[old] = dav.etags[shared]
                if fmt == 'epub':
                    del index['books'][key]
                elif fmt == 'mobi':
                    del dav.files[shared], dav.etags[shared]
                else:
                    dav.files[shared] = b'wrong original'
            dav.files[RESOURCES] = json.dumps(index).encode()
            dav.etags[RESOURCES] = '"updated-index"'
        reset(dav)
        for fmt, url in ids.items():
            start = len(dav.calls)
            found = phone(dav, 'open', id=url, expect=fmt != 'azw3')
            if fmt == 'azw3':
                assert found['cloud']
                assert not any('/files_v1/' in path for _,path,_ in dav.calls[start:])
            else:
                assert found['temporary'] and found['format'] == fmt, found
        print('PASS missing and stale locators, corrupt shared copy rejected without fallback')


if __name__ == '__main__':
    run()
