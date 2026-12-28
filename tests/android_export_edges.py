"""Offline exports on the disposable Android lab. The synthetic source can be stopped independently."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from android_downloads_replay import cache, local
from android_illustrated_replay import LIGHT, TEXT, add, configure
from android_online_replay import PHONE_NOTE, QUOTES, discover
from android_sources_replay import initialize, phone, reverse, server


def serial(dav, site, title=None):
    rule = configure(site, f"http://127.0.0.1:{site.server_port}", False)
    path = "/html/chapter-1"
    site.routes[path] = site.routes[path].replace(
        "<article>", '<article><img src="panel.png"><img src="panel.png">')
    book = add(dav, rule, TEXT)
    if title:
        info, rows = discover(dav, book)
        info["name"] = title
        assert phone(dav, "online", action="add", info=info, chapters=rows)["result"]["id"] == book.mobile
    return book


def check(dav, site):
    book = serial(dav, site)
    folder = str(Path(cache(book, 0)).parent)

    def stash():
        return local("ls", "-1", "cache/offline-export").strip()

    def online(action, **fields):
        return phone(dav, "online", action=action, id=book.mobile, **fields)

    def export(format="epub", expected=True, **fields):
        calls, visits = len(dav.calls), len(site.visits)
        row = online("export", format=format, expect=expected, **fields)
        assert not stash() and not site.visits[visits:] and not dav.calls[calls:]
        if not expected:
            return row["status"]
        result = row["result"]
        data = b64decode(result.pop("data"), validate=True)
        assert len(data) == result["length"] and result["name"].endswith("."+format)
        return result, data

    def inspect(data):
        with ZipFile(BytesIO(data)) as z:
            assert z.testzip() is None
            names = z.namelist()
            assert names[0] == "mimetype" and z.infolist()[0].compress_type == 0
            raw = {n: z.read(n) for n in names if n.endswith((".xml", ".xhtml", ".opf"))}
            for blob in raw.values():
                ET.fromstring(blob)
                for secret in (b"127.0.0.1", b"X-Requested-With", b"app_books/", b"data:image/",
                               b"panel.png", PHONE_NOTE.encode()):
                    assert secret not in blob
            return raw["c0.xhtml"].decode(), raw["book.opf"].decode()

    assert "没有可导出的正文" in export(expected=False)
    doc = online("illustrations", index=0, repair=True)["result"]
    assert doc["text"] == TEXT[0]
    assert [x["offset"] for x in doc["images"]] == [0, 0, 12, 57, 73]
    assert [x["ready"] for x in doc["images"]] == [True, True, True, False, True]
    original = phone(dav, "edit", id=book.mobile, index=0, quote=QUOTES[0], note=PHONE_NOTE)
    site.site_down = True
    result, first = export()
    assert (result["images"], result["missing"], result["exported"], result["total"]) == (4, 1, 1, 2), result
    assert "部分缓存" in result["name"]
    chapter, opf = inspect(first)
    assert chapter[:chapter.index("雨停了")].count("<img ") == 2
    assert chapter.count("〔插图〕") == 1 and "缺图 1 处" in opf and "1 / 2 章" in opf
    assert "InterruptedIOException" in export(expected=False, cancelAfter=1)
    assert export()[1] == first
    print("PASS no empty file, two leading images, missing illustration, partial notice, cancellation and repeatability")

    site.site_down, site.damaged = False, False
    before = len(site.visits)
    online("illustrations", index=0, repair=True)
    assert site.visits[before:] == [LIGHT]
    online("illustrations", index=1, repair=True)
    site.site_down = True
    result, complete = export()
    assert (result["images"], result["missing"], result["exported"], result["unknown"]) == (7, 0, 2, 0), result
    chapter, opf = inspect(complete)
    assert chapter.count("<img ") == 5 and "〔插图〕" not in chapter and "缺图" not in opf
    assert "部分缓存" not in result["name"]
    plain = export("txt")[1].decode()
    assert plain.count("〔插图〕") == 8 and "避风的港湾" in plain and "海与陆地" in plain
    assert PHONE_NOTE not in plain
    assert complete != first
    print("PASS only one missing image re-fetched, complete EPUB and TXT include both notes, no private highlights")

    second = cache(book, 1)
    good = local("cat", second)
    local("tee", second, data=good[:-1])
    partial, _ = export()
    assert partial["exported"] == 1 and "部分缓存" in partial["name"]
    assert local("cat", second) == good[:-1]
    local("tee", second, data=good)
    visual = second[:-4] + ".visual"
    original_sidecar = local("cat", visual)
    local("tee", visual, data=original_sidecar[:-1])
    damaged, _ = export()
    assert damaged["unknown"] == 1 and damaged["exported"] == 2 and damaged["images"] == 5
    local("tee", visual, data=original_sidecar)
    assert export()[1] == complete
    snap = phone(dav, "snapshot", id=book.mobile)
    assert snap["position"] == original["position"] and snap["marks"] == original["marks"]
    print("PASS ignored corrupt chapter, retained text with corrupt sidecar, restored exact export, original marks unchanged")

    # Put valid, difficult text into a legacy cache without any sidecar.
    # The UTF-8 sequence for the wave straddles a 16 KiB chunk boundary.
    raw = ("海"*5461+"🌊<&>\u0001"+"🌊岸<&>"*86000).encode()
    local("tee", second, data=sha256(raw).hexdigest().encode()+raw)
    result, epub = export()
    with ZipFile(BytesIO(epub)) as z:
        docs = [z.read(name) for name in z.namelist() if name.startswith("c") and name.endswith(".xhtml")]
        assert len(docs) > 2 and max(map(len, docs)) < 1024*1024
        letters = "".join("".join(p.itertext()) for d in docs[1:] for p in ET.fromstring(d).iter("{http://www.w3.org/1999/xhtml}p"))
        assert letters == raw.decode().replace("\u0001", "\ufffd")
    assert result["unknown"] == 1
    local("tee", second, data=good)
    toc, = [folder+"/"+n for n in local("ls", "-1", folder).decode().splitlines() if n.endswith(".toc")]
    contents = local("cat", toc)
    local("tee", toc, data=contents[:-1])
    assert "目录已损坏" in export(expected=False)
    assert local("cat", toc) == contents[:-1]
    assert not site.leaks
    print("PASS UTF-8 and XML chunk boundaries, bad catalogue rejected, no network requests or temporary files")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as dav, server() as site, reverse(dav.server_port), reverse(site.server_port):
        check(dav, site)
