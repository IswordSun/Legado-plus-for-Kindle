"""Replay illustrated serials on LegadoLab and four isolated Kindle workers.

Only the loopback fixture and its disposable DAV are used. As in
android_online_replay, only the native reader's edits are simulated by writing
position/annotation files. The workers fetch, cache, parse and sync the books.
"""
import argparse
from base64 import b64encode
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
from struct import pack
import time
from urllib.parse import urlsplit
from zlib import crc32

from android_webdav_guest import catalog_with_positions
from android_online_replay import Edition, KV_NOTE, PHONE_NOTE, QUOTES, Sites, discover
from android_sources_faults import restart
from android_sources_replay import device, initialize, phone, reverse, server, source, sources
from android_webdav_replay import ANNOTATIONS, PACKAGE, adb
from source_chapter_art_replay import ART, ART_B64, make_art
from source_illustrations_replay import fixture, original_text
from source_replay import make_sources


TEXT = ("雨停了。\n远处是港口1。\n海面亮起一盏灯。\n小船靠岸。\n灯塔亮起暖光了。",
        "码头🌊旁有船。\n〔插图〕\n岸边2。\n船只在黎明前靠岸，桥头只剩一盏路灯。")
# Byte positions in the unadorned chapter, before any inserted image rows.
OFFSETS = ((12, 57, 73), (len("码头🌊".encode()), TEXT[1].encode().rindex(b"\n")))
NOTES = ("[1] 避风的港湾。", "[2] 海与陆地交界的地方。")
PANEL, LIGHT = "/html/panel.png", "/html/part/light.bmp"
LIGHT_BYTES = make_art(86, bmp=True)
PICTURES = ((ART_B64, b64encode(LIGHT_BYTES).decode(), ART_B64), (ART_B64, ART_B64))


def padded_png(size):
    # Give a valid, small PNG an exact byte count without changing its pixels.
    chunk = b"tEXtComment\0".ljust(size - len(ART) - 8, b"x")
    return ART[:-12] + pack(">I", len(chunk)-4) + chunk + pack(">I", crc32(chunk)) + ART[-12:]


class IllustratedSite(Sites):
    def do_GET(self):
        site = self.server
        self.routes = site.routes
        path = urlsplit(self.path).path
        if path not in site.images and path not in site.redirects:
            return super().do_GET()
        site.visits.append(path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            site.leaks.append(path)
            return self.reply(403)
        if site.site_down:
            return self.reply(503)
        if path in site.redirects:
            return self.reply(302, Location=site.redirects[path])
        site.requests.append((path, self.headers.get("Referer"), self.headers.get("X-Requested-With")))
        data = b"bad image" if site.damaged and path == LIGHT else site.images[path]
        mime = "image/bmp" if path.endswith(".bmp") else "image/png"
        try:
            self.reply(200, data, **{"Content-Type": mime})
        except (BrokenPipeError, ConnectionResetError):
            if len(data) <= 256 * 1024:
                raise


def configure(dav, base, numbered):
    dav.visits, dav.leaks, dav.requests = [], [], []
    dav.site_down, dav.damaged = False, True
    dav.routes, dav.images, dav.redirects = dict(Sites.routes), {}, {}
    # Reuse the native two-page fixture, including lazy URLs, duplicate art,
    # an excluded tracking pixel and a note outside the selected article.
    spec = fixture(dav, base)
    dav.routes["/html/chapter-1"] = dav.routes.pop("/art/first")
    dav.routes["/html/part/tail"] = dav.routes.pop("/art/part/tail").replace("船上的人回家了", "灯塔亮起暖光了")
    dav.images = {path.replace("/art/", "/html/"): image for path, image in dav.images.items()}
    # The inline image has an empty join. The literal bracketed word in the
    # next paragraph must survive even though it looks like a generated row.
    continuation = "chapter-2_2" if numbered else "part/end"
    panel = "panel.png" if numbered else "../panel.png"
    dav.routes["/html/chapter-2"] = (
        f'<article><p>码头🌊<img src="data:image/png;base64,{ART_B64}">旁有船。</p>'
        f'<p>〔插图〕</p></article><a class="next" href="{continuation}">下一页</a>')
    # There is no following chapter to mark the boundary. Test both styles.
    dav.routes["/html/" + continuation] = (
        '<article><p>岸边<a role="doc-noteref" href="#n">2</a>。</p>'
        f'<img src="{panel}"><p>船只在黎明前靠岸，桥头只剩一盏路灯。</p></article>'
        '<aside id="n" role="doc-footnote">海与陆地交界的地方。</aside>')
    dav.RequestHandlerClass = IllustratedSite
    rule = make_sources(base)[0]
    rule.update(ruleContent=spec["ruleContent"], header='{"X-Requested-With":"artwork"}')
    return rule


def add(dav, rule, prose):
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[rule])
    url = rule["bookSourceUrl"]
    book = Edition(url, sources(dav)[url]["kindleSourceFile"], prose)
    info, toc = discover(dav, book)
    added = phone(dav, "online", action="add", info=info, chapters=toc)["result"]
    assert added["id"] == book.mobile, added
    return book


def note(index):
    offset = TEXT[index].encode().index(str(index+1).encode())
    return dict(start=offset, end=offset+1, text=NOTES[index])


def read_phone(dav, book, index, ready, *, repair=True, offsets=None, refreshed=None):
    row = phone(dav, "online", action="illustrations", id=book.mobile, index=index,
                repair=repair, refresh=refreshed is not None)["result"]
    if refreshed is not None:
        assert row["refreshed"] is refreshed, row
    assert row["text"] == book.texts[index] and row["document"] == book.chapter(index)[1], row
    assert row["roundtrip"], row
    assert row["notes"] == ([note(index)] if offsets is None else []), row
    assert tuple(p["offset"] for p in row["images"]) == (OFFSETS[index] if offsets is None else offsets), row
    assert tuple(p["ready"] for p in row["images"]) == ready, row


def repair_cache(dav, book):
    """Emulate a pre-illustration chapter and then a silently replaced, decodable PNG."""
    assert PACKAGE == "org.legado.plus.lab"
    directory = "app_books/" + sha256(book.mobile.encode()).hexdigest() + ".online"
    prefix = directory + "/" + sha256(book.url(0).encode()).hexdigest()
    text, visual = prefix + ".txt", prefix + ".visual"

    def local(*args, data=None):
        return adb("shell", "-T", "run-as", PACKAGE, *args, data=data)

    def entries():
        return local("ls", "-1", directory).decode().splitlines()

    def prose():
        # An atomic replacement of the same bytes would also be a regression.
        return local("stat", "-c", "%i", text), local("cat", text)

    original = prose()
    assert original[1].endswith(TEXT[0].encode())
    local("rm", visual)
    start = len(dav.visits)
    read_phone(dav, book, 0, (), offsets=(), repair=False)
    assert not dav.visits[start:], dav.visits[start:]
    # Change the second page only and keep the UTF-8 byte count identical.
    pages = ["/html/chapter-1", "/html/part/tail"]
    tail = dav.routes[pages[1]]
    try:
        dav.routes[pages[1]] = tail.replace("小船靠岸", "小船离岸")
        read_phone(dav, book, 0, (), offsets=(), refreshed=False)
        assert dav.visits[start:] == pages, dav.visits[start:]
        assert Path(visual).name not in entries() and prose() == original
    finally:
        dav.routes[pages[1]] = tail
    start = len(dav.visits)
    read_phone(dav, book, 0, (True, True, True), refreshed=True)
    assert dav.visits[start:] == pages, dav.visits[start:]
    assert Path(visual).name in entries() and prose() == original
    print("PASS Android refused changed prose, restored matching metadata and kept the original text file")

    pics = [directory + "/" + f for f in entries() if re.fullmatch(r"[0-9a-f]{64}\.pic", f)]
    panel, = [path for path in pics if local("cat", path) == ART]
    replacement = make_art(114)
    local("tee", panel, data=replacement)
    assert local("cat", panel) == replacement != ART
    start = len(dav.visits)
    read_phone(dav, book, 0, (False, True, False), repair=False)
    assert not dav.visits[start:], dav.visits[start:]
    read_phone(dav, book, 0, (True, True, True))
    assert dav.visits[start:] == [PANEL], dav.visits[start:]
    assert local("cat", panel) == ART and prose() == original
    print("PASS Android detected a swapped PNG and repaired both placements with one image request")


def check_guest_chapter(row, index, damaged=False):
    assert original_text(row) == TEXT[index], (index, row["body"], row.get("imageEdits"))
    edits = row["imageEdits"]

    def original(at):
        return at - sum(e["last"] - e["first"] - len(e["join"].encode())
                        for e in edits if e["last"] <= at)

    assert tuple(original(e["first"]) for e in edits) == OFFSETS[index], edits
    raw = row["body"].encode()
    pics = row["chapterImages"]
    wanted = (0, 2) if damaged else range(len(edits))
    assert [p["base64"] for p in pics] == [PICTURES[index][i] for i in wanted], index
    for pic, i in zip(pics, wanted):
        assert edits[i]["first"] <= pic["start"] < pic["end"] <= edits[i]["last"]
        assert raw[pic["start"]:pic["end"]].decode() == "〔插图〕"
    ref, = row["footnotes"]["references"]
    assert raw[ref["start"]:ref["end"]].decode() == str(index+1), ref
    assert dict(start=original(ref["start"]), end=original(ref["end"]), text=ref["text"]) == note(index), ref
    assert original(raw.index(QUOTES[index].encode())) == TEXT[index].encode().index(QUOTES[index].encode())


def read_guest(guest, book, dav, check_retry):
    args = dict(source=book.source, book_url=book.binding["bookUrl"])
    book.check_toc(guest.require("toc", url=book.binding["tocUrl"], **args))
    for i in range(len(TEXT)):
        key = dict(args, url=book.url(i), toc_url=book.binding["tocUrl"])
        if i == 0:
            key["next"] = book.url(1)
        retry = check_retry and i == 0
        dav.damaged = retry
        row = guest.require("content", **key)
        if retry:
            check_guest_chapter(row, i, damaged=True)
            dav.damaged = False
            row = guest.require("content", **key, refresh=True)
        check_guest_chapter(row, i)
        assert guest.require("content", **key, cached_read=True) == row


def check_dav(dav, book, position, notes):
    book.check_cloud(dav, position)
    marks = json.loads(dav.files[ANNOTATIONS])["books"][book.key]["marks"].values()
    assert len(marks) == 2 * len(notes)
    for i, message in notes.items():
        pair = sorted((r for r in marks if r["chapter"] == book.url(i)), key=lambda r: r["end"])
        bookmark, line = pair
        for mark in pair:
            assert mark["document"] == book.chapter(i)[1] and mark["start"] == book.offset(i), mark
        assert bookmark["end"] == bookmark["start"]
        assert line["quote"] == QUOTES[i] and line["note"] == message
        assert line["end"] == book.offset(i) + len(QUOTES[i].encode())


def check_offline(dav, book, current, missing=0):
    visits, calls = len(dav.visits), len(dav.calls)
    row = phone(dav, "online", action="offline", current=current, images=True, id=book.mobile)["result"]
    assert row["complete"] and not row["error"] and row["checked"] == row["total"] == 2, row
    assert row["readable"] == [0, 1] and row["ready"] == 2 and row["continuous"] == 2-current, row
    assert not row["damaged"] and row["missing"] == row["broken"] == row["unknown"] == 0, row
    assert row["missingImages"] == row["imageChapters"] == missing, row
    assert not dav.visits[visits:] and not dav.calls[calls:], (dav.visits[visits:], dav.calls[calls:])


def offline_batch(dav, book):
    dav.damaged = False
    before = len(dav.visits)
    result = phone(dav, "online", action="download", id=book.mobile, command="enqueue", first=0, last=1)
    deadline = time.monotonic() + 30
    while True:
        task, = result["result"]["tasks"]
        assert task["id"] == book.mobile and time.monotonic() < deadline, task
        if task["state"] not in ("running", "queued"):
            break
        time.sleep(.15)
        result = phone(dav, "online", action="download", command="list")
    assert (task["state"], task["done"], task["missing"], task["failed"]) == ("done", 2, 0, 0), task
    paths = dav.visits[before:]
    assert paths.count(PANEL) == paths.count(LIGHT) == 1, paths
    dav.site_down = True
    before = len(dav.visits)
    restart()
    check_offline(dav, book, 0)
    # Temporarily hide a single cached illustration while both chapters are
    # unreachable. A missing picture must not shorten the readable text run.
    assert PACKAGE == "org.legado.plus.lab"
    folder = "app_books/" + sha256(book.mobile.encode()).hexdigest() + ".online"

    def local(*args):
        return adb("shell", "-T", "run-as", PACKAGE, *args)

    names = local("ls", "-1", folder).decode().splitlines()
    light, = [folder + "/" + name for name in names if re.fullmatch(r"[0-9a-f]{64}\.pic", name)
              and local("cat", folder + "/" + name) == LIGHT_BYTES]
    local("mv", light, light + ".held")
    try:
        check_offline(dav, book, 0, missing=1)
    finally:
        local("mv", light + ".held", light)
    check_offline(dav, book, 1)
    read_phone(dav, book, 0, (True, True, True), repair=False)
    read_phone(dav, book, 1, (True, True), repair=False)
    assert not dav.visits[before:], dav.visits[before:]
    dav.site_down = False
    print("PASS offline check after restart found one lost image, preserved both chapters and made no requests")


def roundtrip(dav, guests, rule, batch=False):
    book = add(dav, rule, TEXT)
    if batch:
        offline_batch(dav, book)
    else:
        check_repair(dav, book)
    sync_and_read(dav, guests, book, batch=batch)


def check_repair(dav, book):
    read_phone(dav, book, 0, (False, False, False), repair=False)
    assert not dav.requests
    read_phone(dav, book, 0, (True, False, True))
    expected = [(PANEL, book.url(0), "artwork"), (LIGHT, book.origin+"/part/tail", "artwork")]
    assert dav.requests == expected, dav.requests
    dav.damaged = False
    read_phone(dav, book, 0, (True, True, True))
    assert dav.requests == expected + [expected[-1]], dav.requests
    assert [p for p in dav.visits if p not in (PANEL, LIGHT)] == [
        "/html/"+p for p in ("search", "book", "toc", "chapter-1", "part/tail")], dav.visits
    repair_cache(dav, book)
    read_phone(dav, book, 1, (True, True))
    print("PASS Android joined pages, retained UTF-8 footnotes and retried only the damaged picture")


def sync_and_read(dav, guests, book, batch=False):
    phone(dav, "sync", id=book.mobile)
    assert not catalog_with_positions(dav)[book.key]["positions"], "repair advanced reading progress"
    notes = {1: PHONE_NOTE}
    edited = phone(dav, "edit", id=book.mobile, index=1, quote=QUOTES[1], note=PHONE_NOTE)
    book.check_phone(edited, 1, notes)
    check_dav(dav, book, 1, notes)
    for i, guest in enumerate(guests):
        guest.sync()
        read_guest(guest, book, dav, check_retry=i == 0)
        book.check_guest(guest, 1, notes)
    print("PASS PW2, KPW3, KV, PW6 projected imageEdits back to the same text, marks and position")

    book.edit_guest(guests[2], 0, KV_NOTE)
    notes[0] = KV_NOTE
    check_dav(dav, book, 0, notes)
    phone(dav, "connect", auto=True, sources=True)
    book.check_phone(phone(dav, "open", id=book.mobile), 0, notes)
    for guest in guests:
        guest.sync()
        book.check_guest(guest, 0, notes)
    print("PASS KV sent its post-image highlight, bookmark and reading position back to Android")

    dav.site_down = True
    start = len(dav.visits)
    restart()
    if batch:
        # The bridge brings HomeActivity to the foreground on every invocation.
        # Leave auto sync enabled through the KV round-trip and cold start, then
        # isolate this measurement from the independent onResume DAV exchange.
        phone(dav, "connect", auto=False, sources=True)
        book.check_phone(phone(dav, "snapshot", id=book.mobile), 0, notes)
        check_offline(dav, book, 0)
        check_dav(dav, book, 0, notes)
        for guest in guests:
            book.check_guest(guest, 0, notes)
        print("PASS offline recheck preserved Android, PW2, KPW3, KV and PW6 positions, bookmarks and notes")
    read_phone(dav, book, 0, (True, True, True))
    read_phone(dav, book, 1, (True, True))
    book.check_phone(phone(dav, "snapshot", id=book.mobile), 0, notes)
    assert not dav.visits[start:], dav.visits[start:]
    dav.site_down = False
    assert not any("/books/" in path.lower() for _, path, _ in dav.calls)
    assert not any(b"panel.png" in data or b"light.bmp" in data for data in dav.files.values())
    print("PASS cached illustrations and anchors survived Android restart with both chapter pages offline")


def limits(dav, base, other):
    # A different loopback port is a different origin, even with the same IP.
    foreign = f"http://127.0.0.1:{other.server_port}/json/foreign.png"
    dav.redirects.update({"/json/local.png": "./panel.png", "/json/away.png": foreign})
    dav.images.update({"/json/panel.png": ART, "/json/large.png": padded_png(256*1024+1),
                       "/json/max.png": padded_png(256*1024), "/json/ninth.png": ART,
                       "/json/a.png": padded_png(192*1024), "/json/b.png": padded_png(192*1024),
                       "/json/c.png": ART})
    # Two unique 192 KiB PNGs use exactly 512 KiB after base64 encoding.
    # Duplicates count toward the placement limit, but not the byte budget.
    cases = (
        ([foreign, "local.png", "away.png", "large.png", "max.png"] + ["local.png"]*4 + ["ninth.png"],
         (True, False, False, True, True, True, True, True)),
        (["a.png", "a.png", "b.png", "c.png"], (True, True, True, False)),
    )
    # Put four placements precisely at the 24,000 UTF-16 window boundary,
    # after a surrogate pair. They must appear only once, on the next slice.
    prose = ("检查插图。\n仍可阅读。", "舟"*23998 + "🌊\n仍可阅读。")
    for i, (urls, _) in enumerate(cases):
        first, last = prose[i].splitlines()
        tags = "".join(f'<img src="{url}">' for url in urls)
        dav.routes[f"/json/chapter-{i+1}"] = {"body": f"<p>{first}</p>{tags}<p>{last}</p>"}
    book = add(dav, make_sources(base)[1], prose)
    for i, (_, ready) in enumerate(cases):
        read_phone(dav, book, i, ready, offsets=(prose[i].encode().index(b"\n"),)*len(ready))
        read_phone(dav, book, i, ready, offsets=(prose[i].encode().index(b"\n"),)*len(ready))
    assert not other.calls and not other.visits, "cross-origin image request"
    assert "/json/ninth.png" not in dav.visits
    assert "/json/c.png" not in dav.visits
    assert dav.visits.count("/json/away.png") == 2  # Neither attempt may contact the target.
    for name in ("local", "panel", "large", "max", "a", "b"):
        assert dav.visits.count(f"/json/{name}.png") == 1, dav.visits
    print("PASS redirects, 8 placements, UTF-16 slice boundary, 256 KiB and 512 KiB limits on reopen")


def run(args):
    assert len(set(args.ports)) == 4
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        base = f"http://127.0.0.1:{dav.server_port}"
        rule = configure(dav, base, args.numbered)
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.soft if i < 3 else args.hard, dav))
                  for i, p in enumerate(args.ports)]
        roundtrip(dav, guests, rule, args.batch)
        other = stack.enter_context(server())
        other.visits, other.leaks, other.site_down = [], [], False
        other.RequestHandlerClass = Sites
        stack.enter_context(reverse(other.server_port))
        limits(dav, base, other)
        assert not dav.leaks and not other.leaks, "DAV credentials sent to the source"
        print("PASS", len(dav.visits), "loopback source requests, no credential leak")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--numbered", action="store_true", help="use chapter-2_2 for the last continuation")
    parser.add_argument("--batch", action="store_true", help="download both chapters before reading on any device")
    parser.add_argument("--ports", type=int, nargs=4, required=True, metavar=("PW2", "KPW3", "KV", "PW6"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--soft", type=Path, required=True)
    parser.add_argument("--hard", type=Path, required=True)
    run(parser.parse_args())
