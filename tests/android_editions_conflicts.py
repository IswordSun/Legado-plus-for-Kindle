"""Exercise EditionSync on LegadoLab with disposable, loopback-only book and DAV sites."""
import json

from android_sources_faults import replace, restart
from android_switch_replay import (
    AUTHOR, EDITIONS, FIRST_NOTE, GROUP, KEYWORD, LIBRARY, SECOND_NOTE, SwitchSite,
    configure, edit, initialize, phone, phone_state, reverse, seed, server, switch,
)


class PeerWrite(SwitchSite):
    def dispatch(self, path, body):
        # The peer published B -> A between the phone's GET and conditional
        # PUT. The real DAV handler must reject the first PUT with HTTP 412.
        dav = self.server
        if path == EDITIONS and self.command == "PUT" and dav.peer is not None:
            dav.attempt = json.loads(body)
            replace(dav, path, dav.peer)
            dav.peer = None
        super().dispatch(path, body)


def install(dav, doc):
    raw = json.dumps(doc, separators=(",", ":")).encode()
    with dav.lock:
        replace(dav, EDITIONS, raw)
    return raw


def family(revision, selected, *members):
    return dict(revision=revision, selected=selected.key, members=sorted(book.key for book in members))


def add_independent_book(dav, d):
    # The two other rules get a second work with the same title but a
    # different author, so a spurious cross-work link must fail validation.
    for name, old in (("third", AUTHOR), ("wrong", "另一位作者")):
        for page in ("search", "book"):
            path = f"/{name}/{page}"
            dav.routes[path] = dav.routes[path].replace(old, "另一位虚构作者")
    extra = []
    for i, title in enumerate(d.titles, 1):
        extra.append(f'<div class="chapter"><a class="title" href="/wrong/chapter-{i}">{title}</a></div>')
        dav.routes[f"/wrong/chapter-{i}"] = dav.routes[f"/third/chapter-{i}"]
    dav.routes["/shared/toc"] += '<section class="wrong">' + "".join(extra) + "</section>"
    hit, = phone(dav, "online", action="search", url=d.origin, keyword=KEYWORD)["result"]["items"]
    info = phone(dav, "online", action="info", hit=hit)["result"]
    assert info["author"] == "另一位虚构作者", info
    toc = phone(dav, "online", action="toc", info=info)["result"]
    d.check_toc(toc)
    assert phone(dav, "online", action="add", info=info, chapters=toc)["result"]["id"] == d.mobile


def check_shelf(dav, first, second, group):
    view = phone(dav, "folders")
    online = [key for key in view["visible"] if key.startswith("cloud://")]
    assert sorted(online) == sorted((first.mobile, second.mobile)), view
    folder, = view["groups"]
    assert folder["id"] == group and folder["name"] == GROUP, view
    assert not view["groupError"] and folder["members"] == view["pinned"] == [first.mobile], view


def sync(dav, partial):
    start = len(dav.calls)
    reply = phone(dav, "sync")
    assert not reply["conflicts"], reply
    assert ("换源记录未同步" in reply["status"]) == partial, reply["status"]
    if partial:
        assert "保留本机选择" in reply["status"], reply["status"]
    calls = [(m, status) for m, path, status in dav.calls[start:] if path == EDITIONS]
    assert any(m == "GET" for m, _ in calls), calls
    return [status for m, status in calls if m == "PUT"]


def run(dav):
    configure(dav)
    a, b, d, e, group = seed(dav)
    add_independent_book(dav, d)
    # Only WebDAV is down. Both synthetic search sites remain available.
    dav.offline = True
    try:
        assert switch(dav, a, b)["id"] == b.mobile
        assert switch(dav, d, e, manual=0)["id"] == e.mobile
        check_shelf(dav, b, e, group)
        phone(dav, "sync", expect=False)
    finally:
        dav.offline = False

    local = {a.key: family(1, b, a, b)}
    peer = {b.key: family(1, a, a, b)}
    other = {d.key: family(1, e, d, e)}
    dav.peer = json.dumps(peer).encode()
    dav.RequestHandlerClass = PeerWrite
    assert sync(dav, partial=True) == [412, 204]
    assert dav.attempt == local | other, dav.attempt
    assert json.loads(dav.files[EDITIONS]) == peer | other
    check_shelf(dav, b, e, group)
    phone_state(dav, b, 4, {})
    edit(dav, b, 5, SECOND_NOTE)
    a.check_cloud(dav, 1)
    b.check_cloud(dav, 5)
    assert set(json.loads(dav.files[LIBRARY])["books"]) == {a.key, b.key, d.key, e.key}
    print("PASS competing root on 412 left each choice intact; D -> E and both editions' notes synced")

    # The unrelated family can also receive a new choice in a partial sync.
    other = {d.key: family(2, d, d, e)}
    before = install(dav, peer | other)
    assert sync(dav, partial=True) == []
    restart()
    check_shelf(dav, b, d, group)
    phone_state(dav, b, 5, {5: SECOND_NOTE})
    assert sync(dav, partial=True) == [] and dav.files[EDITIONS] == before
    install(dav, other)
    assert sync(dav, partial=False) == [204]
    assert json.loads(dav.files[EDITIONS]) == local | other
    check_shelf(dav, b, d, group)
    print("PASS unrelated peer edit survived restart; removing the conflicting root published the original local choice")

    # Every invalid response must fail as a whole. A newer valid-looking
    # selection elsewhere in the same document must not be applied either.
    newest = {d.key: family(3, e, d, e)}
    invalid = (
        local | peer | newest,
        {a.key: family(2, a, a, b, b)} | newest,
        {a.key: family(2, a, a, b, d)},
        {a.key: family(2**53, a, a, b)} | newest,
        {a.key: dict(family(2, a, a, b), selected="../library_v1.json")} | newest,
        {a.key: dict(family(2, a, a, b), revision="2")} | newest,
    )
    visits = dav.visits.copy()
    for doc in invalid:
        raw = install(dav, doc)
        assert sync(dav, partial=True) == [] and dav.files[EDITIONS] == raw
        check_shelf(dav, b, d, group)
    assert dav.visits == visits
    restart()
    phone_state(dav, b, 5, {5: SECOND_NOTE})
    corrected = {a.key: family(2, a, a, b)} | newest
    raw = install(dav, corrected)
    assert sync(dav, partial=False) == [] and dav.files[EDITIONS] == raw
    check_shelf(dav, a, e, group)
    phone(dav, "open", id=a.mobile)
    phone_state(dav, a, 1, {1: FIRST_NOTE})
    b.check_cloud(dav, 5)
    assert not dav.leaks and not any("/books/" in path.lower() for _, path, _ in dav.calls)
    print("PASS corrupt and duplicate entries caused no PUT, source fetch or partial selection; valid document restored A")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        run(dav)
