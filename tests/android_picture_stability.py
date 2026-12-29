"""Hold an illustrated page still while its chapter exceeds the reader bitmap budget."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import time
from zipfile import ZipFile

from PIL import Image
from android_companion_replay import reverse
from android_formats_edges import reset
from android_groups_ui import press, tap
from android_webdav_guest import server
from android_webdav_replay import PACKAGE, adb, phone, verify_emulator

OUT = Path(".build/lifecycle-evidence/android-picture-stability")
TITLE = "插图回归"


def chapter():
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        body, items = [], []
        for i in range(20):
            image = Image.new("RGB", (1220, 900), (35, 64 + i * 7, 220))
            png = BytesIO()
            image.save(png, "PNG")
            z.writestr(f"{i}.png", png.getvalue())
            items.append(f'<item id="i{i}" href="{i}.png" media-type="image/png"/>')
            body.append(f'<p>第 {i+1} 幅，海上的灯塔。</p><p><img src="{i}.png" alt="海"/></p>')
        z.writestr("book.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>灯塔</title></head>'
                   '<body>' + "".join(body) + '</body></html>')
        z.writestr("book.opf", '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:title>{TITLE}</dc:title><dc:identifier id="id">images</dc:identifier><dc:language>zh</dc:language>'
                   '</metadata><manifest><item id="p" href="book.xhtml" media-type="application/xhtml+xml"/>'
                   + "".join(items) + '</manifest><spine><itemref idref="p"/></spine></package>')
    return stream.getvalue()


def sample(label):
    time.sleep(.8)
    samples = []
    for i in range(16):
        data = adb("exec-out", "screencap", "-p")
        im = Image.open(BytesIO(data)).convert("RGB")
        col = [im.getpixel((im.width//2, y)) for y in range(190, im.height-110, 5)]
        blues = [g for r, g, b in col if r < 55 and b > 190]
        samples.append((len(blues), min(blues, default=0), max(blues, default=0)))
        if not i or samples[-1] != samples[0]:
            (OUT / f"{label}-{i}.png").write_bytes(data)
    print(label, len(samples), "frames", set(samples), flush=True)
    assert samples[0][0] > 75 and len(set(samples)) == 1, "picture disappeared on a stationary page"
    return samples[0]


if __name__ == "__main__":
    if not __debug__ or PACKAGE != "org.legado.plus.lab":
        raise RuntimeError("only run on LegadoLab with assertions enabled")
    verify_emulator()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav, reverse(dav.server_port):
        reset(dav)
        raw = chapter()
        uid = "local://" + sha256(raw).hexdigest()
        adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample.epub", data=raw)
        assert phone(dav, "file", id=uid, format="epub")["name"] == TITLE
        press(TITLE)
        time.sleep(2)
        first = sample("opening")
        adb("shell", "input", "tap", "765", "810")
        assert sample("next") != first
        adb("shell", "input", "tap", "66", "810")
        assert sample("back") == first
        print("PASS stationary illustrations, page turn and return")
        adb("shell", "input", "tap", "420", "820")
        tap("设备")
        tap("左右翻页")
        tap("完成")
        before = sample("scroll")
        adb("shell", "input", "swipe", "412", "1370", "412", "256", "600")
        time.sleep(1)
        assert sample("scrolled") != before
        print("PASS scrolling and holding a multi-picture window")
