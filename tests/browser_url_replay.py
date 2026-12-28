#!/usr/bin/env python3
"""Offline URL and query checks with only synthetic form scripts."""
import argparse
from pathlib import Path

from browser_bundle_replay import KEY, outcome, payload, runner


def samples():
    yield 'constructor and search probes', True, """
        if (window.URL !== URL || self.URLSearchParams !== URLSearchParams ||
            !('sort' in URLSearchParams.prototype) || !('size' in URLSearchParams.prototype)) throw Error();
        const u = new self.URL("http://test.invalid");
        u.search = "q=1&b=2";
        if (u.href !== "http://test.invalid/?q=1&b=2") throw Error();
        u.search = "";
        if (u.href !== "http://test.invalid/") throw Error();
        for (const init of ["?a=1", new URLSearchParams("a=1"), {a:"1"}, [["a",1]]]) {
            if (String(new URLSearchParams(init)) !== "a=1") throw Error();
        }
    """
    yield 'relative paths and live queries', True, """
        const u = new URL("../b/c?x=1&x=2#test", "HTTPS://TEST.invalid:443/a/b");
        const p = u.searchParams;
        if (u.origin !== "https://test.invalid" || u.pathname !== "/b/c" || p.size !== 2 ||
            p.getAll("x").join() !== "1,2" || p.get("missing") !== null) throw Error();
        p.set("x", "a +"); p.append("a", "书"); p.sort();
        if (u.href !== "https://test.invalid/b/c?a=%E4%B9%A6&x=a+%2B#test") throw Error();
        u.search = "k=1+2&k=3"; u.hash = "";
        if (u.searchParams !== p || p.get("k") !== "1 2" || !p.has("k", "3")) throw Error();
        const copy = new URLSearchParams(p);
        p.delete("k", "3");
        if (u.search !== "?k=1+2" || copy.size !== 2 || [...p.keys()].join() !== "k") throw Error();
        u.href = "http://local.invalid:8080/?q=2";
        if (p.get("q") !== "2" || u.port !== "8080" ||
            String(new URL("//cdn.invalid/z",u)) !== "http://cdn.invalid/z") throw Error();
    """
    yield 'plain records only and limited schemes', True, """
        let calls = 0;
        for (const bad of ["javascript:0", "file:///abc", "https://u:p@test.invalid/", "ftp://test.invalid/"]) {
            try { new URL(bad, location.href); } catch (_) { continue; }
            throw Error();
        }
        try { new URLSearchParams({get k(){calls++; return "x"}}); } catch (_) {}
        if (calls || location.search || new URL(location.href).search) throw Error();
    """
    submit = """
        document.addEventListener("DOMContentLoaded", () => {
            const form = document.body.lastChild.firstChild;
            form.onsubmit = e => {
                e.preventDefault();
                fetch("/offline", {method:"POST", body:new URLSearchParams(new FormData(e.target))});
            };
        });
    """
    yield 'native opaque submission', True, submit
    yield 'synthetic query cannot be submitted', False, submit.replace('new FormData(e.target)', '"q=1"')
    for name, op in (
        ('URL size', 'new URL("https://test.invalid/"+"a".repeat(4096))'),
        ('query size', 'new URLSearchParams().append("k","x".repeat(4096))'),
        ('parameter count', 'new URLSearchParams("a=x&".repeat(65))'),
        ('control inspection', 'new URLSearchParams(new FormData(document.body))'),
        ('URL request', 'fetch(new URL("/test",location.href))'),
        ('foreign request', 'fetch(new URL("https://other.invalid/").href)'),
    ):
        yield name, False, 'try {' + op + ';} catch (_) {}'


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
