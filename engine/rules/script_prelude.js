// SPDX-License-Identifier: AGPL-3.0-only
// Compile DOM wrappers only when the current rule actually queries a document.
(function (java, doc, base, load, query) {
    delete java.__select;
    delete java.__selectors;
    let selectors;
    function ensureSelectors() {
        if (load) {
            selectors = load()(java, doc, base, query);
            load = null;
        }
        return selectors;
    }
    for (const key of ['getString', 'getStringList', 'getElement', 'getElements', 'setContent']) {
        java[key] = function (...args) {
            ensureSelectors();
            return java[key](...args);
        };
    }
    globalThis.org = {get jsoup() { return ensureSelectors(); }};
    if (java.__jsonRows) {
        delete java.__jsonRows;
        globalThis.result = ensureSelectors().jsonRows(globalThis.input);
    } else if (java.__jsonField) {
        delete java.__jsonField;
        // Fields see their JSON row. Keep the original serialization for
        // JSON.parse(result), string coercion and older string operations.
        // Only the row is wrapped; no global prototypes or source code change.
        const text = globalThis.input;
        // Expose Map-style reads on JSON rows and nested objects only.
        // Never shadow a real field or let get() read inherited properties.
        const own = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
        const rows = new WeakMap();
        function wrap(obj) {
            if (!obj || typeof obj !== 'object') return obj;
            if (rows.has(obj)) return rows.get(obj);
            const row = new Proxy(obj, {
                get(target, key, receiver) {
                    if (own(target, key)) return wrap(Reflect.get(target, key, receiver));
                    if (key === 'get') return k => own(target, k) ? wrap(target[k]) : null;
                    if (key === 'size' && Array.isArray(target)) return () => target.length;
                    if (key === 'containsKey') return k => own(target, k);
                    return Reflect.get(target, key, receiver);
                }
            });
            rows.set(obj, row);
            return row;
        }
        globalThis.result = new Proxy(wrap(JSON.parse(text)), {
            get(target, key, receiver) {
                if (key === Symbol.toPrimitive ||
                    (key === 'toString' && !Object.prototype.hasOwnProperty.call(target, key)))
                    return () => text;
                if (key in target || key === 'get' || key === 'containsKey' || (key === 'size' && Array.isArray(target)))
                    return Reflect.get(target, key, receiver);
                const value = text[key];
                return typeof value === 'function' ? value.bind(text) : value;
            }
        });
        // Map-style src.field and legacy JSON.parse(src) must see the
        // same row. Never replace a distinct parent document.
        if (globalThis.src === text) globalThis.src = globalThis.result;
    } else if (java.__htmlRow) {
        delete java.__htmlRow;
        // Only fields that actually read result need JS bindings for the row.
        const assign = value => Object.defineProperty(globalThis, 'result',
            {value, writable: true, configurable: true, enumerable: true});
        Object.defineProperty(globalThis, 'result', {
            configurable: true, enumerable: true, set: assign,
            get() {
                const row = ensureSelectors().fieldElement();
                assign(row);
                return row;
            }
        });
    }
})(java, src, baseUrl, java.__selectors, java.__select);
