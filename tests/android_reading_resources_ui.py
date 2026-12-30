"""Synthetic, local WebDAV. Drive real resource controls on the lab AVD and three firmware guests."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import time
from xml.etree import ElementTree

from android_groups_replay import PACKAGE, initialize, reverse, server
from android_groups_ui import adb, control, tap, launch, nodes
from android_reading_resources import ANDROID, Reader, bodies, connect
from android_webdav_guest import BASE, DICTS, FONTS, FONT_DIR, DICT_DIR, asset, device
from android_wifi_transfer import receive


def seed(http):
    def store(key, payload):
        http.files[key] = payload
        http.etags[key] = "revision-" + sha256(payload).hexdigest()

    def resource(entries, name, ext, payload):
        key = sha256(payload).hexdigest()
        store(asset(key, "." + ext), payload)
        entries[key] = dict(format=ext, name=name, bytes=len(payload))

    http.collections.update({BASE, FONT_DIR, DICT_DIR})
    fonts, dictionaries = {}, {}
    resource(fonts, "远山字体", "ttf", (ANDROID / "app/src/main/assets/fonts/LegadoRareHan.ttf").read_bytes())
    for i in range(8):
        term = f"岛屿{i}".encode()
        row = term + "\t大海中的小岛".encode()
        digest = 14695981039346656037
        for b in term:
            digest = (digest ^ b) * 1099511628211 % (1 << 64)
        data = b"KLD1" + struct.pack("<II", len(row) + 12, 1) + row + struct.pack("<QII", digest, 12, len(row))
        title = "海上航行常用中英文词汇与航标手册（测试词典）" if i == 1 else "岛屿 0"+str(i+1)
        resource(dictionaries, title, "kld", data)
    for path, entries in ((FONTS, fonts), (DICTS, dictionaries)):
        store(path, json.dumps(dict(version=1, items=entries), ensure_ascii=False).encode())


def android(http, out):
    def options(enabled):
        states = {n.get("text"): n.get("checked") for n, _ in nodes()}
        for caption in ("自备字体", "离线词典"):
            assert states[caption] == str(enabled).lower(), states
        assert all(x in states for x in ("云端字体", "云端词典")), states

    def catalogs(start):
        return [p for m, p, _ in http.calls[start:] if m == "GET" and p in (FONTS, DICTS)]

    def snap(name):
        time.sleep(.75)
        (out / f"android-{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))

    def scroll():
        # Keep the full synchronization group and both links visible on LegadoLab.
        adb("shell", "input", "swipe", "360", "1260", "360", "525", "540")
        time.sleep(.4)

    initialize()
    connect(http, stats=True)
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("我的")
    tap("WebDAV")
    control("账号")
    scroll()
    options(False)
    snap("defaults")
    start = len(http.calls)
    tap("云端词典")
    control("云端同步")
    tap("自备字体")
    tap("离线词典")
    tap("云端字体")
    control("云端同步")
    assert not catalogs(start)
    tap("保存并同步")
    control("立即同步")
    scroll()
    options(True)
    snap("switches")
    start = len(http.calls)
    tap("云端字体")
    control("远山字体")
    assert catalogs(start) == [FONTS]
    assert not bodies(http, 0)
    snap("fonts")
    tap("下载 远山字体")
    control("已下载，可在阅读排版中选择字体")
    assert DICTS not in catalogs(start)
    tap("返回")
    control("云端同步")
    start = len(http.calls)
    tap("云端词典")
    control("岛屿 01")
    assert catalogs(start) == [DICTS]
    assert [path[-4:] for _, path, _ in bodies(http, 0)] == [".ttf"]
    snap("dictionaries")
    tap("下载 岛屿 01")
    control("已下载，可在「词典与生词本」中管理")
    snap("downloaded")
    tap("刷新")
    # Installed actions are intentionally disabled. The regular tap helper
    # only sees enabled controls, so also assert the accessibility state.
    control("岛屿 01")
    xml = adb("shell", "-tt", "uiautomator dump /dev/tty")
    tree = ElementTree.fromstring(xml[xml.index(b"<hierarchy"):xml.rindex(b"</hierarchy>")+12])
    assert any(n.get("package") == PACKAGE and n.get("content-desc") == "已下载 岛屿 01"
               and n.get("enabled") == "false" for n in tree.iter("node"))
    assert [path[-4:] for _, path, _ in bodies(http, 0)] == [".ttf", ".kld"]
    tap("返回")
    control("云端同步")
    assert FONTS not in catalogs(start)
    print("PASS Android opt-in, separate entry points and catalog requests, two downloads, refresh, return")
    start = len(http.calls)
    http.offline = True
    tap("阅读统计")
    tap("自备字体")
    tap("离线词典")
    tap("保存设置")
    control("设置已保存，当前未选择同步内容")
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("我的")
    tap("WebDAV")
    control("设置已保存，当前未选择同步内容")
    scroll()
    options(False)
    tap("云端字体")
    control("云端同步")
    tap("云端词典")
    control("云端同步")
    assert not http.calls[start:], http.calls[start:]
    print("PASS last category revoked offline, both switches remain off after restart, no DAV traffic")


def android_automatic(http):
    """Return from Wi-Fi transfer while dictionary sync is the only selection."""
    initialize()
    http.offline = False
    mark = len(http.calls)
    existing = set(json.loads(http.files[DICTS])["items"])
    connect(http, auto=True, dictionaries=True)
    with receive() as send:
        send("connect")
        font = (ANDROID / "app/src/main/assets/fonts/LegadoRareHan.ttf").read_bytes()
        send("fonts", ("海风字体.ttf", font))
        send("dictionary", ("潮汐.tsv", "潮汐\t海水的周期性涨落\n".encode()))
    until = time.monotonic() + 15
    while time.monotonic() < until:
        current = set(json.loads(http.files[DICTS])["items"])
        if current != existing:
            break
        time.sleep(.2)
    else:
        raise AssertionError("No automatic dictionary upload on shelf return")
    addition, = current - existing
    assert existing < current
    assert not any(path == FONTS for _, path, _ in http.calls[mark:])
    assert bodies(http, mark) == [("PUT", asset(addition, ".kld"), 201)]
    assert sha256(http.files[asset(addition, ".kld")]).hexdigest() == addition
    print("PASS automatic Wi-Fi dictionary upload on shelf return, cloud-only files stay online, fonts untouched")


def kindle(args, http, out):
    font = args.font or Path(".build/device/fonts/AlibabaPuHuiTi-3-55-Regular.ttf")
    if not args.font and not font.is_file():
        font = Path(".build/device/fonts/LXGWWenKai-Regular.ttf")
    if not font.is_file():
        raise FileNotFoundError("Use --font with a local Chinese menu font")
    profiles = (("pw2", "758 1024 212"), ("kpw3", "1072 1448 300"), ("kv", "1072 1448 300"))
    extra = ((("small", "600 800 167"),), (("landscape", "1448 1072 300"),), (("scribe", "1986 2648 300"),))
    if args.extended:
        extra = (extra[0]+(("compact-horizontal", "800 600 167"),),
                 extra[1]+(("pw5", "1236 1648 300"), ("pw6", "1272 1696 300")),
                 extra[2]+(("oasis", "1264 1680 300"), ("scribe-horizontal", "2648 1986 300")))
    for i, port in enumerate(args.ports):
        if args.models and profiles[i][0] not in args.models:
            continue
        target = "kindlepw2" if not i else "kindlehf"
        worker = Path(".build/device/kindle-legado/bin")/target/"kindle-worker"
        with device(port, args.key, worker, http) as guest:
            run, root = guest.run, guest.root
            for name, path in (("ui", Path(".build/native")/target/"login-ui"),
                               ("font", font)):
                run(f"cd {root}; cat > {name}; chmod 500 {name}", path.read_bytes())
            for label, screen in (profiles[i], *extra[i]):
                reader = Reader(guest)
                start = len(http.calls)
                response = run(f"cd {root}; KL_TEST_RESOURCES=1 {root}/ui {root}/font {root}/worker "
                               f"{reader.state} {screen} {reader.root}/inbox unused")
                assert b"PASS WebDAV resource" in response
                assert [path[-4:] for _, path, _ in bodies(http, start)] == [".ttf", ".kld"]
                catalogs = [p for method, p, _ in http.calls[start:] if method == "GET" and p in (FONTS, DICTS)]
                assert catalogs == [FONTS] * 3 + [DICTS] * 3, catalogs
                for name in ("cloud", "defaults", "options", "before", "after", "dictionaries", "page2",
                             "home", "import", "wifi"):
                    (out / f"{label}-{name}.pgm").write_bytes(run(f"cat {root}/resources-{name}.pgm"))
                print("PASS", label, screen, "menu, toggles, paged list, file selection and refresh")
                # Keep the previous installation intact. Each next screen size has a fresh volume.
                run(f"cd {root}; mkdir {label}; mv kindle-legado fonts {label}/")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=3)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--font", type=Path, help="Local Chinese menu font for Kindle UI tests")
    parser.add_argument("--models", choices=("pw2", "kpw3", "kv"), nargs="+")
    parser.add_argument("--extended", action="store_true", help="Also check additional viewport sizes")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.ports) != bool(args.key):
        parser.error("Use --ports and --key together for Kindle, or neither for Android")
    if (args.extended or args.models or args.font) and not args.ports:
        parser.error("Kindle UI options require --ports and --key")
    args.out.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as http:
        seed(http)
        if args.ports:
            kindle(args, http, args.out)
        else:
            with reverse(http.server_port):
                android(http, args.out)
                android_automatic(http)
