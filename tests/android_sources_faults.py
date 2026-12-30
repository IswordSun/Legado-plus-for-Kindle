"""Exercise opt-in source sync, account boundaries and interrupted dual-file writes.

Requires the emulator-only build on LegadoLab. All accounts, rules, folders
and DAV responses are synthetic and never leave the host.
"""
from hashlib import sha256
import json

from android_sources_replay import (
    EDITS, SHELF, check_rules, initialize, ledger, manifest, phone, source, sources,
)
from android_companion_replay import ENTRY, PACKAGE, adb, reverse
from android_groups_replay import android, organize
from android_webdav_guest import GROUPS, V1, Dav, server
from source_replay import make_sources


def scopes(dav, enabled=True, groups=False, expect=True):
    return phone(dav, "connect", auto=False, library=False, annotations=False,
                 stats=not (enabled or groups), groups=groups, sources=enabled, expect=expect)


def restart():
    adb("shell", "am", "force-stop", PACKAGE)
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")


def replace(dav, path, data):
    # Caller owns the DAV lock, including dispatch() from the server thread.
    dav.files[path] = data
    dav.etags[path] = "revision-" + sha256(data).hexdigest()


class Faults(Dav):
    def dispatch(self, path, body):
        dav = self.server
        if self.command == "PUT" and path == SHELF:
            if dav.busy:
                return self.reply(503)
            if dav.race is not None:
                if callable(dav.race):
                    dav.race(dav)
                else:
                    replace(dav, path, dav.race)
                dav.race = None
        super().dispatch(path, body)

    def reply(self, status, body=b"", **headers):
        if (self.command == "PUT" and self.path == self.server.drop and
                status in (201, 204)):
            # The remote write succeeded, but this response never reached the client.
            self.server.drop = None
            self.server.calls.append(("PUT", self.path, status))
            self.close_connection = True
            return
        super().reply(status, body, **headers)


class BetweenReads(Faults):
    def dispatch(self, path, body):
        if self.command == "GET" and path == SHELF and self.server.race is not None:
            self.server.race(self.server)
            self.server.race = None
        super().dispatch(path, body)


def first_connection(a, b):
    class Reject(Dav):
        def dispatch(self, path, body):
            self.reply(403)

    html, api = make_sources("https://example.test")
    a.RequestHandlerClass = Reject
    source(a, "import", raw=json.dumps(html), sync=False)
    scopes(a, expect=False)
    check_rules(sources(a), {html["bookSourceUrl"]: html})
    assert not a.files
    restart()
    scopes(b, False)
    assert not any(p in (EDITS, SHELF) for _, p, _ in b.calls)
    check_rules(sources(b), {html["bookSourceUrl"]: html})
    scopes(b)
    check_rules(manifest(b)["sources"], {html["bookSourceUrl"]: html})
    a.RequestHandlerClass = Dav
    scopes(a)
    assert not sources(a)
    source(a, "import", rules=[api])
    check_rules(manifest(a)["sources"], {api["bookSourceUrl"]: api})
    scopes(b)
    check_rules(sources(b), {html["bookSourceUrl"]: html})
    print("PASS initial 403, restart, opt-in migration and account isolation")


def offline_delete(dav):
    # Local housekeeping before there is any DAV account must not turn into
    # a removal from an unrelated library when that account is first opened.
    html, api = make_sources("https://example.test")
    url = html["bookSourceUrl"]
    source(dav, "import", rules=[html, api], sync=False)
    source(dav, "delete", urls=[url], sync=False)
    restart()
    check_rules(sources(dav), {api["bookSourceUrl"]: api})
    remote = dict(html, bookSourceName="原有云端书源")
    document = dict(organization=dict(groups={}, members={}, pins={}), sources={url: remote})
    with dav.lock:
        dav.collections.update(("/dav/kindle-legado/", "/dav/kindle-legado/legado/"))
        replace(dav, SHELF, json.dumps(document["sources"]).encode())
    scopes(dav)
    expected = {url: remote, api["bookSourceUrl"]: api}
    check_rules(sources(dav), expected)
    check_rules(manifest(dav)["sources"], expected)
    assert sha256(url.encode()).hexdigest() not in json.loads(dav.files.get(EDITS, b"{}"))
    print("PASS pre-account local delete cannot remove a remote rule at first connection")


def ledger_races(dav, before_read=False):
    # A peer publishes both files between GETs or during a conditional PUT.
    # Verify the same sync, before a later sync can mask a bug.
    html, api = make_sources("https://example.test")
    url, other = html["bookSourceUrl"], api["bookSourceUrl"]
    key = sha256(url.encode()).hexdigest()
    dav.busy = False
    dav.race = dav.drop = None
    dav.RequestHandlerClass = BetweenReads if before_read else Faults
    scopes(dav)
    source(dav, "import", rules=[html])
    restored = dict(manifest(dav)["sources"][url], bookSourceName="另一台设备已恢复")

    for revision, removed in ((1, True), (2, False)):
        change = dict(revision=revision, value=removed)

        def peer_update(http):
            document = manifest(http)
            if removed:
                del document["sources"][url]
            else:
                document["sources"][url] = restored
            replace(http, EDITS, json.dumps({key: change}).encode())
            replace(http, SHELF, json.dumps(document["sources"]).encode())

        dav.race = peer_update
        start = len(dav.calls)
        if removed:
            source(dav, "import", rules=[api])
            expected = {other: api}
        else:
            source(dav, "enable", urls=[other], enabled=False)
            expected = {url: restored, other: dict(api, enabled=False)}
        writes = [s for m, p, s in dav.calls[start:] if m == "PUT" and p == SHELF]
        assert dav.race is None and writes == ([204] if before_read else [412, 204]), writes
        assert ledger(dav, url) == change
        check_rules(manifest(dav)["sources"], expected)
        check_rules(sources(dav), expected)
        restart()
        check_rules(sources(dav), expected)
        print("PASS", "between reads" if before_read else "412", "retained concurrent",
              "deletion" if removed else "restore", "in the same sync")
    start = len(dav.calls)
    phone(dav, "sync")
    assert not any(m == "PUT" for m, _, _ in dav.calls[start:])


def switches(dav):
    html, api = make_sources("https://example.test")
    urls = [r["bookSourceUrl"] for r in (html, api)]
    scopes(dav)
    source(dav, "import", rules=[html, api])
    source(dav, "assign", urls=urls, group="本机测试")
    assert all(rule["bookSourceGroup"] == "本机测试" for rule in manifest(dav)["sources"].values())
    assert all(m == "MKCOL" or p in (SHELF, EDITS) or (m == "GET" and
               p in (V1+"shelf_data_v1.json", V1+"source_edits_v1.json"))
               for m, p, _ in dav.calls), dav.calls

    # Groups and rules share a file. With source sync disabled the remote map
    # stays untouched, and source edits (including tombstones) remain local.
    start = len(dav.calls)
    scopes(dav, False, True)
    before = manifest(dav)["sources"]
    group = organize(dav, "create", name="设备分组")["movedTo"]
    source(dav, "rename", url=urls[0], name="本地修改", group="连载")
    source(dav, "delete", urls=urls[1:])
    assert manifest(dav)["sources"] == before
    assert not any(p == EDITS for _, p, _ in dav.calls[start:])
    restart()
    assert sources(dav)[urls[0]]["bookSourceName"] == "本地修改"
    assert urls[1] not in sources(dav)
    scopes(dav)
    remote = manifest(dav)
    assert list(remote["sources"]) == urls[:1]
    assert remote["sources"][urls[0]]["bookSourceName"] == "本地修改"
    assert ledger(dav, urls[1])["value"] is True
    # A source-only sync must not upload an offline rename in organization.
    organize(dav, "rename", group=group, name="暂不上传", local=True)
    source(dav, "enable", urls=urls[:1], enabled=False)
    assert manifest(dav)["organization"] == remote["organization"]
    assert not manifest(dav)["sources"][urls[0]]["enabled"]
    scopes(dav, True, True)
    android(dav, {group: ("暂不上传", set(), False)})
    assert manifest(dav)["organization"]["groups"][group]["value"] == "暂不上传"
    print("PASS batch grouping, independent switches, pending rule deletion and folder rename")


def validation(dav):
    html, api = make_sources("https://example.test")
    url = html["bookSourceUrl"]
    script = r'function title() { return "海港 } \" { "; }'
    vendor = [True, None, {"future": 18446744073709551614}]
    rule = dict(html, jsLib=script, vendor=vendor, kindleSourceFile="not-a-binding")
    scopes(dav)
    source(dav, "import", raw=json.dumps(rule, ensure_ascii=False, indent=2))
    source(dav, "rename", url=url, name="港湾试读", group="幻想")
    source(dav, "enable", urls=[url], enabled=False)
    restart()
    source(dav, "assign", urls=[url], group="小说")
    stored = manifest(dav)["sources"][url]
    assert stored["jsLib"] == script and stored["vendor"] == vendor
    assert json.dumps(script, ensure_ascii=False).encode() in dav.files[SHELF]
    assert stored["kindleSourceFile"] != "not-a-binding"
    assert stored["bookSourceGroup"] == "小说" and not stored["enabled"]

    raw, calls = dict(dav.files), len(dav.calls)
    before = sources(dav)
    for invalid in (
        [html, html],
        [api, dict(html, bookSourceName=" ")],
        [api, dict(html, ruleToc={"chapterName": False})],
        [api, dict(html, ruleSearch="[]")],
    ):
        source(dav, "import", rules=invalid, expect=False)
    source(dav, "edit", url=url, raw=json.dumps(api), expect=False)
    assert len(dav.calls) == calls and dav.files == raw and sources(dav) == before
    print("PASS scripts and unknown numbers retained, invalid batches and identity-changing edit rejected atomically")


def interruptions(dav):
    html, api = make_sources("https://example.test")
    url = html["bookSourceUrl"]
    dav.busy = False
    dav.race = dav.drop = None
    dav.RequestHandlerClass = Faults
    scopes(dav)
    source(dav, "import", rules=[html])

    # Another client adds one rule and a group between our GET and PUT.
    # Retry must merge fresh state without enabling local group sync.
    remote = manifest(dav)
    remote["sources"][api["bookSourceUrl"]] = api
    remote["organization"]["groups"]["a"*32] = {"revision": 1, "value": "云端分组"}
    def other_device(http):
        replace(http, GROUPS, json.dumps(remote["organization"]).encode())
        replace(http, SHELF, json.dumps(remote["sources"]).encode())
    dav.race = other_device
    start = len(dav.calls)
    source(dav, "rename", url=url, name="手机改名", group="文学")
    assert ("PUT", SHELF, 412) in dav.calls[start:]
    html = dict(html, bookSourceName="手机改名", bookSourceGroup="文学")
    both = {url: html, api["bookSourceUrl"]: api}
    check_rules(sources(dav), both)
    check_rules(manifest(dav)["sources"], both)
    assert manifest(dav)["organization"] == remote["organization"]
    android(dav, {})
    print("PASS concurrent source addition and group update preserved after 412")

    # Lose the successful PUT reply. A subsequent GET should prove the change
    # landed without publishing it twice.
    dav.drop = SHELF
    start = len(dav.calls)
    source(dav, "enable", urls=[url], enabled=False)
    assert dav.drop is None
    assert [m for m, p, _ in dav.calls[start:] if p == SHELF] == ["GET", "PUT", "GET"]
    assert not manifest(dav)["sources"][url]["enabled"]
    print("PASS lost shelf acknowledgement recovered with one write")

    # The explicit deletion and the rule list are different DAV resources.
    # Simulate a crash after each first file, on both deletion and restore.
    for removed in (True, False):
        dav.busy = True
        start = len(dav.calls)
        if removed:
            source(dav, "delete", urls=[url], expect=False)
        else:
            source(dav, "import", rules=[html], expect=False)
        assert ("PUT", SHELF, 503) in dav.calls[start:]
        entry = ledger(dav, url)
        assert entry["value"] is removed
        assert (url in manifest(dav)["sources"]) == removed
        restart()
        assert (url not in sources(dav)) == removed
        dav.busy = False
        start = len(dav.calls)
        phone(dav, "sync")
        phone(dav, "sync")
        assert ledger(dav, url) == entry
        assert (url not in manifest(dav)["sources"]) == removed
        assert [p for m, p, _ in dav.calls[start:] if m == "PUT"] == [SHELF]
    print("PASS restart after ledger write, incomplete delete and restore repaired exactly once")

    # Neither a malformed edit row nor a malformed rule may wipe the healthy
    # local cache or cause the user's pending change to overwrite the server.
    source(dav, "rename", url=url, name="待同步修改", sync=False)
    valid = dict(dav.files)
    key = sha256(url.encode()).hexdigest()
    bad = [
        (EDITS, {"bad": {"revision": 1, "value": True}}),
        (EDITS, {key: {"revision": 0, "value": True}}),
        (EDITS, {key: {"revision": 1, "value": "false"}}),
        (EDITS, {key: {"revision": 1, "value": False, "extra": 1}}),
    ]
    for change in ({"bookSourceUrl": "https://other.test"}, {"bookSourceName": "  "}):
        document = json.loads(valid[SHELF])
        document[url].update(change)
        bad.append((SHELF, document))
    for path, corrupt in bad:
        with dav.lock:
            replace(dav, path, json.dumps(corrupt).encode())
        damaged = dict(dav.files)
        start = len(dav.calls)
        phone(dav, "sync", expect=False)
        assert dav.files == damaged and not any(m == "PUT" for m, _, _ in dav.calls[start:])
        assert sources(dav)[url]["bookSourceName"] == "待同步修改"
        with dav.lock:
            replace(dav, path, valid[path])
    phone(dav, "sync")
    assert manifest(dav)["sources"][url]["bookSourceName"] == "待同步修改"
    assert manifest(dav)["organization"] == remote["organization"]
    print("PASS", len(bad), "invalid documents retained, pending rule uploaded after recovery")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as a, server(nutstore=True) as b, reverse(a.server_port), reverse(b.server_port):
        first_connection(a, b)
    for test in (switches, validation, interruptions, offline_delete, ledger_races,
                 lambda dav: ledger_races(dav, before_read=True)):
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            test(dav)
