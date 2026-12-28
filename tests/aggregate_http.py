"""Loopback origin for phone_input_replay. Run the sample's own HTTP code."""
import base64
import json
import re
from urllib.parse import parse_qs, urlsplit

from login_headers_replay import Pages
from shushan_independent_replay import check, run
from source_replay import request


def network_sample(path, origin):
    check(re.fullmatch(r'http://127\.0\.0\.1:\d+', origin), 'requires guest loopback')
    spec = json.loads(path.read_text(encoding='utf-8-sig'))
    if isinstance(spec, list):
        spec, = spec
    # Retain the original login, request construction, dynamic source headers
    # and response parsing. The guest itself has no outbound networking.
    def local(value):
        if isinstance(value, dict):
            return {k: local(v) for k, v in value.items()}
        if isinstance(value, list):
            return list(map(local, value))
        if isinstance(value, str):
            return re.sub(r'https?://[A-Za-z0-9.-]+(?::[0-9]+)?', origin, value)
        return value

    return local(spec)


SPECIAL_TITLE = '海岛&灯塔+信#2'


class AggregateSite(Pages):
    token = base64.b64encode(b'fictional-aggregate-session').decode()

    def reply(self, status, event, data=None):
        # Keep account details, headers and generated IDs out of logs.
        self.server.calls.append((event, status))
        body = json.dumps(dict(code=0 if status == 200 else 1, data=data), ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.headers.get_content_type() != 'application/json':
            return self.reply(415, 'expected JSON')
        try:
            args = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
        except ValueError:
            return self.reply(400, 'malformed body')
        if self.path == '/api/login':
            if args != {'email': 'demo@example.invalid', 'password': 'only-local'}:
                return self.reply(401, 'rejected')
            return self.reply(200, 'login', dict(token=self.token, user=dict(nickname='tester')))
        self.book_request(args)

    def do_GET(self):
        self.book_request(None)

    def book_request(self, args):
        url = urlsplit(self.path)
        if self.headers.get('Cookie') or self.headers.get('Authorization'):
            return self.reply(400, 'unexpected session')
        device = self.headers.get('x-novel-deviceid')
        if not device or not self.headers.get('x-novel-public') or not self.headers.get('x-novel-timestamap'):
            return self.reply(400, 'missing script headers')
        if not hasattr(self.server, 'device'):
            self.server.device = device
        if device != self.server.device:
            return self.reply(401, 'device changed')
        if not self.headers.get('x-novel-token') and url.path == '/api/search':
            return self.reply(401, 'anonymous')
        if self.headers.get_all('x-novel-token') != [self.token]:
            return self.reply(401, 'wrong account')
        if not getattr(self.server, 'phone_stopped', False):
            return self.reply(409, 'phone still running')
        book = dict(source='番茄小说', title='海岛来信', author='测试作者', book_id='island',
                    latest_chapter_title='第2章 灯塔',
                    tab='novel', sing='synthetic', desc='灯塔上的来信', tags='故事')
        if url.path == '/api/search' and args is None:
            params = parse_qs(url.query)
            if params == dict(keyword=[SPECIAL_TITLE], page=['2'], tab=['novel']):
                return self.reply(200, 'page2', dict(list=[book]))
            if params != dict(keyword=['海岛'], page=['1'], tab=['novel']):
                return self.reply(400, 'search fields')
            books = [book]
            if self.server.mixed_sites:
                # Same title and author, separate bindings. Only the second
                # book is accepted by detail, catalog and content below.
                books.insert(0, dict(book, source='灯塔书库', book_id='coast', sing='other',
                                     latest_chapter_title='第1章 港湾'))
            return self.reply(200, 'search', dict(list=books))
        if not args or args.get('source') != book['source'] or args.get('book_id') != book['book_id']:
            return self.reply(400, 'book fields')
        if self.path == '/api/detail' and args.get('sing') == book['sing']:
            return self.reply(200, 'detail', book)
        if self.path == '/api/catalog' and args.get('title') == book['title']:
            return self.reply(200, 'catalog', [
                dict(title=f'第{n}章', source=book['source'], book_id=book['book_id'],
                     item_id=f'letter{n}', chapter_index=n, sing=f'chapter{n}') for n in (1, 2)])
        n = args.get('chapter_index')
        if (self.path == '/api/content' and n in (1, 2) and args.get('item_id') == f'letter{n}'
                and args.get('sing') == f'chapter{n}'):
            return self.reply(200, f'chapter{n}', dict(content=f'海岛来信第{n}章。海风吹过灯塔。'))
        self.reply(400, 'unknown operation')


def signed_out(worker, source, server):
    start = len(server.calls)
    result = request(worker, 'search', source=source, key='海岛', page=1)
    check(result.get('errorCode') == 'SOURCE_LOGIN_REQUIRED' and server.calls[start:] == [('anonymous', 401)],
          f'expected unauthenticated search, got {result.get("errorCode")} {server.calls[start:]}')


def verify_requests(server, retry):
    expected = [('anonymous', 401)] * (2 if retry else 1)
    expected.extend((event, 200) for event in ('login', 'search', 'detail', 'catalog', 'chapter1', 'chapter2'))
    check(server.calls == expected, f'unexpected aggregate requests: {server.calls}')
    print('Aggregate HTTP: same device on anonymous search, authenticated search, detail, TOC and both chapters')


def verify_title(worker, source, server):
    start = len(server.calls)
    books = run(worker, 'search', source=source, key=SPECIAL_TITLE, page=2)
    check(len(books) == 1 and server.calls[start:] == [('page2', 200)], 'changed query or lost pagination')
    print('Aggregate HTTP: literal ampersand, plus and hash with page 2 passed')
