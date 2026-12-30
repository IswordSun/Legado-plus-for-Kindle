"""Paste-to-shelf edge cases in LegadoLab. Only a disposable loopback DAV and source are used."""
import json
import re
from urllib.parse import urlsplit

import android_switch_replay as editions
from android_webdav_guest import catalog_with_positions
from android_online_replay import HTML, PHONE_NOTE, QUOTES, Edition, Sites
from android_sources_replay import initialize, phone, reverse, server, source, sources
from android_webdav_guest import Dav, LIBRARY
from source_replay import AUTHOR, BOOK, make_sources
from webdav_replay import binding_id


INVALID = "请输入有效的书籍详情页链接"
UNMATCHED = "没有匹配的已启用书源"
UNAVAILABLE = "无法获取书籍详情或目录"
INTRO = "从一座灯塔寄出的三封信。"
FIRST, SECOND = "LinkLab/first", "LinkLab/second"


class LinkSite(Dav):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/dav/"):
            return super().do_GET()
        dav = self.server
        agent = self.headers.get("User-Agent")
        dav.hits.append((agent, self.path))
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            dav.leaks.append(path)
            return self.reply(403)
        if agent not in (FIRST, SECOND):
            return self.reply(400)
        case = path.rsplit("/", 1)[-1]
        if path.startswith("/book/"):
            title = " " if case == "empty" else BOOK
            body = (f'<h1>{title}</h1><span class="author">{AUTHOR}</span>'
                    f'<p class="intro">{INTRO}</p><a class="toc" href="../toc/{case}?v=1">目录</a>')
        elif path.startswith("/toc/"):
            # A valid title alone cannot win. Another enabled source knows how
            # to read this catalogue. Later both work and the saved one must win.
            broken = case == "missing" or (case == "retry" and agent == dav.broken)
            body = "<p>尚未发布</p>" if broken else "".join(
                f'<div class="chapter"><a class="title" href="/body/{case}/{i}">第{i}封信</a></div>'
                for i in range(1, 4))
        else:
            # Neither a keyword search nor an actual chapter belongs in a preview.
            return self.reply(404)
        self.reply(200, f"<html><body>{body}</body></html>".encode(),
                   **{"Content-Type": "text/html; charset=utf-8"})


def rule(base, key, name, agent, paths):
    entry = make_sources(base)[0]
    entry.update(bookSourceName=name, bookSourceUrl=base + "/" + key,
                 bookUrlPattern=re.escape(base) + "/book/(?:" + paths + ")",
                 header=json.dumps({"User-Agent": agent}))
    entry["ruleBookInfo"]["intro"] = "@css:.intro@text"
    return entry


def reject(dav, text, message, *, offline=False, **options):
    start = len(dav.calls)
    hits = len(dav.hits)
    result = phone(dav, "online", action="link", text=text, confirm=True, expect=False, **options)
    assert message in result["status"], result["status"]
    if offline:
        assert not dav.calls[start:] and not dav.hits[hits:], (dav.calls[start:], dav.hits[hits:])
    return dav.hits[hits:]


def shelf(dav, *expected):
    visible = phone(dav, "folders")["visible"]
    assert sorted(i for i in visible if i.startswith("cloud://")) == sorted(expected), visible


def exercise(dav):
    base = f"http://127.0.0.1:{dav.server_port}"
    dav.RequestHandlerClass = LinkSite
    dav.hits, dav.leaks, dav.broken = [], [], FIRST
    phone(dav, "connect", auto=False, groups=True, sources=True)
    first = rule(base, "first", "A 旧版书库", FIRST, "retry|empty|missing|stale|account")
    second = rule(base, "second", "B 兼容书库", SECOND, "retry")
    source(dav, "import", rules=[first, second])
    imported = sources(dav)
    first_url = first["bookSourceUrl"]
    file = imported[second["bookSourceUrl"]]["kindleSourceFile"]
    url = base + "/book/retry"
    for text in ("无网址的分享文字", "file:///tmp/fake-book.txt", "intent://open?url=" + url,
                 url.replace("://", "://fake:example@"), url + ', {"method":"POST"}',
                 url + "{{key}}", "javascript:open('" + url + "')", url + "#" + "a" * 4096):
        reject(dav, text, INVALID, offline=True)
    # A valid pattern that does not match must suppress the host-only fallback.
    reject(dav, url + "/chapter", UNMATCHED, offline=True)
    source(dav, "enable", urls=[first_url], enabled=False, sync=False)
    reject(dav, base + "/book/stale", UNMATCHED, offline=True)
    source(dav, "enable", urls=[first_url], enabled=True, sync=False)
    shelf(dav)
    print("PASS invalid input, non-matching patterns and disabled sources triggered no HTTP", flush=True)

    empty = reject(dav, base + "/book/empty", UNAVAILABLE)
    assert empty == [(FIRST, "/book/empty")], empty
    missing = reject(dav, base + "/book/missing", UNAVAILABLE)
    assert missing == [(FIRST, "/book/missing"), (FIRST, "/toc/missing?v=1")], missing
    shelf(dav)
    print("PASS empty title and empty catalogue refused before adding any binding", flush=True)

    query = "?from=mobile&ticket=a%2Bb"
    pasted = f"分享《{BOOK}》\n链接：（{url}{query}#catalog）。另见 {base}/book/empty"
    expected = dict(source=file, bookUrl=url + query, tocUrl=base + "/toc/retry?v=1")
    key = binding_id(expected)
    mobile = "cloud://" + key
    start = len(dav.hits)
    preview = phone(dav, "online", action="link", text=pasted)["result"]
    for field, value in dict(expected, id=mobile, sourceName=second["bookSourceName"], name=BOOK,
                             author=AUTHOR, intro=INTRO, chapters=3, onShelf=False).items():
        assert preview[field] == value, preview
    assert sorted(dav.hits[start:]) == sorted((agent, path) for agent in (FIRST, SECOND)
                                             for path in ("/book/retry" + query, "/toc/retry?v=1")), dav.hits[start:]
    shelf(dav)
    saved = phone(dav, "online", action="link", text=pasted, confirm=True)["result"]
    assert saved["added"] and not saved["onShelf"] and saved["id"] == mobile, saved
    shelf(dav, mobile)
    dav.broken = None
    duplicate = phone(dav, "online", action="link", text=url + query + "#other", confirm=True)["result"]
    assert duplicate["onShelf"] and not duplicate["added"] and duplicate["id"] == mobile, duplicate
    assert duplicate["source"] == file and duplicate["bookUrl"] == url + query, duplicate
    shelf(dav, mobile)
    phone(dav, "sync")
    records = catalog_with_positions(dav)
    assert set(records) == {key} and records[key]["binding"] == expected and not records[key]["positions"], records
    print("PASS fallback, relative TOC, query preservation, explicit confirmation and saved source priority", flush=True)

    # A is working again, but failing to re-open B must not create a second
    # binding for the same URL or change the user's selected edition.
    dav.broken = SECOND
    hits = reject(dav, pasted, UNAVAILABLE)
    assert hits == [(SECOND, "/book/retry" + query), (SECOND, "/toc/retry?v=1")], hits
    shelf(dav, mobile)
    phone(dav, "sync")
    assert catalog_with_positions(dav) == records
    dav.broken = None
    print("PASS empty saved-source catalogue did not fall back to another binding", flush=True)

    stale = reject(dav, base + "/book/stale", "书源已停用", disable=True)
    assert stale == [(FIRST, "/book/stale"), (FIRST, "/toc/stale?v=1")], stale
    assert not sources(dav)[first_url]["enabled"]
    shelf(dav, mobile)
    source(dav, "enable", urls=[first_url], enabled=True, sync=False)
    stale = reject(dav, base + "/book/account", "账号已更改", clear=True)
    assert stale == [(FIRST, "/book/account"), (FIRST, "/toc/account?v=1")], stale
    phone(dav, "connect", auto=False, groups=True, sources=True)
    shelf(dav, mobile)
    assert catalog_with_positions(dav) == records
    assert not dav.leaks and all(path.startswith(("/book/", "/toc/")) for _, path in dav.hits), dav.hits
    print("PASS stale previews after source disable and account removal could not add a book or change progress")


def inactive_edition(dav):
    editions.configure(dav)
    first, second, _, _, group = editions.seed(dav)
    assert editions.switch(dav, first, second)["id"] == second.mobile
    second.read_phone(dav, 5)
    editions.edit(dav, second, 5, editions.SECOND_NOTE)

    def snapshot():
        editions.shelf(dav, second, group)
        editions.phone_state(dav, second, 5, {5: editions.SECOND_NOTE})
        editions.cloud_state(dav, first, 1, second)
        editions.editions(dav, first, second, 1, first, second)
        return [json.loads(dav.files[path]) for path in (LIBRARY, editions.ANNOTATIONS, editions.EDITIONS)]

    before = snapshot()
    start = len(dav.visits)
    duplicate = phone(dav, "online", action="link", text=first.binding["bookUrl"] + "#toc", confirm=True)["result"]
    assert duplicate["onShelf"] and not duplicate["added"], duplicate
    assert duplicate["id"] == first.mobile and duplicate["source"] == first.source, duplicate
    assert duplicate["chapters"] == len(first.titles), duplicate
    assert dav.visits[start:] == ["/first/book", "/shared/toc"] and not dav.leaks, dav.visits[start:]
    editions.shelf(dav, second, group)
    phone(dav, "sync", id=second.mobile)
    assert snapshot() == before, "old link changed an edition, position, annotation or selection revision"
    print("PASS pasting inactive A kept B selected, pinned and grouped, with both editions' positions and notes intact")


def restore(dav):
    """Re-adding a removed book must migrate, not reset, a changed catalogue."""
    dav.RequestHandlerClass = Sites
    dav.visits, dav.leaks, dav.site_down = [], [], False
    rule = make_sources(f"http://127.0.0.1:{dav.server_port}")[0]
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[rule])
    origin = rule["bookSourceUrl"]
    book = Edition(origin, sources(dav)[origin]["kindleSourceFile"], HTML)

    def add(count):
        start = len(dav.visits)
        result = phone(dav, "online", action="link", text=origin + "/book#toc", confirm=True)["result"]
        assert result["id"] == book.mobile and result["added"] and result["chapters"] == count, result
        assert dav.visits[start:] == ["/html/book", "/html/toc"], dav.visits

    add(2)
    book.read_phone(dav, 1)
    edited = phone(dav, "edit", id=book.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    book.check_phone(edited, 1, {1: PHONE_NOTE})
    phone(dav, "remove", id=book.mobile)
    shelf(dav)

    class Updated(Sites):
        routes = dict(Sites.routes)
        routes["/html/toc"] = ('<div class="chapter"><a class="title" href="chapter-3">序章</a></div>'
                               + routes["/html/toc"])

    dav.RequestHandlerClass = Updated
    add(3)
    shelf(dav, book.mobile)
    restored = phone(dav, "sync", id=book.mobile)
    book.check_anchor(restored["position"], 1)
    book.check_cloud(dav, 1)
    marks = restored["marks"]
    assert len(marks) == 2 and all(row["index"] == 2 for row in marks), marks
    assert sum(row["bookmark"] for row in marks) == 1 and any(row["note"] == PHONE_NOTE for row in marks)
    assert not dav.leaks
    print("PASS re-adding a removed URL after an insert preserved the chapter, bookmark and note")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        inactive_edition(dav)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        restore(dav)
