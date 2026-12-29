"""Hold the opening DAV response until LegadoLab has drawn its local page."""
from hashlib import sha256
import json
from threading import Event
from io import BytesIO
from pathlib import Path
import time
from PIL import Image

from android_groups_replay import initialize
from android_groups_ui import IMPORTED, adb, cards, tap
from android_reader_find_ui import text, wait_for
from android_reader_marks_ui import KEY, LINE, NOTE, RAW, SECOND
from android_sources_faults import replace
from android_webdav_guest import Dav, LIBRARY
from android_webdav_replay import ANNOTATIONS, phone, server
from android_companion_replay import reader_reverse
from webdav_replay import binding_id


class Late(Dav):
    def do_GET(self):
        if self.path == ANNOTATIONS and not self.server.arrived.is_set():
            self.server.arrived.set()
            if not self.server.release.wait(12):
                return self.send_error(408)
        super().do_GET()


def page(label):
    return wait_for(label, lambda tree: all(s in text(tree) for s in (SECOND, LINE))
                    and any(n.get("content-desc") == label for n, _ in tree), timeout=8)


def run(dav, baseline=False):
    phone(dav, "connect", auto=True)
    phone(dav, "import", id=KEY, raw=RAW)
    phone(dav, "notes", id=KEY, action="seed", items=[dict(index=1, quote=LINE, note=NOTE)])
    before = phone(dav, "edit", id=KEY, index=1, quote=LINE)
    assert before["position"]["offset"] > 0 and len(before["marks"]) == 1
    _, point = cards(IMPORTED)[IMPORTED]

    # A peer bookmarks the same visible passage without editing the note.
    book = binding_id(dict(source="local-book", bookUrl=KEY))
    with dav.lock:
        positions = json.loads(dav.files[LIBRARY])["books"][book]["positions"]
        assert list(positions.values()) == [before["position"]]
        ledger = json.loads(dav.files[ANNOTATIONS])
        marks = ledger["books"][book]["marks"]
        note, = marks.values()
        assert note["note"] == NOTE and note["quote"] == LINE
        bookmark = dict(note, end=note["start"], note="", syncNonce="f" * 32)
        revision = json.dumps(bookmark, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        marks[sha256(revision.encode()).hexdigest()] = bookmark
        replace(dav, ANNOTATIONS, json.dumps(ledger).encode())
        dav.arrived, dav.release = Event(), Event()
        dav.RequestHandlerClass = Late
        start = len(dav.calls)

    try:
        out = Path(".build/lifecycle-evidence/android-reader-open")
        out.mkdir(parents=True, exist_ok=True)
        start_time = time.monotonic()
        adb("shell", "input", "tap", *point)
        assert dav.arrived.wait(5), dav.calls[start:]
        position_time = time.monotonic()
        time.sleep(.28)
        # Measure the activity switch separately from first paint on cold AVDs.
        while b"org.legado.plus.BookActivity" not in adb("shell","dumpsys","activity","top","-s"):
            assert time.monotonic()-position_time < 5
            time.sleep(.075)
        switched = time.monotonic()-position_time
        print("Reader activity after position GET: %.3f seconds" % switched, flush=True)
        # The actual page has both a chapter header and a progress footer.
        # The shelf and the temporary preview must not count as first paint.
        while True:
            raw = adb("exec-out","screencap","-p")
            elapsed = time.monotonic() - start_time
            with Image.open(BytesIO(raw)) as frame:
                assert frame.size == (840,1640)
                ink = frame.convert("L")
                if all(ink.crop(box).getextrema()[0] < 145 for box in
                       [(36,60,209,141),(531,1548,810,1586),(45,257,720,495)]):
                    break
            assert elapsed < 5, "No real page while waiting for annotations"
        (out/("slow-before.png" if baseline else "slow-after.png")).write_bytes(raw)
        print("Page visible by %.3f seconds, annotations still held" % elapsed, flush=True)
        adb("shell", "input", "tap", "420","810")
        page("添加书签")
        assert not any(path == ANNOTATIONS for _, path, _ in dav.calls[start:])
    finally:
        dav.release.set()
    # No UI action, activity restart or lab call between the two observations.
    page("移除书签")
    assert [row for row in dav.calls[start:] if row[1] == ANNOTATIONS] == [("GET", ANNOTATIONS, 200)]
    tap("书架")
    cards(IMPORTED)
    after = phone(dav, "snapshot", id=KEY)
    assert before["position"] == after["position"]
    assert [m for m in after["marks"] if not m["bookmark"]] == before["marks"]
    assert len(after["marks"]) == 2
    with dav.lock:
        assert json.loads(dav.files[LIBRARY])["books"][book]["positions"] == positions
        assert json.loads(dav.files[ANNOTATIONS]) == ledger
    print("PASS late cloud bookmark appeared on the open page; existing note and nonzero position preserved")
    if not baseline:
        assert switched < 1.2, switched


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as fixture, reader_reverse(fixture.server_port):
        run(fixture)
