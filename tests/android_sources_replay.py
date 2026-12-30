"""Round trip real source rules on LegadoLab, PW2, KPW3 and KV using loopback only.

All source, book and DAV data are synthetic. The Kindle source test requests
the fixture over the same isolated reverse tunnel as DAV, without using DAV
credentials. No real source, user account, or device is required.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

from android_webdav_guest import GROUPS, RULES as SHELF, BASE
from android_groups_replay import android, initialize, phone
from android_companion_replay import reverse
from android_webdav_guest import Dav, NOTE, device, server
from source_replay import BOOK, CHAPTERS, KEYWORD, ReplayHandler, make_sources
from webdav_edits_replay import ref
from webdav_groups_replay import edit
from webdav_replay import ONLINE, binding_id

EDITS = BASE + "Sources/changes.json"


class Fixture(Dav):
    routes = ReplayHandler.routes

    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith(("/html/", "/json/")):
            return super().do_GET()
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            return self.send_error(403)
        self.server.visits.append(path)
        ReplayHandler.do_GET(self)


def source(dav, action, **values):
    return phone(dav, "source", action=action, **values)


def sources(dav):
    result = phone(dav, "sources")
    assert not result["sourceError"], result["sourceError"]
    rows = result["sources"]
    by_url = {row["bookSourceUrl"]: row for row in rows}
    assert len(by_url) == len(rows), "duplicate rule"
    return by_url


def edited(dav, rule, **values):
    return source(dav, "edit", url=rule["bookSourceUrl"],
                  raw=json.dumps(rule, ensure_ascii=False), **values)


def manifest(dav):
    empty = dict(groups={}, members={}, pins={})
    organization = json.loads(dav.files[GROUPS]) if GROUPS in dav.files else empty
    return dict(organization=organization, sources=json.loads(dav.files[SHELF]))


def ledger(dav, url):
    key = sha256(url.encode()).hexdigest()
    return json.loads(dav.files[EDITS])[key]


def check_rules(rows, expected):
    assert set(rows) == set(expected), (set(rows), set(expected))
    for url, ref_rule in expected.items():
        row = rows[url]
        for field in ("bookSourceUrl", "bookSourceName", "bookSourceGroup", "searchUrl"):
            assert row.get(field) == ref_rule.get(field), (url, field, row.get(field))
        assert row.get("enabled", True) is ref_rule.get("enabled", True), (url, "enabled")
        for stage in ("ruleSearch", "ruleBookInfo", "ruleToc", "ruleContent"):
            for field, value in ref_rule[stage].items():
                assert row[stage].get(field) == value, (url, stage, field)


def kindle_rules(guest, files):
    rows = guest.require("sources")
    result = {}
    for item in rows:
        file = item["source"]
        row = guest.require("source_edit", source=file)["value"]
        url = row["bookSourceUrl"]
        assert files.setdefault(url, file) == file, ("source binding changed", url, file)
        assert item["name"] == row["bookSourceName"]
        result[url] = dict(row, enabled=item["enabled"])
    assert len(result) == len(rows)
    return result


def exercise(guest, dav, file, kind):
    start = len(dav.visits)
    result = guest.require("test_source", source=file, key=KEYWORD)
    assert result["passed"] == 4 and result["failure"] is None, result
    assert (result["book"], result["chapter"], result["chapters"]) == (BOOK, CHAPTERS[0][0], len(CHAPTERS))
    expected = [f"/{kind}/{path}" for path in ("search", "book", "toc", "chapter-1")]
    assert dav.visits[start:] == expected, dav.visits[start:]


def roundtrip(guests, dav):
    pw2, pw3, kv = guests
    origin = f"http://127.0.0.1:{dav.server_port}"
    html, api = make_sources(origin)
    html_url, api_url = html["bookSourceUrl"], api["bookSourceUrl"]
    phone(dav, "connect", auto=False, sources=True, groups=True)
    file, = pw2.require("import", sources=[html])["files"]
    files = {html_url: file}
    online = dict(ONLINE, source=file, bookUrl=origin + "/html/book", tocUrl=origin + "/html/toc")
    pw2.require("add_book", book=online)
    net, = pw2.require("shelf")
    assert net["bindingId"] == binding_id(online)
    group = edit(pw2, "create", name="连载", books=[ref(net)])["movedTo"]
    edit(pw2, "set_group_pinned", group=group, pinned=True)
    pw2.seed()
    for guest in (pw3, kv):
        guest.receive()
    phone(dav, "sync")
    check_rules(sources(dav), {html_url: html})
    organization = manifest(dav)["organization"]
    assert manifest(dav)["sources"][html_url]["kindleSourceFile"] == file
    handle = "cloud://" + binding_id(online)

    def verify(expected):
        for guest in guests:
            guest.sync()
            check_rules(kindle_rules(guest, files), expected)
            view = guest.require("shelf_view")
            folder, = view["groups"]
            assert folder["id"] == group and folder["pinned"]
            book, = [row for row in view["books"] if row["groupMask"]]
            assert book["bindingId"] == binding_id(online) and book["source"] == file
        phone(dav, "sync")
        check_rules(sources(dav), expected)
        check_rules(manifest(dav)["sources"], expected)
        assert manifest(dav)["organization"] == organization, "unexpected change in shelf groups"
        android(dav, {group: ("连载", {handle}, True)})

    dav.stale_once(SHELF)
    start = len(dav.calls)
    source(dav, "import", rules=[api])
    assert ("PUT", SHELF, 412) in dav.calls[start:]
    verify({html_url: html, api_url: api})
    for guest in guests:
        exercise(guest, dav, files[api_url], "json")
    print("PASS PW2 -> Android, Android -> three Kindles, 412 retry and four-stage source execution")

    # Change the rule and the enable flag independently on different devices.
    # Android has not fetched KV's toggle yet, so its previous flag is stale.
    kv.require("set_source", source=file, enabled=False)
    kv.sync()
    changed = dict(sources(dav)[html_url], bookSourceName="港湾书苑", bookSourceGroup="都市,连载",
                   searchUrl=html_url + "/search?page={{page}}&q={{key}}")
    edited(dav, changed)
    html = dict(changed, enabled=False)
    verify({html_url: html, api_url: api})
    assert manifest(dav)["sources"][html_url]["kindleSourceFile"] == file
    # Replacing a rule by importing it again must not re-enable a disabled source.
    html = dict(html, bookSourceName="夜读书苑")
    source(dav, "import", rules=[dict(html, enabled=True)])
    assert not sources(dav)[html_url]["enabled"]
    source(dav, "enable", urls=[html_url, api_url], enabled=False)
    verify({html_url: html, api_url: dict(api, enabled=False)})
    html = dict(html, enabled=True)
    source(dav, "enable", urls=[html_url, api_url], enabled=True)
    verify({html_url: html, api_url: api})
    exercise(pw3, dav, file, "html")
    print("PASS independent rule/enable merge, rename, disabled reimport, batch toggle and live HTML rule")

    # Both clients edited the same rule. Preserve the already committed version
    # while still publishing the phone's independent change to the other rule.
    edited(dav, dict(sources(dav)[api_url], bookSourceName="手机离线改名"), sync=False)
    source(dav, "enable", urls=[html_url], enabled=False, sync=False)
    api = dict(api, bookSourceName="云端已提交", bookSourceGroup="书单")
    assert pw3.require("import", sources=api)["updated"] == 1
    assert sources(dav)[api_url]["bookSourceName"] == "手机离线改名"
    committed=pw3.sync()
    assert manifest(dav)["sources"][api_url]["bookSourceName"]==api["bookSourceName"], committed["shelfData"]
    html = dict(html, enabled=False)
    assert "书源有冲突" in phone(dav, "sync")["status"]
    verify({html_url: html, api_url: api})
    print("PASS same-rule conflict keeps the committed Kindle version and independent phone change")

    # An offline Kindle cannot resurrect a source by sending its stale local
    # rule once the phone has explicitly removed it.
    assert kv.require("import", sources=dict(api, bookSourceName="过期副本"))["updated"] == 1
    dav.stale_once(EDITS)
    start = len(dav.calls)
    source(dav, "delete", urls=[html_url, api_url])
    assert ("PUT", EDITS, 412) in dav.calls[start:]
    removed = {u: ledger(dav, u) for u in (html_url, api_url)}
    assert all(row["value"] is True and row["revision"] > 0 for row in removed.values())
    assert not manifest(dav)["sources"]
    verify({})
    print("PASS Android batch delete, edit-ledger retry, stale KV cannot resurrect rules or remove books")

    api = dict(api, bookSourceName="重新导入")
    assert kv.require("import", sources=api)["files"] == [files[api_url]]
    kv.sync()
    verify({api_url: api})
    assert ledger(dav, api_url) == {"revision": removed[api_url]["revision"] + 1, "value": False}
    assert ledger(dav, html_url) == removed[html_url]
    html = dict(html, bookSourceName="Restored", enabled=True)
    html.pop("kindleSourceFile", None)
    source(dav, "import", rules=[html])
    verify({html_url: html, api_url: api})
    assert ledger(dav, html_url) == {"revision": removed[html_url]["revision"] + 1, "value": False}
    assert manifest(dav)["sources"][html_url]["kindleSourceFile"] == file
    exercise(kv, dav, file, "html")
    print("PASS intentional reimport from both sides reuses the original source-to-book binding")

    dav.offline = True
    try:
        edited(dav, dict(sources(dav)[html_url], bookSourceName="离线改动"), expect=False)
        assert sources(dav)[html_url]["bookSourceName"] == "离线改动"
    finally:
        dav.offline = False
    assert pw3.require("delete_sources", sources=[file])["removed"] == 1
    pw3.sync()
    phone(dav, "sync")
    verify({api_url: api})
    assert ledger(dav, html_url) == {"revision": removed[html_url]["revision"] + 2, "value": True}
    for guest in guests:
        guest.assert_position(0)
        assert len(guest.marks()) == 2 and any(row["note"] == NOTE for row in guest.marks())
    start = len(dav.calls)
    verify({api_url: api})
    assert not any(m == "PUT" and p in (SHELF, EDITS) for m, p, _ in dav.calls[start:])
    print("PASS KPW3 deletion beats stale phone edit, reading records retained, no redundant writes")


def run(args):
    assert len(set(args.ports)) == 3
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        dav.visits = []
        dav.RequestHandlerClass = Fixture
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        roundtrip(guests, dav)
        print("PASS", len(dav.calls), "loopback DAV operations,", len(dav.visits), "source requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=3, required=True, metavar=("PW2", "KPW3", "KV"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    run(parser.parse_args())
