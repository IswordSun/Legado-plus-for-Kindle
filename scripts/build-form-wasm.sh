#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/.build/classic-js"
mkdir -p "$out"
export ZIG_GLOBAL_CACHE_DIR="${ZIG_GLOBAL_CACHE_DIR:-$out/zig-cache}"
export ZIG_LOCAL_CACHE_DIR="${ZIG_LOCAL_CACHE_DIR:-$out/zig-local}"
if [[ -z "${QUICKJS_DIR:-}" ]]; then
    for dir in "${CARGO_HOME:-$HOME/.cargo}"/registry/src/*/rquickjs-sys-0.7.0/quickjs; do
        if [[ -f "$dir/quickjs.c" ]]; then
            QUICKJS_DIR="$dir"
            break
        fi
    done
fi
: "${QUICKJS_DIR:?Fetch rquickjs-sys 0.7.0 or set QUICKJS_DIR to its quickjs directory}"
# Work only on a private copy. Pin to the supported source revision and
# reject mismatches rather than applying a partial patch to the Cargo cache.
temp="$(mktemp -d "$out/build.XXXXXX")"
trap 'rm -rf "$temp"' EXIT
compiler="$temp/quickjs.c"
cp "$QUICKJS_DIR/quickjs.c" "$compiler"
(cd "$temp" && patch -s -f -F 0 -p1 < "$root/native/form_js/qjs-descriptor.patch")
if [[ "${KL_FORM_LAZY:-1}" == 1 ]]; then
    (cd "$temp" && patch -s -f -F 0 -p1 < "$root/native/form_js/qjs-lazy.patch")
fi
# QuickJS disables its native stack check on WASI. Locate the stack at
# address zero so an overflow traps instead of overwriting data or the heap.
zig cc -target wasm32-wasi -mexec-model=reactor -Oz -DNDEBUG -D_GNU_SOURCE \
    -DEMSCRIPTEN=1 -DFE_DOWNWARD=0 -DFE_UPWARD=0 \
    -Dgettimeofday=form_gettimeofday -Dclock_gettime=form_clock_gettime \
    -I"$QUICKJS_DIR" "$root/native/form_js/runtime.c" \
    "$compiler" "$QUICKJS_DIR"/{cutils,libbf,libunicode,libregexp}.c \
    -Wl,-z,stack-size=262144 -Wl,--max-memory=12582912 \
    -Wl,--strip-all -o "$temp/qjs.wasm"
if ! cmp -s "$temp/qjs.wasm" "$out/qjs.wasm"; then
    mv "$temp/qjs.wasm" "$out/qjs.wasm"
fi
