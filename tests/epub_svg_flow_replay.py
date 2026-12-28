"""Check chapter SVG rendering, cache reuse, legacy indexes and image-free text scans."""
from argparse import ArgumentParser
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from shutil import copy2
from subprocess import run
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image

from epub_resources_replay import check_chapter, make_book, scan_request
from source_replay import request


PLATE = """<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20" viewBox="0 0 40 20">
  <defs><linearGradient id="sea"><stop offset="0" stop-color="#222222"/>
    <stop offset="1" stop-color="#eeeeee"/></linearGradient></defs>
  <rect width="40" height="20" fill="url(#sea)"/>
  <image href="../bird.png" x="15" y="5" width="10" height="10"/>
</svg>"""


def fixture(path, count):
    make_book(path, 1)
    names = ["map%20one.svg"] + [f"chart{i}.dat" for i in range(1, count)]
    pictures = [f"../art/{name}" for name in names]
    targets = pictures + [pictures[0], "../bird.png", "../missing.svg", "../private.svg",
                          "../invalid.svg", "../../outside.svg", "file:///outside.svg"]
    art = "".join(f'<p><img src="{href}" alt="海图"/></p>' for href in targets)
    manifest = "".join(f'<item id="v{i}" href="art/{name}" media-type="image/svg+xml"/>'
                       for i, name in enumerate(names)) + """
    <item id="bird" href="bird.png" media-type="image/png"/>
    <item id="bad" href="invalid.svg" media-type="image/svg+xml"/>
    <item id="missing" href="missing.svg" media-type="image/svg+xml"/>"""
    with ZipFile(BytesIO(path.read_bytes())) as source, ZipFile(path, "w") as output:
        for item in source.infolist():
            data = source.read(item)
            if item.filename == "OPS/book.opf":
                data = data.replace(b"</manifest>", manifest.encode() + b"</manifest>")
            if item.filename == "OPS/text/0.xhtml":
                data = data.replace(b"</body>", art.encode() + b"</body>")
            output.writestr(item, data)
        for name in names:
            output.writestr("OPS/art/" + name.replace("%20", " "), PLATE)
        output.writestr("OPS/private.svg", PLATE)
        output.writestr("OPS/invalid.svg", "<p>bad image</p>")
        bird = BytesIO()
        Image.new("RGB", (32, 32), (255, 255, 255)).save(bird, format="PNG")
        output.writestr("OPS/bird.png", bird.getvalue())
    return {"../bird.png", *pictures[:12]}


def verify(worker, root, count):
    source = root / "inbox/books/art.epub"
    source.parent.mkdir(parents=True)
    expected = fixture(source, count)
    key = sha256(source.read_bytes()).hexdigest()
    url = "local://" + key
    state = root / "state"
    directory = state / "books" / key
    command = [str(worker.resolve()), str(state)]
    added = request(command, "import_local_books", inbox=str(source.parents[1]))
    assert added["result"]["added"] == 1, added
    index = directory / "epub.json"
    saved = json.loads(index.read_bytes())
    assert "OPS/art/map one.svg" in saved["reading_resources"]["svg"]
    scan = json.dumps(scan_request(url, 1)).encode()
    frames = run(command, input=scan, capture_output=True, check=True, timeout=30).stdout
    text = json.loads(frames.splitlines()[0])["result"]
    check_chapter(text, 0)
    assert not text["images"] and not list((directory / "images").glob("*"))
    with ZipFile(source) as book:
        assert b64decode(text["bodyBase64"]) == book.read("OPS/text/0.xhtml")

    # This copy has no adjacent kindle-pages. A missing decoder must leave
    # the original image placeholders, text and footnotes available.
    bare = [str(copy2(worker, root / "kindle-worker")), str(state)]
    fallback = request(bare, "content", source="local-book", url=url + "/0")["result"]
    assert [entry["target"] for entry in fallback.pop("images")] == ["../bird.png"]
    assert fallback == {k: v for k, v in text.items() if k != "images"}

    def read(reader):
        chapter = request(reader, "content", source="local-book", url=url + "/0")["result"]
        images = chapter.pop("images")
        assert chapter == fallback
        assert len(images) == len(expected) and {img["target"] for img in images} == expected, images
        result, pixels = {}, 0
        for img in images:
            target = Path(img["file"])
            assert target.parent == directory / "images"
            with Image.open(target) as bitmap:
                w, h = bitmap.size
                pixels += w * h
                if img["target"] == "../bird.png":
                    assert (w, h) == (32, 32)
                else:
                    assert w <= 1536 and abs(w - 2 * h) <= 1
                    gray = bitmap.convert("L")
                    assert gray.getpixel((w // 2, h // 2)) >= 250
                    assert gray.getpixel((w // 8, h // 2)) + 100 < gray.getpixel((7 * w // 8, h // 2))
            result[img["target"]] = (target, target.stat().st_mtime_ns)
        assert pixels <= 8 * 1024 * 1024
        return result

    first = read(command)
    assert read(bare) == first
    del saved["reading_resources"]["svg"]
    index.write_text(json.dumps(saved))
    assert read(command) == first
    assert frames == run(command, input=scan, capture_output=True, check=True, timeout=30).stdout
    print(f"PASS {count} SVG references, {len(expected)} cached images, unchanged notes, source and text scan")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        for size in (2, 14):
            verify(args.worker, Path(tmp) / str(size), size)
