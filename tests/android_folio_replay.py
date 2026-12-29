"""Synthetic PDF and CBZ, disposable Android and three Kindle guests, loopback DAV."""
import argparse
import json
from base64 import b64decode
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo
from zlib import compress, decompress

from PIL import Image, ImageDraw
from android_companion_replay import PACKAGE, adb, reverse
from android_groups_replay import initialize
from android_layout_guest import LayoutSample
from android_webdav_guest import device, server
from android_webdav_replay import phone

OUT = Path(".build/lifecycle-evidence/android-folio")
COLORS = [(155, 40, 20), (14, 106, 73), (19, 54, 147)]


def plate(n):
    image = Image.new("RGB", (400, 600), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 75, 349, 524), fill=COLORS[n])
    draw.text((75, 110), f"Plate {n+1}", fill="white", font_size=38)
    return image


def comic():
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for n in (2, 0, 1):
            page = BytesIO()
            plate(n).save(page, "PNG")
            archive.writestr(ZipInfo("volume/%s.png" % (1, 2, 10)[n]), page.getvalue())
    return buf.getvalue()


def pdf(pages=3, *, to_unicode=None):
    # Two text pages, an image-only scan, two levels of bookmarks.
    def stream(raw, props=b""):
        return b"<< " + props + b" /Length %d >>\nstream\n" % len(raw) + raw + b"\nendstream"

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R /Outlines 11 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 /MediaBox [0 0 400 600] "
        b"/Resources << /Font << /F1 9 0 R >> /XObject << /Scan 10 0 R >> >> >>",
    ]
    for n in range(3):
        objects.append(b"<< /Type /Page /Parent 2 0 R /Contents %d 0 R >>" % (6+n))
    for n in range(2):
        ink = " ".join("%.4f" % (v/255) for v in COLORS[n])
        objects.append(stream((ink+" rg 50 75 300 450 re f BT /F1 36 Tf 1 g 76 460 Td "
                               f"(Harbour {n+1}) Tj ET").encode()))
    objects += [
        stream(b"q 400 0 0 600 0 0 cm /Scan Do Q"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream(compress(plate(2).tobytes()), b"/Type /XObject /Subtype /Image /Width 400 /Height 600 "
               b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode"),
        b"<< /Type /Outlines /First 12 0 R /Last 12 0 R /Count 2 >>",
        b"<< /Title (Harbour) /Dest [3 0 R /Fit] /Parent 11 0 R /First 13 0 R /Last 13 0 R /Count 1 >>",
        b"<< /Title (Scanned plate) /Dest [5 0 R /Fit] /Parent 12 0 R >>",
        b"<< /Title (Harbour Test) /Author (Temporary) >>",
    ]
    if pages > 3:
        refs = b" ".join(b"%d 0 R" % k for k in range(15, 15+pages-3))
        objects[1] = objects[1].replace(b"] /Count 3", b" "+refs+b"] /Count %d" % pages)
        objects.extend([objects[4]] * (pages-3))
    if to_unicode:
        objects[8] = objects[8][:-2] + b"/ToUnicode %d 0 R >>" % (len(objects) + 1)
        objects.append(stream(to_unicode))
    buf = BytesIO()
    buf.write(b"%PDF-1.4\n")
    xref = [b"0000000000 65535 f \n"]
    for number, value in enumerate(objects, 1):
        xref.append(b"%010d 00000 n \n" % buf.tell())
        buf.write(b"%d 0 obj\n" % number + value + b"\nendobj\n")
    start = buf.tell()
    buf.write(b"xref\n0 %d\n" % len(xref) + b"".join(xref))
    buf.write(b"trailer\n<< /Size %d /Root 1 0 R /Info 14 0 R >>\nstartxref\n%d\n" % (len(xref), start) + b"%%EOF\n")
    return buf.getvalue()


def local(dav, fmt, raw, ok=True):
    uid = "local://" + sha256(raw).hexdigest()
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample."+fmt, data=raw)
    result = phone(dav, "file", id=uid, format=fmt, expect=ok)
    if not ok:
        assert "name" not in result and raw not in dav.files.values()
    return uid, result


def check_pixels(frame, n):
    w, h = frame.size
    pixel = frame.convert("RGB").getpixel((w//2, h//2))
    assert max(abs(a-b) for a, b in zip(pixel, COLORS[n])) <= 4, pixel


class Sheets(LayoutSample):
    def __init__(self, guest, fmt, raw, name, helper):
        self.root, self.run = guest.root, guest.run
        self.config, self.progress = guest.config, guest.progress
        self.fmt, self.raw, self.name = fmt, raw, name
        self.url = "local://" + sha256(raw).hexdigest()
        self.spine = self.fixed = (0, 1, 2)
        self.offsets = (0, 0, 0)
        if not self.run(f'test ! -x {self.root}/kindle-pages || echo present'):
            payload = helper.read_bytes()
            assert payload[:6] == b'\x7fELF\x01\x01' and payload[18:20] == b'\x28\x00'
            self.run(f'cd {self.root} && cat > kindle-pages && chmod 500 kindle-pages', payload)

    def inspect(self, toc):
        self.toc = toc
        assert toc["fixedLayout"] and len(toc["chapters"]) == 3
        assert self.run(f"cat {self.root}/state/books/{self.url[8:]}/original.{self.fmt}") == self.raw
        assert [x["url"] for x in toc["chapters"]] == [self.chapter_url(i) for i in self.spine]
        if self.fmt == "pdf":
            assert [(e["name"], e["chapter"], e["depth"]) for e in toc["navigation"]] == [
                ("Harbour", 0, 0), ("Scanned plate", 2, 1)]
        else:
            assert toc["comicLayout"]

    def seed(self):
        self.run(f"cat > {self.root}/inbox/books/{self.name.replace(' ', '_')}.{self.fmt}", self.raw)
        assert self.require("import_local_books", inbox=self.root+"/inbox")["added"] == 1
        self.open_sample()
        self.set_position(1)
        self.sync()
        assert self.require("publish_webdav_books", config=self.config)["uploaded"] == 1


def check(dav, guests, helper, origin, fmt, raw):
    name = "Harbour Test" if fmt == "pdf" else "sample"
    a, b, c = [Sheets(g, fmt, raw, name, helper) for g in guests]

    def mobile(op, **kw):
        return phone(dav, op, id=a.url, **kw)

    if origin == "android":
        uid, reply = local(dav, fmt, raw)
        assert uid == a.url and reply["name"] == name, reply
        a.receive()
    else:
        a.seed()
        assert mobile("sync")["cloud"]
        initial = mobile("open")
        assert initial["position"]["chapter"] == a.chapter_url(1) and initial["temporary"]
        assert not mobile("keep")["temporary"]
    assert raw in dav.files.values()
    phone(dav, "connect", auto=False)
    before = len(dav.calls)
    dav.offline = True
    try:
        for n in a.spine:
            r = mobile("probe", index=n, width=480, height=640)
            page = r["page"]
            assert page["fixed"] and page["first"] == page["last"] == n
            assert [(i["name"], i["chapter"], i["depth"]) for i in r["navigation"]] == [
                (i["name"], i["chapter"], i["depth"]) for i in a.toc["navigation"]]
            image, = page["images"]
            path = Path(image["file"])
            png = adb("exec-out", "run-as", PACKAGE, "cat", str(path))
            (OUT / f"{fmt}-{n}.png").write_bytes(png)
            frame = Image.open(BytesIO(png))
            assert frame.size == (480, 640)
            check_pixels(frame, n)
            if n == 0:
                root = path.parent.parent
                meta = json.loads(adb("exec-out", "run-as", PACKAGE, "cat", str(root/"meta.json")))
                cover = adb("exec-out", "run-as", PACKAGE, "cat", str(root/"reader/cache/covers"/meta["cover"]))
                check_pixels(Image.open(BytesIO(cover)), n)
                assert adb("exec-out", "run-as", PACKAGE, "cat", str(root/("original."+fmt))) == raw
        assert len(dav.calls) == before
    finally:
        dav.offline = False
    phone(dav, "connect", auto=True)
    change = mobile("edit", index=2, bookmarkOnly=True, quote="")
    assert change["position"]["document"] == a.document(2) and change["position"]["offset"] == 0
    b.receive()
    c.receive()
    a.sync()
    for device in (a, b, c):
        device.assert_position(2)
        mark, = device.marks()
        assert mark["chapter"] == a.chapter_url(2) and mark["start"] == mark["end"] == 0
        assert mark["document"] == a.document(2)
        view = dict(width=320, height=480, scale=0, x=0, y=0, crop=False)
        pixels = decompress(b64decode(device.require("fixed_page", url=a.url, index=2, view=view)["raster"]))
        assert len(pixels) == 320*480 and pixels[240*320+160] < 110
    c.set_position(0)
    c.sync()
    again = mobile("open")
    assert again["position"]["chapter"] == a.chapter_url(0) and again["position"]["document"] == a.document(0)
    print("PASS", origin, fmt, "original, metadata, color cover, offline pages, bookmark, two-way resume")


def run(args):
    initialize()
    OUT.mkdir(exist_ok=True, parents=True)
    with ExitStack() as stack:
        dav = stack.enter_context(server(nutstore=True))
        stack.enter_context(reverse(dav.server_port))
        guests = [stack.enter_context(device(p, args.key, args.worker, dav)) for p in args.ports]
        phone(dav, "connect", auto=True)
        for fmt, raw in [("pdf", pdf()), ("cbz", comic())]:
            check(dav, guests, args.worker.parent / "kindle-pages", args.origin, fmt, raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", type=int, nargs=3, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--origin", choices=("pw2", "android"), required=True)
    run(parser.parse_args())
