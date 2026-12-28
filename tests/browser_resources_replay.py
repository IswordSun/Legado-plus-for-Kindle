#!/usr/bin/env python3
"""Offline synthetic loader tests. Feed only fixed replies to the helper.

    python3 -B tests/browser_resources_replay.py [--port 4872]
"""
import argparse
from pathlib import Path

from browser_bundle_replay import KEY, outcome, payload, runner
from form_js_replay import frame


SETUP = """
    const live = document.scripts, first = document.currentScript;
    const make = id => {
        const tag = document.createElement("script");
        tag.id = id;
        tag.src = "/" + id + ".js";
        tag.setAttribute("data-chunk", "bundle:" + id);
        return tag;
    };
    const a = make("alpha");
"""
INSERT = "first.parentNode.insertBefore(a, first);"
REQUEST = b'KLS1["/alpha.js","",false]'


def samples():
    yield "UTF-8 bytes and partial write", True, r"""
        const enc = new TextEncoder(), dec = new TextDecoder(" UTF8 ");
        const text = "A\u0000é书📖\ud800";
        const raw = enc.encode(text);
        if (window.TextEncoder !== TextEncoder || self.TextDecoder !== TextDecoder ||
            enc.encoding !== "utf-8" || dec.encoding !== "utf-8" || dec.ignoreBOM || dec.fatal ||
            enc.encode().length || dec.decode() !== "" || !(raw instanceof Uint8Array) ||
            raw.join() !== "65,0,195,169,228,185,166,240,159,147,150,239,191,189" ||
            dec.decode(raw.buffer) !== "A\u0000é书📖\ufffd") throw Error();
        const target = new Uint8Array(8).fill(42);
        const result = enc.encodeInto("📖书",target.subarray(1,7));
        if (result.read !== 2 || result.written !== 4 ||
            target.join() !== "42,240,159,147,150,42,42,42" ||
            dec.decode(new DataView(target.buffer,1,4)) !== "📖") throw Error();
    """, []
    yield "UTF-8 BOM and malformed sequences", True, r"""
        const dec = new TextDecoder(), strict = new TextDecoder("utf-8", {fatal:true,ignoreBOM:true});
        const bytes = new Uint8Array([0,239,187,191,65,0]).subarray(1,5);
        if (!strict.fatal || !strict.ignoreBOM || dec.decode(bytes) !== "A" ||
            strict.decode(bytes,{stream:false}) !== "\ufeffA") throw Error();
        for (const [raw,want] of [[[224,128,128],"���"], [[237,160,128],"���"],
                [[244,144,128,128],"����"], [[226,130,65],"�A"], [[240,159,147],"�"]]) {
            const chunk = new Uint8Array(raw);
            if (dec.decode(chunk) !== want) throw Error();
            try { strict.decode(chunk); } catch (e) { if (e instanceof TypeError) continue; }
            throw Error();
        }
        for (const test of [() => new TextDecoder("gbk"), () => dec.decode(bytes,{stream:true}),
                            () => dec.decode({byteLength:1})]) {
            try { test(); } catch (e) { if (e instanceof RangeError || e instanceof TypeError) continue; }
            throw Error();
        }
    """, []
    for name, code in [
        ("encoded byte limit", 'new TextEncoder().encode("书".repeat(1366));'),
        ("decoder view limit", '''const bytes = new Uint8Array(4097);
            Object.defineProperty(bytes,"byteLength",{value:1});
            new TextDecoder().decode(bytes);'''),
    ]:
        yield name, False, "try {" + code + "} catch (_) {}", []
    # Two consumers subscribe to one pending tag. There must be exactly
    # one request, one evaluation, and two different completion callbacks.
    yield "shared pending tag", True, SETUP + INSERT + """
        const seen = [];
        function subscribe() {
            const tag = document.head.querySelector('script[src="/alpha.js"]');
            if (tag !== a || !tag.isConnected || live.namedItem('alpha') !== tag ||
                document.getElementById('alpha') !== tag || document.querySelector('script#alpha') !== tag ||
                document.querySelector('script[data-chunk="bundle:alpha"]') !== tag ||
                document.querySelector('script[src="/ALPHA.js"]') !== null) throw Error();
            tag.addEventListener("load", function(e) {
                if (document.currentScript !== null || e.target !== a || this !== a) throw Error();
                seen.push("load");
            }, {once:true});
        }
        subscribe();
        subscribe();
        const copy = document.querySelectorAll('script[src="/alpha.js"]');
        a.onload = () => {
            a.remove();
            if (a.isConnected || live.namedItem('alpha') || document.getElementById('alpha') ||
                document.querySelector('script[src="/alpha.js"]') || copy.item(0) !== a ||
                seen.join() !== "run,load,load" || live[0] !== first) throw Error();
        };
    """, [(REQUEST, """if (document.currentScript !== a || live[0] !== a) throw Error();
        seen.push("run");""")]
    yield "eight deferred chunks", True, SETUP + """
        let runs=0,loads=0;
        for(let i=0;i<8;i++){
            const script=make('chunk'+i);
            script.onload=()=>{if(runs!==++loads)throw Error();};
            document.head.appendChild(script);
        }
        window.onload=()=>{if(loads!==8||live.length!==10)throw Error();};
    """, [(f'KLS1["/chunk{i}.js","",false]'.encode(), f"if(runs++!=={i})throw Error();")
          for i in range(8)]
    yield "stylesheet error without network", True, """
        const link=document.createElement('link');
        link.rel='stylesheet'; link.type='text/css'; link.href='/reader.css';
        let handled=false;
        link.onload=()=>{throw Error();};
        link.onerror=e=>{
            if(e.type!=='error'||e.target!==link||link.parentNode!==document.head)throw Error();
            link.onerror=link.onload=null;
            link.parentNode.removeChild(link);
            handled=true;
        };
        document.head.appendChild(link);
        if(document.getElementsByTagName('link')[0]!==link)throw Error();
        setImmediate(()=>{if(!handled||document.getElementsByTagName('link').length)throw Error();});
    """, []
    # A second insertion before the first changes document order only.
    yield "insertion and evaluation order", True, SETUP + INSERT + """
        const b = make("beta");
        b.crossOrigin = "anonymous";
        if (document.head.insertBefore(b, a) !== b) throw Error();
        const copy = document.head.querySelectorAll("script");
        if (copy.length !== 3 || copy.item(0) !== b || copy[1] !== a || copy[2] !== first ||
            document.querySelector("script") !== b) throw Error();
        a.onload = () => a.remove();
        b.onload = () => {
            b.remove();
            if (live.length !== 2 || live[0] !== first || copy[0] !== b) throw Error();
        };
    """, [(REQUEST, "if(document.currentScript !== a || live[0] !== b) throw Error();"),
          (b'KLS1["/beta.js","",true]', "if(document.currentScript !== b || live[1] !== first) throw Error();")]
    for label, code in [
        ("forged anchor", "document.head.insertBefore(a, {});"),
        ("detached anchor", "document.head.insertBefore(a, make('detached'));"),
        ("static removal", "first.remove();"),
        ("pending removal", INSERT + "a.remove();"),
        ("pending mutation", INSERT + "a.src='/other.js';"),
        ("selector outside script nodes", "document.head.querySelector('script[src=\"/alpha.js\"],input');"),
        ("ninth tag", "for(let i=0;i<9;i++)document.head.append(make('item'+i));"),
        ("invalid stylesheet", "const l=document.createElement('link');l.rel='preload';"),
        ("unhandled stylesheet", """const l=document.createElement('link');
            l.rel='stylesheet';l.href='/login.css';document.head.append(l);"""),
        ("credentialed request", "a.crossOrigin='use-credentials';" + INSERT),
    ]:
        yield label, False, SETUP + code, []


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, choices=(4872, 4890, 4892), help="already running local QEMU guest")
    cli.add_argument("--key", type=Path, default=KEY)
    args = cli.parse_args()
    failed = False
    with runner(args.port, args.key) as execute:
        if outcome(*execute(payload([], {}))) != "sentinel-ok":
            cli.error("isolated KLW2 control failed")
        for name, valid, code, jobs in samples():
            data = payload([None], {None: code})
            replies = b"".join(frame(js.encode()) for _, js in jobs)
            requests = b"".join(frame(request) for request, _ in jobs)
            status, raw = execute(data + replies)
            if valid:
                ok = raw.startswith(requests) and outcome(status, raw[len(requests):]) == "sentinel-ok"
            else:
                ok = status == 1 and not raw
            print(name, "PASS" if ok else "FAIL", flush=True)
            failed |= not ok
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
