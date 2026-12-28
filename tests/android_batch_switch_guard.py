"""Later search pages and damaged linked catalogues must not silently change a binding."""
from hashlib import sha256
from urllib.parse import urlsplit, parse_qs

from android_batch_switch_replay import AUTHOR, BatchSite, TITLES, batch, seed_batch
from android_downloads_replay import local
from android_sources_replay import edited, initialize, phone, reverse, server, sources
from android_switch_replay import FIRST_NOTE, phone_state, restart


class Paged(BatchSite):
    def do_GET(self):
        req = urlsplit(self.path)
        if req.path != "/second/search":
            return super().do_GET()
        params = parse_qs(req.query)
        title, page = params["key"][0], int(params["page"][0])
        self.server.pages.append((title, page))
        if page == 1:
            return super().do_GET()
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            self.server.leaks.append(req.path)
            return self.reply(403)
        body = ""
        if title == TITLES["fresh"]:
            body = (f'<div class="result"><a class="name" href="/second/fresh/other">{title}</a>'
                    f'<span class="author">{AUTHOR}</span></div>')
        self.reply(200, f"<html><body>{body}</body></html>".encode(),
                   **{"Content-Type": "text/html; charset=utf-8"})


def guard(dav):
    cases, _ = seed_batch(dav, ("read", "fresh"))
    a, b = cases["read"]
    dav.RequestHandlerClass = Paged
    dav.pages = []
    rule = sources(dav)[b.origin]
    rule["searchUrl"] += "&page={{page}}"
    edited(dav, rule)
    batch(dav, cases, ["fresh", "read"], ["skipped", "switched"])
    assert dav.pages == [(TITLES[k], p) for k in ("fresh", "read") for p in (1, 2)], dav.pages
    assert not any("/fresh/" in path for path in dav.visits), dav.visits
    phone_state(dav, b, 4, {})
    phone(dav, "sync")
    print("PASS second page exposed another matching edition, unique book alone changed")

    folder = "app_books/" + sha256(a.mobile.encode()).hexdigest() + ".online/"
    name, = (n for n in local("ls", "-1", folder).decode().splitlines() if n.endswith(".toc"))
    toc = folder + name
    data = local("cat", toc)
    assert sha256(data).hexdigest() + ".toc" == name
    local("tee", toc, data=data[:-1])
    restart()
    dav.visits.clear()
    back = {"read": (b, a)}
    try:
        batch(dav, back, ["read"], ["skipped"])
        assert not dav.visits and local("cat", toc) == data[:-1]
        phone_state(dav, b, 4, {})
    finally:
        local("tee", toc, data=data)
    dav.site_down = True
    batch(dav, back, ["read"], ["switched"])
    phone_state(dav, a, 1, {1: FIRST_NOTE})
    assert not dav.visits and not dav.leaks, dav.visits
    print("PASS damaged linked catalogue preserved the selection, offline return used the repaired binding")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as site, reverse(site.server_port):
        guard(site)
