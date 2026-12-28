"""Exercise the isolated WebKit or classic JS form login on a provisioned temporary ARM guest."""
import argparse
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from browser_simulator import BROWSER_IDLE, RUNTIME, local_guest, run_guest_command, stage_form_helper
from site_cookie_replay import generic_site, site_sample, site_replay, LOGIN
from source_phone_replay import PhoneSite, replay, request

ROOT = Path(__file__).resolve().parents[1]
GUEST = 'root@127.0.0.1'


def classic(args, run, remote, origin, tls, secure):
    # The optional helper never shares a directory with the full browser.
    helper = args.form_js.read_bytes()
    worker = args.worker.read_bytes()
    assert b'login.example.invalid' in worker and (args.certs / 'ca.crt').read_bytes().strip() in worker
    assert helper[:6] == b'\x7fELF\x01\x01' and helper[18:20] == b'\x28\x00'
    stage_form_helper(run, helper, allow_existing=True)
    assert run(f'cat {RUNTIME}/form-js') == helper
    path = run('umask 077; mktemp -d /dev/shm/kl-form-XXXXXX').decode().strip()
    assert re.fullmatch('/dev/shm/kl-form-[A-Za-z0-9]+', path)
    try:
        classic_cases(args, run, remote, origin, tls, secure, worker, path)
    finally:
        run(f'rm -rf {path}')


def classic_cases(args, run, remote, origin, tls, secure, worker, path):
    for name, data in [('worker', worker), ('ui', args.ui.read_bytes()), ('ui.ttf', args.font.read_bytes())]:
        run(f'cd {path}; cat >{name}; chmod 700 {name}', data)
    env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
           f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
    cmd = remote + [f'{env} {path}/worker {path}/state']
    rows = [generic_site(origin, secure, origin)]
    if args.sample:
        rows.append(site_sample(args.sample, origin, secure))
    names = request(cmd, 'import', sources=rows)['result']['files']
    assert len(names) == len(rows)
    cases = ['engine-cross', 'engine-submit', 'script', 'engine-async']
    if args.sample:
        cases.append('engine')
    if args.public_shell:
        # Anonymous, script-only HTML served locally. No CDN requests or real accounts.
        tls.public_shell = args.public_shell.read_text(encoding='utf-8')
        assert '<form' not in tls.public_shell.lower() and '<script' in tls.public_shell.lower()
        cases.append('public-shell')
    for case in cases:
        tls.case = case
        tls.calls.clear()
        sample = case in ('engine', 'public-shell')
        name = names[1 if sample else 0]
        refused = case not in ('engine', 'engine-async')
        flags = 'KL_TEST_ENGINE_SAMPLE=1' if sample else 'KL_TEST_ENGINE_GENERIC=1'
        if refused:
            flags += ' KL_TEST_DEVICE_UNSUPPORTED=1'
        result = run(f'cd {path}; mkdir {case}; cd {case}; {env} {flags} KL_TEST_CAPTURE= KL_TEST_DEVICE_LOGIN=1 '
                     f'{path}/ui {path}/ui.ttf {path}/worker {path}/state '
                     f'{" ".join(map(str, args.screen))} {shlex.quote(name)} unused', timeout=180)
        if case == 'public-shell':
            assert b'unsupported webpage kept the original account' in result
            assert tls.calls == [LOGIN], tls.calls
        elif refused:
            expected = ['/connect', '/app.js'] if case == 'script' else ['/connect']
            assert b'unsupported form refused' in result and tls.calls == expected, tls.calls
        elif sample:
            assert b'on-device form, private input, saved authorization' in result
            assert tls.calls == [LOGIN, '/signin', '/welcome', '/api/user/info/v2'], tls.calls
        else:
            assert b'cancellation, verification and new worker passed' in result
            assert tls.calls == ['/connect', '/connect', '/signin', '/welcome', '/me', '/me'], tls.calls
            assert request(cmd, 'source_login', source=name, action='status')['result']['status'] == 'signedIn'
            request(cmd, 'source_login', source=name, action='logout')
        assert request(cmd, 'source_login', source=name, action='status')['result']['status'] == 'signedOut'
        print('classic', case, 'passed', flush=True)


def verify(args, tmp, http, origin, tls, secure):
    tls.case = 'engine'
    pid = local_guest(args.port)
    cmd = ['ssh', '-T', '-F', '/dev/null', '-S', tmp + '/ssh', '-i', str(args.key.resolve(strict=True)),
           '-p', str(args.port), '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
           '-o', 'IdentityAgent=none', '-o', 'StrictHostKeyChecking=accept-new',
           '-o', 'UserKnownHostsFile=' + tmp + '/hosts', '-o', 'GlobalKnownHostsFile=/dev/null',
           '-o', 'ExitOnForwardFailure=yes']
    tunnels = []
    for port in [http.server_port, tls.server_port]:
        tunnels += ['-R', f'127.0.0.1:{port}:127.0.0.1:{port}']
    subprocess.run(cmd + ['-M', '-f', '-N', *tunnels, GUEST], timeout=30, check=True)
    remote = [*cmd, GUEST]

    def run(command, data=None, timeout=100):
        return run_guest_command(remote, command, data, timeout, require_helper=bool(args.form_js))

    try:
        assert local_guest(args.port) == pid
        if args.form_js:
            return classic(args, run, remote, origin, tls, secure)
        runtime = '/var/run/kindle-legado-browser/root'
        assert run(f'cat {runtime}/etc/ssl/certs/ca-certificates.crt').strip() == (
            args.certs / 'ca.crt').read_bytes().strip()
        probe = run('/var/run/kindle-legado-browser/launch --probe').decode().strip()
        print(probe, flush=True)
        if args.expect_profile:
            assert probe.endswith('profile=' + args.expect_profile)
        refused = args.expect_profile == 'low-memory'
        reset = BROWSER_IDLE + 'echo 0 > memory.max_usage_in_bytes; echo 0 > memory.failcnt'
        worker = args.worker.read_bytes()
        assert b'login.example.invalid' in worker and (args.certs / 'ca.crt').read_bytes().strip() in worker
        directory = run('mktemp -d /mnt/base-us/.kl-test-web/test-XXXXXX').decode().strip()
        assert re.fullmatch('/mnt/base-us/.kl-test-web/test-[A-Za-z0-9]+', directory)
        for name, data in [('worker', worker), ('ui', args.ui.read_bytes())]:
            run(f'cd {directory}; cat > {name}; chmod 700 {name}', data)
        env = (f'KL_SOURCE_AUTH={directory}/private KL_SOURCE_SESSION={directory}/runtime '
               f'KL_SOURCE_MEMORY={directory}/mem KL_SOURCE_CACHE={directory}/cache')
        worker_cmd = remote + [f'{env} {directory}/worker {directory}/state']
        rows = [generic_site(origin, secure, origin)]
        if args.sample:
            rows.append(site_sample(args.sample, origin, secure))
        names = request(worker_cmd, 'import', sources=rows)['result']['files']
        assert len(names) == len(rows)
        for name, mode in zip(names, ['GENERIC', 'SAMPLE']):
            if refused and mode == 'GENERIC':
                continue
            run(reset)
            tls.calls.clear()
            size = '600 800 167' if mode == 'GENERIC' else '1272 1696 300'
            options = ('KL_TEST_DEVICE_UNSUPPORTED=1 KL_TEST_BROWSER_OOM=1' if refused
                       else 'KL_TEST_DEVICE_ENGINE=1')
            result = run(f'cd {directory}; mkdir {mode}; cd {mode}; '
                         f'{env} {options} KL_TEST_ENGINE_{mode}=1 '
                         f'{directory}/ui {runtime}/usr/share/fonts/ui.ttf {directory}/worker '
                         f'{directory}/state {size} {shlex.quote(name)} unused', timeout=300)
            peak, errors, limit = map(int, run(
                BROWSER_IDLE + 'cat memory.max_usage_in_bytes memory.failcnt memory.limit_in_bytes').split())
            print(mode, 'peak_bytes', peak, 'limit_bytes', limit, 'failcnt', errors, flush=True)
            assert errors == 0 and peak <= limit
            if refused:
                assert b'unsupported webpage kept the original account' in result
                assert tls.calls == [LOGIN], tls.calls
                assert request(worker_cmd, 'source_login', source=name,
                               action='status')['result']['status'] == 'signedOut'
                print(mode, 'low memory, no browser GET, previous account retained until logout')
                continue
            assert peak > 0
            assert b'browser text, click, poll and confirmation passed' in result
            if mode == 'GENERIC':
                assert tls.calls == ['/connect'] * 4 + ['/signin', '/welcome', '/me', '/me'], tls.calls
                assert request(worker_cmd, 'source_login', source=name,
                               action='status')['result']['status'] == 'signedIn'
                request(worker_cmd, 'source_login', source=name, action='logout')
            else:
                assert tls.calls == [LOGIN, LOGIN, '/signin', '/welcome', '/api/user/info/v2'], tls.calls
            assert request(worker_cmd, 'source_login', source=name,
                           action='status')['result']['status'] == 'signedOut'
            print(mode, 'browser and identity check passed, logout confirmed', flush=True)
    finally:
        subprocess.run(cmd + ['-O', 'exit', GUEST], timeout=10, check=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--key', required=True, type=Path)
    parser.add_argument('--sample', type=Path)
    parser.add_argument('--expect-profile', choices=['compact', 'normal', 'low-memory'])
    parser.add_argument('--certs', type=Path, default=ROOT / '.build/site-cookie')
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--ui', type=Path)
    parser.add_argument('--form-js', type=Path, help='Stage and test the optional classic form helper')
    parser.add_argument('--font', type=Path)
    parser.add_argument('--public-shell', type=Path,
                        help='Also replay anonymous HTML that needs a full browser, served by local HTTPS')
    parser.add_argument('--screen', nargs=3, type=int, default=[758, 1024, 212], metavar=('WIDTH','HEIGHT','PPI'))
    args = parser.parse_args()
    if args.expect_profile == 'low-memory' and not args.sample:
        parser.error('low-memory replay requires --sample')
    if args.public_shell and not (args.sample and args.form_js):
        parser.error('--public-shell requires --sample and --form-js')
    if args.form_js and (not args.font or args.expect_profile):
        parser.error('--form-js requires --font and is incompatible with --expect-profile')
    abi = 'kindlepw2' if args.form_js else 'kindlehf'
    if not args.ui:
        args.ui = ROOT / '.build/native' / abi / 'login-ui'
    if not args.worker:
        args.worker = args.certs / '.build/device/kindle-legado/bin' / abi / 'kindle-worker'
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp, replay(PhoneSite) as (http, base):
        with site_replay(args.certs) as (tls, secure):
            verify(args, tmp, http, base, tls, secure)
