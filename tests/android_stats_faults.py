"""Reading statistics failures on the disposable LegadoLab app and loopback DAV.

Run with the Plus lab build installed. Clears only org.legado.plus.lab data.
"""
from hashlib import md5, sha256
import json
import re
import time

from android_webdav_replay import (
    ANNOTATIONS, ENTRY, OTHER, OTHER_URL, PACKAGE, adb, phone, server, verify_emulator,
)
from android_dav_interruptions import Interrupted, reverse
from android_stats_replay import STATS, TODAY, ledger

LOCAL = "no_backup/reading-local.json"
BOOK = md5(json.dumps(["local-book", OTHER_URL], separators=(",", ":")).encode()).hexdigest()


class DropStatsAck(Interrupted):
    def reply(self, status, body=b"", **headers):
        http = self.server
        if (http.fault == "stats-ack" and self.command == "PUT"
                and self.path == STATS and status == 204):
            # The inherited dispatcher already validated If-Match and committed
            # the new file and ETag. Close before sending even the status line.
            http.calls.append((self.command, self.path, status))
            http.fault = None
            self.close_connection = True
            return
        super().reply(status, body, **headers)


def expected(sessions):
    row = ledger(BOOK, sessions)
    row["books"][BOOK]["title"] = "星港样书"
    return row


def local():
    return adb("shell", "-T", "run-as", PACKAGE, "cat", LOCAL)


def check(dav, device, sessions, reply):
    row = expected(sessions)
    assert reply["stats"] == row, reply
    assert json.loads(local()) == {device: row}
    assert json.loads(dav.files[STATS]) == {device: row}


def start():
    adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/{ENTRY}")
    time.sleep(.8)


def run(dav):
    dav.fault, dav.trace = None, []
    dav.RequestHandlerClass = DropStatsAck
    phone(dav, "connect", auto=False)
    assert phone(dav, "import", id=OTHER_URL, raw=OTHER)["name"] == "星港样书"
    sessions = [(20251231, 19)]
    initial = phone(dav, "stats", id=OTHER_URL, day=sessions[0][0], seconds=19)
    backup = local()
    device, = json.loads(backup)
    assert re.fullmatch("[0-9a-f]{32}", device)
    check(dav, device, sessions, initial)

    dav.fault = "stats-ack"
    before = len(dav.calls)
    sessions.append((TODAY, 23))
    reply = phone(dav, "stats", id=OTHER_URL, day=TODAY, seconds=23)
    assert dav.fault is None
    calls = [(m, code) for m, path, code in dav.calls[before:] if path == STATS]
    assert calls == [("GET", 200), ("PUT", 204), ("GET", 200)], calls
    check(dav, device, sessions, reply)
    print("PASS lost statistics acknowledgement, one PUT and a fresh GET", flush=True)

    broken = b'{"version":1,"books":'
    with dav.lock:
        dav.files[ANNOTATIONS] = broken
        dav.etags[ANNOTATIONS] = "revision-" + sha256(broken).hexdigest()
    before = len(dav.calls)
    sessions.append((TODAY, 13))
    reply = phone(dav, "stats", id=OTHER_URL, day=TODAY, seconds=13, expect=False)
    assert reply["status"] and ("GET", ANNOTATIONS, 200) in dav.calls[before:]
    assert not any(m == "PUT" and p == ANNOTATIONS for m, p, _ in dav.calls[before:])
    assert dav.files[ANNOTATIONS] == broken
    assert ("PUT", STATS, 204) in dav.calls[before:]
    check(dav, device, sessions, reply)
    print("PASS annotation error reported, corrupt bytes preserved, statistics uploaded", flush=True)

    # End any earlier asynchronous cover work before checking every request.
    adb("shell", "am", "force-stop", PACKAGE)
    start()
    before = len(dav.calls)
    phone(dav, "connect", auto=False, library=False, annotations=False, stats=True)
    sessions.append((TODAY, 11))
    reply = phone(dav, "stats", id=OTHER_URL, day=TODAY, seconds=11)
    check(dav, device, sessions, reply)
    assert dav.calls[before:] == [
        ("GET", STATS, 200), ("GET", STATS, 200), ("PUT", STATS, 204),
    ], dav.calls[before:]
    print("PASS statistics-only sync did not touch any other domain", flush=True)

    # Restore the early ledger while stopped, retaining the same device UUID.
    remote = dav.files[STATS], dav.etags[STATS]
    adb("shell", "am", "force-stop", PACKAGE)
    adb("shell", "-T", "run-as", PACKAGE, "tee", LOCAL, data=backup)
    assert local() == backup
    before = len(dav.calls)
    start()
    assert phone(dav, "snapshot", id=OTHER_URL)["stats"] == expected(sessions[:1])
    assert not dav.calls[before:], dav.calls[before:]
    reply = phone(dav, "stats", id=OTHER_URL)
    assert dav.calls[before:] == [("GET", STATS, 200)], dav.calls[before:]
    assert remote == (dav.files[STATS], dav.etags[STATS])
    check(dav, device, sessions, reply)
    before = len(dav.calls)
    sessions.append((TODAY, 7))
    reply = phone(dav, "stats", id=OTHER_URL, day=TODAY, seconds=7)
    check(dav, device, sessions, reply)
    check(dav, device, sessions, phone(dav, "snapshot", id=OTHER_URL))
    assert dav.calls[before:] == [("GET", STATS, 200), ("PUT", STATS, 204)], dav.calls[before:]
    print("PASS same-device rollback recovered locally and resumed from the higher snapshot", flush=True)


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("Requires the disposable Plus lab build and assertions enabled")
    verify_emulator()
    adb("shell", "run-as", PACKAGE, "id")
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    try:
        start()
        with server(nutstore=True) as http, reverse(http.server_port):
            run(http)
    finally:
        adb("shell", "am", "force-stop", PACKAGE)
