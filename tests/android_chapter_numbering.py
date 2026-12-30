"""Android EPUB display ordinals must not change the stored reading anchors."""
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_groups_replay import initialize, phone
from android_groups_ui import press, tap
from android_page_turn_ui import touch
from android_reader_find_formats import add
from android_reader_find_ui import text, wait_for
from android_webdav_guest import server


def sparse_epub():
    titles = ("扉页", "海港", "海港续篇", "归来")
    def body(fmt, index):
        return f'<p>沿岸漫步。{titles[index]}测试文字。</p>'

    stream = BytesIO()
    with patch.object(formats, "HEADINGS", titles), patch.object(formats, "section", body):
        raw = formats.make_book("epub")
    with ZipFile(BytesIO(raw)) as src, ZipFile(stream, "w") as dst:
        for entry in src.infolist():
            data = src.read(entry)
            if entry.filename == "nav.xhtml":
                for i in (0, 2):
                    link = f'<li><a href="c{i}.xhtml">{titles[i]}</a></li>'.encode()
                    assert data.count(link) == 1
                    data = data.replace(link, b"")
            dst.writestr(entry, data)
    return stream.getvalue(), titles


def main():
    initialize()
    with server() as dav, reader_reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        raw, titles = sparse_epub()
        key = add(dav, "epub", raw, len(titles))
        for index, number in enumerate((0, 1, 1, 2)):
            quote = titles[index] + "测试文字"
            raw_text = phone(dav, "probe", id=key, index=index)["page"]["text"]
            phone(dav, "edit", id=key, index=index, quote=quote)
            anchor = phone(dav, "snapshot", id=key)["position"]
            assert anchor["chapter"] == f"{key}/{index}"
            assert anchor["offset"] == len(raw_text[:raw_text.index(quote)].encode())
            press(formats.NAMES["epub"])
            ui = wait_for(quote, lambda t: quote in text(t) and " 页" in text(t))
            label = f"{number} / 2 章"
            if number:
                assert label in text(ui), text(ui)
                if index in (1, 2):
                    assert f"{index} / 2 页" in text(ui), text(ui)
                if index == 2:
                    assert titles[1] in text(ui).splitlines(), text(ui)
            else:
                assert " 章" not in text(ui) and "·  " not in text(ui), text(ui)
            touch()
            tap("书架")
        print("PASS unnumbered front matter, continuation and last chapter retain original anchors")


if __name__ == "__main__":
    main()
