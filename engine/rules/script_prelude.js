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
        globalThis.result = new Proxy(JSON.parse(text), {
            get(target, key, receiver) {
                if (key === Symbol.toPrimitive ||
                    (key === 'toString' && !Object.prototype.hasOwnProperty.call(target, key)))
                    return () => text;
                if (key in target) return Reflect.get(target, key, receiver);
                const value = text[key];
                return typeof value === 'function' ? value.bind(text) : value;
            }
        });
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
