"""Shared, loopback-only WebDAV fixture and disposable Kindle workers.

Only mimic the native reader's local position and annotations files. Book
import, transfer, download, merging and deletion all go through kindle-worker.
"""
from base64 import b64encode
from collections import deque
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from threading import Lock, Thread
from urllib.parse import quote, unquote, urlsplit

from browser_multidomain import guest
from browser_simulator import check
from source_illustrations_replay import document_id


NAME = '潮汐来信'
CHAPTERS = (
    '第一章 夜航\n\n岸边的水面映出一轮月亮🌙。港口的灯一盏接着一盏亮了，邮船刚刚靠岸。\n',
    '第二章 钟楼\n\n背着书包🎒的小女孩跑过广场。雨后的石阶上，落着一封没有贴邮票的信。\n',
    '第三章 归帆\n\n黎明时分，一只海鸥飞过帆船⛵。船长的回信终于到了，信封里还夹着一张海图。\n',
)
RAW = ''.join(CHAPTERS).encode()
QUOTES = ('港口的灯', '雨后的石阶', '船长的回信')
OFFSETS = tuple(text.encode().index(fragment.encode()) for text, fragment in zip(CHAPTERS, QUOTES))
NOTE = '灯塔位置已记下'
URL = 'local://' + sha256(RAW).hexdigest()
USER, PASSWORD = 'reader', 'example'
V1 = '/dav/kindle-legado/legado/'
BASE = '/dav/LegadoPlus/'
LIBRARY = BASE + 'Sync/library.json'
PROGRESS = BASE + 'Sync/progress.json'
ANNOTATIONS = BASE + 'Sync/annotations.json'
GROUPS = BASE + 'Sync/groups.json'
RULES = BASE + 'Sources/rules.json'
RESOURCES = BASE + 'Sync/resources.json'
STATS = BASE + 'Sync/statistics.json'
FONT_DIR, DICT_DIR = (BASE + folder + '/' for folder in ('Fonts', 'Dictionaries'))
FONTS = FONT_DIR + 'index.json'
DICTS = DICT_DIR + 'index.json'


def catalog_with_positions(dav):
    """Rejoin only for assertions that compare whole records across devices."""
    books = json.loads(dav.files[LIBRARY])["books"]
    progress = json.loads(dav.files[PROGRESS])["books"]
    assert progress.keys() <= books.keys()
    for key, row in books.items():
        assert "positions" not in row
        row["positions"] = progress.get(key, {})
    return books


def asset(key, suffix):
    return (DICT_DIR if suffix == '.kld' else FONT_DIR) + key + suffix


ANCESTORS_MISSING = (b'<D:error xmlns:D="DAV:" xmlns:S="urn:nutstore">'
                     b'<S:exception>AncestorsNotFound</S:exception></D:error>')


class Dav(BaseHTTPRequestHandler):
    """A small in-memory DAV with atomic compare-and-swap on every PUT."""

    def event(self, stage):
        # Correlate a dropped connection with the request stage without storing
        # credentials, raw headers, book paths or any body bytes.
        self.server.events.append((self.client_address[1], stage))

    def handle(self):
        self.event('accepted')
        try:
            super().handle()
        except OSError as error:
            self.event(type(error).__name__)
            raise
        finally:
            self.event('done')

    def log_message(self, *args):
        pass

    def reply(self, status, body=b'', **headers):
        self.server.calls.append((self.command, self.path, status))
        self.event(f'reply {status}')
        self.send_response(status)
        # BaseHTTPRequestHandler serves one HTTP/1.0 request per connection.
        # Android may reuse the socket before adb reverse propagates its FIN.
        self.send_header('Connection', 'close')
        self.send_header('Content-Length', str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.event('sent')

    def handle_dav(self):
        self.event(self.command)
        expected = 'Basic ' + b64encode(f'{USER}:{PASSWORD}'.encode()).decode()
        if self.headers.get('Authorization') != expected:
            return self.reply(401, **{'WWW-Authenticate': 'Basic realm="local test"'})
        path = unquote(self.path)
        if not path.startswith('/dav/') or '..' in path.split('/'):
            return self.reply(404)
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return self.reply(400)
        if not 0 <= length <= getattr(self.server, 'body_limit', 1024 * 1024):
            return self.reply(413)
        body = self.rfile.read(length)
        if len(body) != length:
            return self.reply(400)
        with self.server.lock:
            self.dispatch(path, body)

    do_PROPFIND = do_MKCOL = do_GET = do_PUT = do_COPY = do_DELETE = handle_dav

    def dispatch(self, path, body):
        http = self.server
        if http.offline:
            return self.reply(503)
        directory = path.rstrip('/') + '/'
        parent = path.rstrip('/').rsplit('/', 1)[0] + '/'
        if self.command == 'MKCOL':
            if directory in http.collections:
                return self.reply(405)
            if parent not in http.collections:
                return self.reply(409)
            http.collections.add(directory)
            return self.reply(201)
        if self.command == 'PROPFIND':
            if directory not in http.collections:
                return self.reply(404)
            rows = [directory]
            if self.headers.get('Depth') == '1':
                rows.extend(sorted(p for p in http.collections | http.files.keys()
                                   if p != directory and p.rstrip('/').rsplit('/', 1)[0] + '/' == directory))
            props = ''.join(
                f'<response><href>{quote(p)}</href><propstat><prop><resourcetype>'
                + ('<collection/>' if p.endswith('/') else '')
                + '</resourcetype></prop><status>HTTP/1.1 200 OK</status></propstat></response>'
                for p in rows)
            return self.reply(207, f'<multistatus xmlns="DAV:">{props}</multistatus>'.encode(),
                              **{'Content-Type': 'application/xml; charset=utf-8'})
        etag = http.etags.get(path)
        if self.command == 'GET':
            if http.nutstore and parent not in http.collections:
                return self.reply(409, ANCESTORS_MISSING, **{'Content-Type': 'application/xml'})
            if etag is None:
                return self.reply(404)
            if path in http.weak:
                http.weak.remove(path)
                return self.reply(200, http.files[path], ETag='W/"temporary"')
            if self.headers.get('If-None-Match') == etag:
                return self.reply(304, ETag=etag)
            return self.reply(200, http.files[path], ETag=etag)
        if self.command == 'DELETE':
            if parent != BASE + 'Books/' or body:
                return self.reply(403)
            if etag is None:
                return self.reply(404)
            if path in http.stale:
                http.stale.remove(path)
                return self.reply(412)
            if self.headers.get('If-Match') != etag:
                return self.reply(412)
            del http.files[path], http.etags[path]
            return self.reply(204)
        if self.command == 'COPY':
            if not getattr(http, 'allow_copy', True):
                return self.reply(405)
            target = urlsplit(self.headers.get('Destination', ''))
            if (target.netloc != self.headers.get('Host') or target.scheme != 'http'
                    or self.headers.get('Overwrite') != 'F'):
                return self.reply(400)
            dest = unquote(target.path)
            if not dest.startswith(BASE) or '..' in dest.split('/'):
                return self.reply(400)
            if path not in http.files:
                return self.reply(404)
            if dest in http.files:
                return self.reply(412)
            if dest.rsplit('/', 1)[0] + '/' not in http.collections:
                return self.reply(409)
            http.files[dest], http.etags[dest] = http.files[path], http.etags[path]
            return self.reply(201)
        if parent not in http.collections:
            return self.reply(409)
        if path in http.stale:
            http.stale.remove(path)
            return self.reply(412)
        match, create = self.headers.get('If-Match'), self.headers.get('If-None-Match')
        if (match, create) != ((etag, None) if etag else (None, '*')):
            return self.reply(412)
        http.files[path] = body
        digest = sha256(body).hexdigest()
        http.etags[path] = 'revision-' + digest if http.nutstore else f'"{digest}"'
        self.reply(204 if etag else 201, ETag=http.etags[path])


class DavServer(ThreadingHTTPServer):
    def __init__(self, nutstore):
        super().__init__(('127.0.0.1', 0), Dav)
        self.url = f'http://127.0.0.1:{self.server_port}/dav/'
        self.files, self.etags, self.collections = {}, {}, {'/dav/'}
        self.calls, self.lock = [], Lock()
        self.events = deque(maxlen=40)
        self.nutstore, self.offline = nutstore, False
        self.stale, self.weak = set(), {LIBRARY} if nutstore else set()

    def stale_once(self, path):
        """Reject the next PUT or DELETE to this decoded path without changing the stored bytes."""
        with self.lock:
            self.stale.add(path)

    def weak_once(self, path):
        """Serve a transient weak validator on the next successful GET."""
        with self.lock:
            self.weak.add(path)


@contextmanager
def server(nutstore=False):
    with DavServer(nutstore) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield http
        finally:
            http.shutdown()
            thread.join()


@contextmanager
def device(ssh_port, key, worker, http):
    """Use an independent tmpfs directory and the same loopback DAV port on both ends."""
    check(http.server_address == ('127.0.0.1', http.server_port), 'local DAV required')
    payload = Path(worker).read_bytes()
    check(payload[:6] == b'\x7fELF\x01\x01' and payload[18:20] == b'\x28\x00'
          and b'sync_webdav' in payload, 'expected ARM kindle-worker with WebDAV')
    with guest(ssh_port, Path(key), [(http.server_port, http.server_port)]) as (_, run):
        root = run('umask 077; mktemp -d /dev/shm/kl-android-dav-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-android-dav-[A-Za-z0-9]+', root), 'unexpected guest path')
        try:
            run(f'cd {root}; mkdir -p inbox/books progress; cat > worker; chmod 500 worker', payload)
            yield Kindle(root, run, http.url)
        finally:
            run(f'rm -rf {root}')


class Kindle:
    fmt, name, raw, url = 'txt', NAME, RAW, URL
    chapters, quotes, offsets = CHAPTERS, QUOTES, OFFSETS
    spine = tuple(range(len(CHAPTERS)))

    def __init__(self, root, run, url):
        self.root, self.run = root, run
        self.config = root + '/inbox/webdav.json'
        self.progress = root + '/progress'
        self.write(self.config, dict(url=url, username=USER, password=PASSWORD, allowHttp=True))
        check(self.require('check_webdav', config=self.config)['status'] == 'connected', 'DAV not connected')

    def write(self, path, data):
        self.run(f'cat > {path}', json.dumps(data, ensure_ascii=False).encode())

    def reply(self, op, **fields):
        request = json.dumps(dict(op=op, **fields), ensure_ascii=False).encode()
        # Mirror device/start.sh. The search, detail and catalog requests use
        # separate workers that share only this guest's per-test directories.
        return json.loads(self.run(
            f'KL_SOURCE_SESSION={self.root}/session KL_SOURCE_CACHE={self.root}/cache '
            f'{self.root}/worker {self.root}/state', request))

    def require(self, op, **fields):
        result = self.reply(op, **fields)
        check(result['ok'], (op, result.get('error')))
        return result['result']

    def sync(self, **flags):
        flags.setdefault('shelf_data', True)
        result = self.require('sync_webdav', config=self.config, progress=self.progress, **flags)
        check(result['status'] == 'synced' and not result.get('conflicts'), result)
        for key in ('annotations', 'shelfData', 'readingStats'):
            check(result.get(key, {}).get('status', 'synced') == 'synced', result)
        return result

    def open_sample(self):
        self.book, = [b for b in self.require('shelf') if b['bookUrl'] == self.url]
        check(self.book['name'] == self.name and self.book['source'] == 'local-book', 'unexpected book')
        identity = self.book['id']
        check(re.fullmatch('[0-9a-f]{32}', identity), 'invalid local book ID')
        self.progress_file = f'{self.progress}/{identity}.json'
        self.marks_file = self.progress_file + '.annotations.json'
        if self.book.get('remoteFile'):
            result = self.require('transfer_webdav_book', config=self.config, progress=self.progress,
                                  id=identity, binding=self.book['bindingId'], upload=False)
            check(result['status'] == 'downloaded' and result['synced'], result)
            self.book, = [b for b in self.require('shelf') if b['bookUrl'] == self.url]
        self.inspect(self.require('toc', source='local-book', url=self.url))

    def inspect(self, toc):
        check(len(toc) == len(self.chapters), 'wrong chapter count')
        for index, chapter in enumerate(toc):
            check(chapter['url'] == self.chapter_url(index), 'unexpected chapter index')
            body = self.require('content', source='local-book', url=chapter['url'])['body']
            check(body == self.chapters[index], 'TXT changed during transfer')

    def seed(self):
        self.run(f'cat > {self.root}/inbox/books/{self.name}.{self.fmt}', self.raw)
        result = self.require('import_local_books', inbox=self.root + '/inbox')
        check(result['added'] == 1, result)
        self.open_sample()
        self.set_position(0)
        self.add_mark(0, bookmark=True)
        self.add_mark(0, note=NOTE)
        self.sync()
        published = self.require('publish_webdav_books', config=self.config)
        check(published['uploaded'] == 1, published)
        return self.book

    def receive(self):
        self.sync()
        self.open_sample()
        return self.book

    def position(self):
        return json.loads(self.run(f'cat {self.progress_file}'))

    def chapter_url(self, index):
        return f'{self.url}/{self.spine[index]}'

    def set_position(self, index):
        chapter, offset = self.chapters[self.spine[index]], self.offsets[index]
        context = chapter.encode()[offset:offset + 96].decode(errors='ignore')
        self.write(self.progress_file, dict(version=1, source='local-book', toc=self.url,
                                            chapter=self.chapter_url(index), document=document_id(chapter),
                                            offset=offset, context=context, px=42))

    def assert_position(self, index):
        saved = self.position()
        check(saved['chapter'] == self.chapter_url(index) and saved['offset'] == self.offsets[index]
              and saved['document'] == document_id(self.chapters[self.spine[index]]), saved)

    def _annotations(self):
        raw = self.run(f'if test -f {self.marks_file}; then cat {self.marks_file}; fi')
        return json.loads(raw) if raw else dict(version=1, items=[])

    def marks(self):
        return self._annotations()['items']

    def add_mark(self, index, note='', bookmark=False):
        chapter = self.chapters[self.spine[index]]
        body, start, text = chapter.encode(), self.offsets[index], self.quotes[index]
        end = start + len(text.encode())
        entry = dict(chapter=self.chapter_url(index), document=document_id(chapter),
                     start=start, end=start if bookmark else end, quote=text, note=note,
                     before=body[max(0, start-48):start].decode(errors='ignore'),
                     after=body[end:end+48].decode(errors='ignore'), uniqueQuote=True,
                     syncNonce=secrets.token_hex(16))
        data = self._annotations()
        data['items'].append(entry)
        self.write(self.marks_file, data)
        return entry

    def delete_mark(self, entry):
        # Keep the observed revisions so the real worker can publish a tombstone.
        data = self._annotations()
        data['items'].remove(entry)
        self.write(self.marks_file, data)
