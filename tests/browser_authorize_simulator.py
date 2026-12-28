"""Local synthetic login through disposable, network-restricted Kindle guests.

The real login page is never opened. The fake server is reverse-forwarded to
guest loopback. The portal binds guest loopback only in the UI test binary.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import shlex
import subprocess
import time
from urllib.parse import urlsplit

from browser_multidomain import ROOT, guest, check
from browser_extension_fixture import extension_fixture
from site_cookie_replay import LOGIN, site_sample
from source_phone_replay import SCAN, WEB, CODE, PhoneSite, code_spec, phone_sample, replay, request

SCREENS = [(600, 800, 167), (758, 1024, 212), (1072, 1448, 300), (1080, 1440, 300),
           (1236, 1648, 300), (1264, 1680, 300), (1272, 1696, 300), (1404, 1872, 300),
           (1860, 2480, 300), (1986, 2648, 300)]


@contextmanager
def forward(client, port):
    rule = ['-L', f'127.0.0.1:{port}:127.0.0.1:{port}', client[-1]]
    def control(op):
        subprocess.run([*client[:-1], '-O', op, *rule], timeout=10, check=True)
    control('forward')
    try:
        yield
    finally:
        control('cancel')


class ApprovalSite(PhoneSite):
    def do_GET(self):
        if self.path == '/otp' and not getattr(self.server, 'approved', False):
            self.server.calls.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{}')
            return
        if self.path == '/otp':
            # A website approval belongs to this guest fixture and is single use.
            self.server.approved = False
        super().do_GET()


def polling_spec(origin, target=CODE):
    row = code_spec(origin)
    row.update(bookSourceName='网站确认', bookSourceUrl=origin + '/poll',
               loginUrl="""@js:
        function connect() {
            java.startBrowserAwait('""" + target + """','网页授权');
            java.ajax(baseUrl.replace('/poll','/otp'));
            return JSON.parse(java.ajax(baseUrl.replace('/poll','/text'))).body === 'welcome';
        }
    """)
    return row


def portal(client, run, path, job, mode, target, server, browser):
    deadline = time.monotonic() + 60
    while not job.done() and time.monotonic() < deadline:
        data = run(f'cd {path}; if test -s portal.txt; then cat portal.txt; rm portal.txt; fi')
        if data:
            break
        time.sleep(.18)
    else:
        job.result(timeout=1)
        raise AssertionError('missing '+mode+' challenge')
    name, address, code = data.decode('ascii').split()
    check(mode == name and re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}', address)
          and re.fullmatch('[0-9]{8}', code), 'invalid guest page')
    port = urlsplit(address).port
    def http(route, pin):
        connection = HTTPConnection('127.0.0.1', port, timeout=6)
        try:
            headers = {'Origin':address, 'X-Kindle-Code':pin}
            connection.request('POST', route, headers=headers)
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()
    with forward(client, port):
        check(http('/challenge', 'invalid')[0] == 403, 'wrong PIN allowed')
        if browser and mode == 'web':
            browser.visit(address, code)
            return
        if browser and mode == 'approved':
            browser.approve(address, code)
            return
        status, body = http('/challenge', code)
        payload = json.loads(body)
        kind = 'web' if mode in ('pending', 'approved') else mode
        check(status == 200 and payload['mode'] == kind and payload['url'] == target, 'wrong challenge')
        if mode == 'approved':
            server.approved = True
        if mode == 'scan':
            check(len(base64.b64decode(payload['qr'], validate=True)) == payload['size'] ** 2, 'missing QR')
        check(http('/confirm', code)[0] == 204, 'completion failed')
    print(mode, 'browser notified guest', flush=True)


def exercise(args, *, companion=None):
    with replay(ApprovalSite) as (server, origin), \
            guest(args.port, args.key, [(server.server_port, server.server_port)]) as (client, run), \
            (companion(server, args.evidence) if companion else
             extension_fixture(server, args.evidence, plain=args.plain)
             if args.extension or args.plain else nullcontext()) as browser:
        print(run('uname -r; cat /etc/prettyversion.txt').decode().strip(), flush=True)
        path = run('umask 077; mktemp -d /dev/shm/kl-portal-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-portal-[A-Za-z0-9]+', path), 'unexpected guest directory')
        try:
            for name, file in [('ui', args.ui), ('worker', args.worker), ('font', args.font)]:
                run(f'cd {path}; cat >{name}; chmod 700 {name}', file.read_bytes())
            if args.layouts:
                for width, height, ppi in SCREENS:
                    for w, h in [(width, height), (height, width)]:
                        out = run(f'cd {path}; ulimit -c 0; KL_TEST_ASSIST_LAYOUT=1 '
                                  f'./ui font unused unused {w} {h} {ppi} unused unused')
                        check(f'layout {w}x{h} passed'.encode() in out, 'layout check missing')
                print(2 * len(SCREENS), 'portrait and landscape layouts passed', flush=True)
            env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
                   f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
            cmd = client + [f'{env} {path}/worker {path}/state']
            visit = args.plain or companion is not None
            approve = args.extension or companion is not None
            url = browser.url if approve else CODE
            sample = (site_sample(args.sample, origin, browser.origin) if visit
                      else phone_sample(args.sample, origin))
            rows = [sample, code_spec(origin), polling_spec(origin, url)]
            names = request(cmd, 'import', sources=rows)['result']['files']
            check(len(names) == 3, 'missing test sources')
            size = ' '.join(map(str, args.screen))
            command = (f'cd {path}; ulimit -c 0; unset KL_UPLOAD_FIREWALL; {env} KL_TEST_PORTAL=1 '
                       f'{path}/ui {path}/font {path}/worker {path}/state {size} '
                       f'{shlex.quote(names[0])} {shlex.quote(names[2])} unused {shlex.quote(names[1])}')
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(run, command, timeout=210)
                login = browser.origin + LOGIN if visit else WEB
                for mode, target in [('scan', SCAN), ('web', login), ('code', CODE),
                                     ('pending', url), ('approved', url)]:
                    use_browser = (mode == 'web' and visit) or (mode == 'approved' and approve)
                    portal(client, run, path, job, mode, target, server, browser if use_browser else None)
                    if args.plain and mode == 'web':
                        print('starting separate code and device-grant controls', flush=True)
                output = job.result().decode()
                check('browser handoff passed' in output, 'missing UI assertions')
                print(output, flush=True)
                if args.plain:
                    print('plain Firefox: Kindle rejected missing session and kept the previous account', flush=True)
            check(server.calls == ['/check', '/exchange', '/otp', '/text', '/otp', '/text'],
                  'unexpected site callbacks')
            check(request(cmd, 'source_login', source=names[2], action='status')['result']['status'] == 'signedIn',
                  'confirmed authorization missing on restart')
            check(not server.approved and
                  request(cmd, 'content', source=names[2], url=origin+'/text', refresh=True)['result']['body'] == 'welcome',
                  'could not read with independent device session after restart')
            print('independent control: device session survived worker restart and fresh content request', flush=True)
        finally:
            if args.evidence:
                args.evidence.mkdir(exist_ok=True, parents=True)
                frames = (['verified', 'web-unverified'] if companion else
                          ['scan-qr', 'browser-portal', 'verified', 'web-qr', 'web-unverified', 'web-code'])
                for frame in frames:
                    pgm = run(f'cd {path}; if test -s {frame}.pgm; then cat {frame}.pgm; fi')
                    if pgm:
                        (args.evidence / (frame + '.pgm')).write_bytes(pgm)
            run(f'rm -rf {path}')


def arguments(description=__doc__, *, companion=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('port', type=int)
    parser.add_argument('sample', type=Path)
    parser.add_argument('--key', type=Path, default=ROOT / '../eink-emulator/build/ssh/id_ed25519')
    parser.add_argument('--screen', nargs=3, type=int, default=(1072, 1448, 300))
    parser.add_argument('--ui', type=Path, default=ROOT / '.build/native/kindlepw2/login-ui')
    parser.add_argument('--worker', type=Path, default=ROOT / '.build/site-cookie/.build/device/kindle-legado/bin/kindlepw2/kindle-worker')
    parser.add_argument('--font', type=Path, default=ROOT / '.build/device/fonts/AlibabaPuHuiTi-3-55-Regular.ttf')
    parser.add_argument('--layouts', action='store_true')
    if companion:
        parser.set_defaults(extension=False, plain=False)
    else:
        browser = parser.add_mutually_exclusive_group()
        browser.add_argument('--extension', action='store_true', help='use the local Firefox consent fixture')
        browser.add_argument('--plain', action='store_true', help='test first-party login in Firefox without an extension')
    parser.add_argument('--evidence', type=Path)
    return parser.parse_args()


if __name__ == '__main__':
    exercise(arguments())
