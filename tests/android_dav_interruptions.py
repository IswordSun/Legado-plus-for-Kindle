"""Reproduce transport interruptions on the isolated Android lab and loopback DAV only."""
import argparse
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import time

from urllib.parse import quote, unquote
from android_formats_guest import make_book, NAMES
from android_webdav_guest import ANNOTATIONS, BASE, Dav, RESOURCES, server
from android_webdav_replay import ENTRY, PACKAGE, adb, phone, verify_emulator
from android_companion_replay import reverse

RAW = make_book('epub')
HASH = sha256(RAW).hexdigest()
ORIGINAL = BASE + 'Books/' + NAMES['epub'] + '.epub'
LOCATOR = RESOURCES
MEMBERSHIP = BASE + 'Sync/changes.json'


class Interrupted(Dav):
    """Drop TCP before dispatch or after storing the complete file under the DAV lock."""

    def send_header(self, name, value):
        if (name.lower() == 'connection' and self.server.fault == 'reuse'
                and self.command == 'PUT' and unquote(self.path) == ORIGINAL):
            # Reproduce the old fixture's HTTP/1.0 response without signaling close.
            return
        super().send_header(name, value)

    def finish(self):
        try:
            if (self.server.fault in ('reuse', 'close') and getattr(self, 'command', '') == 'PUT'
                    and unquote(self.path) == ORIGINAL):
                # Leave the complete 201 response untouched but delay the FIN as
                # a proxy can. Only inspect the next request line, never headers.
                time.sleep(.05)
                self.connection.settimeout(.5)
                try:
                    line = self.rfile.readline(512).split()
                except OSError:
                    line = []
                self.server.reused = line[:2] == [b'GET', quote(ORIGINAL).encode()]
                self.server.fault = None
        finally:
            super().finish()

    def dispatch(self, path, body):
        http = self.server
        http.trace.append((self.command, path))
        if http.fault == 'first' and self.command == 'GET' and path == MEMBERSHIP:
            http.fault = None
            self.close_connection = True
            return
        if self.command == 'PUT' and path == LOCATOR and http.fault == 'locator':
            assert self.headers.get('If-None-Match') == '*'
            http.fault = None
            self.close_connection = True
            return
        if self.command == 'PUT' and path == ORIGINAL and http.fault == 'busy':
            http.fault = None
            return self.reply(503)
        super().dispatch(path, body)

    def reply(self, status, body=b'', **headers):
        http = self.server
        if self.command == 'PUT' and status == 201 and (
            (unquote(self.path) == ORIGINAL and http.fault in ('file', 'corrupt')) or
            (self.path == LOCATOR and http.fault == 'locator-ack')
        ):
            assert self.headers.get('If-None-Match') == '*'
            if http.fault == 'corrupt':
                http.files[ORIGINAL] = RAW[:-1] + bytes([RAW[-1] ^ 1])
            # Same observation as the old fixture: 201 recorded before writing to the socket.
            http.calls.append((self.command, self.path, status))
            http.fault = None
            self.close_connection = True
            return
        super().reply(status, body, **headers)


def run(case, baseline):
    assert PACKAGE == 'org.legado.plus.lab'
    assert b'Success' in adb('shell', 'pm', 'clear', PACKAGE)
    adb('shell', 'am', 'start', '-W', '-n', f'{PACKAGE}/{ENTRY}')
    time.sleep(.8)
    with server(nutstore=case != 'first') as dav, reverse(dav.server_port):
        dav.fault, dav.trace = case, []
        dav.RequestHandlerClass = Interrupted
        print('TEST', case, flush=True)
        expect = case == 'close' or (not baseline and case not in ('corrupt', 'busy'))
        phone(dav, 'connect', expect=expect if case == 'first' else True)
        if case == 'first':
            assert dav.fault is None
            assert dav.trace.count(('GET', MEMBERSHIP)) == (1 if baseline else 2), dav.trace
            assert ('GET', ANNOTATIONS, 404) in dav.calls
            print('PASS membership interruption, GET attempts:', dav.trace.count(('GET', MEMBERSHIP)))
            return
        adb('shell', '-T', 'run-as', PACKAGE, 'tee', 'files/sample.epub', data=RAW)
        phone(dav, 'file', id='local://' + HASH, format='epub', expect=expect)
        if case in ('reuse', 'close'):
            until = time.monotonic() + 2
            while dav.fault and time.monotonic() < until:
                time.sleep(.02)
            print('verification GET observed on original HTTP/1.0 socket:', dav.reused)
            assert dav.reused == (case == 'reuse')
        assert dav.fault is None
        assert dav.trace.count(('PUT', ORIGINAL)) == 1, dav.trace
        if expect:
            assert dav.files[ORIGINAL] == RAW
            assert json.loads(dav.files[LOCATOR])['books'][HASH] == NAMES['epub'] + '.epub'
            assert dav.trace.count(('PUT', LOCATOR)) == (2 if case == 'locator' else 1), dav.trace
        else:
            assert LOCATOR not in dav.files
        assert dav.trace.count(('GET', ORIGINAL)) == int(not baseline and case != 'busy')
        print('PASS', case, 'original PUTs: 1, original GETs:', dav.trace.count(('GET', ORIGINAL)),
              'locator PUTs:', dav.trace.count(('PUT', LOCATOR)), 'published:', LOCATOR in dav.files)


def cold_start(seconds):
    """Replay the layout test's server-before-app startup without fault injection."""
    assert PACKAGE == 'org.legado.plus.lab'
    until = time.monotonic() + seconds
    count = requests = recovered = 0
    while time.monotonic() < until:
        with server() as dav, reverse(dav.server_port):
            assert b'Success' in adb('shell', 'pm', 'clear', PACKAGE)
            adb('shell', 'am', 'start', '-W', '-n', f'{PACKAGE}/{ENTRY}')
            time.sleep(.8)
            with redirect_stdout(StringIO()):
                phone(dav, 'connect')
            count += 1
            requests += len(dav.calls)
            pid = adb('shell', 'pidof', PACKAGE).decode().strip()
            assert pid.isdigit()
            logs = adb('logcat', '-d', '--pid=' + pid, '-v', 'raw', '-s', 'LegadoDAV:W')
            details = [s for s in logs.decode().splitlines() if s.startswith('GET membership interrupted (')]
            if details:
                recovered += 1
                print('RECOVERED', count, details, list(dav.events))
            assert dav.calls[0] == ('GET', MEMBERSHIP, 404), dav.calls
    print('PASS cold starts:', count, 'DAV requests:', requests, 'recovered first reads:', recovered)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', action='store_true', help='expect failures with the old client')
    parser.add_argument('--cold-seconds', type=int, default=0, help='repeat fresh connections instead of injecting faults')
    cases = ['reuse', 'close', 'file', 'first', 'locator']
    parser.add_argument('--case', choices=cases + ['locator-ack', 'corrupt', 'busy'])
    args = parser.parse_args()
    if args.baseline and args.case and args.case not in cases:
        parser.error('unsupported baseline case')
    verify_emulator()
    assert PACKAGE == 'org.legado.plus.lab'
    try:
        if args.cold_seconds:
            assert 1 <= args.cold_seconds <= 600 and not args.case and not args.baseline
            cold_start(args.cold_seconds)
        else:
            if not args.baseline:
                cases.extend(['locator-ack', 'corrupt', 'busy'])
            for case in [args.case] if args.case else cases:
                run(case, args.baseline)
    finally:
        # The intentional 503 must not schedule a background retry 30 seconds
        # after the loopback service and adb reverse mapping are gone.
        adb('shell', 'am', 'force-stop', PACKAGE)
