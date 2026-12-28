// One VM per form or isolated panel. Only a canvas panel can stay alive to
// redraw a native slider. The worker validates all outputs before display.
(() => {
    "use strict";
    // Selected once by the host, before evaluating any page script.
    const panel = globalThis.__loginPanel === true;
    delete globalThis.__loginPanel;
    const parentOrigin = panel && globalThis.__parentOrigin;
    delete globalThis.__parentOrigin;
    const panelConfig = !!parentOrigin && globalThis.__panelConfig === true;
    delete globalThis.__panelConfig;
    // Only a full document with worker-provided metadata has a layout API.
    const page = globalThis.__loginLocation;
    delete globalThis.__loginLocation;
    const runtime = !panel && globalThis.__loginRuntime;
    delete globalThis.__loginRuntime;
    const descriptors = !panel && globalThis.__loginScripts || [];
    delete globalThis.__loginScripts;
    let failed = false, finished = false, interactive = false, loaded = false, count = 0;
    let submitHandler = null, submitting = null;
    const callbacks = [], nodes = new WeakMap();
    function deny() {
        failed = true; // The page may catch an exception or reject a Promise.
        throw new Error("unsupported form");
    }
    if (!Array.isArray(descriptors) || descriptors.length > 16) deny();
    const bundlePage = !!(runtime && descriptors.length && page);
    const safe = value => String(value).replace(/[&<>"']/g,
        c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
    const tags = /^(body|main|section|div|p|span|br|h[1-6]|strong|label|form|button|input|img)$/;
    const attributes = /^(id|class|title|for|aria-label|action|method|enctype|autocomplete|name|type|value|placeholder|required)$/;
    const voidTag = tag => tag === "input" || tag === "br" || tag === "img";
    function set(node, key, value) {
        if (node.probe) deny();
        key = key.toLowerCase();
        if (node.tag === "canvas" && (key === "width" || key === "height")) {
            if (rendered || key in node.attrs || !/^[1-9]\d{0,2}$/.test(String(value)) ||
                Number(value) > (key === "width" ? 512 : 256)) deny();
            node.attrs[key] = Number(value);
            return;
        }
        const imageAttr = (node.tag === "img" || node.tag === "input") && (key === "src" || key === "alt");
        const rangeAttr = node.tag === "input" && /^(min|max|step)$/.test(key);
        if (panel && !(node.tag === "img" ? imageAttr : key === "id" || key === "class")) deny();
        if (submitting || (!attributes.test(key) && !imageAttr && !rangeAttr) || key in node.attrs) deny();
        const text = String(value);
        if (parentOrigin && node.tag === "img" && key === "src") {
            if (assetsIssued || rendered || sources.length >= 2 || key in node.attrs) deny();
            node.index = sources.length;
            sources.push(node);
        }
        node.attrs[key] = text;
    }
    // Observe the form tree only, before native input. No work queues,
    // records or implicit text nodes are allocated for unobserved pages.
    let observers, mutationQueued = false, mutationCount = 0;
    function checkObserver() {
        if (panel || submitting || rendered || failed) deny();
    }
    function MutationObserver(callback) {
        checkObserver();
        if (!new.target || typeof callback !== "function") deny();
        if (!observers) observers = {__proto__:null, length:0};
        if (observers.length >= 8) deny();
        const targets = new Map();
        let records = [];
        function takeRecords() {
            checkObserver();
            const pending = records;
            records = [];
            return pending;
        }
        this.takeRecords = takeRecords;
        this.disconnect = () => {
            checkObserver();
            targets.clear();
            records = [];
        };
        this.observe = (target, options) => {
            checkObserver();
            const node = nodes.get(target);
            if (target !== document && !(root && target === root) &&
                (!node || node.tag === "script" || node.tag === "#text")) deny();
            if (!options || typeof options !== "object" ||
                (!targets.has(target) && targets.size >= 8)) deny();
            const flags = Object.getOwnPropertyDescriptors(options);
            if (!Object.hasOwn(flags, "childList") || flags.childList.value !== true) deny();
            for (const key of Reflect.ownKeys(flags)) {
                if (key === "childList" || (key === "subtree" && typeof flags[key].value === "boolean")) continue;
                if ((key === "attributes" || key === "characterData") && flags[key].value === false) continue;
                deny();
            }
            targets.set(target, Object.hasOwn(flags, "subtree") && flags.subtree.value);
        };
        observers[observers.length++] = {
            accepts(node) {
                if (!targets.size) return false;
                if (targets.has(node.api)) return true;
                for (let n = node; n; n = n.parent) {
                    if (targets.get(n.api)) return true;
                    if (n === body || n === layoutRoot) return targets.get(document) || targets.get(root);
                }
                return false;
            },
            push(record) { records.push(record); },
            deliver:() => {
                if (records.length) callback.call(this, takeRecords(), this);
            }
        };
    }
    function deliverMutations() {
        mutationQueued = false;
        const length = observers.length;
        for (let i = 0; i < length; i++) observers[i].deliver();
    }
    // Materialize text only when observed. Retain the same node identity
    // for firstChild and subsequent mutation records.
    function facade(list, i, parent) {
        if (typeof list[i] === "string") {
            list[i] = nodes.get(createPart("#text", list[i]));
            list[i].parent = parent;
        }
        return list[i].api;
    }
    // [start, end) is the newly inserted range. A removal in the middle
    // has an empty range, not a new insertion of all following siblings.
    function mutation(node, start, removed = [], end = node.children.length) {
        if (start === end && !removed.length) return;
        let record;
        function snapshot(list, begin, parent, stop = list.length) {
            const result = [];
            for (let i = begin; i < stop; i++) result.push(facade(list, i, parent));
            return freeze(result);
        }
        for (let i = 0; i < observers.length; i++) {
            const observer = observers[i];
            if (!observer.accepts(node)) continue;
            if (!record) {
                checkObserver();
                if (++mutationCount > 128) deny();
                record = freeze({
                    type:"childList", target:node.api,
                    nextSibling:end < node.children.length ? facade(node.children, end, node) : null,
                    previousSibling:start ? facade(node.children, start - 1, node) : null,
                    addedNodes:snapshot(node.children, start, node, end),
                    removedNodes:snapshot(removed, 0, null),
                    attributeName:null, attributeNamespace:null, oldValue:null
                });
                if (!mutationQueued) {
                    mutationQueued = true;
                    queueMicrotask(deliverMutations);
                }
            }
            observer.push(record);
        }
    }
    function detach(node) {
        const old = node.children;
        node.children = [];
        for (const child of old) if (typeof child !== "string") child.parent = null;
        return old;
    }
    function append(parent, child) {
        if (submitting || parent.probe || !child || child.tag === "body" || child.tag === "script" ||
            child.parent || voidTag(parent.tag)) deny();
        for (let n = parent; n; n = n.parent) if (n === child) deny();
        // A fragment transfers its children once. Check ancestry before
        // detaching so a descendant cannot consume its own container.
        if (child.tag === "#fragment") {
            const moved = detach(child);
            if (observers) mutation(child, 0, moved);
            for (const item of moved) {
                if (typeof item === "string") parent.children.push(item);
                else append(parent, item);
            }
            return;
        }
        child.parent = parent;
        parent.children.push(child);
    }
    function childMethods(node) {
        function add(args, replace) {
            if (submitting || node.probe || voidTag(node.tag)) deny();
            const removed = replace ? detach(node) : undefined;
            const start = node.children.length;
            for (const arg of args) {
                if (typeof arg === "string") node.children.push(arg);
                else append(node, nodes.get(arg));
            }
            if (observers) mutation(node, start, removed);
        }
        return {
            appendChild(child) {
                const start = node.children.length;
                append(node, nodes.get(child));
                if (observers) mutation(node, start);
                return child;
            },
            append(...args) { add(args, false); },
            ...(!panel && {replaceChildren(...args) { add(args, true); }})
        };
    }
    function createPart(tag, text) {
        if (panel || submitting || ++count > 128) deny();
        const node = {tag, children:[], parent:null, attrs:Object.create(null)};
        if (tag === "#fragment") return node.api = bundlePage
            ? dom({nodeType:11, nodeName:"#document-fragment"}, node, false, DocumentFragment.prototype)
            : dom({nodeType:11, ...childMethods(node)}, node);
        node.text = String(text);
        return node.api = dom({
            nodeType:3, nodeName:"#text", get data() { return node.text; },
            get nodeValue() { return node.text; }, get textContent() { return node.text; }
        }, node, false, bundlePage ? Node.prototype : null);
    }
    // Classic scripts may share plain data and page-local module methods.
    // Keep references for array.push() and object updates. Check again before
    // rendering because code may retain a reference to an assigned object.
    const shared = Object.create(null);
    const exportedNames = [];
    const define = Object.defineProperty;
    const realm = globalThis, descriptor = Object.getOwnPropertyDescriptor;
    const protoOf = Object.getPrototypeOf, keysOf = Reflect.ownKeys;
    const registryName = /^__[A-Z][A-Z0-9_]{0,59}__$/;
    const mirrors = Object.create(null);
    const mapSize = Function.prototype.call.bind(descriptor(Map.prototype, "size").get);
    const visitMap = Function.prototype.call.bind(Map.prototype.forEach);
    // Network information is unavailable. Permit normal feature detection
    // without exposing real connection details or adding own properties.
    const navigatorInfo = {userAgent:"Mozilla/5.0 (Kindle; Mobile) Kindle-Legado"};
    const reserved = /^(?:on.*|__proto__|constructor|prototype|cookie|history|frames|parent|top|self|opener|origin|name|screen|crypto|indexedDB|postMessage|open|close|removeEventListener|dispatchEvent)$/i;
    function checkData(value, depth = 0, budget = {left:128, methods:8, plugins:24}, inList = false) {
        if (--budget.left < 0 || depth > (budget.registry ? 10 : 5)) deny();
        if (value === null || typeof value === "boolean" || Number.isFinite(value)) return;
        if (typeof value === "string" && value.length <= 4096) return;
        if (typeof value !== "object" || nodes.has(value) || linkRecords.has(value)) deny();
        const proto = Object.getPrototypeOf(value);
        if (Array.isArray(value)) {
            if (proto !== Array.prototype || value.length > 128) deny();
        } else if (proto !== Object.prototype && proto !== null) deny();
        // Some SDKs decorate a plain event queue with an observer and
        // its producer. Accept only that pair on dense page-local arrays.
        // Entries are still checked as data, and the host calls neither.
        const queue = bundlePage && depth <= 2 && Array.isArray(value) &&
            Object.hasOwn(value, "push") && Object.hasOwn(value, "observe");
        if (queue) {
            if (typeof ownData(value, "push") !== "function" ||
                typeof ownData(value, "observe") !== "function" ||
                Reflect.ownKeys(value).length !== value.length + 3 ||
                (budget.methods -= 2) < 0) deny();
            for (let i = 0; i < value.length; i++) ownData(value, i);
        }
        for (const key of Reflect.ownKeys(value)) {
            // Module manifests index records by package name plus URL.
            if (typeof key !== "string" || key.length > (budget.registry ? 512 : 64)) deny();
            if (queue && (key === "observe" || key === "push")) continue;
            const property = Object.getOwnPropertyDescriptor(value, key);
            if (!property || !("value" in property)) deny();
            // A module can register methods before a later script mounts it.
            // No callbacks in arrays, accessors, thenables or panel exports.
            if (runtime && depth < 2 && !Array.isArray(value) && typeof property.value === "function") {
                if (key === "then" || reserved.test(key) || --budget.methods < 0) deny();
                continue;
            }
            // A plugin list contains records, never bare callables.
            // Do not allow arbitrary methods on objects nested in arrays.
            if (bundlePage && inList && key === "apply" && typeof property.value === "function") {
                const name = ownData(value, "name");
                const version = ownData(value, "version");
                if (typeof name !== "string" || !identifier.test(name) ||
                    typeof version !== "string" || version.length > 64 ||
                    Reflect.ownKeys(value).length !== 3 || --budget.plugins < 0) deny();
                continue;
            }
            checkData(property.value, depth + 1, budget, Array.isArray(value));
        }
    }
    // Classic bundlers publish a queue before the runtime replaces push().
    // Accept only dense [ids, factoryTable, optionalRuntime] records, never
    // turn arbitrary data arrays into callback lists. Validate retained aliases
    // again before returning any form. No factory is invoked by the bridge.
    const moduleQueue = /^(?:webpackChunk|webpackJsonp|rspackChunk|chunk[_$])[A-Za-z0-9_@.$/-]{0,112}$/;
    const identifier = /^[A-Za-z_$][A-Za-z0-9_$]{0,63}$/;
    function ownData(obj, key) {
        const prop = descriptor(obj, key);
        if (!prop || !("value" in prop)) deny();
        return prop.value;
    }
    function dense(list, limit, queue = false) {
        if (!Array.isArray(list) || Object.getPrototypeOf(list) !== Array.prototype ||
            list.length > limit) deny();
        const keys = Reflect.ownKeys(list);
        if (keys.length !== list.length + 1 && !(queue && keys.length === list.length + 2 &&
            typeof ownData(list, "push") === "function")) deny();
    }
    // Classic loaders initialise a hidden namespace on the JS global, then
    // probe document.defaultView. Mirror only page-owned data descriptors,
    // never the realm itself, global accessors, panel APIs or host hooks.
    function namespace(key, desc) {
        return bundlePage && typeof key === "string" && registryName.test(key) &&
            !reserved.test(key) && desc && desc.writable === true && !desc.enumerable &&
            !desc.configurable && desc.value !== null && typeof desc.value === "object" &&
            protoOf(desc.value) === Object.prototype && !nodes.has(desc.value);
    }
    // Loader instances have cyclic state. Only a named/versioned class
    // instance can occupy the runtime's private instance list. Never walk
    // its prototype, invoke a hook or serialize it into a native response.
    function checkInstances(list) {
        dense(list, 16);
        for (let i = 0; i < list.length; i++) {
            const instance = ownData(list, i);
            if (!instance || typeof instance !== "object" || nodes.has(instance)) deny();
            const proto = protoOf(instance);
            if (!proto || proto === Object.prototype || protoOf(proto) !== Object.prototype ||
                typeof ownData(proto, "constructor") !== "function" || "then" in instance) deny();
            const name = ownData(instance, "name"), version = ownData(instance, "version");
            if (typeof name !== "string" || !name || name.length > 128 ||
                typeof version !== "string" || version.length > 64) deny();
            const fields = keysOf(instance);
            if (fields.length > 32) deny();
            for (const field of fields) {
                if (typeof field !== "string" || !identifier.test(field)) deny();
                const item = ownData(instance, field);
                if (typeof item === "function" || nodes.has(item) || item === realm ||
                    item === window || item === document) deny();
            }
        }
    }
    // host -> scope -> package -> version -> provider. Only get/lib
    // are provider factories. No generic method exemption for metadata.
    function checkProviders(table, budget, depth = 0) {
        if (!table || typeof table !== "object" || nodes.has(table) ||
            (protoOf(table) !== null && protoOf(table) !== Object.prototype)) deny();
        if (depth === 4 && (typeof ownData(table, "version") !== "string" ||
            typeof ownData(table, "from") !== "string" ||
            typeof ownData(table, "get") !== "function")) deny();
        for (const key of keysOf(table)) {
            if (--budget.left < 0 || typeof key !== "string" || !key.length ||
                key.length > 256 || key === "then" || reserved.test(key)) deny();
            const entry = ownData(table, key);
            if (depth < 4) checkProviders(entry, budget, depth + 1);
            else if ((key === "get" || key === "lib") && typeof entry === "function") {
                if (--budget.methods < 0) deny();
            } else if (entry !== undefined) checkData(entry, 2, budget);
        }
    }
    function checkRegistry(value) {
        const fields = keysOf(value), budget = {registry:true, left:768, methods:16, plugins:24};
        if (fields.length > 32) deny();
        for (const field of fields) {
            if (typeof field !== "string" || !identifier.test(field) || field === "then" ||
                reserved.test(field)) deny();
            const item = ownData(value, field);
            if (field === "__SHARE__") {
                checkProviders(item, budget);
            } else if (field === "__INSTANCES__") {
                checkInstances(item);
            } else if (item && typeof item === "object" && protoOf(item) === Map.prototype) {
                if (mapSize(item) > 32 || keysOf(item).length) deny();
                visitMap(item, (entry, id) => {
                    if (typeof id !== "string" || id.length > 128) deny();
                    checkData(entry, 2, budget);
                });
            } else checkData(item, 1, budget);
        }
    }
    function mirror(key) {
        if (!bundlePage || typeof key !== "string" || !registryName.test(key) ||
            (key in shared && !mirrors[key])) return;
        const desc = descriptor(realm, key);
        if (!desc) return;
        if (!namespace(key, desc)) deny();
        if (!mirrors[key]) {
            if (submitting || rendered || ++ordinaryExports > 16) deny();
            mirrors[key] = true;
            exportedNames.push(key);
        }
        // Repeated reads return an alias already owned by this same VM.
        // Avoid traversing a whole mutable package manifest on every lookup.
        // Validate on adoption, replacement and again before any form escapes.
        if (rendered || shared[key] !== desc.value) checkRegistry(desc.value);
        // Proxy invariants require an actual non-configurable target slot.
        if (shared[key] !== desc.value) define(shared, key, desc);
    }
    // The TypeScript browser helpers are a fixed set of page-local
    // functions. They cannot take an ordinary export slot or replace a hook.
    const tsHelper = /^__(?:extends|assign|rest|decorate|param|metadata|awaiter|generator|exportStar|createBinding|values|read|spread|spreadArrays?|await|asyncGenerator|asyncDelegator|asyncValues|makeTemplateObject|importStar|importDefault|classPrivateField(?:Get|Set|In))$/;
    let ordinaryExports = 0;
    function checkExport(key, value) {
        if (bundlePage && tsHelper.test(key)) {
            if (typeof value !== "function" || "then" in value ||
                keysOf(value).some(k => k !== "name" && k !== "prototype" && k !== "length")) deny();
            return;
        }
        if (!bundlePage || !moduleQueue.test(key) || !Array.isArray(value)) return checkData(value);
        dense(value, 32, true);
        let remaining = 256;
        for (let i = 0; i < value.length; i++) {
            const record = ownData(value, i);
            dense(record, 3);
            const ids = ownData(record, 0), table = ownData(record, 1);
            dense(ids, 32);
            if (!ids.length || !table || typeof table !== "object" || nodes.has(table) ||
                ![null, Object.prototype].includes(Object.getPrototypeOf(table))) deny();
            for (let j = 0; j < ids.length; j++) {
                const id = ownData(ids, j);
                if (!(Number.isSafeInteger(id) && id >= 0) &&
                    !(typeof id === "string" && /^[A-Za-z0-9_@.$/-]{1,128}$/.test(id))) deny();
            }
            for (const id of Reflect.ownKeys(table)) {
                if (--remaining < 0 || typeof id !== "string" || id === "then" ||
                    !/^[A-Za-z0-9_@.$/-]{1,128}$/.test(id) || reserved.test(id) ||
                    typeof ownData(table, id) !== "function") deny();
            }
            if (record.length === 3 && typeof ownData(record, 2) !== "function") deny();
        }
    }
    // Stateless UTF-8 only, for page-local bundles. No streams or host codecs.
    function addUTF8(api) {
        const limit = 4096, Bytes = Uint8Array, View = DataView;
        const bind = fn => Function.prototype.call.bind(fn);
        const point = bind(String.prototype.codePointAt), character = String.fromCodePoint;
        const size = bind(descriptor(ArrayBuffer.prototype, "byteLength").get);
        const byteLength = bind(descriptor(protoOf(Bytes.prototype), "byteLength").get);
        const isView = ArrayBuffer.isView;
        // A view can shadow byteLength, byteOffset and buffer with own fields.
        function viewOf(proto) {
            const length = bind(descriptor(proto, "byteLength").get);
            const offset = bind(descriptor(proto, "byteOffset").get);
            const backing = bind(descriptor(proto, "buffer").get);
            return input => new Bytes(backing(input), offset(input), length(input));
        }
        const typed = viewOf(protoOf(Bytes.prototype)), data = viewOf(View.prototype);
        function options(value, decoding) {
            const flags = {__proto__:null};
            if (value == null) return flags;
            if (typeof value !== "object" || (protoOf(value) !== null && protoOf(value) !== Object.prototype))
                throw new TypeError("Invalid UTF-8 options");
            for (const key of keysOf(value)) {
                const flag = descriptor(value, key)?.value;
                if (typeof flag !== "boolean" || (decoding ? key !== "stream" || flag :
                    key !== "fatal" && key !== "ignoreBOM")) throw new TypeError("Unsupported UTF-8 option");
                flags[key] = flag;
            }
            return flags;
        }
        function write(text, bytes, capacity) {
            if (text.length > limit || capacity > limit) deny();
            let read = 0, written = 0;
            while (read < text.length) {
                let cp = point(text, read);
                if (cp >= 0xd800 && cp <= 0xdfff) cp = 0xfffd;
                const n = cp < 128 ? 1 : cp < 2048 ? 2 : cp < 65536 ? 3 : 4;
                if (written + n > capacity) break;
                read += n === 4 ? 2 : 1;
                if (bytes) {
                    for (let j = n - 1; j; j--) {
                        bytes[written + j] = 128 | (cp & 63);
                        cp >>= 6;
                    }
                    bytes[written] = cp | (n === 1 ? 0 : n === 2 ? 192 : n === 3 ? 224 : 240);
                }
                written += n;
            }
            return {read, written};
        }
        class TextEncoder {
            get encoding() { return "utf-8"; }
            encode(source = "") {
                const text = `${source}`;
                const {read, written} = write(text, null, limit);
                if (read !== text.length) deny();
                const bytes = new Bytes(written);
                write(text, bytes, written);
                return bytes;
            }
            encodeInto(source, destination) {
                if (!(destination instanceof Bytes)) throw new TypeError("Expected Uint8Array");
                const bytes = typed(destination);
                return write(`${source}`, bytes, byteLength(bytes));
            }
        }
        class TextDecoder {
            #fatal;
            #ignoreBOM;
            constructor(label = "utf-8", opts) {
                if (!/^[\t\n\f\r ]*(?:utf-?8|unicode-1-1-utf-8|unicode11utf8|(?:x-)?unicode20utf8)[\t\n\f\r ]*$/i.test(label))
                    throw new RangeError("Unsupported encoding");
                const flags = options(opts, false);
                this.#fatal = !!flags.fatal;
                this.#ignoreBOM = !!flags.ignoreBOM;
            }
            get encoding() { return "utf-8"; }
            get fatal() { return this.#fatal; }
            get ignoreBOM() { return this.#ignoreBOM; }
            decode(input, opts) {
                options(opts, true);
                if (input === undefined) return "";
                const bytes = isView(input) ? (input instanceof View ? data : typed)(input)
                    : new Bytes(input, 0, size(input));
                const end = byteLength(bytes);
                if (end > limit) deny();
                let i = !this.#ignoreBOM && bytes[0] === 239 && bytes[1] === 187 && bytes[2] === 191 ? 3 : 0;
                let text = "";
                while (i < end) {
                    const a = bytes[i++];
                    if (a < 128) { text += character(a); continue; }
                    let n = a < 194 || a > 244 ? -1 : a < 224 ? 1 : a < 240 ? 2 : 3;
                    let cp = a & (n === 1 ? 31 : n === 2 ? 15 : 7);
                    // Reject overlong sequences, surrogates and values > U+10FFFF.
                    // A non-continuation byte starts the next scalar.
                    let lo = a === 224 ? 160 : a === 240 ? 144 : 128;
                    let hi = a === 237 ? 159 : a === 244 ? 143 : 191;
                    while (n > 0 && i < end && bytes[i] >= lo && bytes[i] <= hi) {
                        cp = (cp << 6) | (bytes[i++] & 63);
                        lo = 128; hi = 191; n--;
                    }
                    if (n) {
                        if (this.#fatal) throw new TypeError("Invalid UTF-8");
                        cp = 0xfffd;
                    }
                    text += character(cp);
                }
                return text;
            }
        }
        Object.assign(api, {TextEncoder, TextDecoder});
    }
    const withoutPrototype = Object.setPrototypeOf, readProperty = Reflect.get;
    function dom(api, node, isWindow = false, prototype = null) {
        // Use actual properties so later scripts see the same data through
        // reads, 'in', own-property probes and enumeration. Keep the fixed
        // window API out of the page-data count and final validation pass.
        // Ordinary facades are fresh private objects. Reuse them instead
        // of constructing and copying a descriptor for every DOM method.
        let target = withoutPrototype(api, prototype);
        if (isWindow) {
            const descriptors = Object.getOwnPropertyDescriptors(api);
            for (const key of Object.keys(descriptors)) descriptors[key].enumerable = false;
            target = Object.defineProperties(shared, descriptors);
        }
        const proxy = new Proxy(target, {
            ...(isWindow && bundlePage && {
                has(obj, key) { mirror(key); return key in obj; },
                getOwnPropertyDescriptor(obj, key) {
                    mirror(key);
                    return descriptor(obj, key);
                }
            }),
            get(obj, key) {
                if (isWindow) mirror(key);
                // Promise resolution probes the return value of appendChild
                // for a then method. DOM nodes are ordinary non-thenables.
                if (node && key === "then") return undefined;
                if (obj === navigatorInfo && bundlePage &&
                    (key === "connection" || key === "mozConnection" || key === "webkitConnection"))
                    return undefined;
                if (key in obj) {
                    if (isWindow && !(key in api) && !mirrors[key]) checkExport(key, obj[key]);
                    return readProperty(obj, key, proxy);
                }
                // Optional SDK probes are ordinary reads on a page global.
                // This never exposes missing properties on DOM nodes or panels.
                if (isWindow && bundlePage && typeof key === "string" &&
                    (identifier.test(key) || moduleQueue.test(key)) && !reserved.test(key) &&
                    !(key in realm)) return undefined;
                return deny(); // In particular, never emulate reading field values.
            },
            set(obj, key, value) {
                if (submitting || node?.probe) deny();
                if (key === "location" && (isWindow || (!node && key in obj))) {
                    navigate(value);
                    return true;
                }
                if (key === "href" && obj === coordinates) {
                    navigate(value);
                    return true;
                }
                if (isWindow) {
                    mirror(key);
                    if (mirrors[key]) {
                        if (!namespace(key, {value, writable:true})) deny();
                        checkRegistry(value);
                        realm[key] = shared[key] = value;
                        return true;
                    }
                    if (parentOrigin && key === "onmessage") {
                        setMessage(value);
                        return true;
                    }
                    if (key === "onload") {
                        setLoad(value);
                        return true;
                    }
                    if (typeof key !== "string" || !(identifier.test(key) ||
                        (bundlePage && moduleQueue.test(key) && Array.isArray(value))) ||
                        reserved.test(key) || key in api ||
                        (!(key in shared) && (key in realm ||
                         (!(bundlePage && tsHelper.test(key)) && ++ordinaryExports > 16)))) deny();
                    checkExport(key, value);
                    // The host API and any existing global are never shadowed.
                    // Bare module names and window.name see the same updates.
                    if (!(key in shared)) exportedNames.push(key);
                    if (runtime && !(key in shared)) {
                        define(realm, key, {
                            get:() => proxy[key], set:next => { proxy[key] = next; }
                        });
                    }
                    shared[key] = value;
                    return true;
                }
                if (key === "cookie" && !node && key in obj) {
                    assignCookie(value);
                    return true;
                }
                if (key === "onreadystatechange" && !node && key in obj) {
                    if (loaded) deny();
                    subscribe(callbacks, document, "readystatechange", value, undefined, true);
                    return true;
                }
                if (!node || typeof key !== "string") deny();
                if (bundlePage && node.tag === "input" && key === "checked") {
                    // Inert property copied by cloneNode, never markup or a
                    // submitted field. The form whitelist is unchanged.
                    if (rendered || typeof value !== "boolean" ||
                        (node.attrs.type !== "radio" && node.attrs.type !== "checkbox")) deny();
                    node.checked = value;
                } else if (node.tag === "script") {
                    if (key === "onload" || key === "onerror") {
                        // Loaders clear both properties inside their load callback.
                        // A failed request still aborts in the worker.
                        if (node.fixed || rendered || (node.done && value !== null)) deny();
                        subscribe(node.listeners, node.api, key === "onload" ? "load" : "error",
                            value, undefined, true);
                    } else if (key === "timeout") {
                        // Page-local loader hint. Never change the host deadline.
                        if (node.queued || rendered || !Number.isInteger(value) ||
                            value < 0 || value > 120000) deny();
                        node.timeout = value;
                    } else setScript(node, key === "crossOrigin" ? "crossorigin" : key, value);
                } else if (node.tag === "#text") {
                    if (key !== "textContent" && key !== "nodeValue" && key !== "data") deny();
                    node.text = String(value);
                } else if (node.tag === "#fragment" && key !== "textContent") deny();
                else if (parentOrigin && node.tag === "img" && key === "onload") {
                    if (node.complete || (value !== null && typeof value !== "function")) deny();
                    node.onload = value;
                } else if (node.tag === "canvas" && key.startsWith("on")) {
                    listenCanvas(key.slice(2), value);
                } else if (key === "onsubmit" && node.tag === "form") {
                    onSubmit(node, value);
                } else if (key === "textContent" || key === "innerHTML") {
                    if ((panel && node.children.length) || voidTag(node.tag)) deny();
                    const text = String(value);
                    const removed = node.children.length ? detach(node) : undefined;
                    if (key === "innerHTML") parse(node, text);
                    else if (text || panel) node.children.push(text);
                    if (observers) mutation(node, 0, removed);
                } else if (!panel && key === "required" && !value) {
                    if (key in node.attrs) deny();
                } else {
                    set(node, key === "className" ? "class" : key === "htmlFor" ? "for" : key, value);
                }
                return true;
            },
            defineProperty(obj, key, desc) {
                // Non-enumerable namespaces get the same checks on publication
                // and before rendering. No getters or API replacements.
                if (!isWindow || !bundlePage || submitting || rendered || typeof key !== "string" ||
                    key in obj || key in realm || !Object.hasOwn(desc, "value") ||
                    desc.value === null || typeof desc.value !== "object" ||
                    Object.getPrototypeOf(desc.value) !== Object.prototype) deny();
                if (namespace(key, desc)) {
                    define(realm, key, desc);
                    mirror(key);
                    return true;
                }
                proxy[key] = desc.value;
                define(obj, key, {value:desc.value, enumerable:!!desc.enumerable,
                    writable:!!desc.writable, configurable:!!desc.configurable});
                return true;
            },
            deleteProperty: deny, setPrototypeOf: deny
        });
        if (node) nodes.set(proxy, node);
        return proxy;
    }
    let canvas = null;
    const sources = [];
    let assetsIssued = false, assetsPending = false;
    // Only actual element facades inherit these interfaces. Identity alone
    // grants no access to the private tree or to the script-loading path.
    function elementNode(receiver) {
        const node = nodes.get(receiver);
        if (!node || node.tag === "script" || node.tag[0] === "#") deny();
        return node;
    }
    // Private records only. Script descriptors, the document shell and
    // unattached feature probes never enter the ordinary content tree.
    function treeNode(value) {
        const node = nodes.get(value);
        if (!node || node.tag === "script") deny();
        return node;
    }
    function treeError(name, code) {
        const err = new Error(name);
        err.name = name;
        err.code = code;
        throw err;
    }
    function position(list, child) {
        for (let i = 0; i < list.length; i++) if (list[i] === child) return i;
        return -1;
    }
    function erase(list, index) {
        for (let i = index + 1; i < list.length; i++) list[i - 1] = list[i];
        list.length--;
    }
    function unlink(node) {
        const parent = node.parent;
        const at = position(parent.children, node);
        if (at < 0) deny();
        erase(parent.children, at);
        node.parent = null;
        if (observers) mutation(parent, at, [node], at);
    }
    function edit(parent, args, mode, reference = null) {
        if (submitting || rendered || failed || parent.probe || args.length > 128 ||
            parent.tag === "#text" || voidTag(parent.tag)) deny();
        // Check all arguments, including ancestors and the insertion
        // point, before draining a fragment or detaching any live node.
        const before = reference === null ? null : treeNode(reference);
        if (before && before.parent !== parent) treeError("NotFoundError", 8);
        let slots = mode === "replace" ? 0 : parent.children.length;
        for (let i = 0; i < args.length; i++) {
            if (mode !== "insert" && typeof args[i] === "string") {
                if (args[i].length > 65536) deny();
                slots++;
                continue;
            }
            const child = treeNode(args[i]);
            if (child === body || child.probe) deny();
            for (let n = parent; n; n = n.parent)
                if (child === n) treeError("HierarchyRequestError", 3);
            if (child.tag === "#fragment") slots += child.children.length;
            else if (mode === "replace" || child.parent !== parent) slots++;
            args[i] = child;
        }
        // Bound the work requested, including duplicate arguments, before
        // changing either tree. Existing siblings can still be reordered.
        if (slots > 128) deny();
        if (before && before === args[0]) return;
        const removed = mode === "replace" ? detach(parent) : [];
        const added = [];
        for (let i = 0; i < args.length; i++) {
            const item = args[i];
            if (typeof item !== "string" && item.tag === "#fragment") {
                const batch = detach(item);
                if (observers) mutation(item, 0, batch);
                for (let j = 0; j < batch.length; j++) added[added.length] = batch[j];
            } else {
                if (typeof item !== "string") {
                    if (item.parent) unlink(item);
                    else {
                        // Passing a node twice moves it to its final slot.
                        const at = position(added, item);
                        if (at >= 0) erase(added, at);
                    }
                }
                added[added.length] = item;
            }
        }
        const list = parent.children;
        const start = mode === "prepend" ? 0 : before ? position(list, before) : list.length;
        if (start < 0) deny();
        for (let i = list.length - 1; i >= start; i--) list[i + added.length] = list[i];
        for (let i = 0; i < added.length; i++) {
            const child = list[start + i] = added[i];
            if (typeof child !== "string") child.parent = parent;
        }
        if (observers) mutation(parent, start, removed, start + added.length);
    }
    function childAt(node, index) {
        return index >= 0 && index < node.children.length ? facade(node.children, index, node) : null;
    }
    function sibling(node, offset) {
        const parent = node.parent;
        return parent ? childAt(parent, position(parent.children, node) + offset) : null;
    }
    // Re-read the current child array after replaceChildren. Never expose
    // this array itself, even via an iterator or callback.
    const ListProxy = Proxy;
    function liveList(node) {
        if (Object.hasOwn(node, "list")) return node.list;
        const numeric = key => typeof key === "string" && /^(0|[1-9]\d{0,2})$/.test(key);
        const api = {
            __proto__:null,
            get length() { return node.children.length; },
            item:i => childAt(node, i >>> 0),
            *[Symbol.iterator]() {
                for (let i = 0; i < node.children.length; i++) yield childAt(node, i);
            }
        };
        return node.list = new ListProxy(api, {
            get(target, key) {
                if (numeric(key)) return childAt(node, +key) ?? undefined;
                return target[key];
            },
            has:(target, key) => numeric(key) ? +key < node.children.length : key in target,
            set:deny, deleteProperty:deny, defineProperty:deny, setPrototypeOf:deny, preventExtensions:deny
        });
    }
    function cloneTree(source, deep) {
        if (failed || rendered || submitting || source === body || source.probe) deny();
        if (source.tag === "#text") return nodes.get(createPart("#text", source.text));
        const copy = source.tag === "#fragment" ? nodes.get(createPart("#fragment")) : create(source.tag);
        for (const key in source.attrs) set(copy, key, source.attrs[key]);
        if (source.tag === "input") copy.checked = source.checked === true;
        if (deep) for (let i = 0; i < source.children.length; i++) {
            const child = source.children[i];
            if (typeof child === "string") copy.children.push(child);
            else append(copy, cloneTree(child, true));
        }
        return copy;
    }
    // Trace only private node records. Never follow script-supplied
    // parentNode properties or getters while walking the tree.
    function parentOf(value) {
        if (value === document) return null;
        if (value === root) return document;
        if (value === body.api || value === head) return root || document;
        if (value === viewport && viewport) return head;
        if (inertScripts.includes(value)) return head;
        const node = nodes.get(value);
        if (!node) throw new TypeError("Expected a node");
        if (node.tag === "script") return node.fixed || node.attached ? head : null;
        return node.parent?.api ?? null;
    }
    class Node extends null {
        constructor() { throw new TypeError("Illegal constructor"); }
        get ownerDocument() { return this === document ? null : document; }
        get parentNode() { return parentOf(this); }
        get textContent() {
            if (this === document) return null;
            if (submitting || rendered) deny();
            let text = "";
            function collect(item) {
                if (typeof item === "string") text += item;
                else if (item.tag === "#text") text += item.text;
                else for (const child of item.children) collect(child);
                if (text.length > 65536) deny();
            }
            collect(treeNode(this));
            return text;
        }
        get childNodes() { return liveList(treeNode(this)); }
        get firstChild() { return childAt(treeNode(this), 0); }
        get lastChild() {
            const node = treeNode(this);
            return childAt(node, node.children.length - 1);
        }
        get nextSibling() { return sibling(treeNode(this), 1); }
        get previousSibling() { return sibling(treeNode(this), -1); }
        hasChildNodes() { return treeNode(this).children.length !== 0; }
        cloneNode(deep = false) { return cloneTree(treeNode(this), deep).api; }
        appendChild(child) {
            edit(treeNode(this), [child], "insert");
            return child;
        }
        insertBefore(child, reference) {
            edit(treeNode(this), [child], "insert", reference);
            return child;
        }
        removeChild(child) {
            const parent = treeNode(this), target = treeNode(child);
            if (failed || rendered || submitting || parent.probe || target.probe || target === body) deny();
            if (target.parent !== parent) treeError("NotFoundError", 8);
            unlink(target);
            return child;
        }
        contains(other) {
            parentOf(this);
            if (!arguments.length) throw new TypeError("Expected a node");
            for (let n = other; n != null; n = parentOf(n)) {
                if (n === this) return true;
            }
            return false;
        }
        get isConnected() { return this.getRootNode() === document; }
        getRootNode() {
            let n = this;
            for (;;) {
                const p = parentOf(n);
                if (!p) return n;
                n = p;
            }
        }
        isSameNode(other) {
            parentOf(this);
            if (other != null) parentOf(other);
            return this === other;
        }
    }
    function fragmentNode(receiver) {
        const node = treeNode(receiver);
        if (node.tag !== "#fragment") deny();
        return node;
    }
    class DocumentFragment extends Node {
        constructor() {
            if (new.target !== DocumentFragment || rendered || failed) deny();
            return createPart("#fragment");
        }
        append(...items) { edit(fragmentNode(this), items, "append"); }
        prepend(...items) { edit(fragmentNode(this), items, "prepend"); }
        replaceChildren(...items) { edit(fragmentNode(this), items, "replace"); }
        getElementById(id) { return find(fragmentNode(this), String(id)); }
    }
    class Element extends Node {
        constructor() { throw new TypeError("Illegal constructor"); }
        get classList() { return classes.listOf(this); }
        get className() { return classes.listOf(this).value; }
        append(...items) { edit(elementNode(this), items, "append"); }
        prepend(...items) { edit(elementNode(this), items, "prepend"); }
        replaceChildren(...items) { edit(elementNode(this), items, "replace"); }
        remove() {
            const node = elementNode(this);
            if (failed || submitting || rendered || node === body) deny();
            const parent = node.parent;
            if (!parent) return;
            if (parent === layoutRoot) {
                root.removeChild(this);
                return;
            }
            if (node.probe || parent.probe) deny();
            unlink(node);
        }
    }
    class HTMLElement extends Element {}
    function elementDOM(api, node) {
        if (bundlePage) api.nodeName = api.tagName;
        const proxy = dom(api, node, false, bundlePage ? HTMLElement.prototype : null);
        if (classes) classes.bind(api, proxy, node);
        return proxy;
    }
    const classes = bundlePage && (() => {
        const owners = new WeakMap();
        const lookup = owners.get.bind(owners), register = owners.set.bind(owners);
        const make = Object.create, lock = Object.freeze;
        function owner(list) {
            const node = lookup(list);
            if (!node || failed || submitting || rendered) deny();
            return node;
        }
        function token(value) {
            if (typeof value !== "string" || !/^[A-Za-z0-9_:-]{1,64}$/.test(value)) deny();
            return value;
        }
        function words(node) {
            const text = node.attrs.class ?? "";
            if (text.length > 1024) deny();
            const result = new Set();
            for (const word of text.split(/[ \t\r\n\f]+/)) {
                if (word) result.add(token(word));
                if (result.size > 32) deny();
            }
            return result;
        }
        function change(list, values, force) {
            const node = owner(list);
            if (node.probe || node.tag === "script" || values.length > 32) deny();
            const items = words(node);
            let changed = false, present;
            for (const value of values) {
                const word = token(value);
                const has = items.has(word);
                present = force === undefined ? !has : !!force;
                if (has === present) continue;
                if (present) items.add(word);
                else items.delete(word);
                changed = true;
            }
            // Validate the entire set before modifying the single allowed attribute.
            if (changed) {
                let text = "";
                if (items.size > 32) deny();
                for (const word of items) text += (text ? " " : "") + token(word);
                if (text.length > 1024 || node.probe || failed || submitting || rendered) deny();
                node.attrs.class = text;
            }
            return present;
        }
        class DOMTokenList extends null {
            constructor() { throw new TypeError("Illegal constructor"); }
            get value() { return owner(this).attrs.class ?? ""; }
            get length() { return words(owner(this)).size; }
            toString() { return this.value; }
            item(i) { return [...words(owner(this))][i >>> 0] ?? null; }
            contains(word) { return words(owner(this)).has(token(word)); }
            add(...values) { change(this, values, true); }
            remove(...values) { change(this, values, false); }
            toggle(word, force) { return change(this, [word], force); }
        }
        lock(DOMTokenList.prototype);
        lock(DOMTokenList);
        const elements = new WeakMap();
        const read = elements.get.bind(elements), put = elements.set.bind(elements);
        function bind(api, proxy, node) {
            // Getters can be invoked through either the facade or its receiver.
            const entry = {node:node || {attrs:make(null)}, list:null};
            put(api, entry);
            put(proxy, entry);
        }
        function listOf(receiver) {
            const entry = read(receiver);
            if (!entry) throw new TypeError("Illegal receiver");
            if (!entry.list) {
                entry.list = lock(make(DOMTokenList.prototype));
                register(entry.list, entry.node);
            }
            return entry.list;
        }
        function detached(name) {
            if (failed || submitting || rendered || ++count > 128) deny();
            const element = {nodeType:1, tagName:name, nodeName:name, parentNode:null};
            // No node parameter: the facade is not a candidate for append,
            // serialization, form submission, observation or resource dispatch.
            return elementDOM(element);
        }
        return {DOMTokenList, bind, listOf, detached};
    })();
    function create(tag) {
        if (submitting) deny();
        tag = String(tag).toLowerCase();
        if (parentOrigin && tag === "canvas") {
            if (canvas || rendered || ++count > 128) deny();
            return canvas = createCanvas();
        }
        if (panel && !/^(body|main|section|div|img)$/.test(tag)) deny();
        if (!tags.test(tag) || ++count > 128 || (tag === "body" && count !== 1)) deny();
        const node = {tag, attrs:Object.create(null), children:[], parent:null};
        const element = {
            ...(!panel && {nodeType:1, tagName:tag.toUpperCase()}),
            ...(!bundlePage && childMethods(node)),
            addEventListener(name, fn) {
                if (parentOrigin && tag === "img" && name === "load") {
                    if (arguments.length !== 2 || typeof fn !== "function" ||
                        node.complete || node.listeners.length >= 4) deny();
                    if (!node.listeners.includes(fn)) node.listeners.push(fn);
                    return;
                }
                if (arguments.length !== 2 || tag !== "form" || name !== "submit") deny();
                onSubmit(node, fn);
            },
            setAttribute(key, value) { set(node, String(key), value); }
        };
        if (bundlePage && tag === "input")
            define(element, "checked", {get:() => node.checked === true, configurable:true});
        if (parentOrigin && tag === "img") {
            node.listeners = [];
            Object.defineProperties(element, {
                src:{get:() => node.attrs.src || "", configurable:true},
                onload:{get:() => node.onload || null, configurable:true},
                width:{get:() => node.width || 0}, height:{get:() => node.height || 0},
                naturalWidth:{get:() => node.width || 0}, naturalHeight:{get:() => node.height || 0},
                complete:{get:() => !node.attrs.src || !!node.complete}
            });
        }
        node.api = elementDOM(element, node);
        return node;
    }

    // Accept balanced fragments and quoted attributes only. Decode just the
    // basic entities, then escape again through the same serializer as DOM nodes.
    function decode(text) {
        return text.replace(/&([a-zA-Z0-9#]*);?/g, ref =>
            ({"&amp;":"&", "&lt;":"<", "&gt;":">", "&quot;":'"', "&#39;":"'"})[ref] || deny());
    }
    function parse(root, html) {
        if (html.length > 65536 || voidTag(root.tag)) deny();
        let node = root, i = 0;
        function take(re) {
            re.lastIndex = i;
            const match = re.exec(html);
            if (!match) deny();
            i = re.lastIndex;
            return match;
        }
        while (i < html.length) {
            if (html[i] !== "<") {
                node.children.push(decode(take(/[^<]+/y)[0]));
            } else if (html[i + 1] === "/") {
                if (node === root || take(/<\/([a-z0-9]+)\s*>/iy)[1].toLowerCase() !== node.tag) deny();
                node = node.parent;
            } else {
                const child = create(take(/<([a-z0-9]+)/iy)[1]);
                append(node, child);
                while (true) {
                    const match = take(/\s*(?:(\/?>)|([a-z-]+)(?:\s*=\s*(?:"([^"<]*)"|'([^'<]*)'))?)/iy);
                    if (match[1]) {
                        if (!voidTag(child.tag)) {
                            if (match[1] !== ">") deny();
                            node = child;
                        }
                        break;
                    }
                    set(child, match[2], decode(match[3] ?? match[4] ?? ""));
                }
            }
        }
        if (node !== root) deny();
    }
    // These nodes are inert text, never executable markup or mount targets.
    const dataNodes = new Map();
    for (const [id, text] of globalThis.__loginData || []) {
        const type = "application/json";
        const flags = Object.create(null);
        function setAttribute(key, value) {
            if (!bundlePage || submitting || rendered || typeof key !== "string" ||
                !/^data-[a-z][a-z0-9-]{0,31}$/i.test(key) ||
                typeof value !== "string" || value.length > 128) deny();
            const name = key.toLowerCase();
            if (!(name in flags) && Object.keys(flags).length >= 8) deny();
            flags[name] = value;
        }
        function attribute(name) {
            if (typeof name !== "string") deny();
            switch (name.toLowerCase()) {
                case "id": return id;
                case "type": return type;
                default: return flags[name.toLowerCase()] ?? null;
            }
        }
        dataNodes.set(id, elementDOM({
            id, type, text, textContent:text,
            ...(!panel && {
                nodeType:1, nodeName:"SCRIPT", tagName:"SCRIPT", innerHTML:text, src:"", nonce:"", setAttribute,
                getAttribute:attribute, hasAttribute:name => attribute(name) !== null
            })
        }));
    }
    delete globalThis.__loginData;
    // Data blocks are supplied separately from executable descriptors.
    // Keep their identities stable without changing executable script indices.
    const inertScripts = bundlePage ? Array.from(dataNodes.values()) : [];
    // Only script nodes participate. Never match a mount with the same id.
    function queryData(selector, all) {
        if (panel || typeof selector !== "string" || selector.length > 192) deny();
        let results;
        if (/^script\[\s*type\s*=\s*(["'])application\/json\1\s*\]$/i.test(selector)) {
            results = Array.from(dataNodes.values());
        } else if (/^script\[\s*(?:src|data-[\w-]+)\s*=/i.test(selector)) {
            results = resourceMatches(selector);
        } else {
            const match = /^script(?:#([a-z_][\w-]*)|\[\s*id\s*=\s*(?:(["'])([\w.:-]+)\2|([a-z_][\w-]*))\s*\])$/i.exec(selector);
            if (!match) deny();
            const id = match[1] || match[3] || match[4];
            const value = dataNodes.get(id) || scriptById(id);
            results = value ? [value] : [];
        }
        if (!all) return results[0] || null;
        Object.defineProperty(results, "item", {value:i => results[i >>> 0] ?? null});
        return freeze(results);
    }
    const body = create("body");
    for (const id of globalThis.__mounts) {
        const mount = create("div");
        set(mount, "id", id);
        append(body, mount);
    }
    function find(node, id) {
        if (node.attrs.id === id) return node.api;
        for (const child of node.children) {
            if (typeof child === "string") continue;
            const match = find(child, id);
            if (match) return match;
        }
        return null;
    }
    function byId(id) {
        return dataNodes.get(id) || find(body, id) || scriptById(id);
    }
    // Navigation is only a request. The worker validates it again, starts
    // a fresh document and never replays input or exposes URL parameters.
    let destination = null;
    function navigate(path) {
        if (!storageData || panel || submitting || rendered || destination !== null ||
            typeof path !== "string" || path.length > 4096) deny();
        if (path.startsWith(page.origin + "/")) path = path.slice(page.origin.length);
        if (!path.startsWith("/") || path.startsWith("//") || path.length > 1024 ||
            path === page.pathname || /[\\?#\s\x00-\x1f\x7f]/.test(path)) deny();
        destination = path;
    }
    const coordinates = page && {
        assign:navigate, replace:navigate,
        origin:page.origin, protocol:page.protocol, host:page.host, hostname:page.hostname,
        port:page.port, pathname:page.pathname, search:"", hash:"",
        href:page.origin + page.pathname,
        toString:() => page.origin + page.pathname,
        [Symbol.toPrimitive]:() => page.origin + page.pathname
    };
    const location = page && dom(coordinates);
    const where = () => location || deny();
    // The host selects both areas for the exact origin of this document.
    // Without an explicit seed, storage stays local to this one VM.
    const storageAllowed = !panel && page && typeof page.origin === "string" &&
        page.origin.startsWith("https://");
    const storageSeed = globalThis.__loginStorage;
    delete globalThis.__loginStorage;
    if (storageSeed !== undefined && (!storageAllowed || !Array.isArray(storageSeed) ||
        storageSeed.length !== 2)) deny();
    const storageData = storageSeed && [null, null];
    let storageReady = false;
    // Capture intrinsics before page code. Serialize primitive strings only:
    // JSON.stringify on an array could call a page-supplied toJSON method.
    const storageQuote = storageSeed && JSON.stringify;
    // QuickJS can check Latin-1 strings without scanning them. A full
    // regexp pass over every stored value exhausts the page budget.
    const wellFormed = storageSeed && Function.prototype.call.bind(String.prototype.isWellFormed);
    const StorageProxy = Proxy, storageKeys = Object.keys, StorageError = Error;
    function serializeArea(data) {
        if (!data) return "[]";
        const keys = storageKeys(data);
        let json = "[";
        for (let i = 0; i < keys.length; i++) {
            const key = keys[i];
            json += (i ? ",[" : "[") + storageQuote(key) + "," + storageQuote(data[key]) + "]";
        }
        return json + "]";
    }
    function formStorage() {
        if (!storageData || !storageReady || failed || !rendered || submitting) return "";
        // The final native form ends this window. Never export its session
        // area to the persistent frame, even if it was seeded on navigation.
        const next = destination !== null ? serializeArea(storageData[1]) : "[]";
        return "[" + serializeArea(storageData[0]) + "," + next + "]";
    }
    function checkStorage() {
        if (failed || rendered || submitting) deny();
    }
    function makeStorage(index, entries) {
        const data = {__proto__:null};
        let units = 0, count = 0;
        function put(key, text) {
            // Conversion can re-enter the store. Compute the delta only
            // after both arguments have been converted to primitive strings.
            checkStorage();
            if (typeof key !== "string") deny();
            const old = data[key];
            const next = units + text.length + (old === undefined ? key.length : -old.length);
            if (next > 16384 || (old === undefined && count >= 64)) {
                const err = new StorageError("Storage quota exceeded");
                err.name = "QuotaExceededError";
                err.code = 22;
                throw err;
            }
            if (wellFormed && (!wellFormed(key) || !wellFormed(text)))
                throw new StorageError("Invalid UTF-16 storage entry");
            data[key] = text;
            if (old === undefined) count++;
            units = next;
        }
        function drop(key) {
            checkStorage();
            const old = data[key];
            if (old === undefined) return;
            delete data[key];
            units -= key.length + old.length;
            count--;
        }
        if (entries) {
            for (let i = 0; i < entries.length; i++) {
                const pair = entries[i];
                if (!Array.isArray(pair) || pair.length !== 2 || typeof pair[0] !== "string" ||
                    typeof pair[1] !== "string" || pair[0] in data) deny();
                put(pair[0], pair[1]);
            }
        }
        if (storageData) storageData[index] = data;
        const methods = {
            __proto__:null,
            getItem(key) {
                const name = `${key}`;
                checkStorage();
                return data[name] ?? null;
            },
            setItem(key, value) { put(`${key}`, `${value}`); },
            removeItem(key) { drop(`${key}`); },
            clear() {
                checkStorage();
                const keys = storageKeys(data);
                for (let i = 0; i < keys.length; i++) delete data[keys[i]];
                units = count = 0;
            },
            key(index) {
                const i = index >>> 0;
                checkStorage();
                return i < count ? storageKeys(data)[i] : null;
            }
        };
        // Named properties share the same accounting as setItem. Keys such
        // as "__proto__" are plain strings; method names remain callable
        // even when an entry of the same name is present.
        return new StorageProxy(data, {
            __proto__:null,
            get(_, key) {
                checkStorage();
                if (key === "length") return count;
                return key in methods ? methods[key] : data[key];
            },
            set(_, key, value) { put(key, `${value}`); return true; },
            deleteProperty(_, key) { drop(key); return true; },
            has(_, key) {
                checkStorage();
                return key === "length" || key in methods || key in data;
            },
            ownKeys() { checkStorage(); return storageKeys(data); },
            getOwnPropertyDescriptor(_, key) {
                checkStorage();
                if (key in data) return {__proto__:null, value:data[key],
                    enumerable:true, configurable:true, writable:true};
            },
            setPrototypeOf:deny, defineProperty:deny, preventExtensions:deny
        });
    }
    // The native renderer owns layout. Use the shared browser's logical
    // viewport; changing a page hint cannot rescale the keyboard or UI.
    const view = !panel && globalThis.__loginViewport;
    delete globalThis.__loginViewport;
    // One temporary subtree can test the built-in display rules. No CSS,
    // attributes, text, resources or controls outside the rendered body.
    const layoutRoot = bundlePage && {tag:"html", children:[], parent:null};
    function displayOf(tag) {
        switch (tag) {
            case "body": case "main": case "section": case "div": case "p":
            case "h1": case "h2": case "h3": case "h4": case "h5": case "h6": return "block";
            case "strong": case "span": return "inline";
            default: deny();
        }
    }
    function markProbe(node, attached) {
        if (!node || typeof node === "string" || node.tag === "body" || node.tag === "script") deny();
        displayOf(node.tag);
        if (Object.keys(node.attrs).length) deny();
        node.probe = attached;
        for (const child of node.children) markProbe(child, attached);
    }
    function getComputedStyle(element, pseudo) {
        const node = nodes.get(element);
        if (!node || submitting || rendered || (pseudo != null && pseudo !== "")) deny();
        let ancestor = node;
        while (ancestor.parent) ancestor = ancestor.parent;
        if (ancestor !== body && ancestor !== layoutRoot) deny();
        return dom({display:displayOf(node.tag)});
    }
    // Synthetic document events stay on the disposable root. They cannot
    // submit a control or generate trusted keyboard, touch or host actions.
    const focusListeners = [];
    function focusEvent(name) {
        if (!bundlePage || submitting || rendered || (name !== "focusin" && name !== "focusout")) deny();
        return name;
    }
    const root = view && elementDOM({
        clientWidth:view[0], clientHeight:view[1],
        ...(bundlePage && {
            nodeType:1, tagName:"HTML",
            addEventListener(name, fn, opts) {
                subscribe(focusListeners, root, focusEvent(name), fn, opts);
            },
            removeEventListener(name, fn, opts) {
                remove(focusListeners, root, focusEvent(name), fn, opts);
            },
            dispatchEvent(event) {
                if (!(event instanceof api.Event)) deny();
                dispatch(focusListeners, focusEvent(event.type), root, event);
                return !event.defaultPrevented;
            },
            appendChild(element) {
                if (failed || submitting || rendered || layoutRoot.children.length) deny();
                const child = nodes.get(element);
                if (!child || child.parent) deny();
                markProbe(child, true);
                append(layoutRoot, child);
                if (observers) mutation(layoutRoot, 0);
                return element;
            },
            removeChild(element) {
                const child = nodes.get(element);
                if (failed || submitting || rendered || child?.parent !== layoutRoot) deny();
                const removed = detach(layoutRoot);
                markProbe(child, false);
                if (observers) mutation(layoutRoot, 0, removed);
                return element;
            }
        })
    });
    if (layoutRoot) layoutRoot.api = root;
    let content = view && view[2];
    const viewport = !view || content == null ? null : elementDOM({
        ...(bundlePage && {nodeType:1, tagName:"META"}),
        name:"viewport", get content() { return content; },
        getAttribute(key) {
            if (key === "name") return "viewport";
            return key === "content" ? content : deny();
        },
        setAttribute(key, value) {
            if (submitting || rendered || key !== "content" || typeof value !== "string" ||
                value.length > 512 || /[^\x20-\x7e]/.test(value)) deny();
            content = value;
        }
    });
    // Snapshot before dispatch. A callback may remove another listener or
    // install a handler for a later phase, but must not extend this dispatch.
    function subscribe(list, target, name, fn, options, property = false) {
        if (typeof name !== "string" ||
            !(options === undefined || options === false || options && options.once === true &&
              Reflect.ownKeys(options).length === 1 && Object.hasOwn(options, "once"))) deny();
        const previous = list.find(c => c.name === name && c.target === target &&
            c.property === property && (property || c.fn === fn));
        if (property && fn === null) {
            if (previous) list.splice(list.indexOf(previous), 1);
            return;
        }
        if (typeof fn !== "function") deny();
        if (previous) {
            if (property) previous.fn = fn;
        } else {
            if (list.length >= 32) deny();
            list.push({target, name, fn, once:!!options, property});
        }
    }
    function remove(list, target, name, fn, options) {
        if (typeof name !== "string" || typeof fn !== "function" ||
            !(options === undefined || options === false)) deny();
        const i = list.findIndex(c => c.target === target && c.name === name && c.fn === fn && !c.property);
        if (i !== -1) list.splice(i,1);
    }
    function dispatch(list, type, target, event) {
        for (const c of list.slice()) {
            if (c.name !== type || !list.includes(c)) continue;
            if (c.once) list.splice(list.indexOf(c),1);
            c.fn.call(c.target, event || {type, target, currentTarget:c.target});
        }
    }
    let loadHandler = null, loadSent = false;
    const errorObserver = name => name === "error" || (bundlePage && name === "unhandledrejection");
    function listen(target, name, fn, options) {
        // A page may register an error observer before it loads. A script
        // failure still aborts the VM; no exception data is sent to the page.
        // A one-document VM has no unload phase. Keep lifecycle listeners
        // local and bounded, and discard them when the VM is destroyed.
        if (!panel && !submitting && !loadSent &&
            ((target === window && errorObserver(name)) ||
             (bundlePage && typeof name === "string" &&
              (target === window ? /^(unload|beforeunload|pagehide)$/.test(name) :
               name === "visibilitychange")))) {
            subscribe(callbacks, target, name, fn, options === true ? false : options);
            return;
        }
        if (parentOrigin && target === window && name === "message") {
            registerMessage(fn, options);
            return;
        }
        if (submitting || loadSent || !(name === "DOMContentLoaded" && !finished ||
            name === "readystatechange" && target === document && !loaded ||
            name === "load" && target === window)) deny();
        subscribe(callbacks, target, name, fn, options);
    }
    function setLoad(fn) {
        if (loadHandler) deny();
        listen(window, "load", fn);
        loadHandler = fn;
    }

    // QuickJS drains its bounded job queue after each evaluation. Timers
    // only order short initialization callbacks after load, with no real
    // clock, sleeping, polling loop, or string evaluation.
    const enqueue = Promise.prototype.then.bind(Promise.resolve());
    let microtasks = 0, timerId = 0, clock = 0, scheduled = false;
    const timers = [], watchdogs = [];
    // Only an initial login document gets the worker's time sample and
    // random values. No clock or entropy source is imported into Wasm.
    const NativeDate = Date;
    const pageTime = () => runtime[0] + clock;
    function PageDate(...args) {
        if (!new.target) return new NativeDate(pageTime()).toString();
        return args.length ? new NativeDate(...args) : new NativeDate(pageTime());
    }
    function pageFrame(callback) {
        if (typeof callback !== "function") deny();
        // Frames share the existing initialization budget. Never drive an
        // animation loop or refresh the physical display from the page.
        return setTimeout(() => callback.call(window, clock), 16 - clock % 16);
    }
    function queueMicrotask(fn) {
        if (submitting || rendered || typeof fn !== "function" || ++microtasks > 32) deny();
        enqueue(() => {
            try { fn(); } catch (_) { failed = true; }
        });
    }
    function schedule() {
        if (!loaded || scheduled || failed || !timers.length) return;
        scheduled = true;
        enqueue(() => {
            const job = timers.shift();
            if (job) {
                clock = job.time;
                try { job.fn.apply(window, job.args); } catch (_) { failed = true; }
            }
            scheduled = false;
            schedule();
        });
    }
    function setTimeout(fn, delay = 0, ...args) {
        if (submitting || rendered || typeof fn !== "function" || ++timerId > 16 ||
            !Number.isInteger(delay) || delay < 0) deny();
        // SDKs can arm a watchdog even before createElement and cancel it on
        // load. Do not advance virtual time while the native worker still
        // has to deliver the script. Keep only cancellation IDs, never the
        // callbacks. Uncancelled watchdogs prevent rendering. The real worker
        // deadline remains independent of any page-supplied delay.
        if (delay > 100) {
            if (!bundlePage || delay > 300000) deny();
            watchdogs.push(timerId);
            return timerId;
        }
        timers.push({id:timerId, time:clock + delay, fn, args});
        timers.sort((a,b) => a.time - b.time || a.id - b.id);
        schedule();
        return timerId;
    }
    function clearTimeout(id) {
        if (submitting || rendered || !Number.isInteger(id)) deny();
        const index = timers.findIndex(job => job.id === id);
        if (index >= 0) timers.splice(index, 1);
        else {
            const watchdog = watchdogs.indexOf(id);
            if (watchdog >= 0) watchdogs.splice(watchdog, 1);
        }
    }

    // A synchronous submit handler can describe one native POST. Run it
    // before input exists, using opaque placeholders for the complete form.
    // No values, socket, or response are available to the handler.
    function onSubmit(node, fn) {
        if (submitHandler || submitting || typeof fn !== "function") deny();
        submitHandler = {node, fn};
    }
    function FormData(form) {
        if (!new.target || arguments.length !== 1 || !submitting || form !== submitting.form) deny();
        return submitting.data;
    }
    function URLSearchParams(data) {
        if (!new.target || arguments.length !== 1 || !submitting || data !== submitting.data) deny();
        return submitting.body;
    }
    // Pure page data. These objects never authorize a request, navigate,
    // or expose FormData. Native submission still uses the opaque body above.
    function addURL(api) {
        const FormBody = api.URLSearchParams, max = 4096, count = 64;
        const records = new WeakMap(), lookup = records.get.bind(records), store = records.set.bind(records);
        const encode = encodeURIComponent, decode = decodeURIComponent, isArray = Array.isArray;
        const own = Object.getOwnPropertyDescriptor, plain = Object.prototype, proto = Object.getPrototypeOf;
        const isNode = nodes.has.bind(nodes), keys = Object.keys;
        function invalid() { throw new TypeError("Invalid URL data"); }
        function bounded(s) {
            if (s.length > max) deny();
            return s;
        }
        function text(v) {
            if (v !== null && (typeof v === "object" || typeof v === "function")) invalid();
            return bounded('' + v);
        }
        function value(obj, key) {
            const d = own(obj, key);
            if (!d || !Object.hasOwn(d, "value")) invalid();
            return text(d.value);
        }
        function escape(s) {
            return encode(s).replace(/%20/g, "+").replace(/[!'()~]/g,
                c => "%" + c.charCodeAt(0).toString(16).toUpperCase());
        }
        function serialize(list) {
            if (list.length > count) deny();
            let result = "";
            for (const [k, v] of list)
                result = bounded(result + (result ? "&" : "") + escape(k) + "=" + escape(v));
            return result;
        }
        function pairs(query) {
            const list = [];
            for (const part of query.split("&")) {
                if (!part) continue;
                if (list.length >= count) deny();
                const i = part.indexOf("=");
                const parse = s => decode(s.replace(/\+/g, " "));
                list.push(i < 0 ? [parse(part), ""] : [parse(part.slice(0,i)), parse(part.slice(i+1))]);
            }
            return list;
        }
        function update(params, list) {
            const state = lookup(params), query = serialize(list);
            if (state.url) {
                const search = query ? "?" + query : "";
                bounded(state.url.path + search + state.url.hash);
                state.url.search = search;
            }
            state.list = list;
        }
        class URLSearchParams {
            constructor(data = "") {
                if (submitting) return new FormBody(...arguments);
                let list = [];
                if (lookup(data)) list = lookup(data).list.slice();
                else if (data === null || typeof data !== "object")
                    list = pairs(text(data).replace(/^\?/, ""));
                else if (isNode(data)) invalid();
                else if (isArray(data)) {
                    if (data.length > count) deny();
                    for (let i = 0; i < data.length; i++) {
                        const pair = own(data, i)?.value;
                        if (!isArray(pair) || pair.length !== 2) invalid();
                        list.push([value(pair, 0), value(pair, 1)]);
                    }
                } else {
                    if (proto(data) !== plain && proto(data) !== null) invalid();
                    const names = keys(data);
                    if (names.length > count) deny();
                    for (const k of names) list.push([bounded(k), value(data, k)]);
                }
                serialize(list);
                store(this, {list, url:null});
            }
            get size() { return lookup(this).list.length; }
            get(k) { k = text(k); return lookup(this).list.find(p => p[0] === k)?.[1] ?? null; }
            getAll(k) { k = text(k); return lookup(this).list.filter(p => p[0] === k).map(p => p[1]); }
            has(k, v) {
                k = text(k);
                if (v !== undefined) v = text(v);
                return lookup(this).list.some(p => p[0] === k && (v === undefined || p[1] === v));
            }
            append(k, v) { update(this, [...lookup(this).list, [text(k),text(v)]]); }
            set(k, v) {
                k = text(k); v = text(v);
                const list = lookup(this).list, first = list.findIndex(p => p[0] === k);
                const next = list.filter(p => p[0] !== k);
                next.splice(first < 0 ? next.length : first, 0, [k, v]);
                update(this, next);
            }
            delete(k, v) {
                k = text(k);
                if (v !== undefined) v = text(v);
                update(this, lookup(this).list.filter(p => p[0] !== k || (v !== undefined && p[1] !== v)));
            }
            sort() {
                update(this, lookup(this).list.slice().sort((a,b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
            }
            *entries() {
                const state = lookup(this);
                for (let i = 0; i < state.list.length; i++) yield state.list[i].slice();
            }
            *keys() { for (const p of this) yield p[0]; }
            *values() { for (const p of this) yield p[1]; }
            [Symbol.iterator]() { return this.entries(); }
            forEach(fn, receiver) { for (const [k,v] of this) fn.call(receiver, v, k, this); }
            toString() { return serialize(lookup(this).list); }
        }
        function component(s) {
            return bounded(s.replace(/[^\x21-\x7e]|["<>]/gu, c => encode(c)));
        }
        function parse(input, base) {
            const raw = input instanceof URL ? input.href : text(input);
            if (/[\\\x00-\x1f\x7f]/.test(raw)) invalid();
            let [_, path, search, hash] = /^([^?#]*)(\?[^#]*)?(#.*)?$/s.exec(raw);
            if (path.startsWith("//") && base) path = base.protocol + path;
            if (!/^https?:\/\//i.test(path)) {
                if (!base || /^[a-z][a-z0-9+.-]*:/i.test(path)) invalid();
                if (!path && search === undefined) search = base.search;
                path = base.origin + (!path ? base.pathname : path.startsWith("/") ? path :
                    base.pathname.slice(0, base.pathname.lastIndexOf("/") + 1) + path);
            }
            const match = /^(https?:)\/\/([a-z0-9.-]+)(?::([0-9]{1,5}))?(\/.*)?$/i.exec(path);
            if (!match || +match[3] > 65535) invalid();
            const protocol = match[1].toLowerCase(), hostname = match[2].toLowerCase();
            const port = match[3] && +match[3] !== (protocol === "https:" ? 443 : 80) ? String(+match[3]) : "";
            const host = hostname + (port ? ":" + port : ""), origin = protocol + "//" + host;
            const segments = (match[4] || "/").slice(1).split("/"), normalized = [];
            for (const segment of segments) {
                if (segment === "..") normalized.pop();
                else if (segment !== ".") normalized.push(segment);
            }
            if (/^\.\.?$/.test(segments[segments.length-1])) normalized.push("");
            const pathname = component("/" + normalized.join("/"));
            search = component(search || ""); hash = component(hash || "");
            bounded(origin + pathname + search + hash);
            return {protocol, hostname, port, host, origin, pathname, path:origin + pathname, search, hash};
        }
        class URL {
            #state;
            #params = new URLSearchParams();
            constructor(input, base) {
                this.#replace(parse(input, base === undefined ? null : parse(base)));
            }
            #replace(state) {
                const list = pairs(state.search.slice(1));
                serialize(list);
                this.#state = state;
                store(this.#params, {list, url:state});
            }
            get href() { return this.#state.path + this.#state.search + this.#state.hash; }
            set href(s) { this.#replace(parse(s)); }
            get origin() { return this.#state.origin; }
            get protocol() { return this.#state.protocol; }
            get host() { return this.#state.host; }
            get hostname() { return this.#state.hostname; }
            get port() { return this.#state.port; }
            get pathname() { return this.#state.pathname; }
            get searchParams() { return this.#params; }
            get search() { return this.#state.search.length > 1 ? this.#state.search : ""; }
            set search(s) {
                s = text(s);
                const search = s && "?" + component(s.replace(/^\?/, "")).replace(/#/g, "%23");
                bounded(this.#state.path + search + this.#state.hash);
                this.#replace({...this.#state, search});
            }
            get hash() { return this.#state.hash.length > 1 ? this.#state.hash : ""; }
            set hash(s) {
                s = text(s);
                const hash = s && "#" + component(s.replace(/^#/, ""));
                bounded(this.#state.path + this.#state.search + hash);
                this.#state.hash = hash;
            }
            toString() { return this.href; }
            toJSON() { return this.href; }
        }
        Object.assign(api, {URL, URLSearchParams});
    }
    function planSubmit() {
        const {node, fn} = submitHandler;
        let root = node;
        while (root.parent) root = root.parent;
        if (root !== body || submitting) return false;
        const form = node.api;
        const plan = submitting = {form, data:dom({}), body:dom({}), result:dom({}), canceled:false, path:null};
        try {
            const value = fn.call(form, dom({
                type:"submit", target:form, currentTarget:form,
                preventDefault() { plan.canceled = true; }
            }));
            if (failed || !plan.path || (value !== undefined && value !== plan.result && value !== false)) return false;
            node.attrs.method = "post";
            node.attrs.action = plan.path;
            return true;
        } catch (_) {
            return false;
        } finally {
            submitting = null;
        }
    }
    function postPlan(path, options) {
        if (!submitting.canceled || submitting.path || !options || typeof options !== "object" ||
            Object.getPrototypeOf(options) !== Object.prototype) deny();
        checkPath(path);
        const props = Object.getOwnPropertyDescriptors(options);
        if (!Object.hasOwn(props, "method") || !Object.hasOwn(props, "body") ||
            typeof props.method.value !== "string" || !/^post$/i.test(props.method.value) ||
            props.body.value !== submitting.body) deny();
        for (const key of Reflect.ownKeys(props)) {
            if (key === "method" || key === "body") continue;
            if ((key === "mode" || key === "credentials") && props[key].value === "same-origin") continue;
            deny();
        }
        submitting.path = path;
        return submitting.result;
    }

    // Script elements are descriptors, never part of the rendered tree or
    // markup parser. The worker independently matches each request against
    // the document's script preloads and checks integrity before execution.
    const scriptJSON = JSON.stringify, freeze = Object.freeze;
    // The worker supplies only sanitized attributes, in document order.
    // No script text, nonce, original URL query or JSON data nodes.
    const scriptNodes = Object.create(null), attached = Object.create(null);
    // The parser encounters tags in document order. Classic external defer
    // tags become visible while parsing but execute only at interactive.
    const order = [], deferredTags = [];
    for (let i = 0; i < descriptors.length; i++) {
        const [src, deferred] = descriptors[i];
        (src && deferred ? deferredTags : order).push(i);
    }
    order.push(...deferredTags);
    // Same 18-script ceiling as the helper and worker. A short document
    // may spend unused static slots on a burst of independent chunks.
    const lateLimit = bundlePage ? Math.min(8, 18 - descriptors.length) : 2;
    let scripts = 0, pendingScripts = 0, active = null, nextStatic = 0;
    let visible = 0, attachedScripts = 0, collection;
    function enterScript(index) {
        if (failed || finished || active !== null || index !== nextStatic ||
            index >= descriptors.length) deny();
        active = order[nextStatic++];
        if (!interactive) visible = active + 1;
    }
    function leaveScript() {
        if (active === null) deny();
        active = null;
    }
    // Many pages do not inspect any script elements. Materialize an element
    // only on its first read, then keep its identity across snapshots.
    function scriptAt(index) {
        if (scriptNodes[index]) return scriptNodes[index];
        const [src, deferred, anonymous, project] = descriptors[index];
        const attrs = Object.create(null);
        if (src) attrs.src = src.split(/[?#]/, 1)[0];
        if (deferred) attrs.defer = "";
        if (anonymous) attrs.crossorigin = "anonymous";
        if (project) attrs["project-id"] = project;
        return scriptNodes[index] = scriptElement(attrs, true, index);
    }
    function visibleScript(i) {
        // Late tags have insertion slots independent of
        // the parser cursor, which can still expose more static tags.
        for (let j = 0; j < attachedScripts; j++) {
            const node = attached[j];
            const at = node.slot < descriptors.length ? node.slot : visible + node.slot - descriptors.length;
            if (i < at) break;
            if (i === at) return node.api;
            i--;
        }
        if (i < visible) return scriptAt(i);
        i -= visible;
        if (i < inertScripts.length) return inertScripts[i];
    }
    function scriptById(id) {
        for (let i = 0; i < attachedScripts; i++)
            if (attached[i].attrs.id === id) return attached[i].api;
        return null;
    }
    // Loaders may explicitly reuse a pending tag. An exact attribute match
    // never queues a request, joins URLs, or consults the worker's preload list.
    function resourceMatches(selector) {
        const match = /^script\[\s*(src|data-[\w-]{1,58})\s*=\s*(["'])([^"'\\\x00-\x1f]*)\2\s*\]$/i.exec(selector);
        if (!match) deny();
        const results = [];
        for (let i = 0; i < visible + inertScripts.length + attachedScripts; i++) {
            const item = visibleScript(i);
            if (item.getAttribute(match[1]) === match[3]) results.push(item);
        }
        return results;
    }
    // getElementsByTagName is live. querySelectorAll is a snapshot. Keep
    // both lazy so a script that only reads currentScript stays cheap.
    function scriptList(snapshot = false) {
        if (panel) deny();
        if (snapshot) {
            const list = [];
            for (let i = 0; i < visible + inertScripts.length + attachedScripts; i++) list.push(visibleScript(i));
            Object.defineProperty(list, "item", {value:i => list[i >>> 0] ?? null});
            return freeze(list);
        }
        if (!collection) {
            const list = {
                get length() { return visible + inertScripts.length + attachedScripts; },
                item(i) { return visibleScript(i >>> 0) ?? null; },
                namedItem(id) {
                    id = String(id);
                    return (bundlePage && dataNodes.get(id)) || scriptById(id);
                },
                *[Symbol.iterator]() {
                    for (let i = 0; i < visible + inertScripts.length + attachedScripts; i++) yield visibleScript(i);
                }
            };
            for (let i = 0; i < descriptors.length + inertScripts.length + lateLimit; i++)
                Object.defineProperty(list, i, {get:() => visibleScript(i)});
            collection = freeze(list);
        }
        return collection;
    }
    function scriptURL(src) {
        if (!src || !page || /^[a-z][a-z0-9+.-]*:/i.test(src)) return src || "";
        if (src.startsWith("//")) return page.protocol + src;
        const path = src.startsWith("/") ? src :
            page.pathname.slice(0, page.pathname.lastIndexOf("/") + 1) + src;
        const suffix = path.search(/[?#]/), segments = [];
        for (const part of path.slice(1, suffix < 0 ? undefined : suffix).split("/")) {
            if (part === "..") segments.pop();
            else if (part !== ".") segments.push(part);
        }
        return page.origin + "/" + segments.join("/") + (suffix < 0 ? "" : path.slice(suffix));
    }
    function setScript(node, key, value) {
        if (node.queued || submitting || rendered || key in node.attrs) deny();
        if (key === "async") {
            if (value !== false) deny();
        } else if (typeof value !== "string") deny();
        else if (key === "src") {
            if (!value || value.length > 4096 || /[\\#\x00-\x20\x7f-\x9f]/.test(value)) deny();
        } else if (key === "integrity") {
            if (!/^sha256-[a-zA-Z0-9+/]{43}=$/.test(value)) deny();
        } else if (key === "crossorigin") {
            if (value && !/^anonymous$/i.test(value)) deny();
        } else if (key === "charset") {
            if (!/^utf-8$/i.test(value)) deny();
        } else if (key === "id") {
            if (!/^[a-z_][\w.:-]{0,127}$/i.test(value)) deny();
        } else if (/^data-[a-z0-9_-]{1,58}$/.test(key)) {
            if (value.length > 256 || /[\x00-\x1f\x7f]/.test(value) || ++node.dataCount > 8) deny();
        } else if (key !== "type" || !/^(?:text|application)\/javascript$/i.test(value)) deny();
        node.attrs[key] = value;
    }
    function createScript() {
        if (panel || submitting || rendered || ++count > 128) deny();
        return scriptElement(Object.create(null), false);
    }
    function scriptElement(attrs, fixed, slot) {
        const node = {tag:"script", attrs, fixed, listeners:[], queued:fixed, done:fixed,
            attached:fixed, slot, dataCount:0, timeout:undefined};
        function attribute(key) {
            if (typeof key !== "string") deny();
            const value = attrs[key.toLowerCase()];
            return typeof value === "string" ? value : null;
        }
        node.api = elementDOM({
            nodeType:1, tagName:"SCRIPT", get id() { return attrs.id || ""; },
            getAttribute:attribute, hasAttribute:key => attribute(key) !== null,
            get src() { return scriptURL(node.attrs.src); },
            nonce:"",
            get integrity() { return node.attrs.integrity || ""; },
            get crossOrigin() { return node.attrs.crossorigin ?? null; },
            get defer() { return "defer" in attrs; },
            get async() { return node.attrs.async ?? !fixed; },
            get type() { return node.attrs.type || ""; },
            get charset() { return node.attrs.charset || ""; },
            get timeout() { return node.timeout; },
            get parentNode() { return node.attached ? head : null; },
            get parentElement() { return node.attached ? head : null; },
            remove() { if (node.attached) head.removeChild(node.api); },
            get onload() { return node.listeners.find(c => c.property && c.name === "load")?.fn ?? null; },
            get onerror() { return node.listeners.find(c => c.property && c.name === "error")?.fn ?? null; },
            setAttribute(key, value) {
                if (typeof key !== "string" || typeof value !== "string") deny();
                setScript(node, key.toLowerCase(), value);
            },
            addEventListener(name, fn, options) {
                if ((name !== "load" && name !== "error") || node.done || submitting || rendered) deny();
                subscribe(node.listeners, node.api, name, fn, options);
            },
            removeEventListener(name, fn, options) {
                if ((name !== "load" && name !== "error") || fixed || submitting || rendered) deny();
                remove(node.listeners, node.api, name, fn, options);
            }
        }, node);
        return node.api;
    }
    function appendScript(element, before = null) {
        const node = nodes.get(element);
        if (panel || failed || submitting || rendered || node?.tag !== "script" ||
            node.queued || !node.attrs.src || scripts >= lateLimit) deny();
        let slot = descriptors.length + inertScripts.length, index = attachedScripts;
        if (before !== null) {
            const anchor = nodes.get(before);
            if (anchor?.tag !== "script" || !anchor.attached) deny();
            slot = anchor.slot;
            while (index && (attached[index - 1].slot > slot || attached[index - 1] === anchor)) index--;
        }
        node.queued = true;
        const {src, integrity, crossorigin} = node.attrs;
        const path = "!" + scriptJSON([src, integrity || "", crossorigin !== undefined]);
        node.attached = true;
        node.slot = slot;
        for (let i = attachedScripts; i > index; i--) attached[i] = attached[i - 1];
        attached[index] = node;
        attachedScripts++;
        // Insertion changes document order, never execution order or budget.
        scripts++;
        pendingScripts++;
        jobs[issued++] = {path, script:node};
        return element;
    }
    // The native renderer accepts no CSS. A dynamic stylesheet can be
    // observed and removed by its loader. Report a local resource error,
    // never forward the URL, import rules or report a successful load.
    const links = [], linkRecords = new WeakMap();
    let linkCount = 0;
    function stylesheet() {
        if (submitting || rendered || ++linkCount > 8) deny();
        const record = {attached:false, queued:false, listeners:[]};
        const attrs = Object.create(null);
        const link = new Proxy({
            __proto__:null, tagName:"LINK", nodeType:1,
            get parentNode() { return record.attached ? head : null; },
            get isConnected() { return record.attached; },
            getAttribute(key) { return attrs[key.toLowerCase()] ?? null; },
            remove() { if (record.attached) head.removeChild(link); }
        }, {
            get(obj, key) {
                if (key === "onload" || key === "onerror")
                    return record.listeners.find(c => c.name === key.slice(2))?.fn ?? null;
                if (key === "href" || key === "type" || key === "rel") return attrs[key] ?? "";
                return key in obj ? obj[key] : deny();
            },
            set(obj, key, value) {
                if (rendered || submitting) deny();
                if (key === "onload" || key === "onerror") {
                    subscribe(record.listeners, link, key.slice(2), value, undefined, true);
                    return true;
                }
                if (record.queued || typeof value !== "string" ||
                    !(key === "rel" && value === "stylesheet" || key === "type" && value === "text/css" ||
                      key === "href" && value.length <= 4096 &&
                      /^(?:https:\/\/|\/|\.{0,2}\/?)[\w@./-]+\.css(?:\?[^\s#]*)?$/i.test(value))) deny();
                attrs[key] = value;
                return true;
            },
            defineProperty:deny, setPrototypeOf:deny, deleteProperty:deny
        });
        linkRecords.set(link, record);
        return link;
    }
    function insertResource(element, before = null) {
        const record = linkRecords.get(element);
        if (!record) return appendScript(element, before);
        if (failed || submitting || rendered || record.queued || before !== null ||
            element.rel !== "stylesheet" || !element.href || !element.onerror) deny();
        record.queued = record.attached = true;
        links.push(element);
        setTimeout(() => {
            if (record.attached) dispatch(record.listeners, "error", element);
        });
        return element;
    }
    const head = !panel && elementDOM({
        nodeType:1, tagName:"HEAD",
        querySelector:selector => typeof selector === "string" && /^script$/i.test(selector)
            ? scriptList().item(0) : queryData(selector, false),
        querySelectorAll:selector => typeof selector === "string" && /^script$/i.test(selector)
            ? scriptList(true) : queryData(selector, true),
        appendChild:element => insertResource(element),
        insertBefore:insertResource,
        append(...items) { for (const item of items) insertResource(item); },
        removeChild(element) {
            const link = linkRecords.get(element);
            if (link) {
                if (failed || submitting || rendered || !link.attached) deny();
                links.splice(links.indexOf(element), 1);
                link.attached = false;
                return element;
            }
            const node = nodes.get(element);
            if (failed || submitting || rendered || node?.tag !== "script" ||
                node.fixed || !node.attached || !node.done) deny();
            // Only compact the live collection. Removing a completed script
            // cannot refund a request, change its attributes or allow a replay.
            let i = 0;
            while (i < attachedScripts && attached[i] !== node) i++;
            if (i === attachedScripts) deny();
            for (; i + 1 < attachedScripts; i++) attached[i] = attached[i + 1];
            delete attached[--attachedScripts];
            node.attached = false;
            return element;
        }
    });

    // The worker accepts JSON only for bounded same-origin GET paths.
    // Drain serially after DOMContentLoaded, before generating any controls
    // for native input. A callback may append another job within the budget.
    const jobs = Object.create(null), parseJSON = JSON.parse;
    let issued = 0, completed = 0, waiting = false;
    function checkPath(path) {
        if (typeof path !== "string" || path.length > 1024 ||
            path[0] !== "/" || path.includes("//") || /[\\#\x00-\x20\x7f-\x9f]/.test(path)) deny();
    }
    function request(path, deliver) {
        if (failed || submitting || rendered || issued - scripts >= 3 ||
            (panel && (!panelConfig || issued >= 2 || assetsIssued))) deny();
        checkPath(path);
        jobs[issued++] = {path, deliver, script:null};
    }
    function nextJSON() {
        if (failed || !finished || waiting) deny();
        if (completed === issued) return "-";
        waiting = true;
        active = jobs[completed].script?.api ?? null;
        return jobs[completed].path;
    }
    function loadedScript() {
        if (!waiting || active !== null || !jobs[completed].script || failed || rendered || submitting) deny();
        const node = jobs[completed].script;
        delete jobs[completed++];
        waiting = false;
        node.done = true;
        pendingScripts--;
        dispatch(node.listeners, "load", node.api);
        if (!loaded && !pendingScripts) enqueue(complete);
    }
    function replyJSON(raw) {
        if (!waiting || jobs[completed].script || failed || typeof raw !== "string" || raw.length > 16384) deny();
        const parsed = parseJSON(raw);
        waiting = false;
        const job = jobs[completed];
        delete jobs[completed++];
        job.deliver(raw, parsed);
    }
    // The worker verifies HTTP 200 and application/json before returning
    // the body. No raw response headers, such as Set-Cookie, reach the VM.
    function jsonHeader(name) {
        if (typeof name !== "string" || !/^[!#$%&'*+.^_`|~\w-]+$/.test(name)) deny();
        return name.toLowerCase() === "content-type" ? "application/json" : null;
    }
    function fetch(path, options) {
        if (arguments.length > 2 || new.target) deny();
        if (submitting) return postPlan(path, options);
        if (options !== undefined) {
            if (!options || typeof options !== "object" || Object.getPrototypeOf(options) !== Object.prototype) deny();
            for (const key of Reflect.ownKeys(options)) {
                if (key === "method" && /^get$/i.test(options[key])) continue;
                if ((key === "mode" || key === "credentials") && options[key] === "same-origin") continue;
                if (key === "redirect" && options[key] === "error") continue;
                deny();
            }
        }
        let resolve;
        const response = new Promise(accept => { resolve = accept; });
        request(path, (raw, json) => {
            let copies = 0;
            const headers = dom({get:jsonHeader, has:name => jsonHeader(name) !== null});
            function response(data) {
                let used = false;
                function read(value) {
                    if (used) deny();
                    used = true;
                    return Promise.resolve(value);
                }
                return dom({then:undefined, ok:true, status:200, type:"basic", redirected:false, headers,
                    get bodyUsed() { return used; },
                    json:() => read(data), text:() => read(raw),
                    clone() {
                        if (used || ++copies > 2) deny();
                        return response(parseJSON(raw));
                    }
                });
            }
            resolve(response(json));
        });
        return response;
    }
    const states = {UNSENT:0, OPENED:1, HEADERS_RECEIVED:2, LOADING:3, DONE:4};
    Object.assign(XMLHttpRequest, states);
    function XMLHttpRequest() {
        if (!new.target || arguments.length) deny();
        // As with fetch, only describe the complete native form here.
        // No status, response, headers, callbacks or raw body are available.
        if (submitting) {
            const plan = submitting;
            let target;
            return dom({
                open(method, url, async = true) {
                    if (plan !== submitting || target || arguments.length > 3 ||
                        typeof method !== "string" || !/^post$/i.test(method) || async !== true) deny();
                    checkPath(url);
                    target = url;
                },
                send(body) {
                    if (plan !== submitting || !target || arguments.length !== 1) deny();
                    postPlan(target, {method:"POST", body});
                }
            });
        }
        let state = 0, sent = false, path, body = "", json = null;
        let blocked = false, credentials = false;
        const listeners = [];
        function eventName(name) {
            if (typeof name !== "string" || !/^(readystatechange|loadstart|load|loadend|error|abort|timeout)$/.test(name)) deny();
            return name;
        }
        function change(value) {
            state = value;
            dispatch(listeners, "readystatechange", xhr);
        }
        const api = {
            __proto__:null, ...states,
            get readyState() { return state; },
            get status() { return state >= 2 && !blocked ? 200 : 0; },
            get response() { return api.responseType === "json" ? json : body; },
            get responseText() { return api.responseType === "json" ? deny() : body; },
            getResponseHeader(name) { return state >= 2 && !blocked ? jsonHeader(name) : null; },
            getAllResponseHeaders() { return state >= 2 && !blocked ? "content-type: application/json\r\n" : ""; },
            addEventListener(name, fn, options) {
                subscribe(listeners, xhr, eventName(name), fn, options);
            },
            removeEventListener(name, fn, options) {
                remove(listeners, xhr, eventName(name), fn, options);
            },
            ...(bundlePage && {
                setRequestHeader(name, value) {
                    if (state !== 1 || sent || !blocked || arguments.length !== 2 ||
                        typeof name !== "string" || !/^content-type$/i.test(name) ||
                        value !== "application/json") deny();
                }
            }),
            responseType:"",
            open(method, url, async = true) {
                if (arguments.length > 3 || state || !/^get$/i.test(method) || async !== true) deny();
                path = url;
                blocked = bundlePage && typeof path === "string" && path.length <= 1024 &&
                    /^https:\/\/[a-z0-9.-]+\/[!-~]*$/i.test(path) && !path.startsWith(page.origin + "/");
                change(1);
            },
            send(data) {
                if (arguments.length > 1 || data != null || state !== 1 || sent) deny();
                sent = true;
                // Never forward an off-origin URL or credentials. Optional
                // components may handle a network error and fall back locally.
                if (blocked) {
                    if (!listeners.some(x => x.name === "error")) deny();
                    dispatch(listeners, "loadstart", xhr);
                    setTimeout(() => {
                        change(4);
                        dispatch(listeners, "error", xhr);
                        dispatch(listeners, "loadend", xhr);
                    });
                    return;
                }
                request(path, (raw, parsed) => {
                    change(2);
                    body = raw;
                    change(3);
                    json = parsed;
                    change(4);
                    dispatch(listeners, "load", xhr);
                    dispatch(listeners, "loadend", xhr);
                });
                dispatch(listeners, "loadstart", xhr);
            }
        };
        const xhr = new Proxy(api, {
            get(obj, key) {
                if (bundlePage && key === "withCredentials") return credentials;
                if (typeof key === "string" && key.startsWith("on")) {
                    const name = eventName(key.slice(2));
                    return listeners.find(c => c.property && c.name === name)?.fn ?? null;
                }
                return key in obj ? obj[key] : deny();
            },
            set(obj, key, value) {
                if (bundlePage && key === "withCredentials" && !sent && typeof value === "boolean") {
                    credentials = value;
                } else if (key === "responseType" && !sent && ["", "text", "json"].includes(value)) {
                    obj[key] = value;
                } else if (typeof key === "string" && key.startsWith("on")) {
                    subscribe(listeners, xhr, eventName(key.slice(2)), value, undefined, true);
                } else deny();
                return true;
            },
            defineProperty:deny, deleteProperty:deny, setPrototypeOf:deny
        });
        return xhr;
    }
    // A view of one new login page, never the reader's stored session. The
    // parent refreshes it after each GET, before any response callback runs.
    const seed = !panel && globalThis.__loginCookies;
    delete globalThis.__loginCookies;
    const pagePath = seed && seed[0];
    let entries = seed && seed[1], writeCount = 0;
    const changes = [];
    function refreshCookies(raw) {
        if (!seed || !waiting || jobs[completed].script || changes.length || typeof raw !== "string") deny();
        const [path, items] = parseJSON(raw);
        if (path !== pagePath || !Array.isArray(items) || items.length > 128) deny();
        entries = items;
    }
    function nextCookie() {
        if (!seed) return "!";
        if (!finished || failed) deny();
        return changes.length ? changes.shift() : "-";
    }
    function assignCookie(raw) {
        if (submitting || !seed || ++writeCount > 8 || typeof raw !== "string" ||
            raw.length > 4096 || /[^\x20-\x7e]/.test(raw)) deny();
        // Normalize a legacy UTC expiry and a trailing delimiter. Keep the
        // strict calendar comparison and independent worker checks below.
        raw = raw.replace(/; *$/, "").replace(/(; *expires=[^;]* )UTC(?= *;| *$)/i, "$1GMT");
        const [pair, ...attrs] = raw.split(";").map(x => x.trim());
        const match = /^([A-Za-z0-9_.-]+)=([^ "\\]*)$/.exec(pair);
        if (!match || match[1].startsWith("__")) deny();
        const [, name, value] = match;
        let path = pagePath.slice(0, pagePath.lastIndexOf("/")) || "/", expired = false, maxAge;
        const seen = Object.create(null);
        for (const attr of attrs) {
            const i = attr.indexOf("=");
            const key = (i < 0 ? attr : attr.slice(0,i)).toLowerCase(), v = attr.slice(i+1);
            if (seen[key]) deny();
            seen[key] = true;
            if (key === "path" && /^\/[^ \\]*$/.test(v)) path = v;
            else if (key === "max-age" && /^-?\d+$/.test(v)) maxAge = Number(v);
            else if (key === "expires" && runtime) {
                const date = new NativeDate(v);
                if (!Number.isFinite(date.getTime()) || date.getUTCFullYear() < 1601 ||
                    date.getUTCFullYear() > 9999 || date.toUTCString() !== v) deny();
                expired = date.getTime() <= pageTime();
            }
            else if (key === "samesite" && /^(lax|strict|none)$/i.test(v)) continue;
            else if (key !== "secure" || i !== -1) deny();
        }
        // Some bootstrap scripts set comma-separated tracking IDs. They
        // cannot be represented by the cookie jar. Ignore the whole write
        // on a classic page without altering the existing value or sending
        // bytes to the worker. Count the attempt and validate attributes.
        if (value.includes(",")) {
            if (!bundlePage) deny();
            return;
        }
        changes.push(raw);
        if (pagePath !== path && !pagePath.startsWith(path.endsWith("/") ? path : path+"/")) return;
        entries = entries.filter(([n,,p]) => n !== name || p !== path);
        if (maxAge === undefined ? !expired : maxAge > 0) entries.push([name,value,path]);
        entries.sort((a,b) => b[2].length - a[2].length);
    }
    // The worker owns the sole document. Preserve the null prototype
    // boundary above its immutable interface prototypes.
    class Document extends Node {
        constructor() { throw new TypeError("Illegal constructor"); }
    }
    class HTMLDocument extends Document {}
    if (bundlePage) {
        for (const type of [Node, DocumentFragment, Document, HTMLDocument, Element, HTMLElement]) {
            freeze(type.prototype);
            freeze(type);
        }
    }
    const document = dom({
        nodeType:9,
        ...(bundlePage && {hidden:false, visibilityState:"visible"}),
        get documentElement() { return root || deny(); },
        get defaultView() { return bundlePage ? window : deny(); },
        get cookie() {
            if (!seed) deny();
            return entries.map(([name,value]) => name+"="+value).join("; ");
        },
        body:body.api,
        createElement(tag) {
            if (bundlePage && typeof tag === "string" && /^link$/i.test(tag)) return stylesheet();
            if (typeof tag === "string" && /^script$/i.test(tag)) return createScript();
            // A feature probe can inspect classes on an inert placeholder.
            // Never make custom names valid markup or attachable nodes.
            if (classes && typeof tag === "string" && /^x(?:-[a-z0-9-]{1,40})?$/i.test(tag))
                return classes.detached(tag.toUpperCase());
            return create(tag).api;
        },
        get currentScript() {
            if (panel) deny();
            return typeof active === "number" ? scriptAt(active) : active;
        },
        get scripts() { return scriptList(); },
        ...(!panel && {
            head,
            getElementsByTagName(tag) {
                if (typeof tag !== "string") deny();
                if (tag.toLowerCase() === "head") return freeze([head]);
                if (bundlePage && /^link$/i.test(tag)) return freeze(links.slice());
                if (bundlePage && /^style$/i.test(tag)) return freeze([]);
                return tag.toLowerCase() === "script" ? scriptList() : deny();
            },
            querySelectorAll(selector) {
                return typeof selector === "string" && /^script$/i.test(selector) ? scriptList(true) : queryData(selector, true);
            },
            createTextNode:text => createPart("#text", text),
            createDocumentFragment:() => createPart("#fragment")
        }),
        get location() { return where(); },
        get URL() { return where().href; },
        get readyState() { return loaded ? "complete" : interactive ? "interactive" : "loading"; },
        get onreadystatechange() { return callbacks.find(c => c.property)?.fn ?? null; },
        getElementById:id => byId(String(id)),
        querySelector(selector) {
            if (view && typeof selector === "string" &&
                /^meta\[name=(?:"viewport"|'viewport'|viewport)\]$/i.test(selector)) return viewport;
            if (!panel && typeof selector === "string" && /^script(?:$|[#\[])/i.test(selector))
                return head.querySelector(selector);
            // Only simple IDs are represented by the inert mount list.
            // Reject unsupported selectors instead of picking a fallback form.
            if (typeof selector !== "string" || !/^#[A-Za-z_][A-Za-z0-9_-]{0,127}$/.test(selector)) deny();
            return byId(selector.slice(1));
        },
        addEventListener:(...args) => listen(document, ...args),
        removeEventListener:(...args) => remove(callbacks, document, ...args),
        write(...parts) {
            if (interactive) deny();
            const start = body.children.length;
            parse(body, parts.join(""));
            if (observers) mutation(body, start);
        }
    }, null, false, bundlePage ? HTMLDocument.prototype : null);
    function beginDeferred() {
        if (interactive || active !== null) deny();
        interactive = true;
        visible = descriptors.length;
        dispatch(callbacks, "readystatechange", document);
    }
    function finish() {
        if (finished || active !== null || nextStatic !== descriptors.length) deny();
        if (!interactive) beginDeferred();
        finished = true;
        dispatch(callbacks, "DOMContentLoaded", document);
        enqueue(complete);
    }
    function complete() {
        if (pendingScripts || loaded) return;
        loaded = true;
        dispatch(callbacks, "readystatechange", document);
        loadSent = true;
        dispatch(callbacks, "load", document);
        schedule();
    }
    let rendered = false;
    // @panel-start
    // Only public slider state can be subscribed to. Never forward an
    // arbitrary message or expose the surrounding login page.
    let ready = false, onMessage = null, range = null, dragging = false, dispatching = false;
    let updates = false;
    const messageListeners = [], gestures = new Map();
    const parent = parentOrigin && dom({
        postMessage(data, target) {
            if (target && typeof target === "object" &&
                Object.getPrototypeOf(target) === Object.prototype && Reflect.ownKeys(target).length === 1)
                target = Object.getOwnPropertyDescriptor(target,"targetOrigin")?.value;
            if (arguments.length !== 2 || rendered || ready || target !== parentOrigin ||
                !data || typeof data !== "object" || Object.getPrototypeOf(data) !== Object.prototype ||
                Object.getOwnPropertyDescriptor(data,"type")?.value !== "ready") deny();
            updates = Object.getOwnPropertyDescriptor(data,"updates")?.value === true;
            if (Reflect.ownKeys(data).length !== (updates ? 2 : 1)) deny();
            ready = true;
        }
    });
    // The property handler occupies its registration slot even if replaced.
    // The original eight listener slots remain independent of that property.
    function setMessage(fn) {
        if (!parent || (rendered && !dispatching) || (fn !== null && typeof fn !== "function")) deny();
        if (!onMessage && fn) messageListeners.push({property:true, capture:false});
        if (onMessage && !fn) messageListeners.splice(messageListeners.findIndex(c => c.property), 1);
        onMessage = fn;
    }
    function registerMessage(fn, options, remove = false) {
        if (rendered && !dispatching) deny();
        if (fn === null) return;
        if (typeof fn !== "function" && (typeof fn !== "object" ||
            (!remove && typeof fn.handleEvent !== "function"))) deny();
        let once = false, capture = false;
        if (typeof options === "boolean") capture = options;
        else if (options != null) {
            if (typeof options !== "object") deny();
            for (const key of Reflect.ownKeys(options)) {
                const value = Object.getOwnPropertyDescriptor(options, key)?.value;
                if (typeof value !== "boolean") deny();
                if (key === "capture") capture = value;
                else if (key === "once") once = value;
                else if (key !== "passive") deny();
            }
        }
        const i = messageListeners.findIndex(c => !c.property && c.fn === fn && c.capture === capture);
        if (remove) {
            if (i !== -1) messageListeners.splice(i, 1);
        } else if (i === -1) {
            if (messageListeners.length >= (onMessage ? 9 : 8)) deny();
            messageListeners.push({fn, capture, once, property:false});
        }
    }
    function removeListener(name, fn, options) {
        if (name !== "message") deny();
        registerMessage(fn, options, true);
    }
    // Expose the event type for feature checks, never a constructor or
    // dispatch API for injecting messages. Only panelEvent supplies data.
    function MessageEvent() { deny(); }
    Object.defineProperty(MessageEvent.prototype, Symbol.toStringTag, {value:"MessageEvent"});
    freeze(MessageEvent.prototype);
    freeze(MessageEvent);
    const noPorts = freeze([]);
    function message(data) {
        let active = true, stopped = false, immediate = false;
        const event = freeze({
            __proto__:MessageEvent.prototype, type:"message", data:freeze(data),
            origin:parentOrigin, source:parent, target:window, ports:noPorts, lastEventId:"",
            bubbles:false, cancelable:false, composed:false, defaultPrevented:false, isTrusted:false,
            get currentTarget() { return active ? window : null; },
            get eventPhase() { return active ? 2 : 0; },
            composedPath() { return active ? [window] : []; },
            preventDefault() {},
            stopPropagation() { stopped = true; },
            stopImmediatePropagation() { immediate = true; }
        });
        // Freeze the recipient list for this native event. New subscriptions
        // made by the init callback can receive later opted-in updates only.
        const list = messageListeners.slice();
        try {
            for (const capture of [true, false]) {
                if (stopped) break;
                for (const item of list) {
                    if (immediate) return;
                    if (item.capture !== capture || !messageListeners.includes(item)) continue;
                    if (item.once) messageListeners.splice(messageListeners.indexOf(item), 1);
                    const fn = item.property ? onMessage : item.fn;
                    if (typeof fn === "function") fn.call(window, event);
                    else fn.handleEvent(event);
                }
            }
        } finally {
            active = false;
        }
    }
    const pointer = /^(pointerdown|pointermove|pointerup|pointercancel|input)$/;
    function listenCanvas(type, fn) {
        if (!pointer.test(type) || typeof fn !== "function" || (rendered && !dispatching)) deny();
        const list = gestures.get(type) || [];
        if (list.length >= 4) deny();
        if (!list.includes(fn)) list.push(fn);
        gestures.set(type, list);
    }

    // A small grayscale display list, composited on the worker's retained
    // surface. Never allocate a web-controlled framebuffer in the VM.
    const stringify = JSON.stringify;
    const ops = [];
    // Snapshot detached images once, before any native input. The worker
    // owns their pixel buffers and only returns the checked dimensions.
    function panelAssets() {
        if (assetsIssued || failed || !loaded || rendered || timers.length || scheduled) deny();
        assetsIssued = true;
        if (!canvas || !sources.length) return "-";
        assetsPending = true;
        return stringify(sources.map(node => {
            if (node.parent || node.children.length) deny();
            checkPath(node.attrs.src);
            return node.attrs.src;
        }));
    }
    function panelLoaded(raw) {
        if (!assetsPending || failed || rendered || typeof raw !== "string" || raw.length > 128) deny();
        assetsPending = false;
        const sizes = parseJSON(raw);
        if (!Array.isArray(sizes) || sizes.length !== sources.length) deny();
        for (const pair of sizes) {
            if (!Array.isArray(pair) || pair.length !== 2 || !pair.every(Number.isInteger) ||
                pair[0] < 1 || pair[0] > 512 || pair[1] < 1 || pair[1] > 256) deny();
        }
        for (const node of sources) {
            [node.width,node.height] = sizes[node.index];
            node.complete = true;
            const target = node.api;
            const event = Object.freeze({type:"load",target,currentTarget:target});
            if (node.onload) node.onload.call(target,event);
            for (const fn of node.listeners) fn.call(target,event);
        }
    }
    function gray(style) {
        if (typeof style !== "string" || style.length > 32) deny();
        const value = style.toLowerCase();
        if (value === "white") return 255;
        if (value === "black") return 0;
        if (value === "gray" || value === "grey") return 128;
        const hex = /^#([0-9a-f]{1,2})\1\1$/.exec(value);
        if (hex) return parseInt(hex[1], 16) * (hex[1].length === 1 ? 17 : 1);
        const rgb = /^rgb\(\s*(\d{1,3})\s*,\s*\1\s*,\s*\1\s*\)$/.exec(value);
        if (rgb && +rgb[1] <= 255) return +rgb[1];
        deny();
    }
    function createCanvas() {
        const node = {tag:"canvas", attrs:Object.create(null), children:[], parent:null};
        const bounds = node.attrs;
        let fill = "#000000", stroke = "#000000", fillInk = 0, strokeInk = 0;
        // Avoid repeated regexp matches and allocations in drag callbacks.
        const palette = new Map();
        function ink(style) {
            const cached = palette.get(style);
            if (cached !== undefined) return cached;
            const level = gray(style);
            if (palette.size < 16) palette.set(style, level);
            return level;
        }
        function coordinate(n) {
            return Number.isInteger(n) && n >= -65536 && n <= 65536;
        }
        function rect(x, y, w, h, color) {
            if (!bounds.width || !bounds.height || (rendered && !dispatching) ||
                !coordinate(x) || !coordinate(y) || !coordinate(w) || !coordinate(h)) deny();
            if (w < 0) { x += w; w = -w; }
            if (h < 0) { y += h; h = -h; }
            if (x < 0) { w += x; x = 0; }
            if (y < 0) { h += y; y = 0; }
            if (x+w > bounds.width) w = bounds.width-x;
            if (y+h > bounds.height) h = bounds.height-y;
            if (w <= 0 || h <= 0) return;
            if (ops.length >= 128) deny();
            ops.push([x,y,w,h,color]);
        }
        // Keep supported operations on the fast path. Only unsupported
        // properties hit the proxy traps in the prototype.
        const context = Object.freeze({
            __proto__: new Proxy(Object.create(null), {get:deny, set:deny}),
            get canvas() { return node.api; },
            get fillStyle() { return fill; },
            set fillStyle(value) { fillInk = ink(value); fill = value; },
            get strokeStyle() { return stroke; },
            set strokeStyle(value) { strokeInk = ink(value); stroke = value; },
            fillRect(x,y,w,h) { rect(x,y,w,h,fillInk); },
            clearRect(x,y,w,h) { rect(x,y,w,h,255); },
            drawImage(image, ...args) {
                const source = nodes.get(image);
                if (!bounds.width || !bounds.height || (rendered && !dispatching) ||
                    !source?.complete || source.parent || !args.every(coordinate) || ops.length >= 128) deny();
                if (args.length === 2) args.push(source.width,source.height);
                if (args.length === 4) args.unshift(0,0,source.width,source.height);
                const [sx,sy,sw,sh,dx,dy,dw,dh] = args;
                if (args.length !== 8 || sx < 0 || sy < 0 || sw < 1 || sh < 1 || dw < 1 || dh < 1 ||
                    sx+sw > source.width || sy+sh > source.height) deny();
                // Keep the source scale intact when the destination is
                // partially off screen. The compositor clips at paint time.
                if (dx+dw > 0 && dy+dh > 0 && dx < bounds.width && dy < bounds.height)
                    ops.push([source.index,...args]);
            },
            strokeRect(x,y,w,h) {
                rect(x,y,w,1,strokeInk);
                rect(x,y,1,h,strokeInk);
                rect(x,y+h-1,w,1,strokeInk);
                rect(x+w-1,y,1,h,strokeInk);
            }
        });
        node.api = dom({
            get width() { return bounds.width || 0; },
            get height() { return bounds.height || 0; },
            getContext(id) { return arguments.length === 1 && id === "2d" ? context : deny(); },
            setAttribute(key, value) { set(node,String(key),value); },
            addEventListener(type, fn) {
                if (arguments.length !== 2) deny();
                listenCanvas(type,fn);
            }
        },node);
        return node;
    }
    // Sample at most one frame per native event. A callback queued while
    // painting waits for the next event and never starts a background timer.
    let frameId = 0, frameNumber = 0;
    const frames = new Map();
    function requestFrame(fn) {
        if (!canvas || typeof fn !== "function" || frames.size >= 8) deny();
        frames.set(++frameId, fn);
        return frameId;
    }
    function cancelFrame(id) {
        if (!Number.isInteger(id)) deny();
        frames.delete(id);
    }
    function paintFrame() {
        const tick = frameNumber++ * 16;
        for (const id of Array.from(frames.keys())) {
            const fn = frames.get(id);
            if (fn && frames.delete(id)) fn.call(window,tick);
        }
    }
    function panelEvent(raw) {
        if (!rendered || !ready || !canvas || failed || dispatching ||
            typeof raw !== "string" || raw.length > 256) deny();
        const {width,height} = canvas.attrs;
        const data = parseJSON(raw);
        const {type,value} = data;
        const initial = !range;
        if (initial) {
            const {min,max,step} = data;
            if (type !== "init" || Object.keys(data).length !== 5 ||
                ![min,max,step].every(Number.isInteger) || min < -1000000 || max > 1000000 ||
                step < 1 || step > max-min) deny();
            range = {min,max,step};
        } else {
            if (!pointer.test(type) || Object.keys(data).length !== 2 ||
                dragging !== (type !== "pointerdown" && type !== "input")) deny();
            dragging = type === "pointerdown" || type === "pointermove";
        }
        const {min,max,step} = range;
        if (!Number.isInteger(value) || value < min || value > max || (value-min)%step) deny();
        dispatching = true;
        try {
            const x = Math.round((value-min)*(width-1)/(Math.floor((max-min)/step)*step));
            if (initial) message(data);
            else {
                if (updates) message({type:"update",action:type,value});
                const target = canvas.api;
                const event = Object.freeze({type, value, offsetX:x, clientX:x, buttons:dragging ? 1 : 0,
                    target, currentTarget:target});
                for (const fn of (gestures.get(type) || []).slice()) fn.call(target,event);
            }
            paintFrame();
            if (failed) deny();
            const result = "KLD1" + stringify({width,height,ops});
            ops.length = 0;
            return result;
        } finally {
            dispatching = false;
        }
    }
    // Image panels remain inert and cannot mix with the interactive surface.
    function panelHTML() {
        let images = 0, html = "", attached = false;
        function visit(node) {
            if (typeof node === "string") {
                if (/\S/.test(node)) deny();
            } else if (node === canvas) {
                if (!ready || (!messageListeners.length && !onMessage) || !node.attrs.width || !node.attrs.height ||
                    node.children.length) deny();
                attached = true;
            } else if (node.tag === "img") {
                const {src, alt} = node.attrs;
                checkPath(src);
                if (++images > 2 || /[<>"']/.test(src)) deny();
                html += '<img src="' + safe(src) + '"';
                if (alt !== undefined) {
                    if (alt.length > 256 || /[\x00-\x1f\x7f-\x9f]/.test(alt)) deny();
                    html += ' alt="' + safe(alt) + '"';
                }
                html += ">";
            } else {
                for (const child of node.children) visit(child);
            }
        }
        visit(body);
        if (ready || canvas || messageListeners.length || onMessage) {
            if (images || !attached || failed || sources.some(node => !node.complete)) deny();
            return "KLR1"+parentOrigin;
        }
        return !failed && images ? html : "";
    }
    // @panel-end
    function result() {
        if (failed || !loaded || scheduled || timers.length || watchdogs.length ||
            (layoutRoot && layoutRoot.children.length) ||
            waiting || completed !== issued) return "";
        if (rendered) deny();
        rendered = true;
        if (submitHandler && (panel || !planSubmit())) return "";
        for (const key of exportedNames) {
            if (mirrors[key]) mirror(key);
            else checkExport(key, shared[key]);
        }
        if (panel) return panelHTML();
        let forms = 0, inputs = 0, submits = 0, html = "";
        function render(node, inside) {
            const {tag, attrs, children} = node;
            if (tag === "#text") {
                if (inside) html += safe(node.text);
                return;
            }
            if (tag === "form") {
                if (++forms !== 1 || (attrs.method || "").toLowerCase() !== "post") deny();
                if ("enctype" in attrs && attrs.enctype.toLowerCase() !== "application/x-www-form-urlencoded") deny();
                inside = true;
            }
            // An inert image descriptor only. The parent validates the final
            // same-origin URL and displays the challenge outside the VM.
            const point = tag === "input" && (attrs.type || "").toLowerCase() === "image";
            const range = tag === "input" && (attrs.type || "").toLowerCase() === "range";
            for (const key of ["min", "max", "step", "value"]) {
                if (!(key in attrs)) continue;
                if (range ? !/^-?\d+$/.test(attrs[key]) : key !== "value") deny();
            }
            if (tag === "img" || point) {
                if (!inside || !attrs.src || /^(?:\/\/|[a-z][a-z0-9+.-]*:)|[\\\x00-\x20]/i.test(attrs.src)) deny();
            } else if ("src" in attrs || "alt" in attrs) deny();
            if (tag === "input" || tag === "button") {
                const type = (attrs.type || (tag === "button" ? "submit" : "text")).toLowerCase();
                if (!inside || (tag === "button" && type !== "submit")) deny();
                if (point) {
                    if (submitHandler || "value" in attrs) deny();
                    inputs++;
                    submits++;
                } else if (type === "submit") {
                    submits++;
                    // FormData(form) excludes the submitter's name/value.
                    if (submitHandler) delete attrs.name;
                }
                else if (!attrs.name) deny();
                else if (type !== "hidden") {
                    if (!range && (!/^(text|email|password|tel|number)$/.test(type) || "value" in attrs)) deny();
                    inputs++;
                }
            }
            if (inside) {
                html += "<" + tag;
                for (const key in attrs) html += " " + key + '="' + safe(attrs[key]) + '"';
                html += ">";
            }
            for (const child of children) {
                if (typeof child !== "string") render(child, inside);
                else if (inside) html += safe(child);
            }
            if (inside && !voidTag(tag)) html += "</" + tag + ">";
        }
        render(body, false);
        if (failed) return "";
        if (destination !== null) {
            if (forms || submitHandler) return "";
            storageReady = true;
            return "KLN1" + destination;
        }
        if (!inputs || !submits || (submitHandler && submits !== 1) || html.length > 65536) return "";
        storageReady = true;
        return html;
    }
    // Never fall back to the deterministic VM seed or reuse a sample.
    let nextRandom = 0;
    Object.defineProperty(Math, "random", {value:() => {
        if (!runtime || nextRandom >= runtime[1].length) deny();
        return runtime[1][nextRandom++] / 9007199254740992;
    }, writable:false, configurable:false});
    // Binary strings only. Capture the intrinsics before page scripts run.
    // Keep each conversion within 1 KiB of output and the normal VM fuel
    // budget. The existing checkData limits still apply to shared values.
    function addBase64(api) {
        const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        const codeAt = Function.prototype.call.bind(String.prototype.charCodeAt);
        const digit = String.prototype.indexOf.bind(alphabet);
        const strip = RegExp.prototype[Symbol.replace].bind(/[ \t\n\f\r]/g);
        const byte = String.fromCharCode, Base64Error = Error;
        function invalid() {
            const error = new Base64Error("Invalid base64 or Latin-1 character");
            error.name = "InvalidCharacterError";
            error.code = 5;
            throw error;
        }
        Object.assign(api, {
            btoa(value) {
                if (!arguments.length) throw new TypeError("Missing input");
                const text = `${value}`;
                if (text.length > 768) deny(); // 1024 encoded characters
                let out = "";
                for (let i = 0; i < text.length; i += 3) {
                    const a = codeAt(text, i), b = codeAt(text, i + 1), c = codeAt(text, i + 2);
                    if (a > 255 || b > 255 || c > 255) invalid();
                    out += alphabet[a >> 2] + alphabet[((a & 3) << 4) | (b >> 4)] +
                        (i + 1 < text.length ? alphabet[((b & 15) << 2) | (c >> 6)] : "=") +
                        (i + 2 < text.length ? alphabet[c & 63] : "=");
                }
                return out;
            },
            atob(value) {
                if (!arguments.length) throw new TypeError("Missing input");
                const raw = `${value}`;
                if (raw.length > 2048) deny(); // including ASCII whitespace
                const text = strip(raw, "");
                if (typeof text !== "string") deny();
                let end = text.length;
                // Only complete groups can carry padding. Any '=' elsewhere
                // fails the alphabet lookup, as do URL-safe '-' and '_'.
                if (end && end % 4 === 0 && text[end - 1] === "=") {
                    end--;
                    if (text[end - 1] === "=") end--;
                }
                if (end % 4 === 1) invalid();
                if (end > 1366) deny(); // 1024 decoded bytes
                let out = "";
                for (let i = 0; i < end; i += 4) {
                    const a = digit(text[i]), b = digit(text[i + 1]);
                    const c = i + 2 < end ? digit(text[i + 2]) : 0;
                    const d = i + 3 < end ? digit(text[i + 3]) : 0;
                    if ((a | b | c | d) < 0) invalid();
                    const n = (a << 18) | (b << 12) | (c << 6) | d;
                    if (i + 3 < end) out += byte(n >> 16, (n >> 8) & 255, n & 255);
                    else out += i + 2 < end ? byte(n >> 16, (n >> 8) & 255) : byte(n >> 16);
                }
                return out;
            }
        });
    }
    // Clone page-local data by descriptor, without reading accessor values,
    // relying on collection iterators, or granting any transfer capability.
    function cloneAPI() {
        const NativeMap = Map, NativeSet = Set, NativeArray = Array, CloneError = Error;
        const plain = Object.prototype, array = Array.isArray, own = Object.hasOwn;
        const integer = Number.isSafeInteger;
        const isNode = nodes.has.bind(nodes);
        const get = Function.prototype.call.bind(Map.prototype.get);
        const put = Function.prototype.call.bind(Map.prototype.set);
        const add = Function.prototype.call.bind(Set.prototype.add);
        const visitSet = Function.prototype.call.bind(Set.prototype.forEach);
        const setSize = Function.prototype.call.bind(descriptor(Set.prototype, "size").get);
        function invalid() {
            const err = new CloneError("Unsupported clone data");
            err.name = "DataCloneError";
            err.code = 25;
            throw err;
        }
        return function structuredClone(value) {
            if (new.target || !arguments.length) throw new TypeError("Expected clone data");
            if (arguments.length > 1 && arguments[1] !== undefined) invalid();
            const seen = new NativeMap();
            let remaining = 128, units = 16384;
            function copy(input, depth) {
                if (--remaining < 0 || depth > 8) deny();
                const kind = typeof input;
                if (kind === "function" || kind === "symbol") invalid();
                if (kind === "string" && (input.length > 4096 || (units -= input.length) < 0)) deny();
                if (input === null || kind !== "object") return input;
                if (isNode(input) || input === window || input === realm) invalid();
                const old = get(seen, input);
                if (old !== undefined) return old;
                const proto = protoOf(input);
                const map = proto === NativeMap.prototype, set = proto === NativeSet.prototype;
                const list = array(input);
                if (list ? proto !== NativeArray.prototype : !map && !set && proto !== plain && proto !== null)
                    invalid();
                const keys = keysOf(input);
                if (keys.length > 129) deny();
                if (map || set) {
                    if (keys.length) invalid();
                    let size;
                    try { size = map ? mapSize(input) : setSize(input); }
                    catch (_) { invalid(); }
                    if (size * (map ? 2 : 1) > remaining) deny();
                    const result = map ? new NativeMap() : new NativeSet();
                    put(seen, input, result);
                    if (map) visitMap(input, (v, k) => put(result, copy(k, depth + 1), copy(v, depth + 1)));
                    else visitSet(input, v => add(result, copy(v, depth + 1)));
                    return result;
                }
                const length = list ? descriptor(input, "length").value : 0;
                if (!integer(length) || length < 0 || length > 128) deny();
                const result = list ? new NativeArray(length) : {};
                put(seen, input, result);
                for (let i = 0; i < keys.length; i++) {
                    const key = keys[i], desc = descriptor(input, key);
                    if (typeof key !== "string" || !desc || !own(desc, "value")) invalid();
                    if (!desc.enumerable) continue;
                    if (key.length > 128 || (units -= key.length) < 0) deny();
                    // Assignment would invoke inherited setters such as __proto__.
                    define(result, key, {__proto__:null, value:copy(desc.value, depth + 1),
                        enumerable:true, writable:true, configurable:true});
                    if (list && result.length !== length) invalid();
                }
                return result;
            }
            return copy(value, 0);
        };
    }
    const api = {
        document, addEventListener:(...args) => listen(window, ...args),
        queueMicrotask, setTimeout, clearTimeout
    };
    if (panel) {
        api.Image = function Image() {
            if (!new.target || arguments.length) deny();
            return create("img").api;
        };
        api.FormData = api.URLSearchParams = deny;
        api.fetch = panelConfig ? fetch : deny;
        api.XMLHttpRequest = panelConfig ? XMLHttpRequest : deny;
        if (parent) {
            if (typeof parentOrigin !== "string" || !/^https:\/\/[a-z0-9.-]+(:\d{1,5})?$/.test(parentOrigin) ||
                parentOrigin === where().origin) deny();
            api.parent = parent;
            api.MessageEvent = MessageEvent;
            api.removeEventListener = removeListener;
            api.requestAnimationFrame = requestFrame;
            api.cancelAnimationFrame = cancelFrame;
            Object.defineProperty(globalThis, "onmessage", {get:() => onMessage, set:setMessage});
        } else Object.defineProperty(globalThis, "parent", {get:deny, set:deny});
        for (const key of ["top", "frames", "opener", "postMessage"])
            Object.defineProperty(globalThis, key, {get:deny, set:deny});
    } else {
        Object.assign(api, {FormData, URLSearchParams, fetch, XMLHttpRequest, MutationObserver});
        if (runtime) {
            PageDate.prototype = NativeDate.prototype;
            PageDate.prototype.constructor = PageDate;
            Object.assign(PageDate, {now:pageTime, parse:NativeDate.parse, UTC:NativeDate.UTC});
            Object.assign(api, {
                Date:PageDate, Math, performance:dom({
                    timeOrigin:runtime[0], now:() => clock,
                    // No host timing or resource names are collected.
                    ...(bundlePage && {getEntriesByType:() => [], getEntriesByName:() => [],
                        getEntries:() => []})
                }),
                requestAnimationFrame:pageFrame, cancelAnimationFrame:clearTimeout
            });
        }
        api.removeEventListener = (name, fn, options) =>
            remove(callbacks, window, name, fn, errorObserver(name) && options === true ? false : options);
        if (view) Object.assign(api, {innerWidth:view[0], innerHeight:view[1]});
    }
    if (bundlePage) {
        addBase64(api);
        api.structuredClone = cloneAPI();
        // Use the page timer queue rather than a cross-window message shim.
        api.setImmediate = (fn, ...args) => setTimeout(fn, 0, ...args);
        api.clearImmediate = clearTimeout;
        // One bounded task per request, no host clock or message channel.
        api.requestIdleCallback = (fn, options) => {
            if (typeof fn !== "function" || (options !== undefined &&
                (!options || !Number.isInteger(options.timeout) || options.timeout < 0))) deny();
            return setTimeout(() => {
                const start = clock;
                fn(freeze({didTimeout:false, timeRemaining:() => Math.max(0, 8 - (clock - start))}));
            });
        };
        api.cancelIdleCallback = clearTimeout;
        addURL(api);
        // Only the fixed document viewport has authoritative dimensions.
        // Other element geometry belongs to the native renderer.
        if (view) {
            class ResizeObserverEntry {
                constructor() {
                    this.target = root;
                    this.contentRect = freeze({x:0, y:0, top:0, left:0,
                        right:view[0], bottom:view[1], width:view[0], height:view[1]});
                }
            }
            class ResizeObserver {
                #callback;
                #ticket;
                constructor(callback) {
                    if (typeof callback !== "function") throw new TypeError();
                    this.#callback = callback;
                }
                observe(target) {
                    if (target !== root || arguments.length !== 1) deny();
                    if (!this.#ticket) {
                        const ticket = this.#ticket = {};
                        queueMicrotask(() => {
                            if (ticket === this.#ticket) this.#callback([new ResizeObserverEntry()], this);
                        });
                    }
                }
                unobserve(target) {
                    if (target !== root) deny();
                    this.disconnect();
                }
                disconnect() { this.#ticket = null; }
            }
            class MediaQueryList {
                constructor(query) {
                    const text = String(query).trim().toLowerCase();
                    if (text.length > 512) deny();
                    this.media = text;
                    // This VM always presents a fixed screen. Unknown feature
                    // queries do not match and no resize notifications fire.
                    this.matches = !text || text.split(",").some(part =>
                        part.trim().split(/\s+and\s+/).every(test => {
                            if (test === "screen" || test === "all") return true;
                            const size = /^\((?:(min|max)-)?(width|height):\s*(\d+)px\)$/.exec(test);
                            if (size) {
                                const px = view[size[2] === "width" ? 0 : 1], n = Number(size[3]);
                                return size[1] === "min" ? px >= n : size[1] === "max" ? px <= n : px === n;
                            }
                            const direction = view[0] > view[1] ? "landscape" : "portrait";
                            return test === "(orientation: " + direction + ")";
                        }));
                }
                #listeners = [];
                addListener(fn) { this.addEventListener("change", fn); }
                removeListener(fn) { this.removeEventListener("change", fn); }
                addEventListener(name, fn, opts) {
                    if (name !== "change") deny();
                    subscribe(this.#listeners, this, name, fn, opts);
                }
                removeEventListener(name, fn, opts) { remove(this.#listeners, this, name, fn, opts); }
            }
            Object.assign(api, {ResizeObserver, ResizeObserverEntry, MediaQueryList,
                matchMedia:query => new MediaQueryList(query)});
        }
        // Fragment navigation is not available in the fixed login document.
        // Its hash is always empty, so no hash-change event can fire here.
        Object.defineProperty(api, "onhashchange", {value:null, enumerable:true});
        class Window {
            constructor() { throw new TypeError("Illegal constructor"); }
            static [Symbol.hasInstance](item) { return item === window; }
        }
        class Event {
            constructor(type, opts = {}) {
                this.type = String(type);
                this.bubbles = !!opts.bubbles;
                this.cancelable = !!opts.cancelable;
                this.defaultPrevented = false;
                this.isTrusted = false;
            }
            preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
        }
        class CustomEvent extends Event {
            constructor(type, opts = {}) { super(type, opts); this.detail = opts.detail ?? null; }
        }
        Object.assign(api, {Window, Event, CustomEvent});
        api.DOMTokenList = classes.DOMTokenList;
        addUTF8(api);
        Object.assign(api, {Node, DocumentFragment, Document, HTMLDocument, Element, HTMLElement, getComputedStyle});
        // Match the login client's fixed UA. Expose no host device data
        // or networking interfaces through navigator.
        api.navigator = dom(navigatorInfo);
        // No host logging, argument inspection or stringification.
        const quiet = () => {};
        api.console = freeze({log:quiet, info:quiet, debug:quiet, warn:quiet,
            error:quiet, trace:quiet, group:quiet, groupEnd:quiet});
    }
    const windowAPI = {
        ...api, get location() { return where(); }, get origin() { return where().origin; },
        get onmessage() { return parent ? onMessage : deny(); },
        get onload() { return loadHandler; }
    };
    for (const name of ["localStorage", "sessionStorage"]) {
        if (storageAllowed) {
            const index = name === "localStorage" ? 0 : 1;
            const entries = storageSeed && storageSeed[index];
            if (storageSeed && (!Array.isArray(entries) || entries.length > 64)) deny();
            let area = entries && entries.length ? makeStorage(index, entries) : null;
            const descriptor = {get() {
                checkStorage();
                return area || (area = makeStorage(index));
            }, set:deny};
            Object.defineProperty(windowAPI, name, descriptor);
            Object.defineProperty(globalThis, name, descriptor);
        } else Object.defineProperty(globalThis, name, {get:deny, set:deny});
    }
    if (bundlePage) {
        Object.defineProperties(windowAPI, {
            self:{get:() => window}, window:{get:() => window}
        });
        // Only expose existing language intrinsics. Never mirror internal
        // globalThis hooks, host bindings or page-supplied accessors.
        for (const name of ["Array", "Object", "String", "Number", "Boolean", "RegExp", "Error",
            "AggregateError", "TypeError", "EvalError", "RangeError", "URIError", "SyntaxError",
            "ReferenceError", "parseInt", "parseFloat", "isFinite", "isNaN",
            "JSON", "Reflect", "Promise", "Symbol", "Map", "Set", "WeakMap", "WeakSet", "Proxy",
            "ArrayBuffer", "DataView", "Int8Array", "Uint8Array", "Uint8ClampedArray", "Int16Array",
            "Uint16Array", "Int32Array", "Uint32Array", "Float32Array", "Float64Array"])
            if (typeof globalThis[name] !== "undefined") windowAPI[name] = globalThis[name];
    }
    const window = dom(windowAPI, null, true);
    const globals = {
        ...api, window, ...(bundlePage && {self:window}), WebSocket:deny, EventSource:deny,
        navigator:api.navigator || dom({}),
        setInterval:deny, requestAnimationFrame:api.requestAnimationFrame || deny,
        __beginDeferred:beginDeferred, __finishForm:finish, __formHTML:result,
        __formStorage:formStorage,
        __nextJSON:nextJSON, __replyJSON:replyJSON,
        ...(!panel && {__enterScript:enterScript, __leaveScript:leaveScript, __loadedScript:loadedScript}),
        __cookieWrite:nextCookie, __cookieRefresh:refreshCookies
    };
    if (parent) Object.assign(globals, {
        __panelEvent:panelEvent, __panelAssets:panelAssets, __panelLoaded:panelLoaded
    });
    for (const key of Object.keys(globals)) Object.defineProperty(globalThis, key, {value:globals[key]});
    Object.defineProperty(globalThis, "location", {get:where, set:navigate});
    Object.defineProperty(globalThis, "onload", {get:() => loadHandler, set:setLoad});
    if (!runtime) Object.defineProperty(globalThis, "Date", {get:deny, set:deny});
    for (const key of ["onsubmit", "onclick"])
        Object.defineProperty(globalThis, key, {get:deny, set:deny});
})();
