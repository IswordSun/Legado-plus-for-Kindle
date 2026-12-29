"""Exercise the offline PDF text layer on a disposable Android guest."""
from android_companion_replay import reverse
from android_folio_replay import comic, local, pdf
from android_groups_replay import initialize
from android_webdav_guest import server
from android_webdav_replay import phone


# Helvetica "Harbour" mapped via a PDF text layer. The supplementary
# character before the first 海 forces byte, scalar and UTF-16 offsets to differ.
CMAP = b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Lab-UCS def /CMapType 2 def
1 begincodespacerange <00> <FF> endcodespacerange
6 beginbfchar
<48> <706F>
<61> <D840DC00>
<72> <6D77>
<62> <6E7E>
<6F> <8BFB>
<75> <4E66>
endbfchar
endcmap CMapName currentdict /CMap defineresource pop end end"""


def run():
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        raw = pdf()
        mixed, _ = local(dav, "pdf", raw)
        chinese, _ = local(dav, "pdf", pdf(to_unicode=CMAP))
        scan, _ = local(dav, "pdf", raw.replace(b"Contents 6", b"Contents 8").replace(b"Contents 7", b"Contents 8"))
        long_book, _ = local(dav, "pdf", pdf(132))
        cbz, _ = local(dav, "cbz", comic())
        dav.offline = True
        calls = len(dav.calls)

        def find(uid, query, pages, count, empty, excluded=0, pause=False):
            result = phone(dav, "find", id=uid, query=query, pause=pause)["result"]
            assert result["scanned"] == pages and result["total"] == count, result
            assert result["skipped"] == excluded and result["noText"] == empty, result
            assert result["missing"] == 0 and (not pause or 0 < result["paused"] < pages), result
            assert len(dav.calls) == calls
            return result["hits"]

        hits = find(mixed, "hARBOUR", 3, 2, 1)
        for i, hit in enumerate(hits):
            assert hit["chapter"] == i and hit["start"] == 0 and hit["end"] == 7, hit
            assert f"Harbour {i+1}" in hit["excerpt"] and hit["rects"], hit
        chars = find(mixed, "r", 3, 4, 1)
        assert [h["start"] for h in chars] == [2, 6, 2, 6], chars
        assert chars[0]["rects"] != chars[1]["rects"]
        pair = find(chinese, "海湾", 3, 2, 1)
        for hit in pair:
            assert hit["start"] == 3 and hit["end"] == 5 and hit["byte"] == 7, hit
            assert "灯𠀀海湾" in hit["excerpt"] and hit["rects"], hit
        assert find(chinese, "𠀀", 3, 2, 1)[0]["end"] == 3
        find(mixed, "Plate", 3, 0, 1)
        find(scan, "Harbour", 3, 0, 3)
        find(cbz, "Plate", 3, 0, 0, excluded=3)
        find(long_book, "Harbour", 132, 2, 130, pause=True)
        print("PASS PDF text, CJK and UTF-16, repeated hits, scans, CBZ, resumed 132 pages and offline queries")


if __name__ == "__main__":
    run()
