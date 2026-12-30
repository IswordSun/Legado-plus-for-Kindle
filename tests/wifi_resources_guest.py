"""Run wifi_resources_replay against a disposable, verified loopback ARM emulator."""
import argparse
import json
import os
from pathlib import Path
import re
from shlex import quote
import socket
import subprocess
from urllib.parse import urlsplit

from browser_multidomain import guest
from wifi_resources_replay import ROOT, STATE, exercise, verify


def kindle(port, key, target, font, display_font, out):
    worker = ROOT / ".build/device/kindle-legado/bin" / target / "kindle-worker"
    with guest(port, key, []) as (remote, run):
        root = run("umask 077; mktemp -d /dev/shm/kl-wifi-test-XXXXXX").decode().strip()
        assert re.fullmatch("/dev/shm/kl-wifi-test-[A-Za-z0-9]+", root)
        try:
            run(f"cd {root}; mkdir -p {STATE}; cat > worker; chmod 500 worker", worker.read_bytes())
            ui = ROOT / ".build/native" / target / "login-ui"
            run(f"cd {root}; cat > ui; chmod 500 ui", ui.read_bytes())
            run(f"cd {root}; cat > font", display_font.read_bytes())
            screen = "758 1024 212" if target == "kindlepw2" else "1072 1448 300"
            command = (f"cd {root}; ulimit -c 0; export KL_TEST_WIFI_IMPORT=1 KL_LOCAL_BOOKS={root}/kindle-legado/data/books; "
                       f"exec ./ui {root}/font {root}/worker {root}/{STATE} {screen} {root}/kindle-legado/inbox unused")
            with subprocess.Popen(remote + [command], stdout=subprocess.PIPE) as proc:
                try:
                    line = next((v for v in proc.stdout if v.startswith(b'{"address":')), None)
                    assert line, "Transfer did not start"
                    ready = json.loads(line)
                    address = urlsplit(ready["address"])
                    assert address.hostname == "127.0.0.1"
                    with socket.socket() as sock:
                        sock.bind(("127.0.0.1", 0))
                        local = sock.getsockname()[1]
                    option = f"127.0.0.1:{local}:127.0.0.1:{address.port}"
                    subprocess.run([*remote[:-1], "-O", "forward", "-L", option, remote[-1]],
                                   check=True, timeout=20)
                    exercise(local, ready["code"], font, interactive=True)
                    result = proc.communicate(timeout=60)[0]
                    assert proc.returncode == 0 and b"PASS Wi-Fi import" in result, (proc.returncode, result)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
            verify(lambda name: run(f"cd {root}; cat {quote(str(name))}"), font)
            run(f"cd {root}; test ! -d kindle-legado/data/books/.wifi-upload")
            if out:
                out.mkdir(parents=True, exist_ok=True)
                for name in ("review", "result", "wallpaper"):
                    (out / f"wifi-{port}-{name}.pgm").write_bytes(run(f"cd {root}; cat wifi-{name}.pgm"))
            print("PASS", port, target, "Wi-Fi upload, five types, mixed results, intact alpha and StarDict")
        finally:
            run(f"rm -rf {root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("kindlepw2", "kindlehf"), required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--display-font", type=Path, default=ROOT / ".build/device/fonts/AlibabaPuHuiTi-3-55-Regular.ttf")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not __debug__ or os.getenv("KL_PLUS_LAB") != "1":
        raise RuntimeError("Use KL_PLUS_LAB=1 on a disposable local simulator with assertions enabled")
    kindle(args.port, args.key, args.target, args.font.read_bytes(), args.display_font, args.out)
