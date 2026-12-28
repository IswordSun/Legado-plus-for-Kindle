#!/usr/bin/env python3
"""Build an ARM WebKit sysroot and a minimal, separate simulator filesystem.

Requires Python 3.12+, curl, ar and GNU/LLVM readelf. No package scripts run.
--softpipe builds CPU-only Mesa with lazy texture caches using Zig, Meson, Ninja, Bison 3,
Flex, pkg-config, ARM-capable strip, Python Mako, packaging and PyYAML.
Nothing is written to the reader staging tree or release directory.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import io
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

LAB = Path(__file__).resolve().parents[1] / ".build" / "browser-lab"
# Debian unstable, 2026-12-26 02:10 UTC. Pin the signed InRelease's Packages
# digest, then check each archive against that index even when using a cache.
INDEX_SHA256 = "a8ab14d2377fad854c1f6066e02294271012c49d3f9ab4a49c6366fc6bb56eb1"
INDEX = "dists/sid/main/binary-armhf"
SNAPSHOT = "https://snapshot.debian.org/archive/debian/20261226T040000Z"
LIB = Path("usr/lib/arm-linux-gnueabihf")
# The guest requires some dlopen modules in addition to the ELF dependencies.
# Development headers stay in the host-side sysroot.
PACKAGES = set("""
bubblewrap ca-certificates glib-networking gstreamer1.0-plugins-base
libabsl20260817 libaom3 libatk-bridge2.0-0t64
libatk1.0-0t64 libatomic1 libatspi2.0-0t64 libavif16 libblkid1 libbrotli1 libbsd0 libbz2-1.0
libc6 libc6-dev libcap2 libcom-err2 libdav1d7 libdbus-1-3 libdrm-amdgpu1 libdrm2 libedit2
libegl-mesa0 libegl1 libelf1t64 libenchant-2-2 libepoxy0 libevdev2 libexpat1 libffi-dev libffi8
libfontconfig1 libfreetype6 libgav1-2 libgbm1 libgcc-s1 libgcrypt20 libgio-2.0-dev libgl1
libgl1-mesa-dri libgles2 libglib2.0-0t64 libglib2.0-dev libglvnd0 libglx0 libgmp10
libgnutls30t64 libgpg-error0 libgraphite2-3 libgssapi-krb5-2 libgstreamer-gl1.0-0
libgstreamer-plugins-base1.0-0 libgstreamer1.0-0 libgudev-1.0-0 libharfbuzz-icu0 libharfbuzz0b
libhogweed6t64 libhyphen0 libicu78 libidn2-0 libinput10 libjpeg62-turbo libjxl0.13 libk5crypto3
libkeyutils1 libkrb5-3 libkrb5support0 liblcms2-2 libllvm22 libmd0 libmount1 libmtdev1t64
libnettle8t64 libnghttp2-14 liborc-0.4-0t64 libp11-kit0 libpcre2-8-0 libpng16-16t64 libpsl5t64
librav1e0.8 libseccomp2 libselinux1 libsensors5 libsharpyuv0 libsoup-3.0-0 libsoup-3.0-dev
libsqlite3-0 libstdc++6 libsvtav1enc4 libsystemd0 libtasn1-6 libtinfo6 libudev1 libunistring5
libwacom9 libwayland-client0 libwayland-cursor0 libwayland-egl1 libwayland-server0 libwebp7
libwebpdemux2 libwebpmux3 libwpe-1.0-1 libwpe-1.0-dev libwpebackend-fdo-1.0-1 libwpewebkit-2.0-1
libwpewebkit-2.0-dev libx11-6 libx11-xcb1 libxau6 libxcb-dri3-0 libxcb-present0 libxcb-randr0
libxcb-shm0 libxcb-sync1 libxcb-xfixes0 libxcb1 libxdmcp6 libxext6 libxi6 libxkbcommon-dev
libxkbcommon0 libxml2-16 libxres1 libxshmfence1 libxslt1.1 libyuv0 libz3-4 libzstd1
mesa-libgallium xdg-dbus-proxy xkb-data zlib1g
""".split())
MESA_BINARY = set("""
libegl-mesa0 libgl1-mesa-dri mesa-libgallium libdrm-amdgpu1 libbsd0 libedit2 libelf1t64
libllvm22 libmd0 libsensors5 libtinfo6 libxcb-dri3-0 libxcb-present0 libxcb-randr0
libxcb-shm0 libxcb-sync1 libxcb-xfixes0 libxshmfence1 libz3-4
""".split())
MESA_DEV = set("""
libdrm-dev libexpat1-dev zlib1g-dev libglvnd-dev libglvnd-core-dev linux-libc-dev
""".split())
MESA_SOURCE = "mesa_26.1.6.orig.tar.xz"
MESA_SHA256 = "5296b88a0f1e012e2cb9ada150a2bbadf728ca81e5a4fb2ab43c83a4d2158606"
VENDOR = Path("usr/share/glvnd/egl_vendor.d/50_mesa.json")


def fetch(cache, mirrors, name, paths, digest):
    path = cache / name

    def valid(p):
        with p.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest

    if path.is_file() and valid(path):
        return path
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        partial = Path(tmp) / name
        for mirror in mirrors:
            for resource in paths:
                url = mirror.rstrip("/") + "/" + resource
                command = ["curl", "-q", "-fsSL", "--http1.1", "--proto", "=https",
                           "--proto-redir", "=https", "--connect-timeout", "10", "--max-time", "120",
                           "--retry", "2", "--output", str(partial), url]
                if not subprocess.run(command).returncode and valid(partial):
                    partial.replace(path)
                    return path
    raise RuntimeError(f"no verified copy of {name} available for {digest}")


def archives(cache, mirrors, packages):
    index = fetch(cache, mirrors, "Packages.xz",
                  [f"{INDEX}/by-hash/SHA256/{INDEX_SHA256}", f"{INDEX}/Packages.xz"],
                  INDEX_SHA256)
    records = {}
    with lzma.open(index, "rt", encoding="utf-8") as stream:
        for block in stream.read().split("\n\n"):
            if block.partition("\n")[0].removeprefix("Package: ") not in packages:
                continue
            record = dict(re.findall(r"^(Package|Filename|SHA256): (.*)$", block, re.M))
            records[record["Package"]] = record
    if packages - records.keys():
        raise RuntimeError(f"missing package(s): {sorted(packages - records.keys())}")

    def download(name):
        record = records[name]
        resource = record["Filename"]
        return fetch(cache, mirrors, Path(resource).name, [resource], record["SHA256"])

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(download, sorted(packages)))


def extract(deb, root):
    # Only data files are needed. Reject links outside the new filesystem.
    data = subprocess.check_output(["ar", "p", deb, "data.tar.xz"])
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
        for member in archive:
            if not member.name.removeprefix("./").startswith(("usr/lib/", "usr/include/",
                    "usr/share/ca-certificates/mozilla/", "usr/bin/", "usr/share/glvnd/egl_vendor.d/",
                    "usr/share/xkeyboard-config-2/")):
                continue
            if member.issym() and member.linkname.startswith("/"):
                member.linkname = os.path.relpath(member.linkname[1:], Path(member.name).parent)
            archive.extract(member, root, filter="data")


def defer_texture_cache(mesa):
    # Softpipe creates a cache for every shader/sampler combination. Only
    # allocate its 16 tiles when sampled. Keep the original hash and count:
    # a filter can hold references to multiple tile entries simultaneously.
    driver = mesa / "src/gallium/drivers/softpipe"
    header = driver / "sp_tex_tile_cache.h"
    source = driver / "sp_tex_tile_cache.c"

    def edit(path, old, new, count=1):
        text = path.read_text()
        if text.count(old) != count:
            raise RuntimeError(f"unexpected Mesa texture cache definition in {path.name}")
        path.write_text(text.replace(old, new))

    edit(header, "entries[NUM_TEX_TILE_ENTRIES];", "*entries;")
    edit(header, "struct softpipe_tex_cached_tile *last_tile;",
         "const struct softpipe_tex_cached_tile *last_tile;")
    edit(source, '#include "sp_tex_tile_cache.h"', '''#include "sp_tex_tile_cache.h"
static const struct softpipe_tex_cached_tile empty_tile = { .addr.bits.invalid = 1 };''')
    edit(source, "ARRAY_SIZE(tc->entries)", "(tc->entries ? NUM_TEX_TILE_ENTRIES : 0)", 5)
    edit(source, "&tc->entries[0]; /* any tile */", "&empty_tile;")
    edit(source, "FREE( tc );", "FREE(tc->entries);\n      FREE( tc );")
    # A failed allocation must never return a null pointer to the sampler.
    # An invalid transparent tile preserves the next lookup's retry path.
    edit(source, "   tile = tc->entries + tex_cache_pos( addr );", """
   if (!tc->entries) {
      tc->entries = CALLOC(NUM_TEX_TILE_ENTRIES, sizeof(*tc->entries));
      if (!tc->entries)
         return &empty_tile;
      sp_tex_tile_cache_validate_texture(tc);
   }
   tile = tc->entries + tex_cache_pos( addr );""")


def build_softpipe(work, root, cache, mirrors):
    strip = next(filter(None, map(shutil.which, (
        "arm-linux-gnueabihf-strip", "llvm-strip", "gstrip",
        "/opt/homebrew/opt/binutils/bin/strip", "/usr/local/opt/binutils/bin/strip"))), None)
    if not strip:
        raise RuntimeError("install LLVM or ARM binutils for strip")
    src = fetch(cache, mirrors, MESA_SOURCE, [f"pool/main/m/mesa/{MESA_SOURCE}"], MESA_SHA256)
    work, root = work.resolve(), root.resolve()
    include, lib = root / "usr/include", root / LIB
    subprocess.run(["tar", "-xf", src, "-C", work], check=True)
    mesa = work / "mesa-26.1.6"
    defer_texture_cache(mesa)
    # Zig treats a separate *.sym argument as a compilation unit. Pass it
    # attached to the GNU ld option instead, without changing the export list.
    for part in ("egl", "gallium/targets/dri"):
        build = mesa / "src" / part / "meson.build"
        build.write_text(build.read_text().replace("'-Wl,--version-script', join_paths",
                                                   "'-Wl,--version-script=' + join_paths"))
    cross = work / "armhf.ini"
    cross.write_text(f"""[binaries]
c = ['zig','cc','-target','arm-linux-gnueabihf.2.36','-mcpu=cortex_a9']
cpp = ['zig','c++','-target','arm-linux-gnueabihf.2.36','-mcpu=cortex_a9']
ar = ['zig','ar']
strip = '{strip}'
pkg-config = 'pkg-config'
[host_machine]
system = 'linux'
cpu_family = 'arm'
cpu = 'armv7'
endian = 'little'
[properties]
needs_exe_wrapper = true
sys_root = '{root}'
pkg_config_libdir = ['{lib}/pkgconfig']
[built-in options]
c_args = ['-idirafter','{include}/arm-linux-gnueabihf','-idirafter','{include}']
cpp_args = ['-idirafter','{include}/arm-linux-gnueabihf','-idirafter','{include}']
c_link_args = ['-L{lib}']
cpp_link_args = ['-L{lib}']
""")
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(work / "zig-cache"))
    options = """
        --prefix=/usr --libdir=lib/arm-linux-gnueabihf --strip
        -Dbuildtype=release -Doptimization=1 -Db_ndebug=true -Dgallium-drivers=softpipe
        -Dvulkan-drivers= -Dplatforms= -Dglx=disabled -Dgbm=disabled -Degl=enabled
        -Degl-native-platform=surfaceless -Dglvnd=enabled -Dgles1=disabled -Dgles2=enabled
        -Dopengl=false -Dllvm=disabled -Dlibunwind=disabled -Dlmsensors=disabled
        -Dgallium-va=disabled -Dzstd=disabled -Dxmlconfig=disabled
    """.split()
    subprocess.run(["meson", "setup", "obj", mesa, "--cross-file", cross, *options],
                   cwd=work, env=env, check=True)
    subprocess.run(["ninja", "-C", "obj", "-j", "6"], cwd=work, env=env, check=True)
    prefix = work / "mesa-install"
    subprocess.run(["meson", "install", "-C", "obj", "--no-rebuild", "--destdir", prefix],
                   cwd=work, env=env, check=True)
    return prefix


def install_softpipe(prefix, root):
    # Mesa's softpipe target links the rasterizer directly into libgallium.
    # Only these three files are needed, without any driver symlinks.
    for path in (VENDOR, LIB / "libEGL_mesa.so.0", LIB / "libgallium-26.1.6.so"):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(prefix / path, root / path)


def guest_tree(root, guest, softpipe):
    tools = ("greadelf", "readelf", "llvm-readelf",
             "/opt/homebrew/opt/binutils/bin/readelf", "/usr/local/opt/binutils/bin/readelf")
    readelf = next(filter(None, map(shutil.which, tools)), None)
    if not readelf:
        raise RuntimeError("install GNU binutils or llvm-readelf")
    todo = [LIB / name for name in (
        "libWPEWebKit-2.0.so.1", "libEGL.so.1", "libGLESv2.so.2",
        # GLVND loads Mesa on demand even on the headless platform.
        "libEGL_mesa.so.0",
        "ld-linux-armhf.so.3", "libnss_files.so.2", "libnss_dns.so.2",
        "gio/modules/libgiognutls.so",
        "gstreamer1.0/gstreamer-1.0/gst-plugin-scanner",
    )]
    # Even a login page can initialize a media pipeline. appsink and appsrc
    # live in the app plugin, not the linked libgstapp-1.0 client library.
    todo.extend(LIB / "gstreamer-1.0" / f"libgst{name}.so" for name in (
        "coreelements", "app", "audioconvert", "audioresample", "videoconvertscale",
        "playback", "typefindfunctions", "volume",
    ))
    if not softpipe:
        todo.append(LIB / "dri/swrast_dri.so")
    todo.extend([Path("usr/bin/bwrap"), Path("usr/bin/xdg-dbus-proxy")])
    todo.extend(p.relative_to(root) for p in (root / LIB / "wpe-webkit-2.0").rglob("*")
                if p.is_file())
    seen = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        dest = guest / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / path, dest)
        dest.chmod(0o755 if os.access(root / path, os.X_OK) else 0o644)
        dynamic = subprocess.check_output([readelf, "-d", dest], text=True,
                                          env=dict(os.environ, LC_ALL="C"))
        todo.extend(LIB / dep for dep in re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", dynamic))

    for name in ("lib", "bin"):
        (guest / name).symlink_to("usr/" + name)
    (guest / "usr/lib/ld-linux-armhf.so.3").symlink_to("arm-linux-gnueabihf/ld-linux-armhf.so.3")
    for folder in ("proc", "run", "dev/shm", "tmp", "var/tmp", "usr/share/fonts",
                   "sys/block", "sys/bus", "sys/class", "sys/dev", "sys/devices",
                   "usr/local/share", "usr/local/lib", "usr/share/X11",
                   "usr/share/glvnd/egl_vendor.d", "fonts", "etc/fonts", "etc/ssl/certs"):
        (guest / folder).mkdir(mode=0o755, parents=True, exist_ok=True)
    shutil.copyfile(root / VENDOR, guest / VENDOR)
    keymaps = "usr/share/xkeyboard-config-2"
    shutil.copytree(root / keymaps, guest / keymaps, symlinks=True)
    (guest / "usr/share/X11/xkb").symlink_to("../xkeyboard-config-2")
    for folder in ("tmp", "var/tmp", "dev/shm"):
        (guest / folder).chmod(0o1777)
    certs = sorted((root / "usr/share/ca-certificates/mozilla").glob("*.crt"))
    if not certs:
        raise RuntimeError("Debian CA bundle missing")
    (guest / "etc/ssl/certs/ca-certificates.crt").write_bytes(
        b"".join(cert.read_bytes().strip() + b"\n" for cert in certs))
    (guest / "etc/fonts/fonts.conf").write_text('''<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig><dir>/usr/share/fonts</dir><dir>/fonts</dir><cachedir>/tmp/fontconfig</cachedir></fontconfig>''')
    (guest / "etc/passwd").write_text("root:x:0:0:root:/:/bin/false\nnobody:x:65534:65534:nobody:/tmp:/bin/false\n")
    (guest / "etc/group").write_text("root:x:0:\nnogroup:x:65534:\n")
    (guest / "etc/nsswitch.conf").write_text("passwd: files\ngroup: files\nhosts: files dns\n")
    (guest / "etc/hosts").write_text("127.0.0.1 localhost\n::1 localhost\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=LAB / "runtime-pinned")
    parser.add_argument("--cache", type=Path, default=LAB / "debs")
    parser.add_argument("--mirror", default="https://deb.debian.org/debian")
    mesa = parser.add_mutually_exclusive_group()
    mesa.add_argument("--softpipe", action="store_true",
                      help="cross-compile Mesa without LLVM and allocate texture caches on demand")
    mesa.add_argument("--softpipe-prefix", type=Path,
                      help="reuse a local Mesa 26.1.6 softpipe DESTDIR instead of Debian Mesa")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a fresh output directory")
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # The browser runs as nobody. A restrictive build-shell umask would make
    # the system directories or CA bundle unreadable after extraction.
    os.umask(0o022)
    mirrors = [args.mirror, SNAPSHOT]
    softpipe = args.softpipe or args.softpipe_prefix is not None
    packages = PACKAGES - MESA_BINARY if softpipe else PACKAGES
    files = archives(args.cache, mirrors, packages | MESA_DEV if args.softpipe else packages)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        base = Path(tmp) / "build"
        root = base / "runtime"
        guest = base / "runtime-guest"
        root.mkdir(parents=True)
        for archive in files:
            extract(archive, root)
        if softpipe:
            prefix = args.softpipe_prefix or build_softpipe(Path(tmp), root, args.cache, mirrors)
            install_softpipe(prefix, root)
        guest_tree(root, guest, softpipe)
        with (base / "runtime-guest.tar.gz").open("wb") as raw:
            with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0, compresslevel=1) as gz:
                with tarfile.open(fileobj=gz, mode="w|", format=tarfile.GNU_FORMAT) as tar:
                    for path in sorted(guest.rglob("*")):
                        info = tar.gettarinfo(str(path), arcname=str(path.relative_to(guest)))
                        info.uid = info.gid = info.mtime = 0
                        info.uname = info.gname = ""
                        if info.isfile():
                            with path.open("rb") as stream:
                                tar.addfile(info, stream)
                        else:
                            tar.addfile(info)
        base.rename(args.output)
    print(args.output)


if __name__ == "__main__":
    main()
