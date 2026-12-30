"""Mixed selections and pending positions in the isolated Android lab.

Only the disposable lab app is reset. Both source sites and DAV are synthetic
and share a single reverse tunnel. No Kindle worker is needed for this test.
"""
import json
from urllib.parse import urlsplit

from android_webdav_guest import BASE, catalog_with_positions, PROGRESS
from android_batch_switch_replay import seed_batch
from android_sources_faults import replace
from android_switch_edges import move
from android_switch_replay import (
    ANNOTATIONS, EDITIONS, FIRST_NOTE, GROUP, LIBRARY, SECOND_NOTE, edit, editions,
    initialize, phone, phone_state, restart, reverse, server, switch,
)


ORDER = BASE + "Sync/order.json"
SAMPLE = "plus-story-1"


def batch(dav, target, *expected):
    # Exercise retry as well. A deliberate skip must never trigger a second
    # search or turn into an automatic source change.
    ids = [key for key, _, _ in expected]
    rows = phone(dav, "online", action="batch", ids=ids, url=target.origin, retry=True)["result"]
    assert [r["id"] for r in rows] == ids, rows
    for row, (_, status, reason) in zip(rows, expected):
        assert row["status"] == status and reason in row["message"], row


def order(dav):
    rows = json.loads(dav.files[ORDER])["books"]
    times = {r["book"]: r["lastOpened"] for r in rows}
    assert len(rows) == len(times) and list(times.values()) == sorted(times.values(), reverse=True), rows
    return times


def shelf(dav, group, recent, older, unread):
    state = phone(dav, "folders")
    ids = [recent.mobile, older.mobile, unread.mobile]
    assert SAMPLE in state["visible"] and not state["groupError"], state
    assert [key for key in state["visible"] if key.startswith("cloud://")] == ids, state
    assert state["last"] == recent.mobile and state["pinned"] == [recent.mobile], state
    folder, = state["groups"]
    assert folder["id"] == group and folder["name"] == GROUP and folder["pinned"], folder
    assert folder["members"] == ids, folder
    times = [state["lastOpened"][key] for key in ids]
    assert times[0] > times[1] > times[2] == 0, state
    assert [state["displayOpened"][key] for key in ids] == times, state
    return times


def replay(dav):
    cases, group = seed_batch(dav, ("failed", "read", "fresh"))
    old, new = cases["read"]
    older, duplicate = cases["failed"]
    fresh, cold = cases["fresh"]
    times = shelf(dav, group, old, older, fresh)
    original = order(dav)
    assert [original[b.key] for b in (old, older, fresh)] == times
    # The chapter title has a unique match. Only the passage is ambiguous.
    path = urlsplit(duplicate.url(4)).path
    dav.blocked = ""
    dav.routes[path] = "<article>" + duplicate.texts[4] * 2 + "</article>"
    batch(dav, new, (SAMPLE, "skipped", "本地书"), (older.mobile, "skipped", "唯一对应的段落"),
          (old.mobile, "switched", "阅读位置"))
    assert dav.queries == [("second", older.name), ("second", old.name)], dav.queries
    assert dav.visits.count(path) == 1, dav.visits
    phone(dav, "sync")
    assert shelf(dav, group, new, older, fresh) == times
    assert order(dav) == {**original, new.key: original[old.key]}
    editions(dav, old, new, 1, old, new)
    assert duplicate.key not in catalog_with_positions(dav)
    phone_state(dav, older, 1, {})
    phone_state(dav, new, 4, {})
    print("PASS sample and duplicate body skipped, recent book and pin followed the exact switch", flush=True)

    # Publish a new peer position for the inactive edition, and another for
    # a chapter the active book has never cached. Both require confirmation.
    edit(dav, new, 4, SECOND_NOTE)
    assert switch(dav, new, old, cached=True)["id"] == old.mobile
    phone(dav, "sync")
    editions(dav, old, old, 2, old, new)
    target_position = move(dav, new, 5)
    current_position = move(dav, older, 2)
    phone(dav, "sync")
    restart()
    times = shelf(dav, group, old, older, fresh)
    prior_order = order(dav)
    before = {key: json.loads(dav.files[key]) for key in (ORDER, LIBRARY, PROGRESS, EDITIONS, ANNOTATIONS)}
    dav.visits.clear()
    batch(dav, new, (old.mobile, "skipped", "目标版本有云端新进度"),
          (older.mobile, "skipped", "当前版本确认云端进度"))
    phone(dav, "sync")
    assert not dav.visits, dav.visits
    assert shelf(dav, group, old, older, fresh) == times
    for key, expected in before.items():
        assert json.loads(dav.files[key]) == expected, key
    phone_state(dav, old, 1, {1: FIRST_NOTE})
    phone_state(dav, older, 1, {})
    print("PASS current and inactive target positions deferred without requests, edits or rank changes", flush=True)

    # A second installation has no local catalogues, even for the unread book.
    initialize()
    phone(dav, "connect", auto=False, groups=True, sources=True)
    assert phone(dav, "sync", id=fresh.mobile)["cloud"]
    assert phone(dav, "state", id=older.mobile)["cloud"]
    assert shelf(dav, group, old, older, fresh) == times
    dav.queries.clear()
    batch(dav, cold, (older.mobile, "skipped", "云端进度"), (SAMPLE, "skipped", "本地书"),
          (fresh.mobile, "unread", "未读"))
    assert dav.queries == [("second", fresh.name)], dav.queries
    assert dav.visits.count(urlsplit(cold.url(0)).path) == 1, dav.visits
    assert all(p == "/second/search" or p.startswith("/second/fresh/") for p in dav.visits), dav.visits
    phone(dav, "sync")
    restart()
    assert shelf(dav, group, old, older, cold) == times
    assert order(dav) == {**prior_order, cold.key: 0}
    records = catalog_with_positions(dav)
    assert not records[fresh.key]["positions"] and not records[cold.key]["positions"]
    assert records[new.key]["positions"] == target_position
    assert records[older.key]["positions"] == current_position
    assert json.loads(dav.files[EDITIONS]) == {
        **before[EDITIONS], fresh.key: dict(revision=1, selected=cold.key, members=sorted([fresh.key, cold.key]))
    }
    assert json.loads(dav.files[ANNOTATIONS]) == before[ANNOTATIONS]
    assert not dav.leaks and not any("/books/" in path.lower() for _, path, _ in dav.calls)
    print("PASS cloud-only unread migrated without opening either edition or moving recent reading", flush=True)

    # The new edition was read most recently on a peer but the old edition is
    # still selected. Do not move the old edition's own position or timestamp.
    newest = max(prior_order.values()) + 5000
    with dav.lock:
        data = json.loads(dav.files[ORDER])
        for row in data["books"]:
            if row["book"] == new.key:
                row["lastOpened"] = newest
            elif row["book"] == older.key:
                row["lastOpened"] = newest - 1000
        data["books"].sort(key=lambda row: -row["lastOpened"])
        replace(dav, ORDER, json.dumps(data).encode())
    phone(dav, "sync")
    state = phone(dav, "folders")
    assert state["lastOpened"][old.mobile] == times[0] and state["last"] == old.mobile, state
    assert state["displayOpened"][old.mobile] == newest > state["displayOpened"][older.mobile], state
    assert catalog_with_positions(dav)[new.key]["positions"] == target_position
    print("PASS recency follows the latest edition while its pending position stays independent")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as site, reverse(site.server_port):
        replay(site)
