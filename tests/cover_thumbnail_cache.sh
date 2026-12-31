#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
set --
if [ "$(uname)" = Darwin ]; then
    set -- -D_DARWIN_C_SOURCE -Dst_mtim=st_mtimespec -Dst_ctim=st_ctimespec
fi
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror -O2 -Inative "$@" tests/c/cover_thumbnail_cache.c -o "$work/check"
(cd "$work" && ./check)
