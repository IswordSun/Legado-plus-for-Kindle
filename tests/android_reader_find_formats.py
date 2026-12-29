"""Exercise local full-book search on the disposable LegadoLab emulator."""
from hashlib import sha256

from android_groups_replay import initialize
from android_companion_replay import PACKAGE, adb, reverse
from android_formats_edges import fixed
from android_formats_guest import FOOTNOTE, FORMATS, HEADINGS, SECTIONS, make_book
from android_webdav_guest import QUOTES, server
from android_webdav_replay import phone


def add(dav, fmt, raw, chapters):
    key = "local://" + sha256(raw).hexdigest()
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample." + fmt, data=raw)
    reply = phone(dav, "file", id=key, format=fmt)
    assert reply["count"] == chapters and reply["format"] == fmt, reply
    return key


def u16(text):
    return len(text.encode("utf-16-le")) // 2


def find(dav, key, query, chapters, expected=(), *, total=None, skipped=0):
    """expected entries are (chapter, hidden title, visible body, code point index, literal)."""
    pause = chapters > 512
    result = phone(dav, "find", id=key, query=query, pause=pause)["result"]
    if pause:
        assert 0 < result["paused"] <= 512, result
    count = len(expected) if total is None else total
    assert result["scanned"] == chapters and result["missing"] == 0, (query, result)
    assert result["skipped"] == skipped and result["total"] == count, (query, result)
    assert result["kept"] == min(count, 8192), (query, result)
    assert len(result["hits"]) == min(count, 8) == len(expected), (query, result)
    for hit, (chapter, title, body, at, literal) in zip(result["hits"], expected):
        assert body.startswith(literal, at)
        start = u16(body[:at])
        assert (hit["chapter"], hit["start"], hit["end"]) == (
            chapter, start, start + u16(literal)), (query, hit)
        assert hit["byte"] == len((title + body[:at]).encode()), (query, hit)

        # Decode strictly, so a crop inside either half of a surrogate pair fails.
        excerpt = hit["excerpt"]
        encoded = excerpt.encode("utf-16-le")
        left, right = hit["from"], hit["to"]
        assert 0 <= left < right <= u16(excerpt), hit
        assert encoded[2 * left:2 * right].decode("utf-16-le") == literal, hit
        raw = body.replace("\n", " ").encode("utf-16-le")
        pos = 2 * (start - left)
        assert pos >= 0 and raw[pos:pos + len(encoded)] == encoded, hit
    return result["hits"]


def txt_sample():
    # The first 512 chapters fall one hit short of the retained-hit limit.
    # The next batch must keep exactly one more match and still count the rest.
    sections = []
    for n in range(520):
        title = f"第{n + 1}章 仅见于题名\n"
        body = "潮" * (16 if n == 0 else 17) + "。\n"
        if n in (0, 511, 512, 519):
            # Both excerpt boundaries would bisect an emoji without adjustment.
            body += "🌊" + "东" * 19 + "🧭AbA" + "西" * 31 + "🌙。\n"
        if n == 519:
            body += "𠮷野家，aBaBa，Éé。\n"
        sections.append((title, body))
    normalized = "".join(title + body for title, body in sections)
    raw = b"\xff\xfe" + normalized.replace("\n", "\r\n").encode("utf-16-le")
    return sections, raw


def txt_checks(dav, key, sections):
    def at(n, literal, shift=0):
        title, body = sections[n]
        return n, title, body, body.index(literal) + shift, literal

    found = find(dav, key, "🧭aBa", 520, [at(n, "🧭AbA") for n in (0, 511, 512, 519)])
    for hit in found:
        assert hit["excerpt"].startswith("🌊") and hit["excerpt"].endswith("🌙"), hit
    find(dav, key, "aba", 520, [at(n, "AbA") for n in (0, 511, 512, 519)] +
         [at(519, "aBa"), at(519, "aBa", 2)])
    find(dav, key, "é", 520, [at(519, "é")])  # ASCII-only folding.
    find(dav, key, "仅见于题名", 520)
    find(dav, key, "潮潮", 520, [at(0, "潮潮", i) for i in range(8)], total=16 * 520 - 1)
    print("PASS UTF-16LE TXT: 520 chapters, pause/resume, hidden titles, UTF-8 anchors, non-BMP, "
          "ASCII case, overlaps and 8319 matches / 8192 kept", flush=True)


def rich_checks(dav, key, fmt):
    # MOBI 6 packs three logical chapters into a single projected document.
    docs = ("\n".join(SECTIONS),) if fmt == "mobi" else SECTIONS
    for literal in ("潮汐表", "旧地图", QUOTES[1]):
        expected = []
        for index, body in enumerate(docs):
            pos = body.find(literal)
            while pos >= 0:
                expected.append((index, "", body, pos, literal))
                pos = body.find(literal, pos + len(literal))
        hits = find(dav, key, literal, len(docs), expected)
        if fmt == "mobi":
            assert [h["heading"] for h in hits] == ([HEADINGS[1]] if literal == QUOTES[1] else list(HEADINGS)), hits
        for hit in hits:
            assert not any(hidden in hit["excerpt"] for hidden in ("[1]", "航线图", FOOTNOTE)), hit
    for hidden in ("[1]", "航线图", FOOTNOTE):
        find(dav, key, hidden, len(docs))
    # A real render still has the original note, image and hidden spans.
    page = phone(dav, "probe", id=key, index=len(docs) - 1)["page"]
    assert page["text"] == docs[-1], page
    for field, text in (("notes", "[1]"), ("images", "【图片：航线图】"), ("hidden", FOOTNOTE + "↩")):
        spans = [page["text"].encode()[row["start"]:row["end"]].decode() for row in page[field]]
        assert spans == [text] * (3 if fmt == "mobi" else 1), (fmt, field, spans)
    print("PASS", fmt, "visible matches, hidden notes, image placeholders and render offsets", flush=True)


def run(dav):
    phone(dav, "connect", auto=False)
    sections, raw = txt_sample()
    txt = add(dav, "txt", raw, len(sections))
    books = {fmt: add(dav, fmt, make_book(fmt), 1 if fmt == "mobi" else 3) for fmt in FORMATS}
    fixed_key = add(dav, "epub", fixed(), 3)
    for key, index, quote in ((txt, 511, "🧭AbA"), (books["epub"], 1, QUOTES[1])):
        saved = phone(dav, "edit", id=key, index=index, quote=quote, note="搜索前的笔记")
        assert saved["position"]["offset"] > 0 and len(saved["marks"]) == 2, saved

    dav.offline = True
    start = len(dav.calls)
    keys = [txt, *books.values(), fixed_key]
    before = {key: phone(dav, "snapshot", id=key) for key in keys}
    txt_checks(dav, txt, sections)
    for fmt, key in books.items():
        rich_checks(dav, key, fmt)
    find(dav, fixed_key, "图片", 3, skipped=3)
    for key in keys:
        after = phone(dav, "snapshot", id=key)
        for field in ("marks", "position", "readingState", "stats"):
            assert before[key][field] == after[field], (key, field, before[key][field], after[field])
    assert not dav.calls[start:], dav.calls[start:]
    print("PASS fixed pages skipped, no DAV requests, progress, marks and reading statistics unchanged")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as fixture, reverse(fixture.server_port):
        run(fixture)
