"""Use the temporary Android keyboard once, then stop Android before signing in.

Only the network-restricted Kindle guests and disposable LegadoLab emulator
are supported. All account data and books in this test are fictional.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import os
import re
import shlex
import time
from urllib.parse import urlsplit

from android_companion_replay import PACKAGE, adb, control, reverse, start_pair, verify_emulator, verify_stopped
from browser_authorize_simulator import arguments, check, forward, guest, SCREENS
from source_login_replay import Site, spec, replay
from shushan_independent_replay import row, run, verify, check_signed_out, verify_json_rows


def wait_for(shell, path, job, marker):
    until = time.monotonic()+55
    while time.monotonic()<until:
        if job.done():
            job.result()
            raise AssertionError('login exited before '+marker)
        if shell(f'cd {path}; if test -s {marker}; then echo ready; fi'):
            return
        time.sleep(.2)
    raise AssertionError('missing Kindle marker '+marker)


def input_once(client, shell, path, job, evidence, generic):
    wait_for(shell, path, job, 'portal.txt')
    qr = shell(f'cd {path}; cat portal.txt; rm portal.txt').decode('ascii').strip()
    check(re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/#input1\.[A-Za-z0-9_-]{43}', qr),
          'not a loopback input channel')
    port = urlsplit(qr).port
    with forward(client, port), reverse(port):
        start_pair(qr)
        control('手机填表')
        if evidence:
            (evidence/'phone-empty.png').write_bytes(adb('exec-out','screencap','-p'))
        control('请输入书源账号', tap=True)
        adb('shell', 'input', 'text', 'demo' if generic else 'demo@example.invalid')
        adb('shell', 'input', 'keyevent', 'KEYCODE_TAB')
        adb('shell', 'input', 'text', 'only-local')
        ime = adb('shell', 'dumpsys', 'input_method')
        if b'mInputShown=true' in ime or b'mIsInputViewShown=true' in ime:
            adb('shell', 'input', 'keyevent', 'KEYCODE_BACK')
        control('填入 Kindle', tap=True)
        control('请在 Kindle 上确认登录')
        adb('shell','am','force-stop',PACKAGE)
        verify_stopped()
    wait_for(shell, path, job, 'input-review.pgm')


def exercise(args):
    verify_emulator()
    generic = os.getenv('KL_TEST_INPUT_GENERIC') == '1'
    cancel = os.getenv('KL_TEST_CANCEL_INPUT') == '1'
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with (replay(Site) if generic else nullcontext((None,'http://127.0.0.1:1'))) as (server, origin), \
            guest(args.port, args.key, [(server.server_port,server.server_port)] if generic else []) as (client,shell):
        print(shell('uname -r; cat /etc/prettyversion.txt').decode().strip(), flush=True)
        path = shell('umask 077; mktemp -d /dev/shm/kl-input-XXXXXX').decode().strip()
        check(re.fullmatch('/dev/shm/kl-input-[A-Za-z0-9]+',path), 'unexpected directory')
        try:
            for name, file in [('ui',args.ui),('worker',args.worker),('font',args.font)]:
                shell(f'cd {path}; cat >{name}; chmod 700 {name}',file.read_bytes())
            if args.layouts:
                for width,height,ppi in SCREENS:
                    for w,h in [(width,height),(height,width)]:
                        out = shell(f'cd {path}; ulimit -c 0; KL_TEST_ASSIST_LAYOUT=1 '
                                    f'./ui font unused unused {w} {h} {ppi} unused unused')
                        check(f'layout {w}x{h} passed'.encode() in out, 'missing layout result')
                print(2*len(SCREENS), 'portrait and landscape layouts passed', flush=True)
            env = (f'KL_SOURCE_AUTH={path}/private KL_SOURCE_SESSION={path}/runtime '
                   f'KL_SOURCE_MEMORY={path}/mem KL_SOURCE_CACHE={path}/cache')
            worker = client+[f'{env} {path}/worker {path}/state']
            sources = [row(args.sample),spec(origin)]
            # The login stubs normally contain the literal test password.
            # Keep it out of the imported JSON so it cannot mask a leak.
            for source in sources:
                for key in ('loginUrl','jsLib'):
                    if source.get(key):
                        source[key] = source[key].replace("'only-local'", "('only-'+'local')")
            files = run(worker,'import',sources=sources)['files']
            primary,other = files[::-1] if generic else files
            if not generic:
                check_signed_out(worker,primary)
            size = ' '.join(map(str,args.screen))
            flags = 'KL_TEST_CANCEL_INPUT=1' if cancel else ''
            command = (f'cd {path}; ulimit -c 0; unset KL_UPLOAD_FIREWALL; echo $$ > ui.pid; '
                       f'exec env {env} {flags} KL_TEST_PHONE_INPUT=1 '
                       f'{path}/ui {path}/font {path}/worker {path}/state {size} '
                       f'{shlex.quote(primary)} unused')
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(shell,command,timeout=180)
                try:
                    input_once(client,shell,path,job,args.evidence,generic)
                    check(run(worker,'source_login',source=primary,action='status')['status']=='signedOut',
                          'filling a form must not sign in')
                    shell(f'touch {path}/phone-stopped')
                    check(b'one-time phone input passed' in job.result(), 'failed native confirmation')
                finally:
                    if not job.done():
                        shell(f'cd {path}; if test -s ui.pid; then pid=$(cat ui.pid); '
                              'if test "$(readlink /proc/$pid/exe)" = "$PWD/ui"; then '
                              'kill -TERM "$pid" || true; fi; fi')
            # All following requests are new Kindle workers. No phone, no UI.
            check(run(worker,'source_login',source=other,action='status')['status']=='signedOut',
                  'authorization escaped its source')
            if cancel:
                check(run(worker,'source_login',source=primary,action='status')['status']=='signedOut',
                      'cancel changed session')
                print('Cancellation left both sources signed out')
                return
            if generic:
                answer = run(worker,'content',source=primary,url=origin+'/text',refresh=True)
                check('welcome' in answer['body'], 'missing protected body')
                print('Independent source authorized its own chapter')
            else:
                verify(worker,primary)
                verify_json_rows(worker)
            persisted = shell(f'cd {path}; test -d private; test -d state; '
                              'for dir in state private cache mem runtime; do test -d "$dir" || continue; '
                              'if grep -rq only-local "$dir"; then echo found; '
                              'else test $? -eq 1; fi; done; echo clean')
            check(persisted.strip()==b'clean', 'raw fixture password persisted or state unreadable')
            check(run(worker,'source_login',source=primary,action='logout')['status']=='signedOut',
                  'logout failed')
            if not generic:
                check_signed_out(worker,primary)
            print('Phone stopped before authorization, new worker reads, source isolation and logout passed')
        finally:
            if args.evidence:
                for filename in ('input-form.pgm','input-review.pgm'):
                    data = shell(f'cd {path}; if test -s {filename}; then cat {filename}; fi')
                    if data:
                        (args.evidence/filename).write_bytes(data)
            shell(f'rm -rf {path}')


if __name__=='__main__':
    exercise(arguments(__doc__,companion=True))
