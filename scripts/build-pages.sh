#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
pdf_version=1.28.7
pdf_sha=4052527c5064dc15033f8c2d842665afd409be520c9f52945ef703e5dec9d3ea
build_dir="${LEGADO_BUILD_DIR:-$root/.build}"
target="${1:-host}"
compiler=("${CC:-cc}")
decoder_flags=(-Os)
vector_target=
make_options=("AR=zig ar" "RANLIB=zig ranlib")
case "$target" in
    host)
        case "$(uname -s)" in
            Darwin) link=(-Wl,-dead_strip -lc++) ;;
            *) link=(-Wl,--gc-sections -lstdc++) ;;
        esac
        ;;
    armv7-unknown-linux-musleabi|armv7-unknown-linux-musleabihf)
        case "$target" in
            *hf) export LEGADO_ZIG_TARGET=arm-linux-musleabihf ;;
            *) export LEGADO_ZIG_TARGET=arm-linux-musleabi ;;
        esac
        vector_target="$target"
        export ZIG_GLOBAL_CACHE_DIR="${ZIG_GLOBAL_CACHE_DIR:-$build_dir/zig-cache}"
        compiler=("$root/scripts/zig-cc.sh")
        make_options+=(OS=Linux "CXX=zig c++ -target $LEGADO_ZIG_TARGET -mcpu=cortex_a9")
        link=(-static -Wl,--gc-sections -s -lc++)
        ;;
    android-arm64-v8a|android-armeabi-v7a|android-x86_64)
        case "$target" in
            android-arm64-v8a) triple=aarch64-linux-musl; vector_target=aarch64-unknown-linux-musl ;;
            android-armeabi-v7a) triple=arm-linux-musleabi; vector_target=armv7-unknown-linux-musleabi ;;
            android-x86_64) triple=x86_64-linux-musl; vector_target=x86_64-unknown-linux-musl ;;
        esac
        export ZIG_GLOBAL_CACHE_DIR="${ZIG_GLOBAL_CACHE_DIR:-$build_dir/zig-cache}"
        compiler=(zig cc -target "$triple")
        decoder_flags+=(-DKL_ANDROID_PAGES)
        make_options+=(OS=Linux "CXX=zig c++ -target $triple")
        link=(-static -Wl,--gc-sections -Wl,-z,max-page-size=16384 -s -lc++)
        ;;
    *) echo "Unknown page decoder target: $target" >&2; exit 2 ;;
esac
mkdir -p "$build_dir"
build_dir="$(cd "$build_dir" && pwd -P)"
archive="$build_dir/mupdf-$pdf_version-source.tar.gz"
source="$build_dir/mupdf-$pdf_version"
if [ ! -f "$archive" ]; then
    curl --fail --location --retry 2 --output "$archive.part" \
        "https://github.com/ArtifexSoftware/mupdf-downloads/releases/download/$pdf_version/mupdf-$pdf_version-source.tar.gz"
    printf '%s  %s\n' "$pdf_sha" "$archive.part" | shasum -a 256 -c >&2
    mv "$archive.part" "$archive"
fi
printf '%s  %s\n' "$pdf_sha" "$archive" | shasum -a 256 -c >&2
if [ ! -f "$source/.kl-source-ready" ]; then
    mkdir -p "$source"
    tar -xzf "$archive" --strip-components 1 -C "$source"
    touch "$source/.kl-source-ready"
fi
patches=()
for fix in mupdf-cbz mupdf-fixed-epub mupdf-fixed-images mupdf-epub-links mupdf-epub-embedded-links mupdf-epub-svg-resources mupdf-coincident-edges; do
    patches+=("$root/engine/$fix.patch")
done
patch_stamp="$source/.kl-patches"
patch_hash=$(shasum -a 256 "${patches[@]}" | awk '{print $1}' | shasum -a 256 | awk '{print $1}')
if [ ! -f "$patch_stamp" ] || [ "$(head -n 1 "$patch_stamp")" != "$patch_hash" ]; then
    # Later patches can edit earlier hunks. Restore their files together before applying the stack.
    patched_files=$(awk '/^--- a\// {print substr($2, 3)}' "${patches[@]}" | sort -u)
    restored=()
    while IFS= read -r file; do
        if [ -n "$file" ]; then restored+=("mupdf-$pdf_version-source/$file"); fi
    done < <({ printf '%s\n' "$patched_files"; if [ -f "$patch_stamp" ]; then tail -n +2 "$patch_stamp"; fi; } | sort -u)
    rm -f "$patch_stamp"
    tar -xzf "$archive" --strip-components 1 -C "$source" "${restored[@]}"
    for patch_file in "${patches[@]}"; do
        patch -f -s --fuzz=0 -p1 -d "$source" < "$patch_file"
    done
    for file in "${restored[@]}"; do touch "$source/${file#*/}"; done
    printf '%s\n%s\n' "$patch_hash" "$patched_files" > "$patch_stamp.tmp"
    mv "$patch_stamp.tmp" "$patch_stamp"
fi
output="$build_dir/page-decoder-fxl/$target"
mkdir -p "$output"
for library in "$output/libmupdf.a" "$output/libmupdf-third.a"; do
    if [ -f "$library" ] && [ "$(wc -c < "$library")" -le 8 ]; then rm "$library"; fi
done
make_command="${GMAKE:-gmake}"
if ! command -v "$make_command" >/dev/null; then make_command=make; fi
"$make_command" -C "$source" -j "${KL_BUILD_JOBS:-6}" "${make_options[@]}" \
    "CC=${compiler[*]}" "OUT=$output" build=small USE_SYSTEM_LIBS=no HAVE_OBJCOPY=no \
    html=yes svg=yes xps=no mujs=no extract=no brotli=no tofu=yes tofu_cjk_ext=yes USE_CMARK_GFM=no \
    "XCFLAGS=-ffile-prefix-map=$source=/mupdf -DFZ_ENABLE_IMG=0 -DFZ_ENABLE_HTML_ENGINE=1 -DFZ_ENABLE_HTML=0 -DFZ_ENABLE_EPUB=0 -DFZ_ENABLE_FB2=0 -DFZ_ENABLE_MOBI=0 -DFZ_ENABLE_MD=0 -DFZ_ENABLE_OFFICE=0 -DFZ_ENABLE_TXT=0" libs >&2
# Both readers use this same static library. Only the output pixel format
# differs. Keep Cargo out of the MuPDF source tree and the worker build.
vector_dir="$build_dir/page-vector"
vector_flags=()
vector_lib="$vector_dir/release/liblegado_vector.a"
if [ -n "$vector_target" ]; then
    vector_flags+=(--target "$vector_target")
    vector_lib="$vector_dir/$vector_target/release/liblegado_vector.a"
fi
(
    # A build invoked by build-worker may already have a rustc wrapper.
    if [ "${RUSTC_WRAPPER:-}" != "$root/scripts/remap-worker-rustc.sh" ]; then
        export KL_WORKER_RUSTC_WRAPPER="${RUSTC_WRAPPER-${CARGO_BUILD_RUSTC_WRAPPER:-}}"
        export RUSTC_WRAPPER="$root/scripts/remap-worker-rustc.sh"
    fi
    export KL_WORKER_SOURCE_DIR="$root/engine/vector" KL_WORKER_TARGET_DIR="$vector_dir"
    flags=("--remap-path-prefix=$root=/kindle-legado" "--remap-path-prefix=$vector_dir=/cargo/target")
    if [ -n "$vector_target" ]; then
        features=+crt-static
        # The older Kindles use EABI (floats passed via integer registers).
        # Match the VFP arithmetic of our C decoder without changing the ABI.
        # This Rust target switch is compiler-specific, so keep a portable
        # fallback if a different toolchain no longer supports it.
        if [ "$target" = armv7-unknown-linux-musleabi ]; then
            if printf '%s\n' '#![no_std]' | rustc --target "$target" -Ctarget-feature=-soft-float \
                --crate-type lib --emit metadata -o - - >/dev/null 2>&1; then
                features+=,-soft-float
            else
                echo "Using software arithmetic for the ARM EABI SVG decoder" >&2
            fi
        fi
        flags+=(-C link-self-contained=no -C "target-feature=$features")
    fi
    export CARGO_ENCODED_RUSTFLAGS="$(IFS=$'\x1f'; printf '%s' "${flags[*]}")"
    cargo build --locked --release --manifest-path "$root/engine/vector/Cargo.toml" \
        --target-dir "$vector_dir" ${vector_flags[@]+"${vector_flags[@]}"} >&2
)
"${compiler[@]}" "${decoder_flags[@]}" -ffile-prefix-map="$root=/kindle-legado" -I "$source/include" -I "$source/source/html" \
    "$root/native/page_decoder.c" "$root/native/fixed_epub_page.c" "$output/libmupdf.a" "$output/libmupdf-third.a" "$vector_lib" \
    -lm "${link[@]}" -o "$output/kindle-pages"
printf '%s\n' "$output/kindle-pages"
