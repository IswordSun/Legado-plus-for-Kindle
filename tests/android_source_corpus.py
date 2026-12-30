"""Replay selected real TOC fields against generated pages. No external requests.

The optional corpus directory holds local Legado JSON exports. Only reviewed
field triples and login check scripts are loaded. Network configuration and
test responses come from the local fixture. Login checks see normal content
and a rate-limit notice. No third-party verification pages are contacted.
No source data is copied into the readers' distribution.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.parse import urljoin

from android_companion_replay import PACKAGE, adb, verify_emulator
from android_source_capacity import field
from android_sources_replay import Fixture, device, initialize, reverse, server, source
from source_replay import make_sources, request

TRIPLES = {
    "番茄小说1": "e305592ca34caa490e82d40c56b0cc17803757cb4aba6b3145b3454ad882b60e",
    "番茄小说2": "dc3a45698fa42e4f9e921c18326a9a751f8540059873612ef9e7c18bd1acb589",
    "晋江书斋": "e29d5c212db4e66599387ef697405fe9cf1fa2e35eebb16d85f6e5e76413f4f0",
    "晋江文学": "b7bbe7191cc50a7d600f330436926264a0fa99f4ec2f1bb65462870d2b07be52",
    "笔仙阁阅": "6599936504d3e8cc771414b9fd95b8b87bdd1e4254b8af369a07d044b287f713",
    "磨铁中文": "16702a4e6df2d4fba2722da9edd5f517c586f09bd6dd148b3a0a5c2938a3b4a1",
    "火星小说": "bd0dbe3fcc178f87e665c247c66a2b578b42a91ae9f51a0cd4cd77d134ef6863",
    "铁血读书": "141c07d9078255663234c8e9e5b3300aba801a805b29f2566750426bbebd7cb6",
}


CHECKS = {
    "格格党网": "c3815a8a7da0f50f3e106df9d1c983add5b05d621082bba90b5975bf5e010e4d",
    "笔趣阁": "a5fc554686ad13d6fe9c43fe2f8002aa44f1f9faa71f520f7f6b8845707d907d",
    "冷冷文学": "c02f6361f1e4c0344908957af36bbd10019d46b737fb753341f5df3bd6bf922a",
    "哔哩小说": "4beff6372fb94079ed4951260cb1c614a4b5bef9e5f30da2a078350b959ebf5b",
    "101看书": "204b10b8efe55c9c187a2d810f0b81bdc68d8d006c588b280cf40d0359d7b58e",
}


def catalogues(directory, import_only=False):
    rules, checks = {}, {}
    seen = {}
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for row in data if isinstance(data, list) else [data]:
            if not isinstance(row, dict) or not row.get("bookSourceUrl"):
                continue
            seen.setdefault(row["bookSourceUrl"], row)
            if import_only:
                continue
            check = row.get("loginCheckJs")
            if isinstance(check, str):
                digest = hashlib.sha256(check.encode()).hexdigest()
                for name, expected in CHECKS.items():
                    if digest == expected:
                        checks[name] = check
            toc = row.get("ruleToc")
            if not isinstance(toc, dict):
                continue
            subset = {k: toc.get(k) for k in ("chapterList", "chapterName", "chapterUrl")}
            encoded = json.dumps(subset, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(encoded.encode()).hexdigest()
            for name, expected in TRIPLES.items():
                if digest == expected:
                    rules[name] = subset
    print("Inventory", len(seen), {k: sum(bool(v.get(k)) for v in seen.values())
                                  for k in ("loginUrl", "loginCheckJs", "jsLib", "loginWebAuth")})
    if import_only:
        return seen.values()
    assert rules.keys() == TRIPLES.keys(), TRIPLES.keys() - rules.keys()
    assert checks.keys() == CHECKS.keys(), CHECKS.keys() - checks.keys()
    return rules, checks


def samples(rules, checks, size):
    titles = ["灯塔", "海上归来"]
    links = ['<a href="/read/1">灯塔</a>', '<a href="/read/2">海上归来</a>']
    paths = ["/read/1", "/read/2"]
    common = list(zip(titles, paths))
    for name, toc in rules.items():
        expected = common
        if name.startswith("晋江"):
            body = {"chapterlist": [{"chapterid": i, "novelid": 83, "chaptername": t}
                                    for i, t in enumerate(titles, 1)]}
            expected = [(t if name == "晋江书斋" else f"{i}|{t}",
                         f"http://app-cdn.jjwxc.net/androidapi/chapterContent?novelId=83&chapterId={i}")
                        for i, t in enumerate(titles, 1)]
        elif name == "磨铁中文":
            body = {"data": {"data": [{"volume": True, "name": "卷一"},
                                      {"volume": False, "id": 1, "free": True, "name": titles[0]},
                                      {"volume": False, "id": 2, "free": False, "name": titles[1]}]}}
            expected = [("灯塔", "/pc/chapter/1"), ("✿·海上归来", "/pc/chapter/2")]
        elif name == "火星小说":
            body = f'<ul class="catalogue"><li class="isvip2">{links[0]}</li><li class="row IsVip">{links[1]}</li></ul>'
            expected = [common[0], ("🔒海上归来", paths[1])]
        elif name == "铁血读书":
            body = f'<ul class="list01"><li><p>{links[0]}</p><p><i class="vip_icon"></i>{links[1]}</p></li></ul>'
            expected = [common[0], ("🔒海上归来", paths[1])]
        elif name == "笔仙阁阅":
            body = '<div class="catalog"><ul>' + ''.join(f'<li>{a}</li>' for a in links) + '</ul></div>'
            body = body.replace("灯塔", "第一节 灯塔")
            expected = [("第一章 灯塔", paths[0]), common[1]]
        elif name == "番茄小说1":
            body = '<ul class="chapter">' + ''.join(f'<li>{a}</li>' for a in links) + '</ul>'
        else:
            assert name == "番茄小说2"
            body = '<dl id="list">' + ''.join(f'<dd>{a}</dd>' for a in links) + '</dl>'
        yield name, {"ruleToc": toc}, body, expected
    for name, script in checks.items():
        body = {"items": [{"title": t, "url": p} for t, p in common]}
        yield "登录检查-" + name, {"loginCheckJs": script}, body, common
        if name == "格格党网":
            # A page containing valid items but an explicit refusal must not
            # silently become a successful TOC or a request for credentials.
            yield "限频-" + name, {"loginCheckJs": script}, dict(body, msg="搜索间隔"), None
    if size:
        items = [{"name": f"第{i}章 🌙", "url": f"/read/{i}"} for i in range(size)]
        # The helper changes a global. A compiled program must still be run
        # in a fresh context per field, even for long catalogues.
        helper = """let run = 0;
            function title(item) { if (++run !== 1) throw Error('shared global'); return item.name.trim(); }"""
        spec = {"jsLib": helper, "ruleToc": {"chapterList": "$.items[*]",
                "chapterName": "@js:title(result)", "chapterUrl": "@js:result.url"}}
        yield "JS", spec, {"items": items}, [(r["name"], r["url"]) for r in items]


def android_parser():
    assert PACKAGE == "org.legado.plus.lab"
    verify_emulator()
    apk = adb("shell", "pm", "path", PACKAGE).decode().splitlines()[0].removeprefix("package:")
    assert re.fullmatch(r"/data/app/[a-zA-Z0-9~_.+=/-]+/base\.apk", apk)
    abi = adb("shell", "getprop", "ro.product.cpu.abi").decode().strip()
    arch = {"arm64-v8a": "arm64", "armeabi-v7a": "arm"}[abi]
    executable = str(PurePosixPath(apk).parent / "lib" / arch / "libplusreader.so")

    def parse(spec, address, body, refused):
        if "loginCheckJs" in spec:
            fields = ["checkedPage", spec, address, body, {"code": 200}]
            reply = json.loads(adb("shell", "-T", "run-as", PACKAGE, executable, "online",
                                   data=b"".join(map(field, fields))))
            if refused:
                assert reply.get("problem") and not reply.get("required"), list(reply)
                return None
            assert not reply.get("required") and reply.get("body"), reply.get("problem")
            assert json.loads(reply["body"]) == body
            body = reply["body"]
        payload = b"".join(map(field, ["toc", spec, address, body]))
        reply = json.loads(adb("shell", "-T", "run-as", PACKAGE, executable, "online", data=payload))
        assert "problem" not in reply, reply.get("problem")
        return reply["items"]
    return parse


def replay(label, dav, cases, repeat, send=None):
    origin = f"http://127.0.0.1:{dav.server_port}"
    mobile = android_parser() if send is None else None
    failed = []
    dav.visits.clear()
    for index, (name, fields, body, expected) in enumerate(cases):
        path = f"/json/toc-{index}"
        address = origin + path
        rule = make_sources(origin)[1]
        rule.update(fields, bookSourceName=f"测试{index}", bookSourceUrl=f"{origin}/source{index}")
        if send:
            dav.RequestHandlerClass.routes[path] = body
            imported = send("import", sources=[rule])
            assert imported["ok"], imported.get("errorCode")
            file, = imported["result"]["files"]
        timings = []
        try:
            for _ in range(repeat if name == "JS" else 1):
                start = perf_counter()
                if send:
                    reply = send("toc", source=file, url=address, refresh=True)
                    if expected is None:
                        assert not reply["ok"] and reply.get("errorCode") == "SOURCE_LOGIN_CHECK_FAILED", reply.get("errorCode")
                        assert dav.visits.count(path) == 1, dav.visits.count(path)
                        rows = None
                    else:
                        assert reply["ok"], reply.get("errorCode")
                        rows = reply["result"]
                else:
                    rows = mobile(rule, address, body, expected is None)
                timings.append(round(1000 * (perf_counter() - start)))
                if expected is None:
                    assert rows is None
                    continue
                actual = [(row["name"], urljoin(address, row["url"]).replace("jjwxc.net:80/", "jjwxc.net/"))
                          for row in rows]
                wanted = [(t, urljoin(address, link)) for t, link in expected]
                assert actual == wanted, (len(actual), actual[:2], wanted[:2])
            print("PASS", label, name, len(expected) if expected is not None else "refused",
                  timings, "median_ms", median(timings))
        except (AssertionError, KeyError) as error:
            print("FAIL", label, name, str(error)[:320])
            failed.append(name)
    return failed


def import_login_fields(args):
    """Static import only. Keep original field types, discard identity and disable every rule."""
    assert args.corpus
    fields = ("loginUrl", "loginUi", "loginCheckJs", "jsLib", "loginWebAuth")
    rows = []
    for row in catalogues(args.corpus, import_only=True):
        if not any(row.get(k) for k in fields):
            continue
        i = len(rows)
        item = {k: row[k] for k in (*fields, "enabledCookieJar") if k in row}
        item.update(bookSourceUrl=f"https://source-{i}.example.invalid", bookSourceName=f"回放 {i}",
                    enabled=False, enabledExplore=False)
        rows.append(item)
    data = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    assert rows and len(data) <= 16 * 1024 * 1024

    def check(label, saved):
        print(label, "login fields", len(rows), "added", saved["added"], "skipped", saved["skipped"])
        assert saved["added"] == len(rows) == len(set(saved["files"])) and saved["skipped"] == 0

    if args.host:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "sources.json").write_bytes(data)
            reply = request([args.host.resolve(), tmp + "/state"], "import_sources_file", inbox=tmp)
            assert reply["ok"], reply.get("errorCode")
            check("Host", reply["result"])
    if args.ports:
        assert args.worker and args.key and len(set(args.ports)) == 3
        with server() as dav:
            for port, label in zip(args.ports, ("PW2", "KPW3", "KV"), strict=True):
                with device(port, args.key, args.worker, dav) as guest:
                    path = guest.root + "/inbox"
                    guest.run(f"cat >{path}/sources.json", data)
                    check(label, guest.require("import_sources_file", inbox=path))
    if args.android:
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            result = source(dav, "import", rules=rows, brief=True)
            assert result["sourceCount"] == len(rows), result["sourceCount"]
            print("Android login fields", len(rows), "added", result["sourceCount"])


def main(args):
    assert __debug__
    if args.import_only:
        return import_login_fields(args)
    rules, checks = catalogues(args.corpus) if args.corpus else ({}, {})
    cases = list(samples(rules, checks, args.size))
    assert cases and 0 <= args.size <= 5000 and 0 < args.repeat <= 10
    failures = []
    with server() as dav:
        dav.RequestHandlerClass = type("LocalCatalogue", (Fixture,), {"routes": {}})
        dav.visits = []
        if args.android:
            failures.extend(replay("Android", dav, cases, args.repeat))
        if args.host:
            with TemporaryDirectory() as tmp:
                def send(op, **fields):
                    return request([args.host.resolve(), tmp], op, **fields)
                failures.extend(replay("Host", dav, cases, args.repeat, send))
        if args.ports:
            assert args.worker and args.key and len(set(args.ports)) == 3
            for port, label in zip(args.ports, ("PW2", "KPW3", "KV"), strict=True):
                with device(port, args.key, args.worker, dav) as guest:
                    failures.extend(replay(label, dav, cases, args.repeat, guest.reply))
    assert not failures, failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--import-only", action="store_true",
                        help="import disabled copies of login fields, no script evaluation; resets lab app data")
    parser.add_argument("--size", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--ports", type=int, nargs=3)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--android", action="store_true")
    options = parser.parse_args()
    assert options.host or options.ports or options.android
    main(options)
