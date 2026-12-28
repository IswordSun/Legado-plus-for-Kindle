#!/usr/bin/env bash
# Optional, isolated experiment. Does not install anything in a release tree.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
out="$root/.build/classic-js"
export KL_JS_WASM="$out/qjs.wasm" CARGO_TARGET_DIR="$out/target"
export ZIG_GLOBAL_CACHE_DIR="${ZIG_GLOBAL_CACHE_DIR:-$root/.build/zig-cache}"
case "${1:-kindlepw2}" in
   host) set -- ;;
   kindlepw2) export LEGADO_ZIG_TARGET=arm-linux-musleabi
              export CARGO_TARGET_ARMV7_UNKNOWN_LINUX_MUSLEABI_LINKER="$root/scripts/zig-cc.sh"
              export CARGO_TARGET_ARMV7_UNKNOWN_LINUX_MUSLEABI_RUSTFLAGS="-C link-self-contained=no -C target-feature=+crt-static"
              set -- --target armv7-unknown-linux-musleabi ;;
   *) echo 'usage: build-form-js.sh [host|kindlepw2]' >&2; exit 2 ;;
esac
tools="${KL_FORM_WABT:-$root/.build/form-aot}"
backend="${KL_FORM_AOT:-auto}"
if [[ "$backend" == auto ]]; then
    if [[ -x "$tools/tools/wasm2c" ]]; then backend=1; else backend=0; fi
fi
case "$backend" in
    1) test -x "$tools/tools/wasm2c" || { echo 'Run scripts/setup-form-aot.sh first' >&2; exit 1; }
       KL_FORM_WABT="$(cd "$tools" && pwd)"
       export KL_FORM_WABT
       set -- --no-default-features --features aot "$@"
       echo 'Form runtime: metered Wasm AOT' ;;
    0) echo 'Form runtime: Wasmi' ;;
    *) echo 'KL_FORM_AOT must be 0, 1 or auto' >&2; exit 2 ;;
esac
bash scripts/build-form-wasm.sh
cargo build --locked --release --manifest-path native/form_js/Cargo.toml "$@"
