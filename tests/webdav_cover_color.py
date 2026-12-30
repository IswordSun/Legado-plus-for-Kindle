"""One-time migration of old gray renderer caches, with local books only."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image

from android_covers_replay import COVERS, sample, server, thumbnail
from android_webdav_guest import V1
from webdav_edits_replay import Local, sync


def fixture(kind):
    rgb = Image.new("RGB", (1200, 1800), (200, 0, 100))
    data = BytesIO()
    if kind == "pdf":
        rgb.save(data, "PDF")
        return data.getvalue()
    image = BytesIO()
    rgb.save(image, "PNG")
    with ZipFile(data, "w") as dest:
        if kind == "cbz":
            dest.writestr("page.png", image.getvalue())
        else:
            with ZipFile(BytesIO(sample(20))) as src:
                for name in src.namelist():
                    raw = src.read(name)
                    if name == "map.png":
                        raw = image.getvalue()
                    elif kind == "fixed" and name == "book.opf":
                        raw = raw.replace(b"</metadata>", b'<meta property="rendition:layout">pre-paginated</meta></metadata>')
                        raw = raw.split(b"<spine>")[0] + b'<spine><itemref idref="map"/></spine></package>'
                    dest.writestr(name, raw)
    return data.getvalue()


def check_color(data):
    with Image.open(BytesIO(data)) as image:
        assert image.mode == "RGB", image.mode
        r, g, b = image.getpixel((image.width//2, image.height//2))
        assert abs(r-200) < 5 and g < 5 and abs(b-100) < 5, (r, g, b)


def check(kind, worker, legacy):
    with TemporaryDirectory() as td, server() as dav:
        device = Local(Path(td), worker, dav)
        raw = fixture(kind)
        key = sha256(raw).hexdigest()
        suffix = "epub" if kind == "fixed" else kind
        (device.books / ("sample." + suffix)).write_bytes(raw)
        result = device.require("import_local_books", inbox=str(device.inbox))
        assert result["added"] == 1, result
        row, = device.require("shelf")
        cache = device.state / "reader/cache/covers" / row["coverFile"]
        check_color(cache.read_bytes())
        # Simulate the previous page decoder's cached 8-bit grayscale PNG.
        with Image.open(cache) as image:
            old = image.convert("L")
        old.save(cache, "PNG")
        previous = cache.read_bytes()
        device.worker[0] = str(legacy)
        assert sync(device)["covers"]["published"] == 1
        backup = dav.files[V1 + "shelf_covers_v1.json"]
        gray = json.loads(backup)[key]
        device.worker[0] = str(worker)
        result = sync(device)
        assert result["covers"]["published"] == 1, result
        assert thumbnail(dav, gray)[25] == 0
        assert dav.files[V1 + "shelf_covers_v1.json"] == backup
        check_color(thumbnail(dav, json.loads(dav.files[COVERS])[key]))
        assert cache.read_bytes() == previous
        assert sync(device)["covers"]["published"] == 0
        print("PASS", kind, "color import and gray cache recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", required=True, type=Path)
    parser.add_argument("--legacy", required=True, type=Path)
    args = parser.parse_args()
    for kind in ("cbz", "pdf", "epub", "fixed"):
        check(kind, args.worker.resolve(strict=True), args.legacy.resolve(strict=True))
