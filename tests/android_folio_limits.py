"""Real Android import boundaries; use generated files and an isolated AVD only."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo
from PIL import Image

from android_folio_replay import local, pdf, check_pixels
from android_companion_replay import PACKAGE, adb, reverse
from android_groups_replay import initialize
from android_webdav_guest import server
from android_webdav_replay import phone


def cbz(pages):
    buf, image = BytesIO(), BytesIO()
    Image.new("RGB", (4, 6), (19, 54, 147)).save(image, "PNG")
    with ZipFile(buf, "w") as archive:
        for i in range(pages):
            archive.writestr(ZipInfo(f"p{i}.png"), image.getvalue())
    return buf.getvalue()


def cache(path):
    return {s for s in adb("exec-out", "run-as", PACKAGE, "ls", "-1A", str(path)).decode().splitlines()
            if s.startswith("fxl-") and s.endswith(".png")}


def run():
    initialize()
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        for fmt, fixture in [("pdf", pdf), ("cbz", cbz)]:
            before = adb("exec-out", "run-as", PACKAGE, "ls", "-A", "app_books")
            local(dav, fmt, fixture(16385), ok=False)
            assert before == adb("exec-out", "run-as", PACKAGE, "ls", "-A", "app_books")
            uid, row = local(dav, fmt, fixture(16384))
            assert row["count"] == 16384, row["count"]
            for seq, n in enumerate([16383, 3, 101, 4050, 501, 923, 7956, 8000, 10200, 12888]):
                view = phone(dav, "probe", id=uid, index=n, width=300, height=420)["page"]
                assert view["first"] == view["last"] == n
                file = Path(view["images"][0]["file"])
                png = adb("exec-out", "run-as", PACKAGE, "cat", str(file))
                check_pixels(Image.open(BytesIO(png)), 2)
                items = cache(file.parent)
                assert file.name in items and len(items) == min(seq+1, 8), items
            print("PASS", fmt, "16384 pages, last page, eight-raster cache, rejected 16385")


if __name__ == "__main__":
    run()
