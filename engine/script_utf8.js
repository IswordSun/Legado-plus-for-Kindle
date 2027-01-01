// SPDX-License-Identifier: AGPL-3.0-only
// Some jsLib modules prepare text constants while loading, even for ordinary
// public JSON. Only the UTF-8 WordArray representation is provided here.
(function () {
    if (globalThis.CryptoJS !== undefined) return;
    function bytes(value) {
        const {words, sigBytes} = value;
        if (!Array.isArray(words) || !Number.isSafeInteger(sigBytes) ||
            sigBytes < 0 || sigBytes > words.length * 4 || sigBytes > 1048576)
            throw new TypeError('invalid UTF-8 length');
        let text = '';
        for (let i = 0; i < sigBytes; i++)
            text += String.fromCharCode((words[i >>> 2] >>> (24 - 8 * (i & 3))) & 255);
        return text;
    }
    const utf8 = {
        parse(text) {
            const data = unescape(encodeURIComponent(String(text)));
            if (data.length > 1048576) throw new RangeError('UTF-8 input too long');
            const words = [];
            for (let i = 0; i < data.length; i++)
                words[i >>> 2] |= data.charCodeAt(i) << (24 - 8 * (i & 3));
            return {
                words, sigBytes: data.length,
                toString(encoder) {
                    if (encoder != null) return encoder.stringify(this);
                    return bytes(this).replace(/[\s\S]/g, c =>
                        c.charCodeAt(0).toString(16).padStart(2, '0'));
                }
            };
        },
        stringify(value) {
            return decodeURIComponent(escape(bytes(value)));
        }
    };
    globalThis.CryptoJS = {enc: {Utf8: utf8}};
})();
