#!/usr/bin/env python3
"""Offline browser Base64 checks on the host or an isolated local QEMU guest."""
import argparse
from base64 import b64encode
import json
from pathlib import Path

from browser_bundle_replay import KEY, outcome, payload, runner


def samples():
    data = bytes(range(256))
    yield 'Latin-1', True, f'''
        const bytes = {json.dumps(data.decode('latin1'))};
        const encoded = "{b64encode(data).decode()}";
        if (window.btoa !== btoa || self.atob !== atob ||
            btoa(bytes) !== encoded || atob(encoded) !== bytes) throw Error();
    '''
    yield 'padding and whitespace', True, r'''
        if (btoa("") !== "" || atob(" \n\t") !== "" ||
            btoa("f") !== "Zg==" || btoa("fo") !== "Zm8=" || btoa("foo") !== "Zm9v" ||
            atob(" \tZ\ng\f=\r= ") !== "f" || atob("Zg") !== "f" ||
            atob("Zm8") !== "fo" || atob("Zh==") !== "f" || atob("Zm9v") !== "foo" ||
            btoa(12) !== "MTI=" || atob({toString(){return "AA";}}) !== "\0") throw Error();
    '''
    yield 'invalid input caught by page', True, r'''
        function rejects(fn, value) {
            try { fn(value); } catch (err) {
                if (err.name === "InvalidCharacterError" && err.code === 5) return;
            }
            throw Error();
        }
        for (const value of ["A", "=", "==", "AA=", "AA===", "A=AA", "AA==A",
                 "AA\v==", "\u00a0AA", "AA\0", "a-b_", "AA?", "A\xff"]) rejects(atob, value);
        for (const value of ["\u0100", "x\ud800", "ab\u4e66"]) rejects(btoa, value);
        for (const fn of [btoa, atob]) {
            try { fn(); } catch (err) { if (err instanceof TypeError) continue; }
            throw Error();
        }
    '''
    yield 'encoding limit', True, 'if (btoa("abc".repeat(256)) !== "YWJj".repeat(256)) throw Error();'
    yield 'decoding limit', True, r'''
        if (atob(" ".repeat(680) + "A".repeat(1366) + "==") !== "\0".repeat(1024)) throw Error();
    '''
    yield 'uncaught invalid input', False, 'atob("a!");'
    # Catching a policy violation must never permit the final form.
    for name, expression in (
        ('encoding overflow', 'btoa("x".repeat(769))'),
        ('decoding overflow', 'atob("A".repeat(1367))'),
        ('whitespace overflow', 'atob(" ".repeat(2049))'),
        ('shared string limit', 'window.tooLong = btoa("abc").repeat(1025)'),
    ):
        yield name, False, 'try {' + expression + ';} catch (_) {}'


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--port', type=int, choices=(4872, 4890, 4892))
    cli.add_argument('--key', type=Path, default=KEY)
    args = cli.parse_args()
    with runner(args.port, args.key) as execute:
        if outcome(*execute(payload([], {}))) != 'sentinel-ok':
            cli.error('isolated KLW2 control failed')
        for name, valid, source in samples():
            status, raw = execute(payload([None], {None: source}))
            result = outcome(status, raw)
            passed = result == 'sentinel-ok' if valid else status == 1 and not raw
            if not passed:
                raise SystemExit(f'{name} failed ({result})')
            print(name, 'passed', flush=True)


if __name__ == '__main__':
    main()
