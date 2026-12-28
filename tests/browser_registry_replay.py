#!/usr/bin/env python3
"""Offline module federation, isolation and blocked-resource regressions."""
import argparse
from pathlib import Path

from browser_bundle_replay import KEY, load, outcome, payload, public_shell, runner
from form_js_replay import frame


REGISTER = """
    if (Object.hasOwn(window, "__RUNTIME__")) throw Error();
    const table = {__INSTANCES__:[], __SHARE__:{}, plugins:[], modules:new Map()};
    Object.defineProperty(globalThis, "__RUNTIME__", {value:table, writable:true, configurable:false});
    const other = document.defaultView;
    if (!Object.hasOwn(other, "__RUNTIME__") || other.__RUNTIME__ !== table) throw Error();
    Object.defineProperty(other, "__ALIAS__", {value:table, writable:true});
"""
PROVIDER = """
    class Loader {
        constructor() { this.name = "mock-ui"; this.version = "1"; this.self = this; }
        render() { return "mounted"; }
    }
    const provider = {version:"1", from:"mock", get:() => new Loader(), loaded:undefined};
    table.__SHARE__.host = {default:{"@scope/login":{1:provider}}};
    const instance = provider.get();
    table.__INSTANCES__.push(instance);
    table.modules.set("ready", true);
"""


def samples():
    yield "cross-script alias", True, REGISTER + PROVIDER, """
        const slot = Object.getOwnPropertyDescriptor(self, "__ALIAS__");
        if (slot.enumerable || slot.configurable || !slot.writable ||
            slot.value !== __RUNTIME__ || globalThis.__ALIAS__ !== window.__RUNTIME__ ||
            __ALIAS__.__INSTANCES__[0].render() !== "mounted" ||
            !window.__RUNTIME__.modules.get("ready") ||
            Object.keys(window).includes("__ALIAS__")) throw Error();
    """
    yield "new realm", True, """
        if ("__RUNTIME__" in self || "__ALIAS__" in globalThis || typeof __ALIAS__ !== "undefined")
            throw Error();
    """, ""
    yield "reassignment", True, REGISTER, """
        globalThis.__RUNTIME__ = {next:1};
        if (window.__RUNTIME__.next !== 1 || __ALIAS__ !== table) throw Error();
        window.__ALIAS__ = {again:2};
        if (__ALIAS__.again !== 2 || globalThis.__ALIAS__ !== self.__ALIAS__) throw Error();
    """
    yield "first probe via in", True, """
        Object.defineProperty(globalThis, '__LAZY__', {value:{}, writable:true});
        if (!('__LAZY__' in window) || self.__LAZY__ !== globalThis.__LAZY__) throw Error();
    """, ""
    yield "descriptor invariants", True, """
        const target = {};
        Object.defineProperty(target,"state",{value:1,writable:true});
        const wrap = new Proxy(target, { defineProperty() { return true; } });
        Object.defineProperty(wrap,"state",{writable:true});
        Object.defineProperty(wrap,"state",{value:1});
        let rejected = 0;
        try { Object.defineProperty(wrap,"state",{writable:false}); } catch(e) { rejected++; }
        Object.defineProperty(target,"state",{writable:false});
        try { Object.defineProperty(wrap,"state",{value:2}); } catch(e) { rejected++; }
        if (rejected !== 2) throw Error();
    """, ""
    yield "local runtime helpers", True, """
        self.__extends = (s) => s + 1;
        if (__extends(1) !== 2 || !(self instanceof Window)) throw Error();
        clearImmediate(setImmediate(() => { throw Error(); }));
        const el = document.documentElement;
        let seen = 0;
        el.addEventListener('focusin', ev => { if (!ev.isTrusted) seen++; });
        el.dispatchEvent(new Event('focusin'));
        if (seen !== 1 || document.hidden || document.visibilityState !== "visible") throw Error();
        const ob = new ResizeObserver(([entry]) => {
            if (entry.target !== el || entry.contentRect.width !== el.clientWidth) throw Error();
            ob.disconnect();
        });
        ob.observe(el);
    """, ""
    yield "no off-origin frame", True, """
        const xhr = new XMLHttpRequest();
        xhr.withCredentials = true;
        xhr.open("GET", "https://unlisted.invalid/settings");
        xhr.setRequestHeader("Content-Type","application/json");
        xhr.onload = () => {throw Error()};
        let seen = false;
        xhr.onerror = () => {
            if (!xhr.withCredentials || xhr.status || xhr.responseText ||
                xhr.getAllResponseHeaders() || xhr.readyState !== 4) throw Error();
            seen = true;
        };
        xhr.send();
        setImmediate(() => { if (!seen) throw Error(); });
    """, ""
    for name, op in [
        ('window hook', 'window.__formHTML'),
        ('foreign panel', 'window.parent'),
        ('invalid helper', 'window.__bogus = function(){}'),
        ('getter', 'Object.defineProperty(globalThis,"__TRAP__", {get(){throw Error()}}); window.__TRAP__'),
        ('ordinary global', 'globalThis.__PLAIN__ = {}; window.__PLAIN__'),
        ('map leak', 'table.modules.set("body", document.body)'),
        ('getter in map', 'table.modules.set("a", {get secret(){throw Error()}})'),
        ('map limit', 'for(let i=0;i<33;i++)table.modules.set(String(i),i)'),
        ('replacement via realm', 'globalThis.__RUNTIME__ = document.body'),
        ('replacement via window', 'self.__ALIAS__ = new Map()'),
        ('runtime node', 'instance.bad = document.body'),
        ('invalid runtime', 'table.__INSTANCES__.push({name:"x", version:"1"})'),
        ('bare callback', 'table.plugins.push(()=>1)'),
        ('provider callback', 'provider.bad = ()=>1'),
        ('provider accessor', 'Object.defineProperty(provider,"reader",{get(){throw Error()}})'),
        ('helper mutation', 'window.__extends = x=>x; __extends.bad=document.body'),
        ('resource failure', 'const x=new XMLHttpRequest(); x.open("GET","https://other.invalid/"); x.send()'),
        ('namespace quota', 'for(let i=0;i<15;i++)Object.defineProperty(window,"__NS"+i+"__",{value:{},writable:true})'),
    ]:
        yield name, False, REGISTER + PROVIDER, 'try {' + op + '} catch (e) {}'


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--port', type=int, choices=(4872, 4890, 4892))
    cli.add_argument('--key', type=Path, default=KEY)
    cli.add_argument('--public', action='store_true', help='also verify the pinned offline main bundle')
    args = cli.parse_args()
    with runner(args.port, args.key) as execute:
        for name, valid, script, check in samples():
            data = payload([None, 'main'], {None: script, 'main': check or 'void 0'})
            status, raw = execute(data)
            if not (outcome(status, raw) == 'sentinel-ok' if valid else status == 1 and not raw):
                raise SystemExit(f'{name} failed')
            print(name, 'passed', flush=True)
        if args.public:
            # A test-only request marker proves startup. No worker responds,
            # no frame is forwarded and this is NOT a successful login.
            config = next(body for attrs, body in public_shell() if 'application/json' in attrs)
            probe = """
                const r = document.defaultView.__FEDERATION__;
                if (r !== globalThis.__FEDERATION__ || r !== self.__VMOK__ ||
                    !r.__INSTANCES__.length || !Object.keys(r.__SHARE__).length) throw Error();
                fetch('/probe/runtime');
            """
            data = payload(['main'], {'main': load('main')}, check=probe,
                           data=[['garfishModuleInfo', config]])
            status, raw = execute(data)
            if status != 1 or raw != frame(b'KLF1/probe/runtime'):
                raise SystemExit('offline registry startup failed')
            print('pinned main registry observed, no form or network response', flush=True)


if __name__ == '__main__':
    main()
