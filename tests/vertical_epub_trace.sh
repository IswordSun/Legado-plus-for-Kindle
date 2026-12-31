#!/usr/bin/env bash
# Build the host renderer used by vertical_epub_audit.py --kindle-worker.
set -euo pipefail
cd "$(dirname "$0")/.."
read -r -a freetype <<< "$(pkg-config --cflags --libs freetype2)"
flags=(-ffunction-sections -fdata-sections)
if [[ -n "${KL_TEST_APP_ROOT:-}" ]]; then flags+=("-DKL_CORE_APP_ROOT=\"$KL_TEST_APP_ROOT\""); fi
if [[ $(uname) == Darwin ]]; then flags+=(-Wl,-dead_strip); else flags+=(-Wl,--gc-sections); fi
"${CC:-cc}" -O2 -Inative -Inative/core -Inative/core/eink -Inative/core/ui "${flags[@]}" \
    tests/c/vertical_epub_trace.c native/{book,worker,epub,epub_document,image,text_projection,reader_script}.c \
    native/core/reader/{font,fontcatalog,layout,settings,footnotes,epub_hyphen}.c \
    native/core/vendor/liblinebreak/{linebreak,linebreakdata,linebreakdef}.c \
    native/core/chapter/document.c native/core/protocol/json_util.c \
    "${freetype[@]}" -lm -pthread -o "$1"
