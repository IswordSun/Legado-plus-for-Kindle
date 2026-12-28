"""Import synthetic EPUB, MOBI and AZW3 books into the disposable LegadoLab emulator."""
from hashlib import sha256
from io import BytesIO
import json
from struct import pack, pack_into, unpack_from
from zipfile import ZipFile

from android_groups_replay import initialize
from android_sources_faults import restart
from android_companion_replay import PACKAGE, adb, reverse
from android_formats_guest import FOOTNOTE, FORMATS, NAMES, SECTIONS, make_book
from android_webdav_guest import LIBRARY, QUOTES, server
from android_webdav_replay import phone


def with_description(fmt, text):
    raw = make_book(fmt)
    if not text:
        return raw
    if fmt == "epub":
        buf = BytesIO()
        with ZipFile(BytesIO(raw)) as src, ZipFile(buf, "w") as dst:
            for entry in src.infolist():
                content = src.read(entry)
                if entry.filename == "book.opf":
                    assert content.count(b"</metadata>") == 1
                    dc = f"<dc:description><![CDATA[{text}]]></dc:description>"
                    content = content.replace(b"</metadata>", dc.encode() + b"</metadata>")
                dst.writestr(entry, content)
        return buf.getvalue()

    # Insert EXTH 103 between the generator's MOBI header and title. The
    # first record grows; KF8 indices refer to record numbers, not offsets.
    data = bytearray(raw)
    count, first = unpack_from(">HI", data, 76)
    assert data[first + 16:first + 20] == b"MOBI"
    header = 16 + unpack_from(">I", data, first + 20)[0]
    title = unpack_from(">I", data, first + 84)[0]
    assert title == header and unpack_from(">I", data, first + 128)[0] == 0
    value = text.encode()
    exth = pack(">4s4I", b"EXTH", 20 + len(value), 1, 103, 8 + len(value)) + value
    exth += b"\0" * (-len(exth) % 4)
    pack_into(">I", data, first + 128, 0x40)
    pack_into(">I", data, first + 84, title + len(exth))
    for n in range(1, count):
        position = 78 + 8 * n
        offset = unpack_from(">I", data, position)[0]
        pack_into(">I", data, position, offset + len(exth))
    data[first + title:first + title] = exth
    return bytes(data)


def cases():
    # All EPUB variants intentionally share a title and identical chapter text.
    for fmt in FORMATS:
        expected = f"{NAMES[fmt]}里的一封信。"
        text = "简介：" + expected
        if fmt == "epub":
            text = f"<p>{text}</p><script>隐藏文字</script><p>潮汐&nbsp;与灯塔🌊。</p>"
            expected += "\n潮汐 与灯塔🌊。"
        yield fmt, text, expected
    yield "epub", "", ""
    yield "epub", "海" * 682 + "🌊尾", "海" * 682


def check(dav, key, fmt, expected, state="未读"):
    item = phone(dav, "snapshot", id=key)
    assert item["format"] == fmt and item["name"] == NAMES[fmt], item
    assert item["shelfType"] == "本地" and not item["cloud"] and not item["temporary"], item
    assert item["intro"] == expected and len(item["intro"].encode()) <= 2048, item
    assert item["readingState"] == state, item
    return item


def run(dav):
    phone(dav, "connect", auto=False)
    samples = {}
    for fmt, text, expected in cases():
        raw = with_description(fmt, text)
        key = "local://" + sha256(raw).hexdigest()
        assert key not in samples
        samples[key] = (fmt, expected)
        adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample." + fmt, data=raw)
        phone(dav, "file", id=key, format=fmt)
        item = check(dav, key, fmt, expected)
        assert not item["marks"] and item["position"]["offset"] == 0, item
        doc = phone(dav, "probe", id=key, index=0)["page"]
        assert doc["text"] == ("\n".join(SECTIONS) if fmt == "mobi" else SECTIONS[0]), doc
        assert doc["notes"][0]["text"] == "[1] " + FOOTNOTE and doc["images"], doc
        print("PASS", fmt, len(expected.encode()), "intro bytes, unchanged text, footnote and image", flush=True)

    original = next(iter(samples))
    saved = phone(dav, "edit", id=original, index=1, quote=QUOTES[1], note="校对简介")
    assert saved["position"]["offset"] > 0 and len(saved["marks"]) == 2, saved
    library = json.loads(dav.files[LIBRARY])["books"]
    assert len(library) == len(samples) and all("intro" not in row for row in library.values()), library
    # Verify persisted rows, not just the objects returned by the importer.
    dav.offline = True
    start = len(dav.calls)
    restart()
    for key, (fmt, expected) in samples.items():
        item = check(dav, key, fmt, expected, "在读" if key == original else "未读")
        if key == original:
            assert item["position"] == saved["position"] and item["marks"] == saved["marks"], item
        else:
            assert not item["marks"] and item["position"]["offset"] == 0, item
    assert not dav.calls[start:], dav.calls[start:]
    print("PASS offline restart preserved independent descriptions, reading states, position and marks")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as fixture, reverse(fixture.server_port):
        run(fixture)
