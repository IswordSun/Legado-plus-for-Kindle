"""Simulate a changing serial and two independent download jobs in LegadoLab.

All network traffic is confined to the disposable DAV and book source.
For actual foreground read and bookmark assertions see android_serial_updates_ui.
"""
import time
from urllib.parse import urlsplit

from android_downloads_replay import cache, hold, install, local, path
from android_sources_faults import restart, scopes
from android_sources_replay import initialize, phone, reverse, server


def check(dav, site):
    art, book, _ = install(dav, site)
    shelf = book.mobile
    updates = shelf + "#updates"
    toc = site.routes["/json/toc"]
    original = list(toc["items"])

    def news(i):
        site.routes[path(i)] = {"body": f"港口新章 {i}。"}
        return {"title": f"港口 {i}", "url": path(i)}

    def online(action, **options):
        return phone(dav, "online", action=action, id=shelf, **options)["result"]

    def jobs(command="list", key=shelf, **options):
        rows = phone(dav, "online", action="download", command=command, id=key, **options)["result"]["tasks"]
        assert all(0 <= row["done"] <= row["total"] and row["failed"] >= 0 for row in rows)
        result = {row["id"]: row for row in rows}
        if updates in result:
            assert result[updates]["updates"] and result[updates]["bookId"] == shelf
        return result

    def wait(state, count, key=updates):
        deadline = time.monotonic() + 25
        while True:
            row = jobs()[key]
            if row["state"] not in ("running", "queued"):
                assert (row["state"], row["done"]) == (state, count), row
                return row
            assert time.monotonic() < deadline, row
            time.sleep(.15)

    def unread(record, *chapters):
        assert [urlsplit(url).path for url in record["unread"]] == [path(i) for i in chapters], record

    unread(online("updates"))
    with hold(site, 2) as entered:
        jobs("enqueue", first=1, last=3)
        assert entered.wait(12)
        paused = jobs("pause")[shelf]
        assert paused["state"] == "paused" and paused["done"] == 1
    inserted = [news(i) for i in (21, 22, 23)]
    toc["items"] = [original[2], *inserted, original[1], original[0], *original[3:]]
    snap = online("refresh")
    assert snap["chapter"] == 5
    unread(snap, 21, 22, 23)
    assert online("refresh") == snap
    for invalid in ([], original[1:], original[:1]):
        toc["items"] = invalid
        phone(dav, "online", action="refresh", id=shelf, visible=book.url(1), expect=False)
        assert online("updates") == snap
    print("PASS initial import, repeat, empty and missing visible/saved chapters kept catalogue and unread state")

    # Cache one new chapter without reading. While another book occupies the
    # worker, read A, drop B and insert C. Only C should hit the server.
    online("read", chapter=3)
    with hold(dav, "/html/chapter-1") as entered:
        jobs("enqueue", art.mobile, first=0, last=1)
        assert entered.wait(12)
        assert jobs("updates")[updates]["state"] == "queued"
        unread(online("view", chapter=1), 22, 23)
        toc["items"] = [inserted[0], *original, inserted[2], news(24)]
        unread(online("refresh"), 23, 24)
        site.hits.clear()
        jobs("pause", art.mobile)
    assert wait("done", 2)["total"] == 2
    assert site.hits == [path(24)], site.hits
    assert jobs()[shelf] == paused
    unread(online("updates"), 23, 24)
    restart()
    assert jobs()[shelf] == paused
    assert updates not in jobs("clear", updates)
    assert jobs()[shelf] == paused
    print("PASS queued job reselected unread URLs, skipped warm cache and preserved paused range after restart")

    # The source goes down mid-job. The failed run must neither consume
    # notifications nor attempt to re-fetch unrelated chapters.
    toc["items"] += [news(25), news(26)]
    unread(online("refresh"), 23, 24, 25, 26)
    site.hits.clear()
    site.errors.add(path(25))
    jobs("updates")
    assert wait("failed", 3)["failed"] == 1
    site.errors.clear()
    jobs("resume", updates)
    wait("done", 4)
    assert site.hits == [path(25), path(26), path(25)], site.hits
    local("tee", cache(book, 25), data=b"broken")
    site.hits.clear()
    with hold(site, 25) as entered:
        jobs("updates")
        assert entered.wait(12)
        assert jobs("cancel", updates)[updates]["state"] == "cancelled"
    jobs("resume", updates)
    wait("done", 4)
    assert site.hits == [path(25), path(25)], site.hits
    assert jobs()[shelf] == paused
    print("PASS retry after 503, cache corruption and cancellation only re-fetched missing or broken chapters")

    with hold(dav, "/html/chapter-1") as entered:
        jobs("resume", art.mobile)
        assert entered.wait(12), dav.hits
        assert jobs("updates")[updates]["state"] == "queued"
        site.hits.clear()
        for i in range(22, 26):
            online("view", chapter=i)
        unread(online("updates"))
        jobs("pause", art.mobile)
    assert wait("done", 0)["total"] == 0
    restart()
    assert jobs()[updates]["total"] == 0 and jobs()[shelf] == paused
    assert not site.hits, site.hits
    jobs("resume")
    wait("done", 3, shelf)
    assert site.hits == [path(2), path(3)], site.hits
    toc["items"].reverse()
    unread(online("refresh"))
    print("PASS all read before dispatch made zero requests, original job resumed by URL, reverse order kept read state")

    # A same-size edit must identify the new URL. Changing a title alone
    # must not mark the renamed entry or make old chapter #26 unread again.
    toc["items"][0]["title"] = "修订版卷首"
    toc["items"][1] = news(27)
    unread(online("refresh"), 27)
    site.hits.clear()
    with hold(site, 27) as entered:
        jobs("updates")
        assert entered.wait(12)
        scopes(site, enabled=False)
        assert not phone(site, "online", action="download", command="list")["result"]["tasks"]
    restart()
    assert not phone(site, "online", action="download", command="list")["result"]["tasks"]
    phone(dav, "connect", auto=False, sources=True)
    assert jobs()[updates]["state"] == "paused"
    assert site.hits == [path(27)], site.hits
    jobs("resume", updates)
    wait("done", 1)
    assert site.hits == [path(27), path(27)], site.hits
    unread(online("updates"), 27)
    print("PASS same-size edit identified the sole replacement, account switch interrupted only the old session")
    assert not dav.leaks and not site.leaks and not dav.timeouts and not site.timeouts


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        check(dav, site)
