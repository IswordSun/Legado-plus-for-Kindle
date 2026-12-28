#!/usr/bin/env bash
# Optional build tool for the isolated form reactor. No installation or sudo.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
out="${KL_FORM_WABT:-$root/.build/form-aot}"
archive=wabt_1.0.36+dfsg+~cs1.0.36.orig.tar.xz
digest=a786eeef801397ccc8f114b7f379fa91de218c9c19815a31cdb6f4cba247fc64
mkdir -p "$out"
if [[ ! -f "$out/$archive" ]]; then
    curl --fail --location --proto '=https' --proto-redir '=https' \
        "https://deb.debian.org/debian/pool/main/w/wabt/$archive" -o "$out/$archive.part"
    mv "$out/$archive.part" "$out/$archive"
fi
(cd "$out" && printf '%s  %s\n' "$digest" "$archive" | shasum -a 256 -c -)
mkdir -p "$out/wabt"
tar -xJf "$out/$archive" --strip-components=1 -C "$out/wabt"
cmake -S "$out/wabt" -B "$out/tools" -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_TESTS=OFF -DBUILD_TOOLS=ON -DBUILD_LIBWASM=OFF -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build "$out/tools" --target wasm2c --parallel 4
"$out/tools/wasm2c" --version
