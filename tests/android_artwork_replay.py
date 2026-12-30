"""Original website art on a private loopback DAV, Android and four ARM workers."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

from PIL import Image

from android_artwork_ui import DETAIL, SEARCH
from android_covers_replay import Edition as Cover, thumbnail
from android_online_replay import HTML, JSON, Edition, Sites, discover
from android_sources_replay import device, initialize, phone, reverse, server, source, sources
from android_webdav_replay import LIBRARY
from source_replay import KEYWORD, make_sources
from webdav_replay import COVERS, THUMBNAILS


class Artwork(Sites):
    routes = dict(Sites.routes)
    routes["/html/search"] = routes["/html/search"].replace(
        "</div>", '<img data-src="./search.png"></div>')
    routes["/html/deep/view"] = (
        '<img class="jacket" src="../poster.png?ticket=preview-only">' +
        routes["/html/book"].replace('href="toc"', 'href="../toc"'))

    def do_GET(self):
        path = urlsplit(self.path).path
        if path not in ("/html/poster.png", "/html/search.png", "/html/book"):
            return super().do_GET()
        self.server.visits.append(path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            self.server.leaks.append(path)
            return self.reply(403)
        if path == "/html/book":
            return self.reply(302, Location="./deep/view")
        if path == "/html/search.png":
            return self.reply(200, SEARCH.png())
        assert self.path.endswith("?ticket=preview-only")
        return self.reply(200, DETAIL.png(), **{"Content-Type": "image/png"})


def key(edition):
    return sha256(("online-cover-v1:" + edition.key).encode()).hexdigest()


def check_art(dav, edition, art):
    digest = json.loads(dav.files[COVERS])[key(edition)]
    data = thumbnail(dav, digest)
    with Image.open(BytesIO(data)) as decoded:
        assert decoded.mode == "L" and abs(decoded.width/decoded.height - art.width/600) < .01
        for y, color in ((.12, art.sky), (.88, art.sea)):
            gray = sum(c * w for c, w in zip(color, (77, 150, 29))) >> 8
            assert abs(decoded.getpixel((int(.9*decoded.width), int(y*decoded.height))) - gray) <= 1
    return Cover(edition.mobile, edition.key, digest, "")


def verify_guest(dav, guest, cover, own=None):
    row, = [b for b in guest.require("shelf") if b["bindingId"] == cover.key]
    name, data = own or (cover.original[:32] + ".png", thumbnail(dav, cover.original))
    assert row["coverFile"] == name, row
    assert guest.run(f"cat {guest.root}/state/reader/cache/covers/{name}") == data


def exchange(dav, guests):
    pw2, pw3, kv, pw6 = guests
    html, api = make_sources(f"http://127.0.0.1:{dav.server_port}")
    html["ruleSearch"]["coverUrl"] = "@css:img@data-src"
    html["ruleBookInfo"]["coverUrl"] = "@css:.jacket@src"
    phone(dav, "connect", auto=False, sources=True)
    source(dav, "import", rules=[html])
    site = html["bookSourceUrl"]
    first = Edition(site, sources(dav)[site]["kindleSourceFile"], HTML)
    info, chapters = discover(dav, first)
    assert info["coverUrl"] == site+"/poster.png?ticket=preview-only", info
    assert info["coverFallback"] == site+"/search.png", info
    phone(dav, "online", action="add", info=info, chapters=chapters)
    # Add does not wait for artwork. Sync only transfers a completed local preview.
    until = time.monotonic()+12
    while True:
        phone(dav, "sync", id=first.mobile)
        if key(first) in json.loads(dav.files.get(COVERS, b"{}")):
            break
        assert time.monotonic() < until, (dav.visits, dav.calls[-10:])
        time.sleep(.2)
    assert dav.visits.count("/html/poster.png") == 1 and "/html/search.png" not in dav.visits
    assert json.loads(dav.files[LIBRARY])["books"][first.key]["binding"] == first.binding
    first_cover = check_art(dav, first, DETAIL)
    first_cover.verify_android(dav)
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        verify_guest(dav, guest, first_cover)
    print("PASS redirected Android detail, one download, four byte-identical grayscale previews")

    name, = pw6.require("import", sources=[api])["files"]
    second = Edition(api["bookSourceUrl"], name, JSON)
    hit, = pw6.require("search", source=name, key=KEYWORD, page=1)
    detail = pw6.require("detail", source=name, url=hit["bookUrl"])
    # Seed a genuine website image in the same local cache the Kindle UI uses.
    data = SEARCH.png()
    name_on_disk = sha256(data).hexdigest()[:32]+".png"
    directory = f"{pw6.root}/state/reader/cache/covers"
    pw6.run(f"mkdir -p {directory} && cat > {directory}/{name_on_disk}", data)
    pw6.require("add_book", book=dict(detail, source=name, coverFile=name_on_disk))
    assert not pw6.sync().get("coversFailed")
    second_cover = check_art(dav, second, SEARCH)
    assert first_cover.original != second_cover.original
    before = list(dav.visits)
    assert phone(dav, "sync", id=second.mobile)["cloud"]
    second_cover.verify_android(dav)
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        verify_guest(dav, guest, first_cover)
        verify_guest(dav, guest, second_cover, (name_on_disk, data) if guest is pw6 else None)
    print("PASS Kindle original reached Android without opening the book, two same-title sources stayed separate")

    edit = Cover(first.binding["bookUrl"], first.key, first_cover.original, "")
    edit.kindle(kv, 61)
    change = edit.edit(dav)
    phone(dav, "sync", id=first.mobile)
    first_cover.verify_android(dav, change["value"], change["revision"])
    first_cover.android(dav, "reset")
    phone(dav, "sync", id=first.mobile)
    first_cover.verify_android(dav, revision=change["revision"]+1)
    for guest in guests:
        assert not guest.sync().get("coversFailed")
        verify_guest(dav, guest, first_cover)
    assert not dav.leaks and before == dav.visits
    assert not any(b"preview-only" in value for value in dav.files.values())
    assert not any("/chapter-" in p for p in dav.visits)
    start = len(dav.calls)
    phone(dav, "sync", id=first.mobile)
    assert not pw2.sync().get("coversFailed")
    assert not any(path.startswith(THUMBNAILS) and path.endswith(".png") for _, path, _ in dav.calls[start:])
    print("PASS custom edit then reset, no site ticket on DAV, no chapter requests or repeat thumbnail transfer")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", type=int, nargs=4, required=True)
    for name in ("key", "soft", "hard"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    assert len(set(args.ports)) == 4
    initialize()
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        dav.leaks, dav.visits, dav.site_down = [], [], False
        dav.RequestHandlerClass = Artwork
        stack.enter_context(reverse(dav.server_port))
        devices = [stack.enter_context(device(port, args.key, args.soft if i < 3 else args.hard, dav))
                   for i, port in enumerate(args.ports)]
        exchange(dav, devices)
