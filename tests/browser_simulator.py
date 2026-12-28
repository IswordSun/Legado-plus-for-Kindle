#!/usr/bin/env python3
"""Prepare an isolated WPE browser root for one disposable local QEMU guest.

By default this is only an offline check. Pass --stage to provision a fresh
guest launched with restricted user networking and a temporary qcow2 overlay.
No browser or login session is started. Discard the guest after testing.
"""
import argparse
import io
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import ssl
import subprocess
import sys
import tarfile
import tempfile


BIN = Path(__file__).resolve().parents[1] / ".build/browser-lab/bin"
RUNTIME = '/var/run/kindle-legado-browser'
CERTS = "etc/ssl/certs/ca-certificates.crt"
# The UI may return just before the last child leaves the control group.
BROWSER_IDLE = '''cd /sys/fs/cgroup/memory/kl-browser
for delay in 1 2 3 4 5 6 7 8 9 10; do
    test -n "$(cat cgroup.procs)" || break
    sleep 1
done
test -z "$(cat cgroup.procs)"
'''
ASSET_HOSTS = tuple(name + ".example.invalid" for name in
                    ("assets", "cdn", "guard", "privacy", "polyfill", "app"))
FIXTURE_HOSTS = ("127.0.0.1 localhost login.example.invalid " + " ".join(ASSET_HOSTS) + "\n").encode()
LIB = "usr/lib/arm-linux-gnueabihf"
LINKS = {
    "bin": "usr/bin", "lib": "usr/lib",
    "usr/lib/ld-linux-armhf.so.3": "arm-linux-gnueabihf/ld-linux-armhf.so.3",
    "usr/share/X11/xkb": "../xkeyboard-config-2",
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_qemu(command, port):
    args = shlex.split(command)
    check(args and Path(args[0]).name in ("qemu-system-arm", "qemu-system-aarch64"),
          "SSH listener must be QEMU")

    def values(flag):
        return [value for key, value in zip(args, args[1:]) if key == flag]

    nets = values("-netdev")
    check(nets and all(n.startswith("user,") and "restrict=on" in n.split(",") for n in nets)
          and any(re.search(rf",hostfwd=tcp:127\.0\.0\.1:{port}-[0-9.]*:22(,|$)", n)
                  for n in nets), "expected restricted loopback SSH forwarding")
    name, = values("-name")
    drive, = values("-drive")
    check(re.fullmatch(r"kl-[a-zA-Z0-9_-]+", name) and drive.startswith("file=")
          and "format=qcow2" in drive.split(","), "expected a named KL test overlay")
    disk = Path(drive.split(",")[0][5:]).resolve(strict=True)
    home = disk.parent.parent
    check(disk.is_file() and disk.name == "disk.qcow2" and disk.parent.name == name
          and home.parent == Path("/tmp").resolve() and home.name.startswith(name + "-")
          and home.stat().st_uid == os.getuid() and not home.stat().st_mode & 0o077,
          "expected a private temporary guest directory")


def local_guest(port):
    pid, = subprocess.check_output(
        ["lsof", "-nP", "-t", "-a", "-u", str(os.getuid()),
         f"-iTCP@127.0.0.1:{port}", "-sTCP:LISTEN"], text=True, timeout=10).split()
    check_qemu(subprocess.check_output(["ps", "-ww", "-p", pid, "-o", "command="],
                                       text=True, timeout=10), port)
    return pid


def run_guest_command(remote, command, data, timeout, *, require_helper):
    """Don't count a launcher failure as an expected rejection of a bad page."""
    result = subprocess.run(remote + ['set -e\n' + command], input=data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.stderr:
        sys.stderr.buffer.write(result.stderr)
        sys.stderr.buffer.flush()
    result.check_returncode()
    failure = re.search(rb'login-resource stage=(helper-(?:timeout|deadline|signal|unavailable)'
                        rb'|untrusted-(?:dir|file))\b', result.stderr)
    if require_helper and failure:
        raise RuntimeError('unexpected login component failure: ' + failure[1].decode('ascii'))
    return result.stdout


def stage_form_helper(run, helper, *, allow_existing=False):
    """Stage a read-only helper on a verified, disposable classic guest."""
    # PW2 framework.conf recursively sets g=u, then g+s on directories in
    # /var/run. SSH can be ready before that sweep. Remove owner-write from
    # creation onward so the sweep cannot grant write access to javausers.
    existing = 'test -d "$dir"' if allow_existing else 'exit 1'
    run(f'''dir={RUNTIME}
test "$(id -u)" = 0
test ! -L "$dir"
if test -e "$dir"; then
    {existing}
else
    umask 222
    mkdir -m 555 "$dir"
    trap 'rm -f "$dir/form-js"; rmdir "$dir"' EXIT
    cat > "$dir/form-js"
    chmod 555 "$dir/form-js"
fi
test ! -e "$dir/launch"
test ! -L "$dir/launch"
test ! -L "$dir/form-js"
test -f "$dir/form-js"
case "$(stat -c %u:%a "$dir")" in 0:555|0:2555) ;; *) exit 1 ;; esac
test "$(stat -c %u:%a "$dir/form-js")" = 0:555
test "$(stat -c %s "$dir/form-js")" = {len(helper)}
trap - EXIT
''', helper)


def browser_tree(args, output):
    """Rebuild the tar with only root-owned directories, files and internal links."""
    extras = {"launch": args.launch, "root/web-login": args.web_login,
              "root/usr/share/fonts/ui.ttf": args.font}
    for name, path in extras.items():
        with path.open("rb") as source:
            header = source.read(20)
        if name.endswith(".ttf"):
            check(header[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"ttcf"), "expected a font")
        else:
            check(header[:6] == b"\x7fELF\x01\x01" and header[18:] == b"\x28\x00",
                  f"expected an ARM helper for {name}")

    # Replace only this new browser's trust store, never the guest's system CA.
    fixture = {}
    if args.fixture_ca:
        pem = args.fixture_ca.read_bytes().strip()
        check(re.fullmatch(rb"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n]+"
                           rb"-----END CERTIFICATE-----", pem), "expected one public CA certificate")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=pem.decode("ascii"))
        check(ctx.cert_store_stats()["x509_ca"] == 1, "expected a CA certificate")
        fixture = {CERTS: pem + b"\n", "etc/hosts": FIXTURE_HOSTS}

    dirs, files = {"."}, set()
    with tarfile.open(args.runtime, "r|gz") as src, tarfile.open(
            fileobj=output, mode="w|", format=tarfile.GNU_FORMAT) as dest:
        for entry in src:
            path = PurePosixPath(entry.name)
            check(not path.is_absolute() and ".." not in path.parts and str(path) == entry.name
                  and str(path.parent) in dirs and entry.name not in dirs and entry.name not in files
                  and "root/" + entry.name not in extras, "unexpected runtime path")
            info = tarfile.TarInfo("root/" + entry.name)
            payload = None
            if entry.isdir():
                dirs.add(entry.name)
                info.type, info.mode = tarfile.DIRTYPE, 0o755
            elif entry.isfile():
                files.add(entry.name)
                info.mode = 0o755 if entry.mode & 0o111 else 0o644
                info.size, payload = entry.size, src.extractfile(entry)
                if entry.name in fixture:
                    info.size, payload = len(fixture[entry.name]), io.BytesIO(fixture[entry.name])
            else:
                keymap = (entry.name.startswith("usr/share/xkeyboard-config-2/")
                          and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", entry.linkname))
                check(entry.issym() and (LINKS.get(entry.name) == entry.linkname or keymap),
                      "unexpected runtime link or special file")
                files.add(entry.name)
                info.type, info.linkname = tarfile.SYMTYPE, entry.linkname
            dest.addfile(info, payload)
        check({CERTS, "etc/hosts", LIB + "/wpe-webkit-2.0/WPEWebProcess",
               LIB + "/libEGL_mesa.so.0", *LINKS} <= files
              and any(f.startswith(LIB + "/libgallium") for f in files)
              and {"tmp", "dev/shm", "var/tmp", "proc", "usr/share/fonts"} <= dirs,
              "incomplete runtime, rebuild with scripts/browser-runtime.py")
        for name, path in extras.items():
            info = tarfile.TarInfo(name)
            info.size = path.stat().st_size
            info.mode = 0o644 if name.endswith(".ttf") else 0o755
            with path.open("rb") as source:
                dest.addfile(info, source)


GUARD = """
set -eu
run=/var/run/kindle-legado-browser
dest=/mnt/base-us/.kl-test-web
test "$(id -u)" = 0
case "$(uname -m)" in armv7*|armv8*|aarch64) ;; *) exit 1 ;; esac
awk '$2 == "/mnt/base-us" && $3 == "ext4" && $4 ~ /^rw,/ {ok=1} END {exit !ok}' /proc/mounts
test -e /sys/fs/cgroup/memory/memory.limit_in_bytes
test ! -e /sys/fs/cgroup/memory/kl-browser
test ! -L /mnt/base-us
for d in "$dest" "$run"; do test ! -e "$d"; test ! -L "$d"; done
"""

STAGE = """
umask 022
mkdir "$dest"
cd "$dest"
mkdir root
tar xf -
test -x launch
test -x root/web-login
mkdir "$run"
mkdir "$run/root"
mount -o bind "$dest/root" "$run/root"
cd "$run/root"
mkdir -p sys/module sys/firmware sys/kernel sys/fs/cgroup etc/xdg usr/share/locale \
         var/cache/fontconfig run/user/65534
chmod 700 run/user/65534
chown 65534:65534 run/user/65534
chmod 1777 tmp dev/shm var/tmp
touch etc/resolv.conf
for d in full tty null random urandom zero; do
    touch "dev/$d"
    mount -o bind "/dev/$d" "dev/$d"
done
mount -t proc -o nosuid,nodev,noexec proc proc
mkdir /sys/fs/cgroup/memory/kl-browser
cp "$dest/launch" "$run/launch"
"""


def stage(args, image):
    pid = local_guest(args.port)
    required = image.tell() // 1024 + 65536
    guard = GUARD + f'''test "$(df -k /mnt/base-us | awk 'END {{print $(NF-2)}}')" -gt {required}\n'''
    with tempfile.TemporaryDirectory() as tmp:
        ssh = ["ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes",
               "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "ConnectTimeout=16",
               "-o", "UserKnownHostsFile=" + tmp + "/hosts", "-o", "GlobalKnownHostsFile=/dev/null",
               "-i", str(args.key.resolve(strict=True)), "-p", str(args.port)]
        subprocess.run([*ssh, "-o", "StrictHostKeyChecking=accept-new", "root@127.0.0.1", guard],
                       stdin=subprocess.DEVNULL, check=True, timeout=35)
        check(local_guest(args.port) == pid, "simulator changed")
        image.seek(0)
        subprocess.run([*ssh, "-o", "StrictHostKeyChecking=yes", "root@127.0.0.1", guard + STAGE],
                       stdin=image, check=True, timeout=600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True, help="local guest SSH port")
    parser.add_argument("--key", type=Path, required=True, help="simulator SSH identity")
    parser.add_argument("--runtime", type=Path, required=True, help="runtime-guest.tar.gz")
    parser.add_argument("--launch", type=Path, default=BIN / "launch")
    parser.add_argument("--web-login", type=Path, default=BIN / "web-login")
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--fixture-ca", type=Path, help="trust only this local login.example.invalid CA")
    parser.add_argument("--stage", action="store_true", help="explicitly provision the temporary simulator")
    args = parser.parse_args()
    try:
        check(1024 <= args.port <= 65535 and args.key.is_file(), "provide a guest port and identity")
        with (tempfile.TemporaryFile() if args.stage else open(os.devnull, "wb")) as image:
            browser_tree(args, image)
            if args.stage:
                stage(args, image)
        print("Simulator ready" if args.stage else "Offline check passed, no connection made")
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
