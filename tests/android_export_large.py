"""Large offline exports and account separation on the disposable local AVD."""
import time

from android_downloads_replay import enqueue, install, local, path, tasks
from android_illustrated_replay import padded_png
from android_sources_faults import restart, scopes
from android_sources_replay import initialize, phone, reverse, server


def run(dav, site):
    _, book, info = install(dav, site)
    count = 96
    site.requests, site.damaged = [], False
    toc = [{"name": f"第{i+1}章 岛屿", "url": book.url(i)} for i in range(16384)]
    for i in range(count):
        a, b = f"a{i}.png", f"b{i}.png"
        site.images["/json/"+a] = padded_png(192*1024-2*i)
        site.images["/json/"+b] = padded_png(192*1024-2*i-1)
        site.routes[path(i)] = {"body": f'<p>海上第{i+1}日</p><img src="{a}"><img src="{b}"><p>归帆。</p>'}
    assert sum(len(image) for image in site.images.values()) > 32*1024*1024
    phone(dav, "online", action="add", info=info, chapters=toc[:count])
    enqueue(dav, book, 0, count-1)
    until = time.monotonic()+120
    while True:
        task = tasks(dav)[book.mobile]
        if task["state"] not in ("running", "queued"):
            break
        assert time.monotonic() < until, task
        time.sleep(.75)
    assert task["state"] == "done" and not task["missing"] and not task["failed"], task
    assert len(site.requests) == 2*count, len(site.requests)
    site.site_down = True
    restart()

    def export(account, total, cancel=0):
        logs = [site.hits, dav.hits, site.calls, dav.calls]
        start = [len(log) for log in logs]
        reply = phone(account, "online", action="export", format="epub", id=book.mobile,
                      brief=True, expect=not cancel, cancelAfter=cancel)
        assert [len(log) for log in logs] == start
        assert not local("ls", "-1", "cache/offline-export").strip()
        if cancel:
            assert "InterruptedIOException" in reply["status"], reply
            return
        result = reply["result"]
        assert result["total"] == total and result["exported"] == count, result
        assert "data" not in result and not result["missing"]
        if account is dav:
            assert not result["unknown"] and result["images"] == 2*count, result
            assert sum(map(len, site.images.values())) < result["length"] < 38*1024*1024, result
        else:
            assert result["unknown"] == count and result["images"] == 0 and result["length"] < 1024*1024, result
        print("PASS offline export", result)

    export(dav, count)
    scopes(site, enabled=False)
    export(site, count)
    phone(dav, "connect", auto=False, sources=True)
    phone(dav, "online", action="add", info=info, chapters=toc)
    export(dav, len(toc), cancel=100)
    export(dav, len(toc))
    assert not site.leaks and not dav.leaks
    print("PASS 192 distinct images, account isolation and return, cancellation, sparse 16,384-chapter catalogue")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        run(dav, site)
