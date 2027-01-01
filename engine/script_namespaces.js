// SPDX-License-Identifier: AGPL-3.0-only
// Empty package names let optional class aliases bind to undefined.
// There is deliberately no class loader, Java bridge, or host API.
(function () {
    const root = globalThis.Packages || (globalThis.Packages = Object.create(null));
    for (const path of ['java.lang', 'java.io', 'java.net', 'java.util.zip',
                        'java.security', 'javax.crypto.spec']) {
        let parent = root;
        for (const part of path.split('.')) {
            if (!Object.prototype.hasOwnProperty.call(parent, part))
                parent[part] = Object.create(null);
            parent = parent[part];
        }
    }
})();
