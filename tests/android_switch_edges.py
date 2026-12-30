"""Race a download with a return, then publish progress for an inactive edition."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Event
from urllib.parse import urlsplit

from android_webdav_guest import PROGRESS
from android_downloads_replay import enqueue, wait
from android_sources_faults import replace, restart
from android_sources_replay import source
from android_switch_replay import (
    AUTHOR, FIRST_NOTE, SwitchSite, configure, initialize, phone, phone_state,
    reverse, seed, server, shelf, switch,
)
from source_switch_replay import CHAPTER_BODY


class PausedSite(SwitchSite):
    def do_GET(self):
        dav = self.server
        path = urlsplit(self.path).path
        if path == "/first/chapter-4":
            if dav.downloading.is_set():
                dav.duplicate.set()
            dav.downloading.set()
            if not dav.release.wait(25):
                return self.reply(503)
        if path == "/shared/toc" and dav.returning:
            dav.matched.set()
        super().do_GET()


def move(dav, edition, chapter):
    url, document = edition.chapter(chapter)
    offset = edition.offset(chapter)
    context = edition.texts[chapter].encode()[offset:].decode()
    position = dict(chapter=url, document=document, offset=offset, context=context)
    encoded = json.dumps(position, ensure_ascii=False, separators=(",", ":")).encode()
    positions = {sha256(encoded).hexdigest(): position}
    with dav.lock:
        library = json.loads(dav.files[PROGRESS])
        library["books"][edition.key] = positions
        replace(dav, PROGRESS, json.dumps(library, ensure_ascii=False).encode())
    return positions


def recheck(dav):
    configure(dav)
    a, b, _, _, group = seed(dav)
    original = dict(dav.files)
    # Search claims the right author. The actual detail page contradicts it.
    detail = dav.routes["/second/book"]
    dav.routes["/second/book"] = detail.replace(AUTHOR, "另一位作者")
    visits = len(dav.visits)
    switch(dav, a, b, expect=False)
    assert dav.visits[visits:] == ["/second/search", "/second/book"]
    dav.routes["/second/book"] = detail
    body = dav.routes["/second/chapter-5"]
    dav.routes["/second/chapter-5"] = "<article>" + CHAPTER_BODY * 2 + "</article>"
    switch(dav, a, b, expect=False)
    assert dav.files == original
    shelf(dav, a, group)
    phone_state(dav, a, 1, {1: FIRST_NOTE})
    print("PASS contradicted author and duplicate passage left the original untouched")

    dav.routes["/second/chapter-5"] = body
    source(dav, "delete", urls=[a.origin], sync=False)
    assert switch(dav, a, b)["id"] == b.mobile
    phone(dav, "sync")
    move(dav, a, 2)
    phone(dav, "sync")
    dav.site_down = True
    visits = dav.visits.copy()
    review = switch(dav, b, a, cached=True, preview=True)
    assert review["cloud"] and review["matched"] == 2
    assert switch(dav, b, a, cached=True)["id"] == a.mobile
    phone_state(dav, a, 2, {1: FIRST_NOTE})
    assert dav.visits == visits
    print("PASS cached peer progress required confirmation and worked offline after source deletion")


def test(dav):
    configure(dav)
    dav.downloading, dav.duplicate, dav.release, dav.matched = (Event() for _ in range(4))
    dav.returning = False
    dav.RequestHandlerClass = PausedSite
    a, b, _, _, group = seed(dav)
    with ThreadPoolExecutor(max_workers=1) as workers:
        try:
            enqueue(dav, a, 3, 3)
            assert dav.downloading.wait(6)
            assert switch(dav, a, b)["id"] == b.mobile
            phone(dav, "sync")
            dav.returning = True
            result = workers.submit(switch, dav, b, a, manual=3)
            assert dav.matched.wait(8)
            assert not dav.duplicate.wait(.8) and not result.done()
        finally:
            dav.release.set()
        assert result.result(timeout=12)["id"] == a.mobile
    wait(dav, a, "done")
    assert dav.visits.count("/first/chapter-4") == 1, dav.visits
    row = phone(dav, "sync", id=a.mobile)
    assert row["position"]["chapter"] == a.url(3) and row["position"]["offset"] == 0
    print("PASS switch and download shared one response for the same uncached chapter")

    positions = move(dav, b, 5)
    phone(dav, "sync")
    restart()
    plan = switch(dav, a, b, preview=True, cached=True)
    assert plan["cloud"] and plan["matched"] == 5
    switch(dav, a, b, manual=0, expect=False)
    dav.blocked = "/second/chapter-6"
    switch(dav, a, b, expect=False)
    shelf(dav, a, group)
    dav.blocked = ""
    assert switch(dav, a, b)["id"] == b.mobile
    row = phone(dav, "sync", id=b.mobile)
    b.check_anchor(row["position"], 5)
    assert json.loads(dav.files[PROGRESS])["books"][b.key] == positions
    shelf(dav, b, group)
    print("PASS unread peer position required confirmation and survived manual choice, failure and sync")
    phone(dav, "remove", id=b.mobile)
    restart()
    shelf(dav, a, group)
    assert phone(dav, "snapshot", id=a.mobile)["position"]["chapter"] == a.url(3)
    assert not dav.leaks
    print("PASS removal of the active version left the original readable in its pinned group")


if __name__ == "__main__":
    for check in (test, recheck):
        initialize()
        with server(nutstore=True) as dav, reverse(dav.server_port):
            check(dav)
