"""Multi-step rule on the Android lab and the Kindle reader's real form loop."""

import argparse
import json
import shlex
from pathlib import Path
from urllib.parse import urlsplit

from android_groups_ui import adb, control, tap
from android_online_replay import Sites
from android_source_login_engine import field
from android_sources_replay import device, initialize, reverse, server, source
from android_sources_ui import enter
from android_webdav_guest import Dav
from android_webdav_replay import PACKAGE
from source_login_flow import flow_spec
from source_replay import BOOK

SCREENS = (("PW2", "758 1024 212"), ("KPW3", "1072 1448 300"), ("KV", "1072 1448 300"))


class StepsSite(Dav):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/dav/"):
            return super().do_GET()
        if path != "/json/search":
            return self.reply(404)
        signed = self.headers.get("X-Reader") == "demo"
        self.server.searches.append(signed)
        page = Sites.routes[path] if signed else {"prompt": True}
        self.reply(200, json.dumps(page).encode(), **{"Content-Type": "application/json"})


def android(dav, rule):
    initialize()
    with reverse(dav.server_port):
        source(dav, "import", rules=[rule])
        tap("发现")
        tap("在线搜书")
        enter("书名或作者", "beacon")
        tap("搜索")
        tap("登录后重试")
        field("账号", "demo")
        tap("下一步")
        field("验证码", "0000")
        tap("登录")
        control("书源未通过验证，请检查后重试")
        assert dav.searches == [False], dav.searches
        field("验证码", "3569")
        tap("登录")
        control(BOOK)
        assert dav.searches == [False, True], dav.searches
        adb("shell", "am", "force-stop", PACKAGE)
        print("PASS Android 200 challenge, V2 form, retry on step two and single search resume")


def kindle(dav, rule, args, label, screen, port):
    with device(port, args.key, args.worker, dav) as guest:
        run, root = guest.run, guest.root
        for dest, path in (("ui", args.ui), ("font.ttf", args.font)):
            run(f"cd {root}; cat >{dest}; chmod 700 {dest}", path.read_bytes())
        (name,) = guest.require("import", sources=[rule])["files"]
        cmd = (
            f"cd {root}; export KL_SOURCE_AUTH={root}/private KL_SOURCE_SESSION={root}/session "
            f"KL_SOURCE_MEMORY={root}/mem KL_SOURCE_CACHE={root}/cache; "
        )
        output = run(
            cmd + f"KL_TEST_LOGIN_STEPS=1 KL_TEST_CAPTURE= {root}/ui {root}/font.ttf "
            f"{root}/worker {root}/state {screen} {shlex.quote(name)} unused",
            timeout=120,
        )
        assert (
            b"interactive multi-step login, retry, worker continuity, back and timeout passed" in output
        )
        before = len(dav.searches)
        query = dict(op="search", source=name, key="beacon", page=1)
        data = json.loads(run(cmd + f"{root}/worker {root}/state", json.dumps(query).encode()))
        assert data["ok"] and data["result"][0]["name"] == BOOK, (label, data.get("errorCode"))
        assert dav.searches[before:] == [True]
        print("PASS", label, "UI two-step login, bad code retry, cancel, timeout and independent search")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--ui", type=Path)
    parser.add_argument("--font", type=Path)
    parser.add_argument("--ports", type=int, nargs=3, metavar=("PW2", "KPW3", "KV"))
    parser.add_argument("--android", action="store_true")
    args = parser.parse_args()
    assert args.android or args.ports
    with server(nutstore=True) as dav:
        dav.RequestHandlerClass = StepsSite
        dav.searches = []
        rule = flow_spec(f"http://127.0.0.1:{dav.server_port}")
        rule["loginCheckJs"] = "if(JSON.parse(result.body()).prompt) source.login(); result"
        if args.android:
            android(dav, rule)
        if args.ports:
            assert len(set(args.ports)) == 3 and args.ui and args.font
            for (label, screen), port in zip(SCREENS, args.ports, strict=True):
                kindle(dav, rule, args, label, screen, port)
