#!/usr/bin/env python3
"""Offline compatibility probe, never an account or sign-in test.

    python3 -B tests/browser_bundle_replay.py
    python3 -B tests/browser_bundle_replay.py --inline
    python3 -B tests/browser_bundle_replay.py --registration --expect pass
    python3 -B tests/browser_bundle_replay.py 5526 --expect pass
    python3 -B tests/browser_bundle_replay.py --port 4890 --sequence polyfill 5526 main

The optional assets are local only. No download, HTTP server, worker, browser
profile or credential input. Only the project's isolated Wasm helper sees JS.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import re
from pathlib import Path
import struct
import subprocess
import time

from browser_multidomain import guest
from browser_simulator import RUNTIME, stage_form_helper
from form_js_replay import DEFAULT, frame, packet


ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.build/login-ui/public-ui-cache'
ARM = ROOT / '.build/classic-js/target/armv7-unknown-linux-musleabi/release/kindle-form-js'
KEY = ROOT.parent / 'eink-emulator/build/ssh/id_ed25519'
ASSETS = {
    'polyfill': ('polyfill.min.js', 'f4a5036dac07bfda2f41894d715f67e62e28f7d9a914969cd1f485c49b9eb184'),
    '5526': ('5526.480c26ff.js', '786a27357cc7dfeac8e138d11c7d336cda5887d73c1b3003b1ee84a6909d1227'),
    'main': ('main.b6720313.js', 'eee0b2038f405304cf0da53e0d336ca439ecc86e3e89839ace0734d2cefe6aa3'),
}
PATH = '/main/writer/login'
HOST = 'login.example.invalid'
ORIGIN = 'https://' + HOST
VIEWPORT = 'width=device-width,initial-scale=1,maximum-scale=1,user-scalable=0,minimal-ui'
SENTINEL = '<form method="post" action="/offline"><input name="check"><button>OK</button></form>'
PROBE = """(() => {
    const node = document.createElement('div');
    node.innerHTML = %s;
    document.body.appendChild(node);
})();""" % json.dumps(SENTINEL)


def load(key):
    name, digest = ASSETS[key]
    path = CACHE / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 768 * 1024:
        raise ValueError(f'{name}: missing or invalid local file')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f'{name}: unexpected fixture digest')
    return raw.decode('utf-8')


def public_shell():
    # Do not execute an arbitrary page. Require the exact public shell whose
    # seven inline scripts were inspected, excluding its inert JSON data.
    page = CACHE.parent / 'site/current-public.html'
    if page.is_symlink() or not page.is_file() or page.stat().st_size > 64 * 1024:
        raise ValueError('public shell missing or invalid')
    raw = page.read_bytes()
    if hashlib.sha256(raw).hexdigest() != '15dfa96d07381507f3f51f9df2e1a7f48cc38ed40bac4a23e90cec46d7b4c7a5':
        raise ValueError('unexpected public shell digest')
    return re.findall(r'<script([^>]*)>(.*?)</script>', raw.decode(), re.S)


def inline_samples():
    scripts = [body for attrs, body in public_shell()
               if 'src=' not in attrs and 'application/json' not in attrs]
    if len(scripts) != 7:
        raise ValueError('unexpected public shell script count')
    return [(f'inline-{n}', payload([None], {None: code})) for n, code in enumerate(scripts, 1)]


def registration_sample():
    # Test only registration. Do not run the recorded module factory, resolve
    # any of its dependencies or substitute our own entry point for the site.
    config, = [body for attrs, body in public_shell()
               if 'application/json' in attrs and 'id="garfishModuleInfo"' in attrs]
    probe = """
        (() => {
            const tag = document.querySelector('script[id="garfishModuleInfo"]');
            if (!tag || tag.nodeName !== "SCRIPT" || tag.innerHTML !== tag.textContent ||
                !Object.keys(JSON.parse(tag.textContent)).length) throw Error();
            const listed = [...document.querySelectorAll('script')].filter(s => s.id === tag.id);
            if (listed.length !== 1 || listed[0] !== tag || tag.hasAttribute('data-merged')) throw Error();
            listed[0].setAttribute('data-merged', 'true');
            if (tag.getAttribute('data-merged') !== 'true') throw Error();
            const queue = window[Object.keys(window).find(key => key.startsWith('chunk_'))];
            if (queue.length !== 1 || queue[0][0][0] !== "5526" ||
                typeof queue[0][1][39957] !== 'function') throw Error();
        })();
    """
    return payload(['5526'], {'5526': load('5526')}, check=probe, data=[['garfishModuleInfo', config]])


def payload(keys, sources, *, check='', data=()):
    # Mirror only the public tag attributes, viewport and empty mount.
    # A deferred probe follows any deferred bundle so it really runs last.
    descriptors = []
    for key in keys:
        if key is None:
            descriptors.append(['', False, False, ''])
            continue
        poly = key == 'polyfill'
        prefix = ('https://polyfill.example.invalid/0.0.19/' if poly else
                  'https://app.example.invalid/obj/novel-serial-cdn/toutiao/muye/main/static/js/')
        descriptors.append([prefix + ASSETS[key][0], not poly, poly, ''])
    defer = [i for i, tag in enumerate(descriptors) if tag[1]]
    if defer and 'polyfill' in keys[defer[0]:]:
        raise ValueError('deferred scripts must follow the non-deferred polyfill')
    descriptors.append(['https://probe.example.invalid/end.js' if defer else '', bool(defer), False, ''])
    location = dict(origin=ORIGIN, hostname=HOST, host=HOST, protocol='https:', port='',
                    pathname=PATH, href=ORIGIN + PATH, search='', hash='')
    return b'KLW2' + frame(b'[[],[]]') + packet(
        *(sources[key] for key in keys), check + PROBE, descriptors=descriptors, defer=defer[:1], data=data,
        location=location, viewport=VIEWPORT, mounts=['app'], cookies=[PATH, []],
        runtime=[1704067200000, [1] * 64])


@contextmanager
def runner(port, key):
    if port is None:
        def host(data):
            proc = subprocess.run([DEFAULT], input=data, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=8)
            return proc.returncode, proc.stdout
        yield host
        return
    # guest() refuses real devices, non-private overlays or unrestricted
    # networking. No forwarded ports. Never reuse or delete an existing helper.
    with guest(port, key, [], require_helper=True) as (_, run):
        stage_form_helper(run, ARM.read_bytes())
        try:
            def device(data):
                try:
                    # Keep the shell alive to distinguish guest signals (128+N)
                    # from SSH transport errors (255). The helper's own CPU
                    # limit remains active even if the SSH deadline expires.
                    command = f'ulimit -c 0; rc=0; {RUNTIME}/form-js 2>/dev/null || rc=$?; exit "$rc"'
                    return 0, run(command, data, timeout=14)
                except subprocess.CalledProcessError as error:
                    if error.returncode == 255:
                        raise
                    return error.returncode, error.stdout
            yield device
        finally:
            run(f'rm -f {RUNTIME}/form-js; rmdir {RUNTIME}')


def outcome(status, raw):
    # Don't log page output, request paths, cookies or storage contents.
    frames = []
    while raw:
        if len(raw) < 4:
            return 'invalid-frame'
        size, = struct.unpack_from('>I', raw)
        if not 1 <= size <= min(32768, len(raw) - 4):
            return 'invalid-frame'
        data, raw = raw[4:4 + size], raw[4 + size:]
        if data.startswith(b'KLCW'):
            continue  # Discard, never save or send cookie writes.
        if data.startswith((b'KLS1', b'KLF1', b'KLJ1', b'KLI1')):
            return 'resource-request-blocked'
        if data.startswith(b'KLN1'):
            return 'navigation-blocked'
        frames.append(data)
    if status not in (0, 1):
        return f'helper-exit-{status}'
    if status:
        return 'helper-rejected'
    if len(frames) != 2 or frames[0] != SENTINEL.encode():
        return 'sentinel-missing'
    try:
        state = json.loads(frames[1])
    except (ValueError, RecursionError):
        return 'invalid-state'
    if not (isinstance(state, list) and len(state) == 2 and state[1] == []
            and isinstance(state[0], list) and len(state[0]) <= 64
            and all(isinstance(pair, list) and len(pair) == 2
                    and all(isinstance(s, str) for s in pair) for pair in state[0])):
        return 'invalid-state'
    return 'sentinel-ok'


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('assets', nargs='*', help='polyfill, 5526, main or their exact local filenames')
    cli.add_argument('--port', type=int, choices=(4872, 4890, 4892), help='already running local QEMU guest')
    cli.add_argument('--key', type=Path, default=KEY, help='isolated guest SSH key')
    cli.add_argument('--registration', action='store_true', help='verify the public module record and inert JSON')
    cli.add_argument('--inline', action='store_true', help='probe each inline script alone from the local shell')
    cli.add_argument('--cold-body', action='store_true',
                     help='compile each script in a dead branch for an isolated cost probe')
    cli.add_argument('--sequence', action='store_true', help='run the selected scripts together in order')
    cli.add_argument('--expect', choices=('pass', 'fail'), help='assert each result, default only reports')
    args = cli.parse_args()
    aliases = {filename: key for key, (filename, _) in ASSETS.items()}
    keys = [aliases.get(k, k) for k in args.assets] or list(ASSETS)
    if not set(keys) <= ASSETS.keys() or len(set(keys)) != len(keys):
        cli.error('choose each of polyfill, 5526 and main at most once')
    try:
        if args.inline or args.registration:
            if args.assets or args.sequence or args.cold_body or (args.inline and args.registration):
                cli.error('use --inline or --registration alone without a sequence or asset names')
            samples = inline_samples() if args.inline else [('registration', registration_sample())]
        else:
            sources = {k: load(k) for k in keys}
            if args.cold_body:
                # This measures a conditional parse only. Never count it as a
                # successful execution of the original page or script.
                sources = {k: 'if(false){\n' + s + '\n}' for k, s in sources.items()}
                print('COLD BODY ONLY: no bundle code executed.')
            groups = [keys] if args.sequence else [[k] for k in keys]
            samples = [('+'.join(ASSETS[k][0] for k in group), payload(group, sources)) for group in groups]
    except (OSError, ValueError) as err:
        cli.error(str(err))
    mismatch = False
    with runner(args.port, args.key) as execute:
        # A missing/incompatible helper must never count as a rejected JS test.
        if outcome(*execute(payload([], {}))) != 'sentinel-ok':
            cli.error('isolated KLW2 control failed')
        print('KLW2 offline control passed. Sentinel only, no login attempted.', flush=True)
        for label, data in samples:
            start = time.monotonic()
            try:
                result = outcome(*execute(data))
            except subprocess.TimeoutExpired:
                result = 'timeout'
            print(f'{label} {result} elapsed_ms={round((time.monotonic() - start) * 1000)}', flush=True)
            if args.expect:
                valid = ('sentinel-ok',) if args.expect == 'pass' else (
                    'helper-rejected', 'resource-request-blocked', 'navigation-blocked', 'sentinel-missing')
                mismatch |= result not in valid
    return int(mismatch)


if __name__ == '__main__':
    raise SystemExit(main())
