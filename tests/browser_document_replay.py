#!/usr/bin/env python3
"""Offline DOM interface and temporary layout checks using synthetic markup."""
import argparse
from pathlib import Path

from browser_bundle_replay import KEY, outcome, payload, runner


SETUP = """
    const root = document.documentElement;
    const box = document.createElement('p');
    box.innerHTML = '<section></section>';
"""
ATTACH = 'root.appendChild(box);'
DETACH = 'root.removeChild(box);'


def samples():
    yield 'clone data graph', True, """
        if (window.structuredClone !== structuredClone) throw Error();
        const child = Object.create(null);
        child.text = "reader";
        const source = {child, sparse:[, child, undefined], map:new Map(), set:new Set()};
        source.self = source;
        source.map.set(child, source.set);
        source.map.set(source.map, source);
        source.set.add(child);
        source.set.add(source.set);
        const copy = structuredClone(source);
        if (copy === source || copy.self !== copy || copy.child === child || copy.sparse[1] !== copy.child ||
            copy.sparse.length !== 3 || 0 in copy.sparse || !(2 in copy.sparse) ||
            copy.map === source.map || copy.map.get(copy.child) !== copy.set ||
            copy.map.get(copy.map) !== copy || !copy.set.has(copy.set) || !copy.set.has(copy.child))
            throw Error();
        copy.child.text = "copy";
        if (child.text !== "reader" || structuredClone(null) !== null || structuredClone(undefined) !== undefined ||
            !Object.is(structuredClone(-0), -0) || !Number.isNaN(structuredClone(NaN))) throw Error();
    """
    yield 'clone data keys', True, """
        const data = {['__proto__']:{privateKey:7}, constructor:1, toString:false};
        Object.defineProperty(data, 'hidden', {value:'skip'});
        const copy = structuredClone(data);
        if (Object.getPrototypeOf(copy) !== Object.prototype || !Object.hasOwn(copy, '__proto__') ||
            copy.__proto__.privateKey !== 7 || copy.__proto__ === data.__proto__ || copy.privateKey !== undefined ||
            copy.constructor !== 1 || copy.toString !== false || 'hidden' in copy) throw Error();
    """
    yield 'clone denied types', True, """
        let calls = 0;
        function blocked(value, opts) {
            try { structuredClone(value, opts); }
            catch (err) { if (err.name === 'DataCloneError' && err.code === 25) return; }
            throw Error();
        }
        const buf = new ArrayBuffer(8);
        blocked({get secret(){ calls++; return 1; }});
        blocked({set field(value){ calls++; }});
        blocked({}, {get transfer(){ calls++; return [buf]; }});
        blocked(buf, {transfer:[buf]});
        for (const v of [document, window, document.body, new DocumentFragment(), buf,
                new WeakMap(), {f(){}}, Symbol(), new Set([document.body])]) blocked(v);
        if (calls || buf.byteLength !== 8) throw Error();
    """
    yield 'clone graph depth', False, 'let a={};for(let i=0;i<9;i++)a={a};try{structuredClone(a)}catch(_){}'
    yield 'clone sparse length', False, 'try{structuredClone(new Array(129))}catch(_){}'
    yield 'clone graph size', False, 'try{structuredClone(new Array(128).fill(1))}catch(_){}'
    yield 'clone string limit', False, 'try{structuredClone("a".repeat(4097))}catch(_){}'
    yield 'clone aggregate size', False, 'try{structuredClone(new Array(5).fill("a".repeat(4096)))}catch(_){}'
    yield 'fragment construction and live children', True, """
        const frag = new DocumentFragment(), other = document.createDocumentFragment();
        if (window.DocumentFragment !== DocumentFragment || !Object.isFrozen(DocumentFragment.prototype) ||
            Object.getPrototypeOf(DocumentFragment.prototype) !== Node.prototype) throw Error();
        for (const f of [frag, other]) {
            if (!(f instanceof DocumentFragment) || !(f instanceof Node) ||
                f.constructor !== DocumentFragment || f.nodeType !== 11 || f.nodeName !== '#document-fragment' ||
                f.ownerDocument !== document || f.firstChild || f.lastChild || f.parentNode ||
                f.isConnected || f.getRootNode() !== f || f.hasChildNodes()) throw Error();
        }
        const items = frag.childNodes, span = document.createElement('span');
        span.id = 'staged';
        frag.append(span, 'tail');
        frag.prepend('head');
        if (items !== frag.childNodes || items.length !== 3 || !(0 in items) || 3 in items ||
            Array.prototype.slice.call(items)[1] !== span || items[0].data !== 'head' ||
            items.item(1) !== span || items[3] !== undefined || items.item(3) !== null ||
            [...items][2] !== frag.lastChild || span.previousSibling !== frag.firstChild ||
            span.nextSibling !== frag.lastChild || frag.firstChild.parentNode !== frag ||
            frag.getElementById('staged') !== span || document.getElementById('staged')) throw Error();
        if (other.appendChild(frag) !== frag || items.length || 0 in items || frag.firstChild ||
            other.firstChild.data !== 'head' || span.parentNode !== other) throw Error();
        document.body.append(other);
        if (!span.isConnected || other.hasChildNodes() || document.getElementById('staged') !== span)
            throw Error();
    """
    yield 'shallow and deep clone', True, """
        const f = new DocumentFragment(), field = document.createElement('input');
        field.type = 'radio';
        field.checked = true;
        const div = document.createElement('div');
        div.className = 'sample';
        div.append(field, 'before');
        f.append(div);
        const copy = f.cloneNode(true), child = copy.firstChild;
        if (!(copy instanceof DocumentFragment) || copy === f || copy.parentNode !== null ||
            f.cloneNode().childNodes.length || div.cloneNode().childNodes.length ||
            child === div || child.parentNode !== copy || child.firstChild === field ||
            !child.firstChild.checked || child.className !== 'sample' ||
            !field.cloneNode(false).checked || child.lastChild.data !== 'before') throw Error();
        child.firstChild.checked = false;
        child.classList.add('copy');
        child.lastChild.data = 'after';
        if (!field.checked || div.className !== 'sample' || div.lastChild.data !== 'before' ||
            child.firstChild.checked || child.lastChild.data !== 'after') throw Error();
    """
    yield 'fragment movement and observer order', True, SETUP + """
        const frag = new DocumentFragment(), list = frag.childNodes;
        const dest = document.createElement('div'), old = document.createElement('span');
        dest.append(old);
        frag.append(box, 'tail');
        const observer = new MutationObserver(() => { throw Error(); });
        for (const node of [frag, dest]) observer.observe(node, {childList:true});
        dest.prepend(frag);
        const text = dest.childNodes[1];
        frag.appendChild(box);
        frag.insertBefore(text, box);
        if (list[0] !== text || list[1] !== box || box.getRootNode() !== frag ||
            dest.childNodes.length !== 1 || dest.firstChild !== old) throw Error();
        const records = observer.takeRecords();
        if (records.length !== 6 || records[0].target !== frag ||
            records[0].removedNodes[0] !== box || records[0].removedNodes[1] !== text ||
            records[1].addedNodes[1] !== text || records[1].nextSibling !== old ||
            records[2].target !== dest || records[2].removedNodes[0] !== box ||
            records[3].target !== frag || records[4].removedNodes[0] !== text ||
            records[5].addedNodes[0] !== text || records[5].nextSibling !== box) throw Error();
        observer.disconnect();
        frag.replaceChildren(box, text, box);
        if (list.length !== 2 || list[0] !== text || list[1] !== box ||
            frag.removeChild(text) !== text || text.parentNode) throw Error();
        frag.replaceChildren();
        if (list.length !== 0 || box.parentNode) throw Error();
    """
    yield 'hierarchy errors leave both trees unchanged', True, SETUP + """
        const parent = document.createDocumentFragment(), donor = new DocumentFragment();
        const leaf = box.firstChild, spare = document.createElement('span');
        parent.append(box);
        donor.append(spare);
        const obs = new MutationObserver(() => { throw Error(); });
        for (const f of [parent, donor]) obs.observe(f, {childList:true, subtree:true});
        for (const [fn, name] of [
            [() => box.replaceChildren(donor, parent), 'HierarchyRequestError'],
            [() => box.prepend(spare, box), 'HierarchyRequestError'],
            [() => parent.append(parent), 'HierarchyRequestError'],
            [() => parent.insertBefore(donor, leaf), 'NotFoundError'],
            [() => box.removeChild(spare), 'NotFoundError']
        ]) {
            try { fn(); throw Error(); } catch (e) { if (e.name !== name) throw e; }
            if (obs.takeRecords().length || box.firstChild !== leaf || parent.firstChild !== box ||
                donor.firstChild !== spare || spare.parentNode !== donor) throw Error();
        }
        obs.disconnect();
    """
    yield 'document identity', True, """
        if (document.defaultView !== window || window.Document !== Document || self.HTMLDocument !== HTMLDocument ||
            !(document instanceof Document) || !(document instanceof HTMLDocument) ||
            document.constructor !== HTMLDocument ||
            Object.getPrototypeOf(document) !== HTMLDocument.prototype ||
            Object.getPrototypeOf(HTMLDocument.prototype) !== Document.prototype ||
            Object.getPrototypeOf(Document.prototype) !== Node.prototype ||
            Object.getPrototypeOf(Node.prototype) !== null ||
            !Object.isFrozen(HTMLDocument.prototype) || !Object.isFrozen(Document.prototype))
            throw Error();
        for (const C of [Node, Document, HTMLDocument, Element, HTMLElement]) {
            try { new C(); } catch (e) { if (e instanceof TypeError) continue; }
            throw Error();
        }
    """
    yield 'element identity', True, SETUP + """
        if (self.Element !== Element || window.HTMLElement !== HTMLElement ||
            Object.getPrototypeOf(HTMLElement.prototype) !== Element.prototype ||
            Object.getPrototypeOf(Element.prototype) !== Node.prototype ||
            !Object.isFrozen(Element.prototype) || !Object.isFrozen(HTMLElement.prototype))
            throw Error();
        for (const element of [root, document.head, document.body, box, box.firstChild,
                document.querySelector('meta[name=viewport]'), document.currentScript,
                document.createElement('input'), document.createElement('script')]) {
            if (!(element instanceof Element) || !(element instanceof HTMLElement) ||
                element.constructor !== HTMLElement || element.nodeType !== 1 ||
                element.nodeName !== element.tagName) throw Error();
        }
        for (const other of [document, window, document.createTextNode('t'),
                document.createDocumentFragment(), getComputedStyle(document.body)]) {
            if (other instanceof Element || other instanceof HTMLElement) throw Error();
        }
        const holder = document.createElement('div');
        Element.prototype.append.call(holder, box);
        if (holder.firstChild !== box || box.parentNode !== holder) throw Error();
    """
    yield 'live class tokens', True, SETUP + """
        const tokens = box.classList;
        if (!(tokens instanceof DOMTokenList) || tokens !== box.classList ||
            tokens.toggle("ready", false) || box.className) throw Error();
        box.className = 'a b';
        tokens.add("c", "a");
        tokens.remove("b");
        if (tokens.length !== 2 || tokens.item(0) !== "a" || tokens.item(1) !== "c" ||
            !tokens.contains("a") || tokens.toggle("a") || box.className !== "c") throw Error();
        const probe = document.createElement("x");
        if (probe.classList.toggle("x",false) || probe.className) throw Error();
    """
    yield 'invalid class', False, SETUP + 'box.classList.add("a b");'
    yield 'probe attachment', False, 'document.body.appendChild(document.createElement("x"));'
    yield 'probe class', False, SETUP + ATTACH + 'box.classList.toggle("x");' + DETACH
    yield 'class budget', False, SETUP + 'box.classList.add(...Array(33).fill("a"));'
    yield 'forged list', False, 'DOMTokenList.prototype.toggle.call({}, "x");'
    yield 'document ancestry', True, SETUP + """
        const text = document.createTextNode("sample");
        const section = box.firstChild;
        if (!document.isConnected || document.nodeType !== 9 || box.isConnected || !(text instanceof Node) || !(root instanceof Node) || !(document instanceof Node) ||
            document.contains(section) || section.getRootNode() !== box || !box.contains(section))
            throw Error();
        root.appendChild(box);
        if (!section.isConnected || !document.contains(section) || !root.contains(section) || !root.contains(document.head) ||
            document.contains(null) || !section.isSameNode(box.firstChild) ||
            section.getRootNode() !== document || section.contains(root)) throw Error();
        box.remove();
        section.appendChild(text);
        if (text.isConnected || !box.contains(text) || text.getRootNode() !== box || document.contains(text)) throw Error();
        if (!document.contains(document.body) || !document.body.isSameNode(document.body)) throw Error();
    """
    yield 'temporary subtree', True, SETUP + """
        const section = box.firstChild;
        if (box.parentNode || section.parentNode !== box || section.tagName !== 'SECTION' ||
            section.firstChild !== null) throw Error();
        if (root.appendChild(box) !== box || box.parentNode !== root ||
            box.firstChild !== section || window.getComputedStyle(section).display !== 'block' ||
            root.removeChild(box) !== box || box.parentNode !== null) throw Error();
        box.innerHTML = '<span></span>';
        root.appendChild(box);
        if (section.parentNode !== null || getComputedStyle(box.firstChild).display !== 'inline')
            throw Error();
        root.removeChild(box);
    """
    yield 'mutation delivery', True, SETUP + """
        const observer = new MutationObserver(() => { throw Error(); });
        observer.observe(root, {childList:true});
        root.appendChild(box);
        root.removeChild(box);
        const pair = observer.takeRecords();
        if (pair.length !== 2 || pair[0].target !== root || pair[0].addedNodes[0] !== box ||
            pair[1].removedNodes[0] !== box) throw Error();
        observer.disconnect();
    """
    yield 'ordered remove and replace', True, SETUP + """
        const list = document.createElement('div');
        const left = document.createElement('p'), right = document.createElement('p');
        list.append(left, box, right);
        const observer = new MutationObserver(() => { throw Error(); });
        observer.observe(list, {childList:true});
        if (box.remove() !== undefined || box.parentNode !== null) throw Error();
        box.remove(); // Already detached, no new record.
        list.append(box);
        Element.prototype.replaceChildren.call(list, right);
        if (list.firstChild !== right || box.parentNode || left.parentNode) throw Error();
        Element.prototype.remove.call(right);
        const records = observer.takeRecords();
        if (records.length !== 4 || list.firstChild !== null) throw Error();
        const [middle, append, replace, last] = records;
        if (middle.previousSibling !== left || middle.nextSibling !== right ||
            middle.addedNodes.length || middle.removedNodes.length !== 1 ||
            middle.removedNodes[0] !== box || append.previousSibling !== right ||
            append.addedNodes[0] !== box || replace.addedNodes[0] !== right ||
            replace.removedNodes.length !== 3 || replace.removedNodes[0] !== left ||
            replace.removedNodes[1] !== right || replace.removedNodes[2] !== box ||
            last.previousSibling || last.nextSibling || last.addedNodes.length ||
            last.removedNodes[0] !== right) throw Error();
        observer.disconnect();
    """
    yield 'remove with text siblings', True, SETUP + """
        const holder = document.createElement('div');
        holder.append("before", box, "after");
        const observer = new MutationObserver(() => { throw Error(); });
        observer.observe(holder, {childList:true});
        box.remove();
        holder.replaceChildren();
        const [a, b] = observer.takeRecords();
        if (a.previousSibling.data !== "before" || a.nextSibling.data !== "after" ||
            a.previousSibling !== b.removedNodes[0] || a.nextSibling !== b.removedNodes[1]) throw Error();
        observer.disconnect();
        root.appendChild(box);
        box.remove();
        if (box.parentNode !== null) throw Error();
    """
    yield 'left attached', False, SETUP + ATTACH
    # Clean up even after a caught exception. Rejection must come from the
    # forbidden operation, not from accidentally leaving a subtree attached.
    for name, op in (
        ('document reassignment', 'document.constructor = Object'),
        ('document prototype change', 'Object.setPrototypeOf(document, {})'),
        ('element prototype change', 'Object.setPrototypeOf(box, {})'),
        ('element constructor change', 'box.constructor = Object'),
        ('forged receiver', 'Element.prototype.append.call(Object.create(HTMLElement.prototype), box)'),
        ('text receiver', 'Element.prototype.append.call(document.createTextNode("t"), box)'),
        ('script receiver', 'Element.prototype.append.call(document.createElement("script"), box)'),
        ('prototype script attachment', 'Element.prototype.append.call(box, document.createElement("script"))'),
        ('protected body removal', 'document.body.remove()'),
        ('protected script removal', 'document.currentScript.remove()'),
        ('forged removal', 'Element.prototype.remove.call(Object.create(HTMLElement.prototype))'),
        ('fragment receiver', 'Element.prototype.replaceChildren.call(document.createDocumentFragment())'),
        ('forged fragment', 'DocumentFragment.prototype.append.call(Object.create(DocumentFragment.prototype), box)'),
        ('fragment script', 'new DocumentFragment().append(document.createElement("script"))'),
        ('fragment probe', 'new DocumentFragment().prepend(document.createElement("x"))'),
        ('fragment ordinary object', 'new DocumentFragment().append({nodeType:1})'),
        ('fragment body', 'new DocumentFragment().append(document.body)'),
        ('fragment shared', 'window.frag = new DocumentFragment()'),
        ('fragment list assignment', 'box.childNodes[0] = box'),
        ('fragment list length', 'box.childNodes.length = 0'),
        ('fragment list redefine', 'Object.defineProperty(box.childNodes, "0", {value:box})'),
        ('fragment parent write', 'new DocumentFragment().parentNode = box'),
        ('fragment raw string ceiling', 'new DocumentFragment().append("x".repeat(65537))'),
        ('fragment child ceiling', 'new DocumentFragment().append(...Array(129).fill("x"))'),
        ('fragment transfer ceiling', 'const f = new DocumentFragment(); f.append(...Array(128).fill("x")); box.append(f)'),
        ('fragment checked markup', "box.innerHTML = '<input checked=\"checked\">'"),
        ('checked text input', 'document.createElement("input").checked = true'),
        ('clone descriptor', 'document.currentScript.cloneNode(true)'),
        ('clone ceiling', 'for(let i=0; i<128; i++)box.cloneNode(true)'),
        ('prototype script replacement', 'Element.prototype.replaceChildren.call(box, document.createElement("script"))'),
        ('shared node', 'window.published = box.firstChild'),
        ('event handler', "box.innerHTML = '<section onclick=\"x\"></section>'"),
        ('script element', "box.innerHTML = '<script></script>'"),
        ('style injection', "box.innerHTML = '<span style=\"display:none\"></span>'"),
        ('image resource', "box.innerHTML = '<img src=\"/asset\">';" + ATTACH + DETACH),
        ('form control', "box.innerHTML = '<input name=\"n\">';" + ATTACH + DETACH),
        ('script attachment', "root.appendChild(document.createElement('script'))"),
        ('unknown node', 'getComputedStyle({tagName:"SECTION"})'),
        ('detached node', 'getComputedStyle(box.firstChild)'),
        ('foreign removal', 'root.removeChild(box)'),
    ):
        yield name, False, SETUP + 'try {' + op + ';} catch (_) {}'
    for op in ('box.append("text")', 'box.firstChild.setAttribute("id","new")',
               'box.innerHTML = "<input>"', 'box.firstChild.replaceChildren()', 'box.firstChild.remove()',
               'Element.prototype.replaceChildren.call(box)'):
        yield 'attached mutation ' + op, False, SETUP + ATTACH + 'try {' + op + ';} catch (_) {}' + DETACH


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
