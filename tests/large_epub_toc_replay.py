"""Large EPUB 2 anthologies. Check both the reading order and the deeper NCX."""
import argparse
from base64 import b64decode
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from source_replay import request


def create(path, count=4601):
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('mimetype', 'application/epub+zip', ZIP_STORED)
        archive.writestr('META-INF/container.xml', '<container><rootfiles>'
                         '<rootfile full-path="p.opf"/></rootfiles></container>')
        manifest, order, toc = [], [], []
        for i in range(count):
            archive.writestr(f'p{i}.xhtml', f'<html><body><p id="a">篆刻 {i}</p>'
                             f'<p id="b">序文 {i}</p></body></html>')
            manifest.append(f'<item id="p{i}" href="p{i}.xhtml" media-type="application/xhtml+xml"/>')
            order.append(f'<itemref idref="p{i}"/>')
            toc.append(f'<navPoint id="p{i}"><navLabel><text>序 &amp; &#x5377; {i}</text></navLabel>'
                       f'<content src="p{i}.xhtml#a"/><navPoint id="s{i}"><navLabel>'
                       f'<text><![CDATA[内篇 {i}]]></text></navLabel><content src="p{i}.xhtml#b"/>'
                       '</navPoint></navPoint>')
        archive.writestr('p.opf', '<package><metadata><title>长目录</title></metadata>'
                         '<manifest><item id="toc" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
                         + ''.join(manifest) + '</manifest><spine toc="toc">' + ''.join(order) +
                         '</spine></package>')
        archive.writestr('toc.ncx', '<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" '
                         '"http://example.invalid/ncx.dtd"><ncx><navMap>' + ''.join(toc) + '</navMap></ncx>')
        assert archive.getinfo('toc.ncx').file_size > 1024 * 1024


def check(args, sample):
    with TemporaryDirectory() as t:
        root = Path(t)
        inbox = root/'inbox'
        (inbox/'books').mkdir(parents=True)
        path = inbox/'books'/'book.epub'
        if sample:
            shutil.copyfile(sample, path)
        else:
            create(path)
        with path.open('rb') as f:
            url = 'local://' + hashlib.file_digest(f, 'sha256').hexdigest()
        cmd = [str(args.worker.resolve()), str(root/'state')]

        def run(op, **kwargs):
            result = request(cmd, op, **kwargs)
            assert result['ok'], (op, result.get('error'))
            return result['result']

        assert run('import_local_books', inbox=str(inbox))['added'] == 1
        path.unlink()
        toc = run('toc', source='local-book', url=url)
        nav, chapters = toc['navigation'], toc['chapters']
        print('chapters', len(chapters), 'navigation', len(nav), flush=True)
        if not sample:
            assert (len(chapters), len(nav)) == (4601, 9202)
            assert nav[-2]['name'] == '序 & 卷 4600' and nav[-2]['depth'] == 0
            assert nav[-1]['name'] == '内篇 4600' and nav[-1]['depth'] == 1
            assert nav[-1]['fragment'] == 'b' and nav[-1]['chapter'] == 4600
        for item in [nav[1], nav[len(nav)//2], nav[-1]]:
            entry = chapters[item['chapter']]
            content = run('content', source='local-book', url=entry['url'], accept_body_base64=True)
            body = b64decode(content['bodyBase64']).decode()
            assert body
            if not sample:
                assert f"篆刻 {item['chapter']}" in body
            if args.reader and args.font:
                manifest = root/'book.json'
                manifest.write_text(json.dumps(dict(source='local-book', tocUrl=url)))
                position = root/'position.json'
                position.write_text(json.dumps(dict(version=1, source='local-book', toc=url, chapter=entry['url'],
                                                    document='', offset=0, px=42)))
                result = subprocess.run([str(args.reader.resolve()), '--book', str(args.font.resolve()),
                                         str(manifest), *cmd, str(position), str(root/'preview.pgm')],
                                        text=True, capture_output=True, timeout=40)
                assert result.returncode == 0, result.stderr[:500]
                assert f"chapter={item['chapter']+1} " in result.stdout, result.stdout[:240]
        print('early, middle and final entries opened')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('worker', type=Path)
    parser.add_argument('--sample', type=Path)
    parser.add_argument('--reader', type=Path)
    parser.add_argument('--font', type=Path)
    args = parser.parse_args()
    if args.sample:
        check(args, args.sample)
    check(args, None)
