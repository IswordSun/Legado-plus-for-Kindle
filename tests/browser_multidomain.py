"""Isolated, synthetic multi-origin replay. Only disposable local QEMU guests.

By default the old guest runs the restricted JS form helper. With --renderer
a second guest runs WPE. No listener on the LAN, accounts or public sites.
"""
import argparse
from contextlib import contextmanager, ExitStack
from itertools import repeat
from pathlib import Path
import re
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
import subprocess
import tempfile
import time

from browser_simulator import (check, local_guest, run_guest_command, stage_form_helper,
                               FIXTURE_HOSTS, BROWSER_IDLE, RUNTIME)
from browser_fixture_sites import (multi_site, SHELL_SCRIPTS, DEFERRED_SCRIPTS, INTERACTIVE_CASES,
                                   BOOTSTRAP_FAILURES, BOOTSTRAP_SUCCESSES,
                                   NAV_CASES, NAV_FAILURE, NAV_SUCCESS, WINDOW_STEPS,
                                   STORAGE_LAZY, STORAGE_PANELS, STORAGE_SUCCESSES, STORAGE_UNCAUGHT,
                                   LAZY_CASES, LAZY_FAILURES, LAZY_SCRIPT, LAZY_SUCCESSES,
                                   PANEL, PANEL_IMAGE, OVERLAY_ASSETS, BOOKMARK_CASES, CANVAS_ASSETS,
                                   CANVAS_IMAGE_ASSETS, IMAGE_BOOKMARK_CASES, LIVE_BOOKMARK_CASES,
                                   SECOND_PANEL_CASES, SWITCH_BOOKMARK, SWITCH_ASSETS, CONFIG_ASSETS, CONFIG_FAILURES)
from site_cookie_replay import generic_site, site_sample, LOGIN
from source_phone_replay import PhoneSite, replay, request

ROOT = Path(__file__).resolve().parents[1]
HOST = 'root@127.0.0.1'
# A mismatched script path blocks the entire manifest before fetch. Response
# policies must stop loading immediately after the offending script.
OVERLAY_FAILURES = {**dict.fromkeys(STORAGE_PANELS, 2), 'classic-overlay-parent': 2, 'classic-overlay-origin': 2,
                    'classic-overlay-write': 2, 'classic-overlay-cookie': 1,
                    'classic-overlay-digest': 2, 'classic-overlay-size': 4}
CANVAS_FAILURES = ('classic-canvas-origin', 'classic-canvas-message',
                   'classic-canvas-size', 'classic-canvas-budget')
# How far the isolated artwork session may proceed. In particular a broken
# first image must stop the loader before the second image is requested.
CANVAS_IMAGE_FAILURES = {
    'classic-canvas-images-domain': 1,
    'classic-canvas-images-wildcard': 1,
    'classic-canvas-images-credentials': 4,
    'classic-canvas-images-origin': 2,
    'classic-canvas-images-corrupt': 3,
    'classic-canvas-images-bounds': 4,
}
CLASSIC_FAILURES = {**BOOTSTRAP_FAILURES, STORAGE_UNCAUGHT: 7, **dict.fromkeys(NAV_FAILURE, 0),
                    'classic-path': 0, 'classic-corp': 1, 'classic-cors': 5,
                    'classic-image-origin': 0, 'classic-image-mime': 0,
                    'classic-cookie-protected': 7, 'classic-submit-origin': 7,
                    'classic-panel-cors': 0, 'classic-panel-xfo': 0, 'classic-panel-active': 0,
                    'classic-interrupted': 1, **dict.fromkeys(CONFIG_FAILURES, 0),
                    **dict.fromkeys(OVERLAY_FAILURES, 0),
                    **dict.fromkeys(CANVAS_FAILURES, 0), **dict.fromkeys(CANVAS_IMAGE_FAILURES, 0)}
CONFIG_STOPS = ('classic-dynamic-mime', 'classic-dynamic-config-cut')
DYNAMIC_FAILURES = (*CONFIG_STOPS, 'classic-dynamic-redirect', *LAZY_FAILURES)
IMAGE_FORMS = ('classic-dynamic', 'classic-dynamic-panel', 'classic-dynamic-reviewed',
               *LAZY_SUCCESSES, *BOOTSTRAP_SUCCESSES, *STORAGE_SUCCESSES, *NAV_SUCCESS, *WINDOW_STEPS)
STORAGE_CASES = (*STORAGE_SUCCESSES, STORAGE_UNCAUGHT, *STORAGE_PANELS)
DYNAMIC_FORMS = (*IMAGE_FORMS, *INTERACTIVE_CASES)
RECOVERIES = ('classic-drop', 'classic-truncated', 'classic-chunked')


@contextmanager
def guest(port, key, forwards, *, require_helper=False):
    pid = local_guest(port)
    with tempfile.TemporaryDirectory(dir='/tmp') as folder:
        ssh = ['ssh', '-T', '-F', '/dev/null', '-S', folder + '/s', '-i', str(key.resolve(strict=True)),
               '-p', str(port), '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
               '-o', 'IdentityAgent=none', '-o', 'StrictHostKeyChecking=accept-new',
               '-o', 'UserKnownHostsFile=' + folder + '/hosts', '-o', 'GlobalKnownHostsFile=/dev/null',
               '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=16']
        tunnels = []
        for inside, outside in forwards:
            tunnels += ['-R', f'127.0.0.1:{inside}:127.0.0.1:{outside}']
        subprocess.run(ssh + ['-M', '-f', '-N', *tunnels, HOST], timeout=45, check=True)
        try:
            check(local_guest(port) == pid, 'guest changed')
            remote = [*ssh, '-o', 'StrictHostKeyChecking=yes', HOST]

            def run(command, data=None, timeout=180):
                return run_guest_command(remote, command, data, timeout, require_helper=require_helper)

            yield remote, run
        finally:
            subprocess.run([*ssh, '-O', 'exit', HOST], timeout=12, check=False)


# Exercise the actual computer tool and the app's --browser-assist command.
# No fixture launcher or Cookie conversion in the stream.
sys.path.insert(0, str(ROOT / 'scripts'))
import browser_assist


def check_client(client, run, path):
    """Exercise the actual listener independently of opening a website."""
    command = client + [f'exec {path}/reader --browser-assist']
    ready = '/var/run/kindle-legado-assist/ready.sock'
    with browser_assist.channel(command) as first:
        deadline = time.monotonic() + 6
        while not run(f'if test -S {ready}; then echo ready; fi'):
            check(first.poll() is None and time.monotonic() < deadline, 'listener unavailable')
            time.sleep(.1)
        second = subprocess.run(command, input=b'', capture_output=True, timeout=5)
        check(second.returncode == 1 and not second.stdout, 'concurrent connection accepted')
        run(f'test -S {ready}')
    run(f'test ! -e {ready}')
    print('single connection and SSH disconnect passed', flush=True)
    for width, height, ppi in [(600, 800, 167), (758, 1024, 212), (1072, 1448, 300),
                              (1080, 1440, 300), (1264, 1680, 300), (1272, 1696, 300),
                              (1404, 1872, 300), (1860, 2480, 300), (1986, 2648, 300)]:
        for w, h in [(width, height), (height, width)]:
            out = run(f'cd {path}; ulimit -c 0; KL_TEST_ASSIST_LAYOUT=1 '
                      f'./ui font unused unused {w} {h} {ppi} unused unused')
            check(f'layout {w}x{h} passed'.encode() in out, 'layout check missing')
    print('18 portrait and landscape layouts passed', flush=True)


def companion(client, backend, path, secure, case):
    device = client + [f'exec {path}/reader --browser-assist']
    renderer = backend + ['exec ' + browser_assist.LAUNCH]
    if case == 'drop':
        # The computer refuses an unapproved origin before starting WebKit.
        try:
            browser_assist.assist(device, renderer, 'https://other.example.invalid', wait=20)
        except browser_assist.Refused:
            return
        raise AssertionError('unexpected approval')
    for _ in range(3 if case == 'independent' else 1):
        browser_assist.assist(device, renderer, secure, wait=20)


def act(run_ui, client, backend, path, secure, case):
    if backend is None or case == 'offline':
        return run_ui()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(companion, client, backend, path, secure, case)
        out = run_ui()
        job.result(timeout=15)
        return out


def capture_frames(case, sample, refused, backend):
    # Only keep one case's requested frames in guest memory at a time.
    if case in ('offline', 'drop'):
        return ['assist-' + case]
    if case == 'otp':
        return ['web-second-step']
    if case == 'independent':
        return ['assist-rejected'] if backend else []
    if not sample:
        return []
    if refused:
        return ['web-unsupported']
    if case == 'classic-dynamic-window-reject':
        return ['web-rejected']
    if case == 'classic-dynamic-window-cancel':
        return ['web-cancel']
    if case == 'early':
        return ['assist-early']
    if backend:
        return ['assist-choice', 'assist-prompt', 'engine-web', 'engine-result', 'web-saved']
    names = ['web-device', 'web-saved']
    if case in IMAGE_FORMS:
        names.extend(['web-second-step', 'web-image-entry'])
    elif case == 'classic-range':
        names.extend(['web-range', 'web-range-adjusted'])
    elif case == 'classic-overlay':
        names.extend(['web-overlay', 'web-overlay-adjusted'])
    elif case in LIVE_BOOKMARK_CASES:
        names.extend(['web-canvas', 'web-canvas-drag', 'web-canvas-adjusted'])
        if case in SECOND_PANEL_CASES:
            names.append('web-canvas-next')
    elif case in INTERACTIVE_CASES:
        names.extend(['web-second-step', 'web-point-selected'])
    return names


def check_window_files(run, path, window):
    # Probe only for known synthetic markers. Never print authorization data.
    expected = {'seed': 'columns', 'cancel': 'columns', 'reject': 'columns', 'rewrite': 'rows'}.get(window)
    for value in ('columns', 'rows', 'draft', 'rejected', 'shelf', 'one-window'):
        marker = 'one-window' if value == 'one-window' else f'["layout","{value}"]'
        # Scratch subdirectories are exclusive to this fixture. Use fixed
        # strings, since square brackets are part of the serialized pairs.
        files = run(f"cd {path}; find . -name '*.json' -type f -exec grep -lF "
                    f"{shlex.quote(marker)} {{}} \\;").decode().splitlines()
        if value == expected:
            check(len(files) == 1 and re.fullmatch(r'\./private/authorization-[0-9a-f]{64}\.json', files[0]),
                  'missing or misplaced private window storage')
        else:
            check(not files, 'unexpected persistent window marker')


def exercise(args, stack, http, origin, tls, secure, assets):
    auth = (args.certs / 'ca.crt').read_bytes().strip()
    worker = args.worker.read_bytes()
    check(b'login.example.invalid' in worker and auth in worker, 'expected a disposable test worker')
    login = tls.server_port
    hosts = [(login, login), (443, assets.server_port)]
    backend = None
    forwards = [(http.server_port, http.server_port)]
    if args.renderer:
        check(args.renderer != args.port, 'use a separate WPE guest')
        backend, probe = stack.enter_context(guest(args.renderer, args.renderer_key, hosts))
        check(probe(f'cat {RUNTIME}/root/etc/ssl/certs/ca-certificates.crt').strip() == auth,
              'only the fixture CA is allowed')
        check(probe(f'cat {RUNTIME}/root/etc/hosts') == FIXTURE_HOSTS, 'restage the browser fixture')
        profile = probe(f'{RUNTIME}/launch --probe').decode().strip()
        check(profile.endswith(('profile=normal', 'profile=compact')), profile)
        print('WebKit', profile, flush=True)
        forwards.append((login, login))
    else:
        forwards.extend(hosts)
    client, run = stack.enter_context(guest(args.port, args.key, forwards, require_helper=not backend))
    print(run('uname -r; cat /etc/prettyversion.txt').decode().strip(), flush=True)
    run(f'test ! -e {RUNTIME}; test ! -L {RUNTIME}; test ! -e /var/run/kindle-legado-assist/ready.sock')
    path = run('umask 077; mktemp -d /dev/shm/kl-multi-XXXXXX').decode().strip()
    check(re.fullmatch('/dev/shm/kl-multi-[A-Za-z0-9]+', path), 'unexpected temporary directory')
    staged = False
    try:
        if backend:
            run(f'cat >{path}/reader; chmod 700 {path}/reader', args.reader.read_bytes())
        else:
            stage_form_helper(run, args.form_js.read_bytes())
            staged = True
        for name, data in [('worker', worker), ('ui', args.ui.read_bytes()), ('font', args.font.read_bytes())]:
            run(f'cd {path}; cat > {name}; chmod 700 {name}', data)
        if backend:
            check_client(client, run, path)
        env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
               f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
        cmd = client + [f'{env} {path}/worker {path}/state']
        rows = [generic_site(origin, secure, origin), site_sample(args.sample, origin, secure)]
        names = request(cmd, 'import', sources=rows)['result']['files']
        check(len(names) == 2, 'fixture sources missing')
        cases = ['offline', 'drop', 'early', 'sample', 'independent'] if backend else [
            'unsigned', 'tampered', 'cors', 'same-origin', 'sample', 'deferred',
            *CLASSIC_FAILURES, 'classic', *RECOVERIES, *DYNAMIC_FAILURES, *DYNAMIC_FORMS, 'otp', 'independent']
        if args.dynamic_only:
            cases = ['classic-dynamic']
        elif args.bootstrap_only:
            cases = (*BOOTSTRAP_SUCCESSES, *BOOTSTRAP_FAILURES)
        elif args.documents_only:
            cases = NAV_CASES
        elif args.storage_only:
            cases = STORAGE_CASES
        elif args.windows_only:
            cases = WINDOW_STEPS
        elif args.lazy_only:
            cases = ('classic-dynamic-reviewed', *LAZY_CASES)
        elif args.interactive_only:
            cases = ['classic-interactive']
        elif args.range_only:
            cases = ['classic-range']
        elif args.overlay_only:
            cases = ['classic-overlay']
        elif args.canvas_only:
            cases = ['classic-canvas']
        elif args.canvas_images_only:
            cases = IMAGE_BOOKMARK_CASES
        elif args.interruptions_only:
            cases = ['classic-chunked', 'classic-overlay', 'classic-drop',
                     'classic-truncated', 'classic-interrupted']
            assets.cut_preview = True
        elif args.repeat_panels:
            cases = (SWITCH_BOOKMARK, 'classic-canvas-images-reopen') * args.repeat_panels
        elif args.repeat_deferred:
            cases = repeat('deferred', args.repeat_deferred)
        for iteration, case in enumerate(cases, 1):
            if args.repeat_panels:
                print(f'panel {iteration}/{len(cases)} {case}', flush=True)
                started = time.monotonic()
            if args.repeat_deferred:
                print(f'deferred {iteration}/{args.repeat_deferred}', flush=True)
                started = time.monotonic()
            tls.classic = case if case.startswith('classic') else ''
            sample = bool(tls.classic) or case in ('drop', 'early', 'sample', 'deferred')
            refused = case in CLASSIC_FAILURES or case in DYNAMIC_FAILURES or case in ('unsigned', 'tampered', 'cors')
            tls.case = 'otp' if case == 'otp' else 'engine'
            tls.deferred = case == 'deferred'
            tls.same_origin = case == 'same-origin'
            tls.shell = case == 'unsigned' or (sample and backend is not None)
            assets.case = 'shell' if tls.shell else case
            tls.calls.clear()
            assets.calls.clear()
            route = LOGIN if sample else '/connect'
            name = names[int(sample)]
            flags = 'KL_TEST_ENGINE_SAMPLE=1' if sample else 'KL_TEST_ENGINE_GENERIC=1'
            window = case.rsplit('-', 1)[1] if case in WINDOW_STEPS else None
            keep = window and window not in ('signout', 'reset')
            if window:
                flags += ' KL_TEST_DEVICE_WINDOW=' + window
            if backend:
                probe(BROWSER_IDLE + 'echo 0 > memory.max_usage_in_bytes; echo 0 > memory.failcnt')
                flags += ' KL_TEST_DEVICE_ENGINE=1 KL_TEST_ASSIST=1'
                if case == 'independent':
                    flags += ' KL_TEST_ASSIST_REPLACE=1'
                if case in ('offline', 'drop', 'early'):
                    flags += ' KL_TEST_ASSIST_' + case.upper() + '=1'
            else:
                flags += ' KL_TEST_DEVICE_LOGIN=1'
                if case == 'otp':
                    flags += ' KL_TEST_DEVICE_TWO_STEP=1'
                if case in IMAGE_FORMS:
                    flags += ' KL_TEST_DEVICE_TWO_STEP=1 KL_TEST_DEVICE_IMAGE=1'
                if case == 'classic-range':
                    flags += ' KL_TEST_DEVICE_RANGE=1'
                elif case == 'classic-overlay':
                    flags += ' KL_TEST_DEVICE_OVERLAY=1'
                elif case in LIVE_BOOKMARK_CASES:
                    flags += ' KL_TEST_DEVICE_CANVAS=1'
                    if case in SECOND_PANEL_CASES:
                        flags += ' KL_TEST_DEVICE_CANVAS_NEXT=1'
                elif case in INTERACTIVE_CASES:
                    flags += ' KL_TEST_DEVICE_TWO_STEP=1 KL_TEST_DEVICE_POINT=1'
            if refused:
                flags += ' KL_TEST_DEVICE_UNSUPPORTED=1'
            size = ' '.join(map(str, args.screen))
            try:
                pictures = (capture_frames(case, sample, refused, backend)
                            if args.evidence and not (args.repeat_deferred or args.repeat_panels) else [])
                capture = ','.join(frame + '.pgm' for frame in pictures)
                command = (f'cd {path}; mkdir {case}; cd {case}; ulimit -c 0; {env} {flags} KL_TEST_CAPTURE={capture} '
                          f'{path}/ui {path}/font {path}/worker {path}/state '
                          f'{size} {shlex.quote(name)} unused')
                out = act(lambda: run(command, timeout=320), client, backend, path, secure, case)
            except Exception:
                if args.evidence and backend:
                    folder = args.evidence / ('failed-' + case)
                    folder.mkdir(exist_ok=True, parents=True)
                    for frame in ['assist-prompt', 'engine-web', 'engine-result']:
                        pgm = run(f'cd {path}/{case}; if test -f {frame}.pgm; then cat {frame}.pgm; fi')
                        if pgm:
                            (folder / (frame + '.pgm')).write_bytes(pgm)
                raise
            finally:
                if case in STORAGE_CASES or case in NAV_CASES or window:
                    print(case, 'login requests', len(tls.calls), 'asset requests', len(assets.calls), flush=True)
                else:
                    print(case, 'login', tls.calls, 'CDN', assets.calls, 'errors', tls.errors + assets.errors,
                          flush=True)
            check(not tls.errors and not assets.errors, 'credential or origin error')
            if backend:
                run('test ! -e /var/run/kindle-legado-assist/ready.sock')
            if case in ('offline', 'drop'):
                check(not tls.calls and not assets.calls, 'unexpected request while disconnected')
                check((b'assistant offline' if case == 'offline' else b'original account retained') in out,
                      'missing cancellation')
                if args.evidence:
                    args.evidence.mkdir(exist_ok=True, parents=True)
                    (args.evidence / f'assist-{case}.pgm').write_bytes(run(f'cat {path}/{case}/assist-{case}.pgm'))
                run(f'rm -rf {path}/{case}')
                print(case, 'passed', flush=True)
                continue
            replace = case == 'independent' and backend is not None
            expected = 1 if sample or refused else 3 if replace else 2
            if tls.shell and backend:
                # WebKit can both preload and fetch the non-cacheable resources.
                # The form itself checks exactly-once execution in source order.
                check(set(assets.calls) == set(SHELL_SCRIPTS)
                      and all(assets.calls.count(k) <= 2 for k in SHELL_SCRIPTS),
                      'missing, unexpected or repeatedly fetched browser script')
            elif tls.deferred:
                check(assets.calls == list(DEFERRED_SCRIPTS), 'incomplete or reordered deferred scripts')
            elif tls.classic:
                count = CLASSIC_FAILURES.get(case, len(SHELL_SCRIPTS))
                assets_expected = list(SHELL_SCRIPTS)[:count]
                if case in ('classic-interrupted', 'classic-drop'):
                    assets_expected.insert(0, assets_expected[0])
                elif case in ('classic-truncated', 'classic-chunked'):
                    assets_expected.append(assets_expected[-1])
                elif case in (*LAZY_CASES, *STORAGE_LAZY):
                    # One transport retry budget shared by static and lazy
                    # scripts. A URL absent from the HTML never goes on wire.
                    if case == 'classic-dynamic-lazy-exhausted':
                        assets_expected.insert(0, assets_expected[0])
                    if case != 'classic-dynamic-lazy-unlisted':
                        assets_expected.append(LAZY_SCRIPT)
                    if case == 'classic-dynamic-lazy-truncated':
                        assets_expected.append(LAZY_SCRIPT)
                elif case.startswith('classic-panel-'):
                    assets_expected.append(PANEL)
                elif case == 'classic-dynamic-panel':
                    assets_expected.extend([PANEL, PANEL_IMAGE])
                elif case == 'classic-overlay' or case in OVERLAY_FAILURES:
                    assets_expected.extend(OVERLAY_ASSETS[:OVERLAY_FAILURES.get(case)])
                    if args.interruptions_only:
                        assets_expected.insert(-2, OVERLAY_ASSETS[1])
                elif case == 'classic-canvas' or case in CANVAS_FAILURES:
                    assets_expected.extend(CANVAS_ASSETS)
                elif case in SECOND_PANEL_CASES:
                    assets_expected.extend(CONFIG_ASSETS)
                    assets_expected.extend(SWITCH_ASSETS if case == SWITCH_BOOKMARK else CONFIG_ASSETS)
                elif case in CONFIG_FAILURES:
                    assets_expected.extend(CONFIG_ASSETS[:3])
                elif case in IMAGE_BOOKMARK_CASES or case in CANVAS_IMAGE_FAILURES:
                    assets_expected.extend(CANVAS_IMAGE_ASSETS[:CANVAS_IMAGE_FAILURES.get(case)])
                check(assets.calls == assets_expected, 'wrong classic script sequence')
            elif case == 'otp':
                check(not assets.calls, 'second-step form requested a script')
            else:
                scripts = [] if tls.same_origin or tls.shell else [
                    ('assets.example.invalid', '/base.js'), ('cdn.example.invalid', '/form.js')] * expected
                check(sorted(assets.calls) == sorted(scripts), 'wrong script fetch count')
            initial = [route, '/app.js'] if tls.same_origin else [route]
            calls = initial * (2 if replace else expected)
            if case in NAV_SUCCESS:
                calls.extend(['/boot', '/settings', LOGIN])
            elif case == 'classic-navigation-loop':
                calls.extend(['/boot', '/settings', '/loop'])
            if case == 'classic-image-mime':
                calls.append('/invalid-image')
            if case in DYNAMIC_FORMS or case in DYNAMIC_FAILURES:
                calls.append('/api/config')
                if case not in CONFIG_STOPS and case not in LAZY_FAILURES:
                    calls.append('/api/fields')
            if case == 'early':
                check(b'empty session refused' in out, 'unverified session accepted')
            elif window == 'cancel':
                check(b'unsubmitted replacement window cancelled' in out, 'replacement was not cancelled')
            elif not refused:
                calls += ['/signin'] + (['/verify'] if case == 'otp' else [])
                if case in ('classic-range', *BOOKMARK_CASES, 'classic-dynamic-panel'):
                    calls += ['/verify']
                    if case in SECOND_PANEL_CASES:
                        calls += ['/verify/finish']
                elif case in DYNAMIC_FORMS:
                    calls += ['/verify/image.png', '/verify']
                calls += ['/welcome'] + (['/api/user/info/v2'] if sample else ['/me', '/me'])
            if replace:
                calls += [route, '/signin', '/welcome', '/me', '/me']
                check(b'previous session rechecked' in out and tls.rechecks == [True, True],
                      'failed replacement lost the original session')
            check(tls.calls == calls, 'unexpected requests or duplicate form submission')
            if backend:
                stats = probe(BROWSER_IDLE + 'cat memory.max_usage_in_bytes memory.failcnt')
                peak, fail = map(int, stats.split())
                check(peak > 0 and fail == 0, 'WebKit memory error')
                print('WebKit group peak bytes', peak, flush=True)
            if refused:
                refusal = (b'unsupported webpage kept the original account and source form' if sample
                           else b'unsupported form refused')
                check(refusal in out, 'invalid script accepted or original account lost')
            elif window == 'reject':
                check(b'rejected replacement kept the original window' in out, 'unverified window accepted')
            elif window != 'cancel' and (case in ('classic', 'deferred') or case in DYNAMIC_FORMS or case in RECOVERIES):
                check(b'on-device form, private input, saved authorization and source isolation passed' in out,
                      'classic form did not save a verified session')
            if keep:
                check(b'window closed without logout' in out, 'window did not preserve authorization')
            elif sample:
                check(b'logout passed' in out, 'sample did not sign out')
            elif not refused:
                check(request(cmd,'source_login',source=name,action='status')['result']['status']=='signedIn',
                      'lost session across worker restart')
                request(cmd, 'source_login', source=name, action='logout')
            expected_status = 'signedIn' if keep else 'signedOut'
            check(request(cmd, 'source_login', source=name, action='status')['result']['status'] == expected_status,
                  'session lost after closing window' if keep else 'session survived logout')
            if window:
                check_window_files(run, path, window)
            if pictures:
                args.evidence.mkdir(exist_ok=True, parents=True)
                for fname in pictures:
                    image = run(f'cat {path}/{case}/{fname}.pgm')
                    prefix = f'{case}-' if tls.deferred or tls.classic else ''
                    (args.evidence / (prefix + fname + '.pgm')).write_bytes(image)
            # Only this case's images live in tmpfs. The worker state above
            # them survives until the end of the suite to test sign-out.
            usage = run(f'du -sk {path} | cut -f1; rm -rf {path}/{case}')
            print('guest tmpfs KiB', int(usage), flush=True)
            if args.repeat_panels:
                print(f'{case} passed in {time.monotonic() - started:.2f}s', flush=True)
            elif args.repeat_deferred:
                print(f'deferred {iteration}/{args.repeat_deferred} passed in {time.monotonic() - started:.2f}s',
                      flush=True)
            else:
                print(case, 'passed', flush=True)
    finally:
        # Free this run's tmpfs space. The guest and its temporary overlay
        # were matched above and path is the result of this run's mktemp.
        if staged:
            run(f'rm -f {RUNTIME}/form-js; rmdir {RUNTIME}')
        run(f'rm -rf {path}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--key', type=Path, required=True)
    parser.add_argument('--font', type=Path, required=True)
    parser.add_argument('--sample', type=Path, required=True)
    parser.add_argument('--screen', nargs=3, type=int, default=(758, 1024, 212))
    parser.add_argument('--certs', type=Path, default=ROOT / '.build/site-cookie')
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--reader', type=Path, default=ROOT / '.build/native/kindlepw2/kindle-legado')
    parser.add_argument('--ui', type=Path, default=ROOT / '.build/native/kindlepw2/login-ui')
    parser.add_argument('--evidence', type=Path)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--dynamic-only', action='store_true',
                           help='repeat only the on-device two-step image challenge, e.g. at another screen size')
    selection.add_argument('--bootstrap-only', action='store_true',
                           help='check static script metadata, large bundles and both size limits')
    selection.add_argument('--documents-only', action='store_true',
                           help='check pre-input document storage, redirects and dynamic mounting')
    selection.add_argument('--storage-only', action='store_true',
                           help='check document storage, restart isolation, quotas, panels and large JS bundles')
    selection.add_argument('--windows-only', action='store_true',
                           help='check local storage across windows, cancellation, clear and sign-out')
    selection.add_argument('--lazy-only', action='store_true',
                           help='check only predeclared scripts loaded after the first JSON response')
    selection.add_argument('--interactive-only', action='store_true',
                           help='repeat only the on-device cookie, custom submit and touch image test')
    selection.add_argument('--range-only', action='store_true',
                           help='repeat the scripted startup and manual volume slider test')
    selection.add_argument('--overlay-only', action='store_true',
                           help='repeat only the isolated manual bookmark preview')
    selection.add_argument('--canvas-only', action='store_true',
                           help='repeat only the live canvas bookmark preview')
    selection.add_argument('--canvas-images-only', action='store_true',
                           help='repeat only the canvas image and isolated artwork session preview')
    selection.add_argument('--interruptions-only', action='store_true',
                           help='close login and preview script streams early and verify bounded recovery')
    selection.add_argument('--repeat-panels', type=int, metavar='N',
                           help='alternate the two previously interrupted panel logins N times')
    selection.add_argument('--repeat-deferred', type=int, metavar='N',
                           help='run only the deferred script success case N times without screenshots')
    parser.add_argument('--form-js', type=Path, default=ROOT /
                        '.build/classic-js/target/armv7-unknown-linux-musleabi/release/kindle-form-js')
    parser.add_argument('--renderer', type=int)
    parser.add_argument('--renderer-key', type=Path)
    args = parser.parse_args()
    if args.repeat_panels is not None and not 1 <= args.repeat_panels <= 50:
        parser.error('--repeat-panels requires a count from 1 to 50')
    if args.repeat_deferred is not None and args.repeat_deferred < 1:
        parser.error('--repeat-deferred requires a positive count')
    if (args.dynamic_only or args.interactive_only or args.range_only or args.overlay_only or args.canvas_only
            or args.canvas_images_only or args.lazy_only or args.interruptions_only or args.repeat_panels
            or args.repeat_deferred or args.bootstrap_only or args.storage_only or args.documents_only
            or args.windows_only) and args.renderer:
        parser.error('the selected case requires the on-device form helper')
    if args.renderer and not args.renderer_key:
        parser.error('provide --renderer-key for the other simulator')
    if not args.worker:
        args.worker = args.certs / '.build/device/kindle-legado/bin/kindlepw2/kindle-worker'
    with ExitStack() as resources:
        h, base = resources.enter_context(replay(PhoneSite))
        site, url, resources_server = resources.enter_context(multi_site(args.certs))
        exercise(args, resources, h, base, site, url, resources_server)
