#!/usr/bin/env python3
"""Offline synthetic JS regression. No website, credentials or JS host runtime.

    python3 -B tests/browser_lazy_replay.py
    python3 -B tests/browser_lazy_replay.py --large
    python3 -B tests/browser_lazy_replay.py --large --port 4890

--large selects the independent startup benchmark instead of the small fixtures.
Elapsed times include helper startup and, on a guest, local SSH transfer.
"""
import argparse
from pathlib import Path
import subprocess
import time

from browser_bundle_replay import KEY, outcome, payload, runner


# Function-shaped tokens inside literal text must survive unchanged.
PREFIX = r'''
"use strict";
const log = [], seed = 40;
const text = "12:function(a){return '}';}";
const pattern = /^12:function\(a\)\{return '[}]';\}$/;
const message = `function unused(){return ${`{${seed}}`};}`;
/* } 13:function(){throw Error()} { */
// function patch0(){ throw Error(); }
if (!pattern.test(text) || message !== 'function unused(){return {40};}') throw Error();
'''
LIVE = '''
    log.push('load');
    let value = seed;
    return function(step) { log.push('call'); return value += step; };
'''
CHECK = '''
    if (log.join() !== 'start') throw Error();
    const first = load(), second = load();
    if (first === second || first(1) !== 41 || first(2) !== 43 || second(2) !== 42 ||
        log.join() !== 'start,load,load,call,call,call') throw Error();
'''


def sample(kind, count, invalid):
    # Even syntax errors in a never-called factory must abort before the probe.
    def body(i):
        if i == count // 2:
            return LIVE
        if invalid and i == count - 1:
            return 'const broken = ;'
        return f'log.push({i});const n=seed+{i};throw Error("unused"+n);'

    if kind == 'modules':
        table = ','.join(f'{i}:function(module,exports,require){{{body(i)}}}' for i in range(count))
        script = f'const table={{{table}}};log.push("start");const load=table[{count // 2}];'
    else:
        script = 'const nativeSupport = true;log.push("start");\n'
        script += '\n'.join(f'function patch{i}(){{{body(i)}}}if(!nativeSupport)patch{i}();'
                            for i in range(count))
        script += f'\nconst load=patch{count // 2};'
    return PREFIX + script


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--port', type=int, choices=(4872, 4890, 4892), help='already running local QEMU guest')
    cli.add_argument('--key', type=Path, default=KEY)
    cli.add_argument('--large', action='store_true')
    args = cli.parse_args()
    failed = False
    with runner(args.port, args.key) as execute:
        if outcome(*execute(payload([], {}))) != 'sentinel-ok':
            cli.error('isolated KLW2 control failed')
        for kind in ('modules', 'branches'):
            valid_ok = False
            for invalid in (False, True):
                source = sample(kind, 2500 if args.large else 12, invalid)
                size = len(source.encode())
                if args.large and not 200 * 1024 < size <= 768 * 1024:
                    cli.error('unexpected benchmark size')
                data = payload([None], {None: source}, check=CHECK)
                start = time.monotonic()
                try:
                    status, raw = execute(data)
                    result = outcome(status, raw)
                    passed = (status == 1 and not raw) if invalid else result == 'sentinel-ok'
                except subprocess.TimeoutExpired:
                    result, passed = 'timeout', False
                elapsed = round((time.monotonic() - start) * 1000)
                # Budget exhaustion can also reject the malformed script.
                verdict = 'PASS' if passed else 'FAIL'
                if not invalid:
                    valid_ok = passed
                elif passed and not valid_ok:
                    verdict = 'INCONCLUSIVE'
                print('large' if args.large else 'small', kind, 'invalid' if invalid else 'valid',
                      f'bytes={size} elapsed_ms={elapsed}', result, verdict, flush=True)
                failed |= not passed
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
