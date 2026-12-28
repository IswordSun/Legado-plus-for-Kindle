"""Offline handshake checks. Both ends use pipes and synthetic data only."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import browser_assist as link


SITE = 'https://login.example.invalid:6443'
URL = SITE + '/connect?step=1'
SINK = [sys.executable, '-c', 'import sys; sys.stdin.buffer.read()']


def device(packet):
    return [sys.executable, '-c', f'import sys; sys.stdout.buffer.write({packet!r})']


def hello(url):
    raw = url.encode()
    return struct.pack('>I', len(raw)) + raw


class Handshake(unittest.TestCase):
    def test_active_build(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            loader = path / 'ld-linux-armhf.so.3'
            command = link.READER.replace('/var/run/kindle-legado-runtime', '"$1"').replace(
                '/lib/ld-linux-armhf.so.3', '"$1/ld-linux-armhf.so.3"')
            for abi in ['kindlepw2', 'kindlehf']:
                if abi == 'kindlehf':
                    loader.touch()
                reader = path / 'bin' / abi / 'kindle-legado'
                reader.parent.mkdir(parents=True)
                reader.write_text('#!/bin/sh\nprintf "%s %s" "$0" "$*"\n')
                reader.chmod(0o700)
                out = subprocess.check_output(['sh', '-c', command, 'sh', root], text=True)
                self.assertEqual(out, f'{reader} --browser-assist')

    def test_round_trip(self):
        # Backpressure: a complete monochrome frame exceeds the pipe size.
        # Read the final reply after the renderer has already exited.
        device_program = f'''
import sys
r, w = sys.stdin.buffer, sys.stdout.buffer
for byte in {hello(URL)!r}:
    w.write(bytes([byte]))
    w.flush()
assert r.read(432012) == b"F" * 432012
w.write(b"confirm")
w.flush()
assert r.read(8) == b"complete"
'''
        browser_program = f'''
import sys
r, w = sys.stdin.buffer, sys.stdout.buffer
assert r.read({len(hello(URL))}) == {hello(URL)!r}
w.write(b"F" * 432012)
w.flush()
assert r.read(7) == b"confirm"
w.write(b"complete")
'''
        link.assist([sys.executable, '-c', device_program],
                    [sys.executable, '-c', browser_program], SITE, wait=4)

    def test_wait_deadline(self):
        with self.assertRaises(TimeoutError):
            link.assist(SINK, SINK, SITE, wait=0.1)

    def test_authority(self):
        self.assertEqual(link.authority(URL), link.authority(SITE, origin=True))
        self.assertEqual(link.authority('https://x.example.invalid:443/'),
                         link.authority('https://X.example.invalid'))
        for origin in [SITE + '?', SITE + '/secret', SITE + '#user', 'file:///tmp/nope',
                       'http://login.example.invalid', 'https://localhost', 'https://site.local',
                       'https://127.0.0.1', 'https://test@site.invalid',
                       'https://site.invalid:0', 'https://site.invalid:65536']:
            with self.subTest(origin=origin), self.assertRaises(link.Refused):
                link.authority(origin, origin=True)

    def test_disconnect_and_wrong_site(self):
        for packet in [b'', b'\0', b'\0\0\0\0', struct.pack('>I', 1025), hello(URL)[:-1],
                       hello(SITE + '/测试'),
                       hello('https://login.example.invalid:6444/'),
                       hello('https://other.example.invalid/'),
                       hello('https://login.example.invalid.evil.invalid:6443/'),
                       hello(SITE + '@evil.invalid'), hello(SITE + '/a\nb')]:
            with self.subTest(size=len(packet)), self.assertRaises(link.Refused):
                link.assist(device(packet), SINK, SITE, wait=4)

    def test_no_shell_or_tty(self):
        for alias in ('-t', '@host', 'lab;id', 'a b', 'a\n'):
            with self.assertRaises(link.Refused):
                link.ssh(alias)
        args = link.ssh('lab')
        self.assertIn('-T', args)
        self.assertIn('-oStrictHostKeyChecking=yes', args)
        local = link.ssh('browser-vm', renderer=True)
        self.assertIn('-oHostName=127.0.0.1', local)
        self.assertIn('-oProxyCommand=none', local)


if __name__ == '__main__':
    unittest.main()
