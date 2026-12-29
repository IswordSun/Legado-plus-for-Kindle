"""Opening previews must not show folded notes, picture labels or later TOC entries."""
from android_chapter_find import combined_epub
from android_formats_guest import LEADS
from android_progress_excerpts import clean
from android_reader_find_formats import add, u16
from android_companion_replay import reader_reverse
from android_sources_replay import initialize, phone, server
from android_visible_quotes import FIRST, HIDDEN, SECOND, book


def run():
    initialize()
    with server() as dav, reader_reverse(dav.server_port):
        phone(dav,"connect",auto=False)
        key, raw = book(dav)
        shared = add(dav,"epub",combined_epub(),1)
        body = phone(dav,"probe",id=shared,index=0)["page"]["text"]
        dav.offline = True
        start = len(dav.calls)

        def samples(identifier, content, anchors):
            points = [u16(content[:content.index(s)]) for s in anchors]
            return phone(dav,"probe",id=identifier,index=0,openingOffsets=points)["opening"]

        original = phone(dav,"snapshot",id=key)["position"]
        plain = samples(key,raw,[FIRST,HIDDEN,SECOND])
        clean(str(plain))
        assert [s.strip() for s in plain] == [FIRST,SECOND,SECOND], plain
        assert phone(dav,"snapshot",id=key)["position"] == original
        for i, piece in enumerate(samples(shared,body,LEADS)):
            assert piece.strip()==LEADS[i]+"海潮", piece
        assert len(dav.calls)==start, dav.calls[start:]
        print("PASS opening preview omits note text and image fallback, respects three TOC stops and UTF-16, no network")


if __name__ == "__main__":
    run()
