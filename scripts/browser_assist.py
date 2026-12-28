#!/usr/bin/env python3
"""Attach one fresh, sandboxed WPE login over two authenticated SSH channels.

Use SSH aliases with pinned host keys. The renderer runs in a separate
WPE environment on this computer. There is no listening TCP port, browser
profile access, credential store or automatic reconnection here.
"""
import argparse
import contextlib
import os
import re
import resource
import selectors
import struct
import subprocess
import sys
import time
from urllib.parse import urlsplit

LAUNCH = '/var/run/kindle-legado-browser/launch'
# Use the executable already staged by device/start.sh. USB storage may
# be mounted noexec, and the active version can differ from the files there.
READER = ('target=kindlepw2; if [ -e /lib/ld-linux-armhf.so.3 ]; then target=kindlehf; fi; '
          'exec /var/run/kindle-legado-runtime/bin/$target/kindle-legado --browser-assist')


class Refused(Exception):
    """Never include the URL, browser content or input in diagnostics."""


def authority(value, *, origin=False):
    if not value.startswith('https://') or not value.isascii() or len(value) > 1024 or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 or c == '\\' for c in value):
        raise Refused
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise Refused from None
    if not host or host.endswith(('.local', '.localhost')) or len(parsed.netloc) > 48 or not re.fullmatch(
            r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*', host):
        raise Refused
    if port == 0 or parsed.netloc.lower() != host + (f':{port}' if port else ''):
        raise Refused
    if origin and value[8:] not in (parsed.netloc, parsed.netloc + '/'):
        raise Refused
    return host, port or 443


def ssh(alias, *, renderer=False):
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]*', alias):
        raise Refused
    # Limit the browser guest to a local forwarded port, even if an alias
    # accidentally refers to another host or an SSH jump server.
    local = ['-oHostName=127.0.0.1', '-oProxyCommand=none'] if renderer else []
    return ['ssh', '-T', *local, '-oBatchMode=yes', '-oStrictHostKeyChecking=yes',
            '-oClearAllForwardings=yes', '-oForwardAgent=no', '-oForwardX11=no',
            '-oConnectTimeout=12', '-oServerAliveInterval=15', '-oServerAliveCountMax=2',
            '-oControlPath=none', 'root@' + alias]


@contextlib.contextmanager
def channel(command, output=subprocess.PIPE):
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output,
                            stderr=subprocess.DEVNULL, bufsize=0)
    try:
        yield proc
    finally:
        proc.stdin.close()
        if proc.stdout is not None:
            proc.stdout.close()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def read(stream, size, deadline):
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        if time.monotonic() >= deadline or not selector.select(deadline - time.monotonic()):
            raise TimeoutError
        return os.read(stream.fileno(), size)


def exact(stream, size, deadline):
    data = bytearray()
    while len(data) < size:
        chunk = read(stream, size - len(data), deadline)
        if not chunk:
            raise Refused
        data.extend(chunk)
    return data


def write(stream, data, deadline):
    view = memoryview(data)
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_WRITE)
        while view:
            if time.monotonic() >= deadline or not selector.select(deadline - time.monotonic()):
                raise TimeoutError
            count = os.write(stream.fileno(), view[:4096])
            if not count:
                raise BrokenPipeError
            view = view[count:]


def assist(device_command, renderer_command, origin, *, wait=195):
    """Handle a single device confirmation. No browser starts before approval."""
    allowed = authority(origin, origin=True)
    with channel(device_command) as device:
        header = exact(device.stdout, 4, time.monotonic() + wait)
        size, = struct.unpack('>I', header)
        if not 1 <= size <= 1024:
            raise Refused
        url = exact(device.stdout, size, time.monotonic() + 5)
        if not url.isascii() or authority(url.decode('ascii')) != allowed:
            raise Refused
        # Connect the renderer's output directly to the SSH pipe. The computer
        # tool never decodes browser snapshots or the final session packet.
        with channel(renderer_command, device.stdin) as browser:
            device.stdin.close()
            end = time.monotonic() + 310
            os.set_blocking(browser.stdin.fileno(), False)
            write(browser.stdin, header + url, time.monotonic() + 8)
            del url
            while chunk := read(device.stdout, 4096, end):
                write(browser.stdin, chunk, min(end, time.monotonic() + 8))
                del chunk
            browser.stdin.close()
            status = device.wait(timeout=5)
            if status:
                raise Refused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kindle', required=True, help='SSH alias of the Kindle')
    parser.add_argument('--renderer', required=True, help='SSH alias of the local isolated WPE VM')
    parser.add_argument('--origin', required=True, help='exact HTTPS origin shown by the Kindle, without a path')
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        if args.kindle == args.renderer:
            raise Refused
        client = ssh(args.kindle) + [READER]
        renderer = ssh(args.renderer, renderer=True) + ['exec ' + LAUNCH]
        print('等待 Kindle 选择「电脑辅助」。本次仅允许所指定的网站，按 Ctrl+C 取消。', flush=True)
        assist(client, renderer, args.origin)
    except (OSError, UnicodeError, subprocess.SubprocessError, Refused):
        print('连接未完成，请检查 SSH、浏览器环境和允许的网站。', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print('连接已关闭，登录结果请在 Kindle 上查看。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
