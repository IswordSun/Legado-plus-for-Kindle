// Run with node tests/form_dom.js. Only this test's own fixture scripts run.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const dom = fs.readFileSync(path.join(__dirname, "../native/form_js/dom.js"), "utf8");
const fixture = fs.readFileSync(path.join(__dirname, "site_cookie_replay.py"), "utf8")
    .match(/ENGINE_LOGIN = '''[\s\S]*?<script>([\s\S]*?)<\/script>/)[1];

const page = {
    origin:"https://books.example.invalid:8443", host:"books.example.invalid:8443",
    protocol:"https:", hostname:"books.example.invalid", port:"8443", pathname:"/main/login",
    search:"?private", hash:"#private", href:"https://books.example.invalid:8443/main/login?private#private"
};
async function run(script, mounts = [], responses = [], location = page, extra = {}) {
    const context = vm.createContext({__mounts:mounts, __loginLocation:location, ...extra},
        {codeGeneration:{strings:false, wasm:false}, microtaskMode:"afterEvaluate"});
    const evaluate = code => vm.runInContext(code, context, {timeout:200});
    evaluate(dom);
    for (const part of Array.isArray(script) ? script : [script]) evaluate(part);
    evaluate("__finishForm()");
    for (const [path, value] of responses) {
        assert.equal(evaluate("__nextJSON()"), path);
        evaluate("__replyJSON(" + JSON.stringify(JSON.stringify(value)) + ")");
    }
    return evaluate("__formHTML()");
}

async function imagePanels() {
    const panel = script => run(script, ["gallery"], [], page, {
        __loginPanel:true, __loginData:[["assets", '["/page.png?a=1&b=2","/bookmark.png"]']]
    });
    const build = [
        'if (typeof __loginPanel !== "undefined" || location.hash || location.search) throw Error();',
        'const urls = JSON.parse(document.getElementById("assets").textContent);',
        'const gallery = document.querySelector("#gallery");',
        'gallery.innerHTML = " <main><section class=\'page\'></section></main> ";',
        'const base = new window.Image(); base.alt = "页 & 纸"; base.src = urls[0];',
        'gallery.appendChild(base);',
        'window.onload = () => setTimeout(() => {',
        '  const bookmark = new Image(); bookmark.src = urls[1]; gallery.append(bookmark);',
        '}, 1);'
    ].join("\n");
    assert.equal(await panel(build), '<img src="/page.png?a=1&amp;b=2" alt="页 &amp; 纸"><img src="/bookmark.png">');
    const single = '<img src="/page.png">';
    const draw = markup => "document.write(" + JSON.stringify(markup) + ");";
    assert.equal(await panel(draw(single)), single);
    assert.equal(await panel(draw("<section></section>")), "");
    await assert.rejects(run("globalThis.__loginPanel=true;" + draw(single)), /unsupported form/);
    for (const bad of [
        single.repeat(3), single + "text", "<img>", '<img alt="missing path">',
        ...["", "page.png", "//other.invalid/p", "https://other.invalid/p", "data:x",
            "/a//b", "/a\\b", "/a#b", "/a\nb", "/a b", "/" + "x".repeat(1024)]
            .map(src => '<img src="' + src + '">')
    ]) await assert.rejects(panel(draw(bad)), /unsupported form/);
    for (const bad of [
        "fetch('/config')", "window.fetch('/send', {method:'POST'})", "new XMLHttpRequest()",
        "void document.cookie", "document.cookie='a=b'", "new FormData()", "void window.parent",
        "window.postMessage('hello','*')", "parent.postMessage('hello','*')",
        "window.addEventListener('message',()=>{})", "document.createElement('form')",
        "const img=new Image();img.onload=()=>{}", "const img=new Image();img.className='test'",
        draw('<img src="/a" onerror="bad()">'), draw('<iframe src="/page">')
    ]) assert.equal(await panel(draw(single) + "try {" + bad + "} catch (_) {}"), "", bad);
}

function canvasPanels() {
    const target = "https://reader.example.invalid:8443";
    const open = (extra = {}) => {
        const context = vm.createContext({
            __mounts:["drawing"], __loginLocation:page,
            __loginPanel:true, __parentOrigin:target, ...extra
        },{codeGeneration:{strings:false, wasm:false}, microtaskMode:"afterEvaluate"});
        const evaluate = code => vm.runInContext(code, context, {timeout:200});
        evaluate(dom);
        return evaluate;
    };
    const post = 'parent.postMessage({type:"ready"}, "' + target + '");';
    const build = [
        'if (parent !== window.parent || typeof __parentOrigin !== "undefined") throw Error();',
        'const c = document.createElement("canvas");',
        'c.width = 101; c.setAttribute("height", "24");',
        'document.getElementById("drawing").appendChild(c);',
        'const ctx = c.getContext("2d");',
        'if (ctx.canvas !== c || c.getContext("2d") !== ctx) throw Error();',
        'window.onmessage = function(e) {',
        '    if (this !== window || e.type !== "message" || e.source !== parent ||',
        '        e.origin !== "' + target + '" || e.data.type !== "init" || e.data.value !== 50) throw Error();',
        '    ctx.fillStyle = "#666666"; ctx.fillRect(-1, -2, 8, 5);',
        '    ctx.strokeStyle = "black"; ctx.strokeRect(20, 2, 40, 11);',
        '    c.oninput = e => ctx.clearRect(e.value, 23, 12, 2);',
        '};',
        'for (const name of ["pointerdown","pointermove","pointercancel","pointerup"]) {',
        '    c.addEventListener(name,function(e) {',
        '        if (this !== c || e.target !== c || e.type !== name || e.offsetX !== e.clientX ||',
        '            e.value !== e.offsetX || "timeStamp" in e || "screenX" in e) throw Error();',
        '        ctx.fillStyle = e.buttons ? "#333" : "rgb(128,128,128)";',
        '        ctx.fillRect(e.offsetX, 10, 2, 6);',
        '    });',
        '}'
    ].join("\n");
    const session = (extra = "") => {
        const ev = open();
        ev(build + extra + post);
        ev("__finishForm()");
        assert.equal(ev("__nextJSON()"), "-");
        assert.equal(ev("__cookieWrite()"), "!");
        assert.equal(ev("__panelAssets()"), "-");
        assert.equal(ev("__formHTML()"), "KLR1"+target);
        return data => {
            const frame = ev("__panelEvent(" + JSON.stringify(JSON.stringify(data)) + ")");
            assert.equal(frame.slice(0,4), "KLD1");
            const {width,height,ops} = JSON.parse(frame.slice(4));
            assert.equal(width,101);
            assert.equal(height,24);
            return ops;
        };
    };
    const init = {type:"init",min:0,max:100,step:5,value:50};
    const messages = open();
    messages(build.split("window.onmessage")[0] + `
        const order = [];
        let initial;
        const removed = () => { throw Error("removed"); };
        const followup = {
            handleEvent(event) {
                if (this !== followup || event.data.type !== "update" || event.data.action !== "input" ||
                    event.data.value !== 75 || event.target !== window || event.origin !== "${target}" ||
                    event.source !== parent || event.currentTarget !== window) throw Error();
                order.push("followup");
                event.stopImmediatePropagation();
            }
        };
        const once = {
            handleEvent(event) {
                if (this !== once || !(event instanceof window.MessageEvent) ||
                    MessageEvent !== window.MessageEvent || Object.prototype.toString.call(event) !== "[object MessageEvent]" ||
                    event.type !== "message" || event.data.type !== "init" || event.data.value !== 50 ||
                    event.eventPhase !== 2 || event.target !== window || event.currentTarget !== window ||
                    event.composedPath().length !== 1 || event.composedPath()[0] !== window ||
                    event.source !== parent || event.origin !== "${target}" || event.ports.length ||
                    event.lastEventId !== "" || event.bubbles || event.cancelable || event.isTrusted ||
                    !Object.isFrozen(event) || !Object.isFrozen(event.data) || !Object.isFrozen(event.ports))
                    throw Error();
                event.preventDefault();
                if (event.defaultPrevented) throw Error();
                initial = event;
                order.push("capture");
                window.removeEventListener("message", removed, {capture:false});
                window.addEventListener("message", followup, {once:true, passive:true});
                window.addEventListener("message", () => order.push("tail"));
            }
        };
        addEventListener("message", function(event) {
            if (this !== window || event !== initial) throw Error();
            order.push("normal");
        }, {once:true, capture:false, passive:false});
        window.onmessage = removed;
        window.addEventListener("message", removed);
        addEventListener("message", once, {capture:true, once:true, passive:true});
        addEventListener("message", once, true);
        addEventListener("message", once, false);
        removeEventListener("message", once, {capture:false, passive:true});
        onmessage = function() {
            order.push("property");
            if (order.length > 3) window.onmessage = null;
        };
        parent.postMessage({type:"ready", updates:true}, {targetOrigin:"${target}"});
        if (order.length) throw Error();
    `);
    messages("__finishForm()");
    assert.equal(messages("__panelAssets()"), "-");
    assert.equal(messages("__formHTML()"), "KLR1"+target);
    assert.equal(messages("order.length"), 0);
    const dispatch = data => messages("__panelEvent(" + JSON.stringify(JSON.stringify(data)) + ")");
    dispatch(init);
    assert.equal(messages("order.join()"), "capture,normal,property");
    assert.equal(messages("initial.currentTarget === null && initial.eventPhase === 0 && !initial.composedPath().length"), true);
    dispatch({type:"input", value:75});
    assert.equal(messages("order.join()"), "capture,normal,property,property,followup");
    dispatch({type:"input", value:80});
    assert.equal(messages("order.join()"), "capture,normal,property,property,followup,tail");
    const slots = open();
    slots(build + `
        const duplicate = () => {};
        addEventListener("message", duplicate);
        for (let i=0; i<7; i++) addEventListener("message", () => {});
        addEventListener("message", duplicate, {once:true});
    `);
    assert.throws(() => slots('addEventListener("message", duplicate, true)'), /unsupported form/);
    const draw = session();
    assert.deepEqual(draw(init), [[0,0,7,3,102], [20,2,40,1,0], [20,2,1,11,0],
        [20,12,40,1,0], [59,2,1,11,0]]);
    assert.deepEqual(draw({type:"pointerdown", value:0}), [[0,10,2,6,51]]);
    assert.deepEqual(draw({type:"pointermove", value:100}), [[100,10,1,6,51]]);
    assert.deepEqual(draw({type:"pointercancel", value:50}), [[50,10,2,6,128]]);
    draw({type:"pointerdown", value:25});
    assert.deepEqual(draw({type:"pointerup", value:80}), [[80,10,2,6,128]]);
    assert.deepEqual(draw({type:"input", value:95}), [[95,23,6,1,255]]);
    const animated = session(`
        const skipped = requestAnimationFrame(() => { throw Error(); });
        window.cancelAnimationFrame(skipped);
        window.requestAnimationFrame(function(first) {
            if (this !== window || !Number.isFinite(first)) throw Error();
            ctx.fillRect(1,1,2,2);
            requestAnimationFrame(next => {
                if (next <= first) throw Error();
                ctx.clearRect(3,3,2,2);
            });
        });
    `);
    assert.deepEqual(animated(init).at(-1), [1,1,2,2,102]);
    assert.deepEqual(animated({type:"input",value:95}), [[95,23,6,1,255],[3,3,2,2,255]]);
    assert.deepEqual(animated({type:"input",value:30}), [[30,23,12,1,255]]);
    for (const invalid of [
        init, {type:"pointerup", value:25}, {type:"input", value:17}, {type:"input", value:105},
        {type:"click", value:10}, {type:"input", value:10, extra:"ignored"}
    ]) {
        const step = session();
        step(init);
        assert.throws(() => step(invalid), /unsupported form/);
    }
    for (const invalid of [
        post.replace(target,"*"), post.replace(target,page.origin), post.replace("ready","submit"),
        post.replace("ready\"", "ready\", value:1"), post+post, "void parent.document",
        "void window.parent.location", "void document.cookie", "fetch('/private')",
        "new MessageEvent('message')", "window.dispatchEvent({type:'message'})",
        "addEventListener('message', {handleEvent:42})",
        "addEventListener('message',()=>{}, {signal:true})",
        "addEventListener('message',()=>{}, {get capture(){return true}})",
        "removeEventListener('message',()=>{}, {capture:1})",
        'parent.postMessage({type:"ready"},{get targetOrigin(){return "' + target + '"}})',
        'parent.postMessage({type:"ready"},{targetOrigin:"' + target + '"},[])',
        'document.createElement("canvas")', 'c.getContext("webgl")', 'void ctx.getImageData',
        'c.width = 513', 'ctx.fillStyle = "#ff0000"', 'for(let i=0;i<=128;i++)ctx.fillRect(0,0,1,1)',
        'for(let i=0;i<9;i++)requestAnimationFrame(()=>{})', 'ctx.unknown = 42'
    ]) assert.throws(() => open()(build + invalid), /unsupported form/, invalid);
    for (const origin of [page.origin, "http://reader.example.invalid", target+"/path", "*"])
        assert.throws(() => open({__parentOrigin:origin}), /unsupported form/);
    for (const extra of [{__loginPanel:false}, {__parentOrigin:undefined}]) {
        assert.throws(() => open(extra)('document.createElement("canvas")'), /unsupported form/);
    }
    const image = 'document.write(\'<img src="/page.png">\');';
    const inert = open();
    inert(image+"__finishForm()");
    assert.equal(inert("__panelAssets()"), "-");
    assert.equal(inert("__formHTML()"), '<img src="/page.png">');
    for (const invalid of ["void window.parent.document", post.replace("ready","save")]) {
        assert.throws(() => open()(image+invalid), /unsupported form/);
    }
    const mixed = open();
    mixed(build + post + image);
    mixed("__finishForm()");
    assert.throws(() => mixed("__formHTML()"), /unsupported form/);

    const pictures = `
        const c = document.createElement("canvas"), a = new Image(), b = document.createElement("img");
        c.width = 100; c.height = 66;
        document.getElementById("drawing").appendChild(c);
        const ctx = c.getContext("2d");
        const sequence = [];
        b.src = "/cover.png";
        a.setAttribute("src", "/page.jpg");
        if (a.complete || b.complete || a.width || b.naturalHeight || a.src !== "/page.jpg") throw Error();
        b.onload = function(e) {
            if (this !== b || e.target !== b || e.type !== "load" || !b.complete ||
                b.naturalWidth !== 40 || b.naturalHeight !== 60) throw Error();
            sequence.push("cover");
            ctx.drawImage(b, -10, 2);
        };
        a.addEventListener("load", function(e) {
            if (this !== a || !a.complete || a.width !== 36 || a.height !== 48) throw Error();
            sequence.push("page");
            ctx.drawImage(a, 21, 7, 36, 22);
        });
        const removed = () => { throw Error(); };
        window.addEventListener("message", removed);
        removeEventListener("message", removed);
        addEventListener("message", function(e) {
            if (e.data.type !== "init" || sequence.join("-") !== "cover-page") throw Error();
            ctx.drawImage(b, 5, 6, 17, 23, 76, -2, 43, 30);
        }, {once:true});
        window.addEventListener("message", function handler(e) {
            if (e.source !== parent || e.origin !== "${target}" || this !== window) throw Error();
            if (e.data.type === "init") return;
            if (e.data.type !== "update" || e.data.action !== "input" || e.data.value !== 25 ||
                !Object.isFrozen(e.data) || Object.keys(e.data).length !== 3) throw Error();
            ctx.drawImage(a, e.data.value, 1);
            window.removeEventListener("message", handler);
        });
        parent.postMessage({type:"ready",updates:true}, {targetOrigin:"${target}"});
    `;
    const assetSession = (script = pictures) => {
        const ev = open();
        ev(script);
        ev("__finishForm()");
        assert.deepEqual(JSON.parse(ev("__panelAssets()")), ["/cover.png", "/page.jpg"]);
        return ev;
    };
    const dimensions = '__panelLoaded("[[40,60],[36,48]]")';
    const live = assetSession();
    live(dimensions);
    assert.equal(live("__formHTML()"), "KLR1"+target);
    const send = data => JSON.parse(live("__panelEvent(" + JSON.stringify(JSON.stringify(data)) + ")").slice(4)).ops;
    assert.deepEqual(send(init), [
        [0,0,0,40,60,-10,2,40,60], [1,0,0,36,48,21,7,36,22], [0,5,6,17,23,76,-2,43,30]
    ]);
    assert.deepEqual(send({type:"input",value:25}), [[1,0,0,36,48,25,1,36,48]]);
    assert.deepEqual(send({type:"input",value:45}), []);
    for (const extra of [
        "__panelAssets()", "__formHTML()", 'ctx.drawImage(a,0,0)', 'new Image().src="/late.png"',
        '__panelLoaded("[[40,60]]")', '__panelLoaded("[[513,60],[36,48]]")',
        '__panelLoaded("[[40,60],[36,48.1]]")', '__panelLoaded("[[40,60],[36,0]]")',
        dimensions + ";" + dimensions
    ]) assert.throws(() => assetSession()(extra), /unsupported form/, extra);
    for (const args of ["a,2", "a,0.3,4", "b,0,0,0,60", "a,0,0,37,48,0,0,10,10",
                        "a,-1,2,10,10,10,10,10,10", "a,65537,0", "c,0,0", "{},0,0"])
        assert.throws(() => assetSession()(dimensions + ";ctx.drawImage(" + args + ")"), /unsupported form/, args);
    for (const invalid of [
        pictures.replaceAll("/page.jpg", "//other.invalid"),
        pictures + 'new Image().src="/third.png"',
        pictures + 'document.getElementById("drawing").appendChild(b)',
        pictures.replace('targetOrigin:"'+target+'"', 'targetOrigin:"*"'),
        pictures.replace('targetOrigin:', 'transfer:[],targetOrigin:'),
        pictures.replace('updates:true','updates:1'), pictures.replace('updates:true','updates:true,token:"x"')
    ]) assert.throws(() => assetSession(invalid), /unsupported form/);
}

async function responseEvents(form) {
    const scripts = `
        const log = [];
        const stale = () => { throw Error("removed listener"); };
        document.onreadystatechange = stale;
        document.onreadystatechange = function(e) {
            if (this !== document || e.target !== document || e.currentTarget !== document ||
                e.type !== "readystatechange") throw Error("ready event");
            log.push(document.readyState);
            if (document.readyState === "complete")
                window.addEventListener("load", () => log.push("load"));
        };
        document.addEventListener("readystatechange", stale);
        document.removeEventListener("readystatechange", stale);
        document.addEventListener("readystatechange", () => log.push("once"), {once:true});
        document.addEventListener("DOMContentLoaded", () => log.push("dom"));
        window.onload = () => fetch("/config").then(async r => {
            if (r.bodyUsed || r.redirected || r.type !== "basic" || !r.ok || r.status !== 200 ||
                !r.headers.has("CONTENT-TYPE") || r.headers.get("Content-Type") !== "application/json" ||
                r.headers.has("set-cookie") || r.headers.get("Authorization") !== null) throw Error("headers");
            const copy = r.clone(), text = copy.clone();
            const pending = r.json();
            if (!r.bodyUsed || copy.bodyUsed) throw Error("bodyUsed");
            const json = await pending;
            json.nested.key = "modified";
            if ((await copy.json()).nested.key !== "original" ||
                JSON.parse(await text.text()).nested.key !== "original") throw Error("clone");
            const xhr = new XMLHttpRequest();
            if (xhr.readyState !== XMLHttpRequest.UNSENT || xhr.getResponseHeader("Content-Type") !== null)
                throw Error("unexpected initial state");
            const trace = function(e) {
                if (this !== xhr || e.currentTarget !== xhr || e.target !== xhr) throw Error("target");
                if (xhr.readyState === xhr.HEADERS_RECEIVED &&
                    (xhr.getResponseHeader("Content-Type") !== "application/json" ||
                     xhr.getAllResponseHeaders() !== "content-type: application/json\\r\\n" ||
                     xhr.getResponseHeader("Set-Cookie") !== null)) throw Error("raw headers");
                log.push(xhr.readyState);
            };
            xhr.addEventListener("readystatechange", trace);
            xhr.addEventListener("readystatechange", trace);
            xhr.addEventListener("readystatechange", () => log.push("once"), {once:true});
            xhr.open("GET", json.path);
            xhr.onloadstart = () => log.push("start");
            xhr.onload = stale;
            xhr.addEventListener("load", () => {
                xhr.removeEventListener("load", stale);
                xhr.addEventListener("load", stale);
                log.push("second");
            });
            xhr.addEventListener("load", stale);
            xhr.onload = () => log.push("first");
            xhr.addEventListener("loadend", () => {
                if (log.join() !== "interactive,once,dom,complete,load,1,once,start,2,3,4,first,second" ||
                    xhr.readyState !== XMLHttpRequest.DONE || xhr.status !== 200 ||
                    xhr.response !== xhr.responseText) throw Error("order");
                document.body.innerHTML = JSON.parse(xhr.responseText).markup;
            });
            xhr.send(null);
        });`;
    const replies = [["/config", {nested:{key:"original"}, path:"/fields"}], ["/fields", {markup:form}]];
    assert.equal(await run(scripts, [], replies), form);
    assert.equal(await run([scripts, "__beginDeferred()"], [], replies), form);
    for (const invalid of ["r.json(); r.clone()", "r.text(); r.json()",
                           "r.clone().clone().clone()", "r.headers.set('a', 'b')"]) {
        const script = fixture + "\nfetch('/config').then(r => {try {" + invalid + "} catch (_) {}});";
        assert.equal(await run(script, [], replies.slice(0,1)), "", invalid);
    }
}

async function fragmentForms() {
    const build = `
        const root = document.getElementById('app');
        root.innerHTML = '<span id="placeholder">Loading</span>';
        const fragment = document.createDocumentFragment();
        const form = document.createElement('form');
        form.method = 'post';
        const field = document.createElement('input');
        field.name = 'user';
        const button = document.createElement('button');
        const text = document.createTextNode('before');
        if (form.nodeType !== 1 || form.tagName !== 'FORM' || text.nodeType !== 3 ||
            fragment.nodeType !== 11 || button.appendChild(text) !== text) throw Error();
        form.append(field, button);
        fragment.append(' ', form);
        root.replaceChildren(fragment);
        if (document.getElementById('placeholder') || root.appendChild(fragment) !== fragment) throw Error();
        fragment.append(' & finish');
        button.append(fragment);
        text.nodeValue = '<login>';
        if (text.data !== text.textContent || text.data !== '<login>') throw Error();
    `;
    const result = '<form method="post"><input name="user"><button>&lt;login&gt; &amp; finish</button></form>';
    assert.equal(await run(build, ['app']), result);
    assert.equal(await run(build + 'root.textContent=""; root.append(form);', ['app']), result);
    assert.equal(await run(build + 'root.innerHTML="<div></div>";root.replaceChildren(form);', ['app']), result);
    const handler = `form.onsubmit = e => {
        e.preventDefault();
        fetch('/accept',{method:'POST',body:new URLSearchParams(new FormData(e.target))});
    };`;
    assert.equal(await run(build + handler, ['app']), result.replace('post"', 'post" action="/accept"'));
    assert.equal(await run(build + handler + 'root.innerHTML=' + JSON.stringify(result), ['app']), '');
    assert.equal(await run(build + handler.replace('e.preventDefault();',
        'try {root.replaceChildren(form)} catch (_){} e.preventDefault();'), ['app']), '');
    for (const bad of [
        'fragment.append(fragment)', 'fragment.append(root);',
        'const c=document.createElement("div");fragment.append(c);c.append(fragment)',
        'form.replaceChildren(root)', 'form.append(text)', 'fragment.appendChild(document.body)',
        'field.append(document.createTextNode("x"))', 'void field.value', 'text.innerHTML="<b>"',
        'fragment.innerHTML="<input>"', 'document.createElement("#text")', 'button.nodeType=3',
        'root.replaceChildren({nodeType:11})', 'window.nodes=[fragment]',
        'for(let i=0;i<128;i++) document.createTextNode("x")',
        'for(let i=0;i<128;i++) document.createDocumentFragment()'
    ]) assert.equal(await run(build + 'try {' + bad + '}catch (_){}', ['app']), '', bad);
    for (const bad of ['root.replaceChildren()', 'document.createDocumentFragment()', 'document.createTextNode("x")'])
        await assert.rejects(run('const root=document.body;' + bad, [], [], page, {__loginPanel:true}), /unsupported form/);
}

async function pageRuntime(login) {
    const epoch = Date.UTC(2024, 0, 1), hour = "Mon, 01 Jan 2024 01:00:00 GMT";
    const env = {__loginRuntime:[epoch,[0, 2**53-1]], __loginCookies:["/main/login",[]]};
    const runtime = scripts => run(scripts, ["app"], [], page, env);
    assert.equal(await runtime([
        `if (typeof __loginRuntime !== "undefined" || Date !== window.Date ||
            Date.now() !== ${epoch} || new Date().getTime() !== performance.timeOrigin ||
            !(new Date() instanceof Date) || Date.parse("${hour}") !== Date.now()+3600000 ||
            Math.random() !== 0 || window.Math.random() !== 1-2**-53) throw Error();
         window.widget = { view: { mount(el, part) { el.replaceChildren(part); } } };`,
        `let order = "";
         const cancel = requestAnimationFrame(() => {throw Error()});
         window.cancelAnimationFrame(cancel);
         setTimeout(() => { order += "t"; }, 5);
         window.requestAnimationFrame(t => {
            if (order !== "t" || t !== 16 || t !== performance.now() ||
                Date.now() !== ${epoch}+16 || widget !== window.widget) throw Error();
            const fragment = document.createDocumentFragment();
            fragment.appendChild(form);
            widget.view.mount(document.getElementById("app"), fragment);
         });`,
        fixture.replace('document.body.appendChild(form);', '')
    ]), login);
    const old = "Thu, 01 Jan 1970 00:00:00 GMT";
    assert.equal(await runtime(`
        document.cookie = 'view=first; Expires=${hour}';
        if (document.cookie !== 'view=first') throw Error();
        document.cookie = 'view=; Expires=${old}';
        if (document.cookie) throw Error();
        document.cookie = 'view=last; Max-Age=60; Expires=${old}';
        if (document.cookie !== 'view=last') throw Error();
        document.cookie = 'view=; Expires=${hour}; Max-Age=0';
        if (document.cookie) throw Error();
    ` + fixture), login);
    for (const script of [
        "Math.random();Math.random();Math.random()", "requestAnimationFrame('load')",
        "window.widget={then(){}}", "window.widget={get x(){return 1}}",
        "window.widget=[()=>1]", "window.widget={};widget.a=document.body;void window.widget",
        "window.widget={};widget=()=>1", "window.onclick=()=>1", "window.fetch={}",
        "window.widget={};for(let i=0;i<9;i++) widget['m'+i]=()=>1;void window.widget",
        "document.cookie='x=y; Expires=Tue, 01 Jan 2024 01:00:00 GMT'",
        "document.cookie='x=y; Expires=never'",
        "document.cookie='x=y; Expires=" + hour + "; expires=" + hour + "'"
    ]) assert.equal(await runtime(fixture + "try {" + script + "} catch (_) {}"), "", script);
    await assert.rejects(runtime(fixture + "window.widget={};widget.a=document.body"), /unsupported form/);
}

async function jsonScripts(login) {
    const raw = '  {"modules":["<form>","a&amp;b"]}\n';
    const extra = {__loginData:[["moduleData", raw], ["next.item:2", "{}"]]};
    const test = code => run(fixture + "\n" + code, ["mount"], [], page, extra);
    assert.equal(await test(`
        const data = document.getElementById("moduleData");
        const all = document.querySelectorAll('script[type="application/json"]');
        if (!data || data.nodeName !== "SCRIPT" || data.tagName !== "SCRIPT" || data.nodeType !== 1 ||
            data.id !== "moduleData" || data.getAttribute("ID") !== data.id ||
            data.getAttribute("type") !== "application/json" || !data.hasAttribute("type") ||
            data.src || data.nonce || data.getAttribute("nonce") !== null || data.hasAttribute("src") ||
            data.innerHTML !== ${JSON.stringify(raw)} || data.text !== data.innerHTML ||
            data.textContent !== data.text || JSON.parse(data.text).modules[1] !== "a&amp;b")
            throw Error();
        for (const selector of ["#moduleData", "script#moduleData", "script[id=moduleData]",
                                'SCRIPT[ID = "moduleData"]', "script[id='moduleData']",
                                "script[type='application/json']"]) {
            if (document.querySelector(selector) !== data) throw Error();
        }
        if (!Object.isFrozen(all) || all.length !== 2 || all.item(0) !== data ||
            all[1] !== document.querySelector('script[id="next.item:2"]') || all.item(2) !== null ||
            document.querySelectorAll("script#moduleData")[0] !== data ||
            document.querySelector("script#mount") !== null || document.querySelector("script#moduledata") !== null ||
            document.querySelectorAll('script[id="absent"]').length || document.scripts.length ||
            typeof __loginData !== "undefined") throw Error();
    `), login);
    for (const bad of [
        "data.text = ''", "data.innerHTML = '<div>'", "data.id = 'other'", "data.src = '/other.js'",
        "document.body.append(data)", "document.head.appendChild(data)",
        "document.querySelector('script[nonce]')", "document.querySelectorAll('script[src]')",
        "document.querySelector('script#moduleData,form')", "document.querySelector('script[id*=module]')"
    ]) assert.equal(await test("const data=document.querySelector('script#moduleData');try{" +
        bad + "}catch(_){}"), "", bad);
    for (const bad of ["document.querySelector('script#moduleData')", "document.getElementById('moduleData').innerHTML"])
        await assert.rejects(run(bad, [], [], page, {...extra, __loginPanel:true}), /unsupported form/);
}

function dynamicScripts(login) {
    // Mirror the helper's separate evaluations, including its form-only
    // build. All returned script bodies are local test constants.
    function session(panel = false, metadata, page) {
        const context = vm.createContext({__mounts:[], __loginPanel:panel, __loginScripts:metadata, __loginLocation:page},
            {codeGeneration:{strings:false, wasm:false}, microtaskMode:"afterEvaluate"});
        const ev = code => vm.runInContext(code, context, {timeout:200});
        ev(panel ? dom : dom.replace(/\/\/ @panel-start[\s\S]*?\/\/ @panel-end/, "const parent = null;"));
        return ev;
    }
    const sri = "sha256-" + "A".repeat(43) + "=";
    const setup = 'const s = document.createElement("script"); s.src="/first.js";';
    const insert = "document.head.appendChild(s)";
    const metadata = [
        ["", false, false, ""],
        ["https://cdn.example.invalid/a.js?hidden#private", false, true, "app-42"],
        ["https://cdn.example.invalid/late.js", true, false, ""]
    ];
    const mixed = session(false, [metadata[2], metadata[1], metadata[0]],
        {origin:"https://login.invalid", pathname:"/book/login", protocol:"https:"});
    mixed(`__enterScript(0);
        const live = document.getElementsByTagName("script"), snapshot = document.querySelectorAll("script");
        if (live.length !== 2 || !live[0].defer || document.currentScript !== live.item(1) ||
            document.currentScript.nonce !== "" || live[2] !== undefined || live.item(2) !== null) throw Error();
        __leaveScript(); __enterScript(1);
        if (live.length !== 3 || snapshot.length !== 2 || live[2] !== document.currentScript) throw Error();
        __leaveScript(); __beginDeferred(); __enterScript(2);
        if (document.currentScript !== live[0]) throw Error();
        const relative = document.createElement("script");
        relative.src="../lazy.js";
        if (relative.src !== "https://login.invalid/lazy.js" ||
            relative.getAttribute("src") !== "../lazy.js") throw Error();
        document.head.appendChild(relative);
        if ([...live][3] !== relative || snapshot.length !== 2) throw Error();
        __leaveScript();`);
    const stat = session(false, metadata);
    assert.equal(stat("typeof __loginScripts"), "undefined");
    assert.equal(stat("document.currentScript"), null);
    stat("__enterScript(0)");
    // Node drains microtasks at the end of each evaluation. Mirror the
    // host resetting currentScript immediately before that checkpoint.
    stat(`
        const first = document.currentScript, trace = [];
        if (first.src !== "" || first.async || first.defer || first.hasAttribute("src") ||
            first.getAttribute("src") !== null || first.crossOrigin !== null) throw Error();
        document.addEventListener("readystatechange", () => trace.push(document.currentScript));
        Promise.resolve().then(() => trace.push(document.currentScript));
        __leaveScript();
    `);
    stat("__enterScript(1)");
    stat(`
        const mod = document.currentScript;
        const all = document.scripts;
        if (all.length !== 2 || all[0] !== first || all[1] !== mod || !Object.isFrozen(all) ||
            document.getElementsByTagName("SCRIPT")[1] !== mod ||
            document.getElementsByTagName("head")[0] !== document.head ||
            document.querySelectorAll("script")[1] !== mod ||
            mod.getAttribute("PROJECT-ID") !== "app-42" || !mod.hasAttribute("project-id") ||
            mod.getAttribute("src") !== "https://cdn.example.invalid/a.js" || mod.src !== mod.getAttribute("SRC") ||
            mod.getAttribute("nonce") !== null || mod.hasAttribute("nonce") || mod.hasAttribute("onclick") ||
            mod.getAttribute("__proto__") !== null || mod.crossOrigin !== "anonymous" ||
            mod.getAttribute("crossorigin") !== "anonymous") throw Error();
        queueMicrotask(() => trace.push(document.currentScript));
        __leaveScript();
    `);
    stat("__beginDeferred()");
    stat("__enterScript(2)");
    stat(`
        if (document.readyState !== "interactive" || document.currentScript !== all[2] ||
            !all[2].defer || all[2].getAttribute("defer") !== "" || !all[2].hasAttribute("defer"))
            throw Error();
        ${setup}
        document.getElementsByTagName("head")[0].appendChild(s);
        if (all.length !== 4 || document.scripts.length !== 4 || document.scripts[3] !== s ||
            s.getAttribute("src") !== "/first.js" || !s.hasAttribute("SRC") ||
            s.hasAttribute("async") || !s.async || s.defer) throw Error();
        s.onload = () => trace.push(document.currentScript);
        __leaveScript();
    `);
    stat("__finishForm()");
    assert.equal(stat("__nextJSON()"), '!' + JSON.stringify(["/first.js", "", false]));
    stat(fixture + "\nqueueMicrotask(() => trace.push(document.currentScript)); __leaveScript()");
    stat("__loadedScript()");
    assert.equal(stat("trace.length === 6 && trace.every(x => x === null)"), true);
    assert.equal(stat("__formHTML()"), login);
    for (const bad of [
        "__enterScript(1)", "__enterScript(0);__enterScript(1)", "__leaveScript()",
        "__finishForm()", "document.scripts[1].src='/change.js'",
        "document.scripts[1].setAttribute('project-id', 'change')",
        "document.head.removeChild(document.scripts[1])", "document.scripts[1].onerror=null",
        "document.head.appendChild(document.scripts[1])", "document.body.appendChild(document.scripts[0])",
        "document.scripts[1].onload=()=>{}", "document.querySelectorAll('*')",
        "document.getElementsByTagName('input')"
    ]) {
        const invalid = session(false, metadata);
        if (bad.startsWith("document.")) invalid("__enterScript(0);__leaveScript();__enterScript(1)");
        assert.throws(() => invalid(bad), /unsupported form/, bad);
    }
    for (const bad of ["document.currentScript", "document.scripts",
                       "document.getElementsByTagName('script')", "document.querySelectorAll('script')"])
        assert.throws(() => session(true, metadata)(bad), /unsupported form/, bad);
    const ev = session();
    ev(setup + `
        const log = [];
        document.addEventListener("DOMContentLoaded", () => log.push("DOM"));
        window.onload = () => log.push(document.readyState);
        setTimeout(() => log.push("timer"), 0);
        s.async = false;
        s.integrity = "${sri}";
        s.onload = function(e) {
            if (document.currentScript || this !== s || e.type !== "load" || e.target !== s ||
                e.currentTarget !== s || document.readyState !== "interactive") throw Error();
            log.push("first");
            const next = document.createElement("SCRIPT");
            next.setAttribute("src","https://assets.invalid/second.js");
            next.crossOrigin = "anonymous";
            next.addEventListener("load", () => log.push("second"), {once:true});
            document.head.append(next);
        };
        fetch("/config");
        if (${insert} !== s || document.currentScript) throw Error();
        fetch("/more");`);
    ev("__finishForm()");
    assert.equal(ev("__formHTML()"), "");
    assert.equal(ev("__nextJSON()"), "/config");
    ev('__replyJSON("{}")');
    assert.equal(ev("__nextJSON()"), "!" + JSON.stringify(["/first.js", sri, false]));
    assert.equal(ev("document.currentScript === s && !s.async"), true);
    ev('"use strict"; log.push(document.readyState); fetch("/last"); __leaveScript();');
    ev("__loadedScript()");
    for (const path of ["/more", "/last"]) {
        assert.equal(ev("__nextJSON()"), path);
        ev('__replyJSON("{}")');
    }
    assert.equal(ev("__nextJSON()"), '!' + JSON.stringify(["https://assets.invalid/second.js", "", true]));
    assert.equal(ev("document.currentScript.src"), "https://assets.invalid/second.js");
    ev(fixture + "\n__leaveScript();");
    ev("__loadedScript()");
    assert.equal(ev("__nextJSON()"), "-");
    assert.equal(ev("log.join()"), "DOM,interactive,first,second,complete,timer");
    assert.equal(ev("__formHTML()"), login);
    // Two pending loader tags. Detach each only after the host has evaluated
    // its script, retaining the original query snapshot and the request cap.
    const loader = session();
    loader(String.raw`
        const tags = document.scripts, events = [];
        function requestChunk(id) {
            const el = document.createElement("script");
            if (el.parentNode || el.parentElement || el.onload || el.onerror) throw Error();
            el.timeout = 120;
            el.charset = "utf-8";
            el.setAttribute("data-rspack", "book/app:" + id);
            el.src = "/" + id + ".js";
            const unexpected = () => { throw Error("unexpected loader event"); };
            el.onerror = unexpected;
            el.addEventListener("error", unexpected);
            el.addEventListener("load", unexpected);
            el.removeEventListener("load", unexpected);
            el.onload = function(event) {
                if (event.target !== el || this !== el || el.onerror !== unexpected ||
                    el.onload === unexpected || event.type !== "load" ||
                    el.parentNode !== document.head || el.parentElement.tagName !== "HEAD") throw Error();
                el.onerror = el.onload = null;
                el.removeEventListener("error", unexpected);
                if (el.parentNode.removeChild(el) !== el || el.onerror !== null ||
                    el.onload !== null || el.parentNode || el.parentElement) throw Error();
                events.push(id);
            };
            return document.head.appendChild(el);
        }
        const a = requestChunk("first"), b = requestChunk("second");
        const snapshot = document.querySelectorAll("script");
        if (a.timeout !== 120 || a.getAttribute("timeout") !== null || a.charset !== "utf-8" ||
            a.getAttribute("DATA-RSPACK") !== "book/app:first" || tags.length !== 2) throw Error();
        __finishForm();
    `);
    assert.equal(loader("__nextJSON()"), '!' + JSON.stringify(["/first.js", "", false]));
    assert.equal(loader("events.length"), 0);
    loader("__leaveScript(); __loadedScript()");
    assert.equal(loader("tags.length === 1 && tags[0] === b && tags.item(1) === null && snapshot[0] === a"), true);
    assert.equal(loader("__nextJSON()"), '!' + JSON.stringify(["/second.js", "", false]));
    loader(fixture + "\n__leaveScript(); __loadedScript()");
    assert.equal(loader("events.join() === 'first,second' && !tags.length && snapshot.length === 2"), true);
    assert.equal(loader("__formHTML()"), login);
    for (const attempt of ["document.head.appendChild(s)", "document.head.removeChild(s)",
        "s.onload = () => {}", "s.src='/again.js'",
        "for (let i=0;i<2;i++){const n=document.createElement('script');n.src='/next.js';document.head.append(n)}"]) {
        const used = session();
        used(setup + insert + ";__finishForm();__nextJSON();__leaveScript();__loadedScript();document.head.removeChild(s)");
        assert.throws(() => used(attempt), /unsupported form/, attempt);
    }
    assert.throws(() => ev("document.createElement('script')"), /unsupported form/);
    assert.throws(() => session(true)(setup), /unsupported form/);
    for (const bad of [
        "document.body.appendChild(s)", "document.head.appendChild(document.createElement('script'))",
        "document.head.appendChild({src:'/forged.js'})", "s.textContent='x'", "s.async=true",
        "s.integrity='sha256-abc'", "s.crossOrigin='use-credentials'", "s.type='module'",
        "s.setAttribute('onload','x')", "s.onerror='x'", "s.onload=42",
        "s.timeout=-1", "s.timeout=Infinity", "s.charset='utf-16'",
        "s.setAttribute('data-label','x'.repeat(257))",
        "for(let i=0;i<9;i++) s.setAttribute('data-'+i,'x')",
        "document.head.removeChild(s)", insert + ";document.head.removeChild(s)",
        insert + "; s.crossOrigin='anonymous'", insert + ";" + insert,
        "for(let i=0;i<3;i++){const el=document.createElement('script');el.src='/item';document.head.append(el)}",
        "__loadedScript()", "fetch('/config');__finishForm();__nextJSON();__loadedScript()",
        insert + ';__finishForm();__nextJSON();__replyJSON("{}")'
    ]) assert.throws(() => session()(setup + bad), /unsupported form/, bad);
}

function storageHandoff(login) {
    function open(seed, extra = {}) {
        const context = vm.createContext({__mounts:[], __loginLocation:page, __loginStorage:seed, ...extra},
            {codeGeneration:{strings:false, wasm:false}, microtaskMode:"afterEvaluate"});
        const ev = code => vm.runInContext(code, context, {timeout:200});
        ev(dom);
        assert.equal(ev("typeof __loginStorage"), "undefined");
        assert.equal(ev("__formStorage()"), "");
        return ev;
    }
    function render(ev) {
        ev(fixture);
        ev("__finishForm()");
        assert.equal(ev("__formStorage()"), "");
        assert.equal(ev("__formHTML()"), login);
    }
    const unseeded = open();
    unseeded("localStorage.old = 'private'");
    render(unseeded);
    assert.equal(unseeded("__formStorage()"), "");
    const empty = open([[], []]);
    render(empty);
    assert.equal(empty("__formStorage()"), "[[],[]]");
    const initial = [[["__proto__", "safe"], ["getItem", "book"], ["length", "2"]],
        [["constructor", "📖"], ["id", "one"]]];
    const first = open(initial);
    first(String.raw`
        if (localStorage.getItem("getItem") !== "book" || localStorage.length !== 3 ||
            sessionStorage.constructor !== "📖" || window.sessionStorage.id !== "one" ||
            localStorage.getItem("id") !== null || Object.getPrototypeOf(localStorage) !== null)
            throw Error();
        localStorage.removeItem("getItem");
        localStorage["a\nb"] = '"\\\u0000📖';
        delete sessionStorage.id;
        sessionStorage.setItem("toJSON", "not a method");
        const exec = RegExp.prototype.exec;
        RegExp.prototype.exec = () => null;
        for (const write of [
            () => localStorage.__proto__ = "\ud800",
            () => sessionStorage.setItem("\udc00", ""),
            () => sessionStorage.constructor = "\ud800🐳"
        ]) {
            let rejected = false;
            try { write(); } catch (_) { rejected = true; }
            if (!rejected) throw Error();
        }
        RegExp.prototype.exec = exec;
        __formStorage = () => "replaced";
    `);
    first("location.assign('/next'); __finishForm()");
    assert.equal(first("__formHTML()"), "KLN1/next");
    first(`
        const poison = () => { throw Error("page callback during export"); };
        Array.prototype.toJSON = Object.prototype.toJSON = String.prototype.toJSON = poison;
        Array.prototype[Symbol.iterator] = Array.prototype.join = poison;
        JSON.stringify = Object.keys = poison;
    `);
    const snapshot = JSON.parse(first("__formStorage()"));
    assert.deepEqual(snapshot, [[["__proto__", "safe"], ["length", "2"], ["a\nb", '"\\\u0000📖']],
        [["constructor", "📖"], ["toJSON", "not a method"]]]);
    assert.equal(initial[1][1][1], "one");
    const second = open(snapshot);
    assert.equal(second("sessionStorage.length"), 2);
    render(second);
    assert.deepEqual(JSON.parse(second("__formStorage()")), [snapshot[0], []]);
    const full = open([[["a", "x".repeat(16383)]], []]);
    full("try { localStorage.a += 'x' } catch (e) { if (e.name !== 'QuotaExceededError') throw e; }");
    render(full);
    assert.equal(JSON.parse(full("__formStorage()"))[0][0][1].length, 16383);
    const invalid = open(initial);
    invalid("sessionStorage.invalid = 1; __finishForm()");
    assert.equal(invalid("__formHTML()"), "");
    assert.equal(invalid("__formStorage()"), "");
    for (const extra of [{__loginPanel:true}, {__loginLocation:null},
                         {__loginLocation:{origin:"http://other.invalid"}}])
        assert.throws(() => open(initial, extra), /unsupported form/);
    for (const seed of [null, [], [[], null], [[["bad", 1]], []], [[], [["same",""], ["same",""]]],
        [[["", "\ud800"]], []], [[], [["a", "x".repeat(16384)]]],
        [Array.from({length:65}, (_, i) => [String(i), ""]), []]])
        assert.throws(() => open(seed), /unsupported form|quota exceeded|Invalid UTF-16/);
}

async function storageForms(login) {
    const context = vm.createContext({__mounts:[], __loginLocation:page,
        __loginCookies:["/main/login", [["ui","small","/"]]]},
        {codeGeneration:{strings:false, wasm:false}, microtaskMode:"afterEvaluate"});
    const ev = code => vm.runInContext(code, context, {timeout:200});
    ev(dom);
    ev(`
        const local = window.localStorage, session = sessionStorage;
        if (local !== localStorage || session !== window.sessionStorage ||
            session === local || local.length || session.length || local.getItem('ui') !== null ||
            local.missing !== undefined || local.key(0) !== null) throw Error();
        local.setItem("empty", "");
        local.count = 4;
        session.count = 2;
        if (local.length !== 2 || session.length !== 1 || local.empty !== "" ||
            local.getItem("count") !== "4" || session.count !== "2" ||
            Object.keys(local).join() !== "empty,count" || !("empty" in local) ||
            local.key(1) !== "count" || local.key(-1) !== null) throw Error();
        local.removeItem("empty");
        delete local.count;
        if ("count" in local || local.length || session.count !== "2") throw Error();
        local.__proto__ = "safe";
        local.constructor = "book";
        local.setItem("getItem", "entry");
        local.setItem("length", "length entry");
        if (Object.getPrototypeOf(local) !== null || local.getItem("__proto__") !== "safe" ||
            local.constructor !== "book" || local.getItem("getItem") !== "entry" ||
            local.getItem("length") !== "length entry" || local.length !== 4 ||
            ({}).safe !== undefined) throw Error();
        local.clear();
        if (local.length || Object.keys(local).length || session.count !== "2") throw Error();
        local.ui = "large";
        if (document.cookie !== "ui=small") throw Error();
    `);
    ev(`
        if (sessionStorage.getItem("count") !== "2" || localStorage.ui !== "large") throw Error();
        window.addEventListener("load", () => sessionStorage.setItem("loaded", true));
    `);
    ev(fixture);
    ev("__finishForm()");
    assert.equal(ev("session.loaded"), "true");
    assert.equal(ev("__formHTML()"), login);
    for (const code of ["window.localStorage", "local.ui", "Object.keys(session)", "session.clear()"])
        assert.throws(() => ev(code), /unsupported form/);
    assert.equal(await run(`
        if (localStorage.length || sessionStorage.length) throw Error();
        function quota(fn) {
            try { fn(); } catch (e) {
                if (e.name === "QuotaExceededError" && e.code === 22) return;
            }
            throw Error("missed quota");
        }
        for (const area of [localStorage, sessionStorage]) {
            area.setItem("a", "📖".repeat(8191) + "b");
            quota(() => area.setItem("a", "📖".repeat(8192)));
            quota(() => area[""] = "x");
            if (area.length !== 1 || area.a.length !== 16383) throw Error();
            area.setItem("a", "xyz");
            area.setItem("", 0);
            for (let i = 0; i < 62; i++) area["k"+i] = null;
            quota(() => area.setItem("extra",""));
            if ("extra" in area || area.length !== 64 || area.k0 !== "null") throw Error();
            area.k0 = "updated";
            delete area.k1;
            area.setItem("extra", "yes");
            if (area.length !== 64 || area.k0 !== "updated") throw Error();
            area.clear();
            quota(() => area.setItem("q".repeat(16385), ""));
            quota(() => area.setItem("after", {toString(){
                area.before = "x".repeat(16378); return "!";
            }}));
            if (area.length !== 1 || area.before.length !== 16378 || "after" in area) throw Error();
        }
    ` + fixture), login);
    assert.equal(await run(`
        const saved = {Proxy, String, keys:Object.keys, create:Object.create};
        const fail = () => { throw Error("unexpected use of modified intrinsic"); };
        Proxy = String = Object.keys = Object.create = fail;
        try {
            const store = localStorage;
            store.a = "x".repeat(16383);
            let rejected = false;
            try { store.b = 1; } catch(e) { rejected = e.name === "QuotaExceededError"; }
            if (!rejected || store.length !== 1 || store.key(0) !== "a") throw Error();
            store.clear();
            if (store.length) throw Error();
        } finally {
            Proxy = saved.Proxy; String = saved.String;
            Object.keys = saved.keys; Object.create = saved.create;
        }
    ` + fixture), login);
    for (const loc of [null, {origin:"http://example.invalid"}])
        assert.equal(await run(fixture + "try { localStorage.getItem('old') } catch (_) {}", [], [], loc), "");
    for (const code of ["window.sessionStorage", "localStorage.setItem('x','y')"])
        assert.equal(await run(`document.write('<img src="/page.png">');try { ${code} } catch (_) {}`,
            [], [], page, {__loginPanel:true}), "", code);
    for (const code of ["localStorage.getItem('old')", "saved.key(0)", "saved.x = 'after'",
                        "Object.keys(saved)", "read('x')", "delete saved.x"]) {
        assert.equal(await run(fixture + `
            const saved = sessionStorage, read = saved.getItem;
            form.onsubmit = e => {
                e.preventDefault();
                try { ${code}; } catch (_) {}
                fetch('/signin', {method:'POST', body:new URLSearchParams(new FormData(e.target))});
            };
        `), "", code);
    }
}

async function observedForms() {
    const html = '<form method="post"><input name="u"><button>Go</button></form>';
    const markup = JSON.stringify(html);
    // The component mounts only after a batch has run. Its own write must
    // schedule a second delivery, after the previously queued microtask.
    assert.equal(await run([`
        const box = document.getElementById("app"), order = [];
        const item = document.createElement("span");
        const observer = new window.MutationObserver(function (records, owner) {
            if (this !== owner || owner !== observer || owner.takeRecords().length) throw Error();
            const [first, second] = records;
            if (first.type !== "childList" || first.target !== box || first.nextSibling !== null)
                throw Error();
            if (order.length === 1) {
                if (records.length !== 2 || first.addedNodes[0] !== item ||
                    first.removedNodes.length !== 0 || second.previousSibling !== item ||
                    second.addedNodes[0].data !== "Loading") throw Error();
                order.push("batch");
                box.innerHTML = ${markup};
            } else {
                if (records.length !== 1 || first.addedNodes[0].tagName !== "FORM" ||
                    first.removedNodes.length !== 2 || first.removedNodes[0] !== item) throw Error();
                order.push("commit");
                owner.disconnect();
            }
        });
        if (!(observer instanceof MutationObserver)) throw Error();
        for (const target of [document, document.documentElement, document.body])
            observer.observe(target, {childList:true, subtree:true});
        queueMicrotask(() => order.push("before"));
        box.appendChild(item);
        box.append("Loading");
        if (order.length) throw Error();
        queueMicrotask(() => order.push("after"));
    `, 'if (order.join() !== "before,batch,after,commit") throw Error();'],
        ["app"], [], page, {__loginViewport:[600,720,null]}), html);

    assert.equal(await run(`
        const watch = new MutationObserver(() => {throw Error()});
        const box = document.createElement("section");
        const fragment = document.createDocumentFragment();
        const span = document.createElement("span");
        watch.observe(document.body, {childList:true});
        document.body.append(box);
        box.textContent = "not observed";
        if (watch.takeRecords().length !== 1 || watch.takeRecords().length !== 0) throw Error();
        watch.observe(document.body, {childList:true, subtree:true});
        watch.observe(fragment, {childList:true});
        fragment.append(span, "title");
        box.replaceChildren(fragment);
        const records = watch.takeRecords();
        const [added, moved, replaced] = records;
        if (records.length !== 3 || added.target !== fragment || moved.target !== fragment ||
            added.addedNodes.length !== 2 || added.addedNodes[0] !== span ||
            added.addedNodes[1] !== moved.removedNodes[1] ||
            moved.removedNodes[1] !== replaced.addedNodes[1] ||
            replaced.target !== box || replaced.removedNodes[0].textContent !== "not observed")
            throw Error();
        box.textContent = "";
        document.write(${markup});
        watch.disconnect();
        if (watch.takeRecords().length) throw Error();
        watch.observe(box, {childList:true});
        box.append("one");
        box.replaceChildren();
        const [a, b] = watch.takeRecords();
        if (a.addedNodes[0] !== b.removedNodes[0] || b.addedNodes.length) throw Error();
    `), html);
    for (const bad of [
        "new MutationObserver(null)", "MutationObserver(()=>{})",
        "o.observe(document.body, {attributes:true,childList:true})",
        "o.observe(document.body, {characterData:true})",
        "o.observe(document.head, opts)", "o.observe(document.createElement('script'), opts)",
        "o.observe({nodeType:1}, opts)", "o.observe(document.body, {get childList(){return true}})",
        "for(let i=0;i<8;i++) new MutationObserver(()=>{})",
        "for(let i=0;i<9;i++) o.observe(document.createElement('span'), opts)",
        "o.observe(box,opts);for(let i=0;i<129;i++) box.replaceChildren(item)",
        "new MutationObserver(()=>box.replaceChildren(item)).observe(box,opts); box.append(item)",
        "new MutationObserver(rs=>rs[0].addedNodes[0].value).observe(box,opts);" +
            "box.append(document.createElement('input'))",
        "form.onsubmit=e=>{e.preventDefault();try{o.takeRecords()}catch(_){};" +
            "fetch('/signin',{method:'POST',body:new URLSearchParams(new FormData(form))})}"
    ]) assert.equal(await run(fixture + `
        const o = new MutationObserver(()=>{}), opts = {childList:true};
        const box = document.createElement('div'), item = document.createElement('span');
        try { ${bad} } catch (_) {}
    `), "", bad);
    const panel = '<img src="/page.png">';
    assert.equal(await run(`
        if (typeof globalThis.MutationObserver !== "undefined" || "MutationObserver" in window) throw Error();
        document.write('${panel}');
    `, [], [], page, {__loginPanel:true}), panel);
}

async function main() {
    await observedForms();
    await fragmentForms();
    canvasPanels();
    await imagePanels();
    const login = await run(fixture);
    await storageForms(login);
    storageHandoff(login);
    await jsonScripts(login);
    dynamicScripts(login);
    await pageRuntime(login);
    assert.match(login, /^<form action="\/signin" method="post" autocomplete="off">/);
    assert.match(login, /<input name="csrf" type="hidden" value="csrf-only-in-worker">/);
    assert.match(login, /aria-label="邮箱" required="true"/);
    assert.match(login, /<input name="password" type="password"/);
    assert.match(login, /<button type="submit">登录<\/button><\/form>$/);
    // A submit handler can only describe the request. The VM never gets
    // credentials, executes the POST or receives its response.
    const send = "fetch('/signin',{method:'POST',body:new URLSearchParams(new FormData(e.target))})";
    const custom = fixture.replace("form.action = '/signin';", "")
                          .replace("form.method = 'post';", "") + "\nbutton.name='excluded';\n";
    const expected = login.replace('action="/signin" method="post" autocomplete="off"',
                                   'autocomplete="off" method="post" action="/signin"');
    assert.equal(await run(custom + "form.addEventListener('submit',e=>{e.preventDefault();" + send + ";});"), expected);
    const sendXHR = "const x = new XMLHttpRequest(); x.open('POST','/signin'); x.send(new URLSearchParams(new FormData(form)))";
    assert.equal(await run(custom + "form.onsubmit=e=>{e.preventDefault();" + sendXHR + ";}"), expected);
    assert.equal(await run(custom + `form.onsubmit = function(e){
        if (e.currentTarget !== this || e.type !== 'submit') throw Error();
        e.preventDefault();
        return window.fetch('/signin',{method:'post',credentials:'same-origin',
            body:new window.URLSearchParams(new window.FormData(this))});
    };`), expected);
    assert.equal(await run(fixture + `
        fetch('/config').then(r=>r.json()).then(c=>{
            form.onsubmit=e=>{ e.preventDefault(); fetch(c.route,{method:'POST',
                body:new URLSearchParams(new FormData(form))}); };
        });`, [], [["/config", {route:"/custom?x=1&y=2"}]]), login.replace('/signin', '/custom?x=1&amp;y=2'));
    for (const invalid of [
        "e.preventDefault();" + sendXHR.replace("/signin", "//other.invalid/login"),
        "e.preventDefault();" + sendXHR.replace("x.send", "x.onload=()=>{}; x.send"),
        "e.preventDefault();" + sendXHR.replace("new URLSearchParams(new FormData(form))", "'raw'"),
        "e.preventDefault();" + sendXHR + "; " + send,
        send, "e.preventDefault()", "e.preventDefault();" + send + ";" + send,
        "e.preventDefault();" + send + ".then(()=>{})",
        "e.preventDefault();" + send.replace("/signin", "//other.invalid/login"),
        "e.preventDefault();" + send.replace("/signin", "https://other.invalid/"),
        "e.preventDefault();" + send.replace("/signin", "/test#fragment"),
        "e.preventDefault();" + send.replace("POST", "GET"),
        "e.preventDefault();" + send.replace("method:", "headers:{},method:"),
        "e.preventDefault();" + send.replace("method:", "redirect:'error',method:"),
        "e.preventDefault();" + send.replace("e.target", "document.body"),
        "e.preventDefault();" + send.replace("new URLSearchParams(new FormData(e.target))", "'raw'"),
        "e.preventDefault();fetch('/signin',{method:'POST',body:new FormData(form)})",
        ...["new FormData(form).get('password')", "form.append('text')",
            "form.setAttribute('class','changed')", "button.value", "e.target.elements",
            "fetch('/config')", "form.onsubmit=()=>{}"].map(x =>
            "e.preventDefault();try {" + x + "} catch(_){};" + send)
    ]) {
        assert.equal(await run(fixture + "\nform.onsubmit = e => {" + invalid + "};"), "", invalid);
    }
    assert.equal(await run(fixture + "\ntry { new FormData(form) } catch(_) {}"), "");
    assert.equal(await run(fixture + "\nform.onsubmit=e=>{e.preventDefault();" + send + "};" +
                           "form.appendChild(document.createElement('button'));"), "");
    assert.equal(await run([
        "window.stages=[]; window.app={ready:false, names:['first']}; window.step=0;",
        "if (!('stages' in window) || !Object.prototype.hasOwnProperty.call(window,'app') || " +
        "!Object.keys(window).includes('step') || 'other' in window) throw Error();",
        "window.stages.push(1); window.app.names.push('last'); window.step++;",
        "window.app.ready=true; if (!window.app.ready || window.step !== 1 || " +
        "window.app.names.join(',') !== 'first,last' || window.stages[0] !== 1) throw Error();",
        fixture
    ]), login);
    assert.equal(await run(fixture + "\ntry { void window.stages; } catch (_) {}"), "");
    assert.equal(await run("for (let i=0;i<16;i++) window['chunk'+i]=null; window.chunk0=1;\n" + fixture), login);

    const form = '<form method="post"><label for="u">名字</label><input id="u" name="u">' +
                 '<button>确认 &amp; 登录</button></form>';
    await responseEvents(form);
    const viewport = {__loginViewport:[600,720,"width=device-width"]};
    const viewScript = `
        const report = () => { throw Error(); };
        window.addEventListener('error', report, true);
        window.removeEventListener('error', report, true);
        const root = document.documentElement;
        const view = document.querySelector('meta[name="viewport"]');
        if (root.clientWidth !== innerWidth || window.innerHeight !== 720 ||
            view.content !== 'width=device-width' || typeof __loginViewport !== 'undefined') throw Error();
        view.setAttribute('content', 'initial-scale=' + root.clientWidth / 1200);
        if (view.getAttribute('content') !== 'initial-scale=0.5' ||
            document.querySelector("meta[name=viewport]") !== view || root.clientWidth !== 600) throw Error();
        document.body.innerHTML = ${JSON.stringify(form)};
    `;
    assert.equal(await run(viewScript, [], [], page, viewport), form);
    for (const bad of ['view.setAttribute("name","refresh")', 'document.querySelector("meta[name=secret]")',
                       'view.setAttribute("content","x".repeat(513))', 'root.clientWidth=0'])
        await assert.rejects(run(viewScript + bad, [], [], page, viewport), /unsupported form/);
    assert.equal(await run('if(document.querySelector("meta[name=viewport]") !== null) throw Error();' +
        'document.body.innerHTML=' + JSON.stringify(form), [], [], page, {__loginViewport:[600,720,null]}), form);
    const challenge = form.replace("<label", '<img alt="验证码" src="/verify/code.png"><label');
    const dynamicForm = [
        "window.fetch('/config',{method:'GET'}).then(r=>r.json()).then(config=>{",
        "  const xhr=new window.XMLHttpRequest(); let states='';",
        "  xhr.onreadystatechange=()=>{states+=xhr.readyState};",
        "  xhr.open('GET', config.path, true); xhr.responseType='json';",
        "  xhr.onload=function(event){",
        "    if (event.target !== xhr || this !== xhr || xhr.status !== 200 || states !== '1234') throw Error();",
        "    document.body.innerHTML=xhr.response.markup;",
        "  }; xhr.send();",
        "});"
    ].join("\n");
    assert.equal(await run(dynamicForm, [], [
        ["/config", {path:"/api/step"}], ["/api/step", {markup:challenge}]
    ]), challenge);
    assert.equal(await run(dynamicForm, [], [["/config", {path:"/api/step"}]]), "");
    assert.equal(await run("document.write(" + JSON.stringify(form) + ")"), form);
    const deferred = "document.addEventListener('DOMContentLoaded', () => Promise.resolve().then(() => {" +
        "document.getElementById('app').innerHTML = " + JSON.stringify(form) + ";}));";
    assert.equal(await run(deferred, ["app"]), form);
    const dynamic = [
        'if (document.readyState !== "loading") throw "expected parser";',
        'if (document.querySelector("#absent") !== null) throw "missing node";',
        '__beginDeferred();',
        'if (document.readyState !== "interactive") throw "expected deferred script";',
        'document.addEventListener("DOMContentLoaded", () => {',
        '  if (document.readyState === "interactive") document.querySelector("#login-box").innerHTML = ' +
            JSON.stringify(form) + '; });'
    ].join('\n');
    assert.equal(await run(dynamic, ['login-box']), form);
    assert.equal(await run(dynamic.replace('__beginDeferred();',
        '__beginDeferred();try {document.write("too late")} catch (_) {}'), ['login-box']), '');
    assert.equal(await run([
        `if (typeof __loginLocation !== "undefined" || window.location !== document.location ||
             location !== window.location || location.hostname !== "books.example.invalid" ||
             location.host !== "books.example.invalid:8443" || location.protocol !== "https:" ||
             location.port !== "8443" || window.origin !== location.origin ||
             location.origin !== "https://books.example.invalid:8443" ||
             location.pathname !== "/main/login" || location.search || location.hash ||
             location.href !== location.origin + location.pathname ||
             document.URL !== location.href || String(location) !== document.URL ||
             location.toString() !== document.URL) throw Error("unexpected location");
         const order = [];
         const canceled = setTimeout(() => { throw Error("canceled"); }, 0);
         window.clearTimeout(canceled);
         queueMicrotask(() => order.push("A"));`,
        `__beginDeferred();
         if (order.join("") !== "A") throw Error("missing microtask checkpoint");
         const ready = e => {
             if (e.currentTarget !== document || document.readyState !== "interactive") throw Error();
             order.push("B");
             window.queueMicrotask(() => order.push("C"));
             window.addEventListener("load", function(e) {
                 if (this !== window || e.currentTarget !== window || e.target !== document ||
                     document.readyState !== "complete") throw Error();
                 order.push("D");
             }, {once:true});
         };
         document.addEventListener("DOMContentLoaded", ready);
         document.addEventListener("DOMContentLoaded", ready);
         setTimeout((selector) => {
             if (order.join("") !== "ABCDEF") throw Error("task order");
             fetch("/app").then(r => r.json()).then(data => window.setTimeout(() => {
                 document.querySelector(selector).innerHTML = data.form;
             }, 1));
         }, 100, "#app");
         window.setTimeout(() => {
             order.push("E");
             queueMicrotask(() => order.push("F"));
         }, 0);`
    ], ["app"], [["/app", {form}]]), form);
    const build = "function render(){document.body.innerHTML=" + JSON.stringify(form) + ";}";
    for (const init of ["window.onload=render", "onload=render", "addEventListener('load', render)"])
        assert.equal(await run(build + init), form);
    assert.equal(await run(fixture + "try { void window.location; } catch (_) {}", [], [], null), "");
    const range = '<form method="post"><input type="range" name="volume" min="0" max="100" step="5" value="50">' +
                  '<button>确认</button></form>';
    assert.equal(await run("document.write(" + JSON.stringify(range) + ")"), range);
    for (const bad of [range.replace("range", "text"), range.replace("100", "1.5"), range.replace("5", "any")])
        await assert.rejects(run("document.write(" + JSON.stringify(bad) + ")"), /unsupported form/);
    const special = `const box = document.createElement('div');
        document.body.append(box);
        box.innerHTML = '<form method="post" id="f"><input name="user"></form>';
        const button = document.createElement('button');
        button.setAttribute('value', '" onsubmit="x&y');
        button.textContent = '<img src=x> & "';
        document.getElementById('f').appendChild(button);`;
    assert.match(await run(special), /value="&quot; onsubmit=&quot;x&amp;y">&lt;img src=x&gt; &amp; &quot;/);
    assert.equal(await run(fixture.replace("document.body.appendChild(form);", "")), "");
    for (const invalid of [
        "form.onsubmit = () => {}", "button.onclick = () => {}", "form.addEventListener('submit', () => {})",
        "document.addEventListener('click', () => {})", "form.submit()", "form.requestSubmit()", "button.click()",
        "form.setAttribute('onsubmit', 'return false')", "form.action = '/other'", "button.type = 'button'",
        "void document.cookie", "document.cookie = 'x=y'", "fetch('/verify')", "fetch('//other.invalid')",
        "fetch('/query#fragment')", "fetch('/path', {method:'POST'})", "fetch('/path', {headers:{}})",
        "new XMLHttpRequest().open('POST','/anything')", "new XMLHttpRequest().open('GET','/api',false)",
        "new XMLHttpRequest().withCredentials = true", "new XMLHttpRequest().setRequestHeader('x','y')",
        "new XMLHttpRequest().addEventListener('upload', () => {})",
        "const xhr = new XMLHttpRequest(); for(let i=0;i<33;i++) xhr.addEventListener('load', () => {})",
        "fetch('/a');fetch('/b');fetch('/c');fetch('/d')",
        "document.readyState = 'complete'", "document.querySelector('#root input')",
        "document.querySelector('form')", "document.querySelector('[name=user]')",
        "navigator.sendBeacon('/log')", "window.location = '/go'", "onsubmit = () => {}",
        "window.document = {}", "window.fetch = 1", "window.cookie = 'x'", "window.localStorage = {}",
        "window.onload = null", "window.onclick = 'x'", "window.navigator = {}", "window.top = {}",
        "window.__proto__ = {}", "window.constructor = {}", "window['bad-name'] = 1",
        "window['s'.repeat(65)] = 1", "for (let i=0;i<17;i++) window['chunk'+i] = true",
        "window.callback = () => 0", "window.state = {node:form}", "window.data = [Promise.resolve()]",
        "window.state = {get x(){return 0}}", "window.state = []; window.state.push(form); void window.state",
        "window.state = new Array(129)", "window.state = 's'.repeat(4097)", "window.state = [[[[[[1]]]]]]",
        "Object.defineProperty(window,'data',{value:123})",
        "Object.defineProperty(localStorage,'x',{value:'b'})", "Object.setPrototypeOf(sessionStorage,{})",
        "location.href = '/other'", "setTimeout(() => form.submit(), 0)",
        "document.location = '/go'", "location = '/go'", "window.location.assign('/go')",
        "location.reload()", "location.replace('/go')", "location.hash = '#x'",
        "Object.defineProperty(location, 'origin', {value:'other'})",
        "setTimeout('form.submit()', 0)", "window.setTimeout(() => {}, 101)", "setInterval(() => {}, 1)",
        "setTimeout(() => {throw Error()})", "queueMicrotask(() => {throw Error()})",
        "for(let i=0;i<33;i++) queueMicrotask(()=>{})", "for(let i=0;i<17;i++) setTimeout(()=>{})",
        "window.addEventListener('message', () => {})", "window.addEventListener('load', () => {}, true)",
        "window.onclick = () => {}", "window.onload = () => {}; window.onload = () => {}",
        "const vol=document.createElement('input');vol.type='range';void vol.value",
        "document.write('<div></div>', '<script></script>')",
        "document.body.appendChild(form)", "form.appendChild(document.body)", "form.innerHTML = ''",
        "const x = document.createElement('input'); x.value = 'one'; x.value = 'two'",
        "document.write('<input onclick=\"submit()\">')", "document.write('<script src=\"abc\"></script>')"
    ]) {
        // Swallowing a forbidden operation must not leave a usable form.
        assert.equal(await run(fixture + "\ntry {" + invalid + "} catch (_) {}"), "", invalid);
    }
    for (const invalid of [
        form + form, form.replace("post", "get"), form.replace('name="u"', 'name="u" value="x"'),
        form.replace("method=", 'enctype="text/plain" method='),
        form.replace('name="u"', 'name="u" type="file"'), form.replace("</form>", ""),
        form.replace("<button>", '<button type="button">'), form.replace("<button>", '<button disabled>')
    ]) {
        await assert.rejects(run("document.write(" + JSON.stringify(invalid) + ")"), /unsupported form/);
    }
    console.log("DOM fixture, ready events, response cloning, XHR listeners, isolated images, drawImage, canvas events, message subscriptions and origins, page-scoped data, deferred rendering, escaping and unsupported controls passed");
}
main().catch(error => { console.error(error); process.exitCode = 1; });
