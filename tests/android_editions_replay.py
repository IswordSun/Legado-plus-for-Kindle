"""Round-trip an explicit edition family between four ARM workers and LegadoLab.

Run with the same --ports, --key, --soft and --hard flags as android_switch_replay.
The launcher and cold-restore step clear only the disposable Android lab package.
All switches use normal application or worker actions, including the offline race.
"""
import json

from android_switch_replay import (
    ANNOTATIONS, EDITIONS, FIRST_NOTE, LIBRARY, MODELS, SECOND_NOTE, edit, editions,
    initialize, kindle_shelf, kindle_state, main, phone, phone_state, restart, seed,
    shelf, switch,
)


def choose(guest, row, target, index, *, manual=False):
    """Use the same plan and commit operations as the Kindle reader menu."""
    args = dict(id=row["id"], progress=guest.progress)
    plan = guest.require("prepare_switch", source=target.source, url=target.binding["bookUrl"], **args)
    assert plan["binding"] == row["bindingId"] and plan["target"] == target.binding, plan
    target.check_toc(plan["chapters"])
    assert plan["suggested"] == (None if manual else index), plan
    updated = guest.require("read_switch", binding=plan["binding"], target=plan["target"],
                            chapter=plan["chapters"][index]["url"], manual=manual, **args)
    assert updated["id"] == row["id"] and updated["bindingId"] == target.key, updated


def retried(dav, start):
    statuses = [status for method, path, status in dav.calls[start:] if path == EDITIONS and method == "PUT"]
    assert statuses == [412, 204], statuses


def roundtrip(dav, guests):
    a, b, c, _, group = seed(dav)
    # A3 and B6 have identical text. The worker can carry this UTF-8 position
    # without a reader layout pass, unlike A2/B5 in android_switch_replay.
    edit(dav, a, 2)
    assert a.texts[2] == b.texts[5] and a.offset(2) == b.offset(5)
    phone_state(dav, a, 2, {1: FIRST_NOTE})
    for guest in guests:
        guest.sync()
        kindle_shelf(guest, group, a, a, a)
        kindle_state(guest, a, 2, 1, FIRST_NOTE)

    def all_kindles(active, revision):
        for device in guests:
            device.sync()
            kindle_shelf(device, group, a, active, a, b)
            kindle_state(device, a, 2, 1, FIRST_NOTE)
            kindle_state(device, b, 5, 5, SECOND_NOTE)
        a.check_cloud(dav, 2)
        b.check_cloud(dav, 5)
        editions(dav, a, active, revision, a, b)

    for i, (model, guest) in enumerate(zip(MODELS, guests)):
        active, target, index = (a, b, 5) if i % 2 == 0 else (b, a, 2)
        row = kindle_shelf(guest, group, a, active, *((a, b) if i else (a,)))
        options = guest.require("switch_sources", id=row["id"])["books"]
        assert any(hit["source"] == target.source and hit["bookUrl"] == target.binding["bookUrl"]
                   for hit in options), options
        choose(guest, row, target, index)
        kindle_shelf(guest, group, a, target, a, b)
        target.bind_guest(guest)
        target.check_anchor(guest.position(), index)
        start = len(dav.calls)
        if i == 1:
            dav.stale_once(EDITIONS)
        guest.sync()
        if i == 1:
            retried(dav, start)
        editions(dav, a, target, i + 1, a, b)
        phone(dav, "sync", id=target.mobile)
        shelf(dav, target, group)
        opened = phone(dav, "open", id=target.mobile)
        target.check_anchor(opened["position"], index)
        if not i:
            assert not opened["marks"], opened
            edit(dav, b, 5, SECOND_NOTE)
        phone_state(dav, target, index, {5: SECOND_NOTE} if target is b else {1: FIRST_NOTE})
        all_kindles(target, i + 1)
        print("PASS", model, "changed the selected source; four workers and Android kept one pinned book",
              flush=True)

    # The linked versions are now both local on Android. Switching needs no
    # source request, and a retry must not spend an additional selection revision.
    dav.site_down = True
    visits = dav.visits.copy()
    start = len(dav.calls)
    dav.stale_once(EDITIONS)
    assert switch(dav, a, b, cached=True)["id"] == b.mobile
    phone(dav, "sync", id=b.mobile)
    retried(dav, start)
    shelf(dav, b, group)
    all_kindles(b, 5)
    assert dav.visits == visits, dav.visits[len(visits):]
    print("PASS cached Android switch and conditional-write retries in both directions", flush=True)

    # Hiding an edition must not erase the original, or turn a temporary
    # fallback into a new choice that defeats a subsequent restore.
    phone(dav, "remove", id=b.mobile)
    shelf(dav, a, group)
    for guest in guests:
        guest.sync()
        kindle_shelf(guest, group, a, a, a)
        kindle_state(guest, a, 2, 1, FIRST_NOTE)
    editions(dav, a, b, 5, a, b)
    phone(dav, "restore", id=b.mobile)
    shelf(dav, b, group)
    all_kindles(b, 5)
    assert dav.visits == visits
    print("PASS active removal and restoration kept the pin, original, notes and explicit choice on all five clients")

    # Restore from the server with no remaining Android data. Do not open a
    # hidden book by ID: open the visible one and search for the other source.
    initialize()
    phone(dav, "connect", auto=False, groups=True, sources=True)
    cold = phone(dav, "sync", id=b.mobile)
    assert cold["cloud"] and not cold["conflicts"], cold
    shelf(dav, b, group)
    assert dav.visits == visits, "joining the shelf fetched a chapter or contacted the source"
    editions(dav, a, b, 5, a, b)
    dav.site_down = False
    phone(dav, "open", id=b.mobile)
    phone_state(dav, b, 5, {5: SECOND_NOTE})
    mark = len(dav.visits)
    linked = switch(dav, b, a, linked=True, preview=True)
    assert linked["matched"] == 2 and linked["cloud"], linked
    assert not any(p.endswith("/search") or "/chapter-" in p for p in dav.visits[mark:]), dav.visits[mark:]
    shelf(dav, b, group)
    print("PASS previous cloud version found by its original binding without searching or fetching prose", flush=True)
    mark = len(dav.visits)
    back = switch(dav, b, a)
    assert back["id"] == a.mobile and back["matched"] == 2, back
    assert "/first/search" in dav.visits[mark:], dav.visits[mark:]
    phone(dav, "sync", id=a.mobile)
    shelf(dav, a, group)
    phone(dav, "open", id=a.mobile)
    phone_state(dav, a, 2, {1: FIRST_NOTE})
    restart()
    shelf(dav, a, group)
    all_kindles(a, 6)
    print("PASS clean Android restore, cloud-only selected book, search back, restart and independent notes",
          flush=True)

    # Both workers start from revision 6 and make different local choices.
    # Publish the larger binding first so last-writer-wins would be wrong.
    writers = [(b, guests[0], 5), (c, guests[3], 6)]
    for target, guest, index in writers:
        row = kindle_shelf(guest, group, a, a, a, b)
        choose(guest, row, target, index, manual=target is c)
    writers.sort(key=lambda row: row[0].key, reverse=True)
    winner = writers[0][0]
    for _, guest, _ in writers:
        guest.sync()
    editions(dav, a, winner, 7, a, b, c)
    for guest in guests:
        guest.sync()
        kindle_shelf(guest, group, a, winner, a, b, c)
        kindle_state(guest, a, 2, 1, FIRST_NOTE)
        kindle_state(guest, b, 5, 5, SECOND_NOTE)
    phone(dav, "sync")
    shelf(dav, winner, group)
    restart()
    phone(dav, "sync")
    shelf(dav, winner, group)
    editions(dav, a, winner, 7, a, b, c)
    assert set(json.loads(dav.files[LIBRARY])["books"]) == {a.key, b.key, c.key}
    assert {a.key, b.key} <= set(json.loads(dav.files[ANNOTATIONS])["books"])
    assert not dav.leaks and not any("/books/" in path.lower() for _, path, _ in dav.calls)
    print("PASS same revision converged by selection ID, unioned three members and kept both annotation pairs")


if __name__ == "__main__":
    main(__doc__, roundtrip)
