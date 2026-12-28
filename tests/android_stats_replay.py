"""Exercise Android and three Kindle reading ledgers on the disposable loopback lab.

Install the Plus lab build on LegadoLab first. This resets only its test data.
All four devices use one fictional account on an in-memory WebDAV server.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import time

from android_webdav_replay import (
    ENTRY, LIBRARY, NAME, NOTE, PACKAGE, adb, check_position, device, phone,
    server, verify_emulator,
)

STATS = LIBRARY.replace("library_v1", "reading_stats_v1")
TODAY = 20261227
KINDLE_SESSIONS = ((20251231, 36), (20261226, 52), (TODAY, 65))


def ledger(book, sessions):
    days, years = {}, {}
    for day, seconds in sessions:
        d, y = str(day), str(day // 10000)
        days[d] = days.get(d, 0) + seconds
        years[y] = years.get(y, 0) + seconds
    total = sum(days.values())
    return dict(total=total, days=days, years=years,
                books={book: dict(title=NAME, seconds=total, days=days)})


def native(book, sessions):
    row = ledger(book, sessions)
    lines = [f"1 {row['total']}"]
    lines.extend(f"{day} {n}" for day, n in sorted(row["days"].items()))
    lines.append("years")
    lines.extend(f"{year} {n}" for year, n in sorted(row["years"].items()))
    pairs = ",".join(f"{day}:{n}" for day, n in sorted(row["days"].items()))
    lines.extend(["books", f'{book} {row["total"]} "{NAME}"\t{pairs}'])
    return ("\n".join(lines) + "\n").encode()


def check_book(reply):
    check_position(reply, 0)
    assert len(reply["marks"]) == 2 and any(m["bookmark"] for m in reply["marks"]), reply
    assert any(m["note"] == NOTE for m in reply["marks"]), reply


def check_phone(dav, book, sessions):
    start = len(dav.calls)
    snapshot = phone(dav, "snapshot")
    expected = ledger(book, KINDLE_SESSIONS + tuple(sessions))
    assert snapshot["stats"] == expected, (snapshot["stats"], expected)
    assert not any(path == STATS for _, path, _ in dav.calls[start:]), dav.calls[start:]
    check_book(snapshot)


def check_kindles(kindles, book, sessions):
    expected = ledger(book, KINDLE_SESSIONS + tuple(sessions))
    for i, guest in enumerate(kindles):
        stats = guest.sync()["readingStats"]
        assert stats["devices"] == 3, stats
        # Require the exact split: the local file contains only this reader,
        # the peer file contains the phone plus the two other readers.
        others = KINDLE_SESSIONS[:i] + KINDLE_SESSIONS[i+1:] + tuple(sessions)
        state = guest.root + "/state/"
        assert guest.run("cat " + state + "reading-time-v2") == native(book, [KINDLE_SESSIONS[i]])
        assert guest.run("cat " + state + "reading-time-peers-v1") == native(book, others)
        ranks = guest.require("reading_statistics")["ranking"]
        assert ranks == [{"title": NAME, "seconds": str(expected["total"])}], ranks
        guest.assert_position(0)
        marks = guest.marks()
        assert len(marks) == 2 and any(m["note"] == NOTE for m in marks), marks
        assert any(m["start"] == m["end"] for m in marks), marks


def check_corruption(dav, book, sessions):
    original, tag = dav.files[STATS], dav.etags[STATS]
    peer = "a" * 32
    value = ledger(book, [(TODAY, 99)])
    body = json.dumps(value)
    broken = [
        original + b" garbage",
        json.dumps({peer: dict(value, total=1)}).encode(),
        json.dumps({peer: dict(value, days={"20260229": 9})}).encode(),
        f'{{"{peer}":{body},"{peer}":{body}}}'.encode(),
    ]
    # A valid local increment is pending throughout all of these failures.
    sessions.append((TODAY, 7))
    try:
        for i, bad in enumerate(broken):
            with dav.lock:
                dav.files[STATS] = bad
                dav.etags[STATS] = "revision-" + sha256(bad).hexdigest()
            start = len(dav.calls)
            change = dict(day=TODAY, seconds=7) if i == 0 else {}
            phone(dav, "stats", expect=False, **change)
            assert ("GET", STATS, 200) in dav.calls[start:], dav.calls[start:]
            assert not any(m == "PUT" and p == STATS for m, p, _ in dav.calls[start:])
            assert dav.files[STATS] == bad
            check_phone(dav, book, sessions)
    finally:
        with dav.lock:
            dav.files[STATS], dav.etags[STATS] = original, tag
    phone(dav, "stats")
    check_phone(dav, book, sessions)


def run(args):
    if not __debug__ or PACKAGE != "org.legado.plus.lab" or len(set(args.ports)) != 3:
        raise RuntimeError("Requires an isolated Plus lab app and three different simulators")
    verify_emulator()
    adb("shell", "run-as", PACKAGE, "id")
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    time.sleep(.8)
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        port = f"tcp:{dav.server_port}"
        adb("reverse", "--no-rebind", port, port)
        stack.callback(adb, "reverse", "--remove", port)
        kindles = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        phone(dav, "connect")
        book = kindles[0].seed()["id"]
        assert phone(dav, "sync")["cloud"]
        check_book(phone(dav, "open"))
        phone(dav, "keep")
        # Delivering a lab command resumes the home activity. Isolate each
        # explicit CAS exchange here from Android's automatic foreground sync.
        phone(dav, "connect", auto=False)
        for guest in kindles[1:]:
            assert guest.receive()["id"] == book
        assert STATS not in dav.files
        peers = {}
        for guest, session in zip(kindles, KINDLE_SESSIONS):
            guest.run(f"cat > {guest.root}/state/reading-time-v2", native(book, [session]))
            guest.sync()
            ident = json.loads(guest.run(f"cat {guest.root}/state/kindle-reading-device.json"))
            assert re.fullmatch("[a-f0-9]{32}", ident) and ident not in peers
            peers[ident] = ledger(book, [session])
            assert json.loads(dav.files[STATS]) == peers

        sessions = [(TODAY, 81)]
        start = len(dav.calls)
        dav.stale_once(STATS)
        result = phone(dav, "stats", day=TODAY, seconds=81)
        calls = [(m, s) for m, p, s in dav.calls[start:] if p == STATS]
        assert calls == [("GET", 200), ("PUT", 412), ("GET", 200), ("PUT", 204)], calls
        assert result["stats"] == ledger(book, KINDLE_SESSIONS + tuple(sessions))
        mobile, = json.loads(dav.files[STATS]).keys() - peers.keys()
        assert re.fullmatch("[a-f0-9]{32}", mobile)

        def remote():
            expected = {**peers, mobile: ledger(book, sessions)}
            assert json.loads(dav.files[STATS]) == expected

        remote()
        start = len(dav.calls)
        check_kindles(kindles, book, sessions)
        for _ in range(2):
            phone(dav, "stats")
            check_phone(dav, book, sessions)
        assert not any(m == "PUT" and p == STATS for m, p, _ in dav.calls[start:])
        print("PASS four distinct snapshots, one book, cross-year days, 412 and idempotence", flush=True)

        good = dav.files[STATS]
        sessions.append((TODAY, 23))
        dav.offline = True
        try:
            phone(dav, "stats", day=TODAY, seconds=23, expect=False)
            check_phone(dav, book, sessions)
            assert dav.files[STATS] == good
        finally:
            dav.offline = False
        phone(dav, "stats")
        remote()
        print("PASS offline reading preserved and sent once after reconnect", flush=True)

        start = len(dav.calls)
        phone(dav, "connect", stats=False, auto=False)
        sessions.append((TODAY, 11))
        local = phone(dav, "stats", day=TODAY, seconds=11)
        assert local["stats"] == ledger(book, sessions), local["stats"]
        assert not any(p == STATS for _, p, _ in dav.calls[start:]), dav.calls[start:]
        phone(dav, "connect", stats=True, auto=False)
        remote()
        check_phone(dav, book, sessions)
        print("PASS disabled statistics did not access DAV, re-enable caught up", flush=True)

        check_corruption(dav, book, sessions)
        remote()
        check_kindles(kindles, book, sessions)
        print("PASS corrupt data preserved, recovery, positions and annotations intact", flush=True)
        print("PASS", len(dav.calls), "loopback DAV operations", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True, metavar=("PW2", "KPW3", "KV"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    run(parser.parse_args())
