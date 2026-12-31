#!/usr/bin/env bash
# Build only the optional browser and its launcher, never install in a device package.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
runtime="${1:-$root/.build/browser-lab/runtime-pinned/runtime}/usr"
out="$root/.build/browser-lab/bin"
inc="$runtime/include"
lib="$runtime/lib/arm-linux-gnueabihf"
mkdir -p "$out"
common=(-std=c11 -O2 -Wall -Wextra -Werror -Wno-unused-parameter -D_GNU_SOURCE -mcpu=cortex_a9)
zig cc -target arm-linux-musleabi "${common[@]}" -static "$root/native/login/browser_launch.c" -o "$out/launch"
zig cc -target arm-linux-gnueabihf "${common[@]}" \
    -isystem "$inc/wpe-webkit-2.0" -isystem "$inc/wpe-webkit-2.0/wpe-platform" \
    -isystem "$inc/glib-2.0" -isystem "$lib/glib-2.0/include" \
    -idirafter "$inc" -isystem "$inc/wpe-1.0" -isystem "$inc/libsoup-3.0" \
    "$root/native/login/browser_wpe.c" "$lib"/lib{WPEWebKit-2.0,gio-2.0,gobject-2.0,glib-2.0,soup-3.0}.so \
    -o "$out/web-login"
