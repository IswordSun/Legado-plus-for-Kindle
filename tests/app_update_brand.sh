#!/usr/bin/env bash
# Run from the checkout with an optional CJK font and optional PGM output directory.
set -euo pipefail
cd "$(dirname "$0")/.."
font=${1:-.build/device/fonts/AlibabaPuHuiTi-3-55-Regular.ttf}
if [[ -z "${1:-}" && ! -f "$font" ]]; then font=.build/native-deps/LXGWWenKai-Regular.ttf; fi
[[ "$font" = /* ]] || font="$PWD/$font"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
flags=(-ffunction-sections -fdata-sections)
if [[ $(uname) == Darwin ]]; then
    # The event loop is not used on the host, but library.c includes its key constants.
    mkdir -p "$work/linux"
    printf '#define KEY_BACK 158\n#define KEY_PAGEUP 104\n#define KEY_PAGEDOWN 109\n' > "$work/linux/input.h"
    flags+=(-I"$work" -D_DARWIN_C_SOURCE -Dst_mtim=st_mtimespec -Dst_ctim=st_ctimespec -Wl,-dead_strip)
else
    flags+=(-Wl,--gc-sections)
fi
read -r -a freetype <<< "$(pkg-config --cflags --libs freetype2)"
"${CC:-cc}" -O1 -Inative -Inative/core -Inative/core/ui -Inative/core/eink '-DKL_CORE_APP_ROOT="device"' \
    "${flags[@]}" tests/c/app_update_brand.c native/core/reader/{font,layout}.c native/reader_script.c \
    native/image.c native/core/vendor/qrcodegen.c "${freetype[@]}" -lm -pthread -o "$work/upgrade"
if [[ -n "${2:-}" ]]; then mkdir -p "$2"; fi
"$work/upgrade" "$font" present ${2:+"$2"}
(cd "$work" && ./upgrade "$font" missing)
