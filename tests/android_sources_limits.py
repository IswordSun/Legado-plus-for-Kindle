"""Real Android manager and sync code, synthetic rules, isolated lab package only."""
import json
from android_companion_replay import reverse
from android_groups_large import LargeShelfDav, MIB, LIMIT, rules, install, LEGACY
from android_sources_faults import restart, scopes, replace
from android_sources_replay import SHELF, initialize, phone, source, sources
from android_webdav_guest import server, GROUPS


def limits(dav):
    dav.RequestHandlerClass = LargeShelfDav
    dav.collections.update(("/dav/kindle-legado/", "/dav/kindle-legado/legado/"))
    org = dict(groups={}, members={}, pins={})
    scopes(dav)
    # A GET followed by a cold restart must actually leave the large collection
    # readable on disk. Only return metadata for these requests to avoid testing
    # the lab JSON bridge's capacity instead of the production code.
    for size in (5*MIB, LIMIT):
        raw = install(dav, org, size, sources_first=size==LIMIT)
        before = dav.files[LEGACY]
        with dav.lock:
            dav.files.pop(SHELF, None)
            dav.etags.pop(SHELF, None)
        start = len(dav.calls)
        phone(dav, "sync")
        assert [p for m,p,_ in dav.calls[start:] if m=="PUT"] == [SHELF]
        assert GROUPS not in dav.files and before == dav.files[LEGACY]
        start = len(dav.calls)
        restart()
        phone(dav, "sync")
        assert all(method == "GET" for method, _, _ in dav.calls[start:])
        assert raw in dav.files[SHELF]
        print("PASS cold read and idempotence at", size, "bytes")
    before = json.loads(raw)
    url = next(iter(before))
    start = len(dav.calls)
    source(dav, "enable", urls=[url], enabled=False, brief=True)
    now = json.loads(dav.files[SHELF])
    before[url]["enabled"] = False
    assert now == before and GROUPS not in dav.files
    assert [p for m, p, _ in dav.calls[start:] if m == "PUT"] == [SHELF]
    print("PASS single toggle in a full document kept all script strings and large numbers")
    saved = dav.files[SHELF]
    with dav.lock:
        replace(dav, SHELF, rules(LIMIT+1))
    start = len(dav.calls)
    assert "上限" in phone(dav, "sync", expect=False)["status"]
    restart()
    assert all(m == "GET" for m, _, _ in dav.calls[start:])
    with dav.lock:
        replace(dav, SHELF, saved)
    phone(dav, "sync")
    assert saved == dav.files[SHELF] and all(m == "GET" for m, _, _ in dav.calls[start:])
    print("PASS oversized file did not displace the on-device copy")


def invalid(dav):
    scopes(dav)
    rule = dict(bookSourceUrl="https://example.test/test", bookSourceName="篝火")
    start = len(dav.calls)
    for malformed in (dict(rule, ruleSearchUrl=42), dict(rule, ruleSearchName=[]),
                      dict(rule, ruleToc={"chapterUrl": True}), dict(rule, customOrder=1.3)):
        source(dav, "import", rules=[malformed], expect=False)
    original = json.dumps(rule)
    for bad in (r"\q", r"\ud83d", r"\udc00", r"\ud800\u0041"):
        source(dav, "import", raw=original[:-1]+',"jsLib":"'+bad+'"}', expect=False)
    assert not sources(dav) and len(dav.calls) == start
    script = "/* 月亮 🌙 */"
    source(dav, "import", raw=json.dumps(dict(rule, jsLib=script)))
    assert sources(dav)[rule["bookSourceUrl"]]["jsLib"] == script
    print("PASS rejected invalid legacy types, escapes and surrogate pairs; accepted valid emoji")


if __name__ == "__main__":
    for case in (invalid, limits):
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            case(dav)
