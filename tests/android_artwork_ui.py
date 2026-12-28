"""Check real search, detail and shelf pixels on the disposable LegadoLab AVD.

Only setup and the custom-cover override use the replay bridge. The last
three checks run after removing the emulator's sole route to the fixture.
"""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from android_groups_ui import PACKAGE, adb, cards, control, launch, tap
from android_online_ui import UiSites, wait_cloud
from android_sources_replay import initialize, phone, reverse, server, source, sources
from android_sources_ui import enter
from source_replay import BOOK, make_sources
from webdav_replay import binding_id

OUT = Path(".build/lifecycle-evidence/android-artwork")


@dataclass(frozen=True)
class Jacket:
    width: int
    sky: tuple
    sea: tuple

    def png(self):
        # The moon and lighthouse are off-centre to catch mirrored/cropped art.
        w = self.width
        frame = Image.new("RGB", (w, 600), self.sky)
        draw = ImageDraw.Draw(frame)
        draw.ellipse((w//4-58, 92, w//4+58, 208), fill="#ffedaf")
        x = 2*w//3
        draw.polygon([(x-20, 165), (x+20, 165), (x+38, 396), (x-38, 396)], fill="white")
        draw.rectangle((x-15, 169, x+15, 202), fill="#ffb02c")
        draw.polygon([(x-36, 165), (x, 126), (x+36, 165)], fill="#16223e")
        draw.polygon([(12, 430), (x-51, 360), (w-20, 384), (w, 430)], fill="#16223e")
        draw.rectangle((0, 414, w, 600), fill=self.sea)
        for y in range(445, 558, 25):
            draw.line((w//4-18, y, w//4+18, y), fill="#ffedaf", width=4)
        output = BytesIO()
        frame.save(output, "PNG")
        return output.getvalue()


SEARCH = Jacket(480, (208, 38, 100), (26, 62, 183))
DETAIL = Jacket(360, (90, 35, 164), (7, 151, 164))
CUSTOM = Jacket(360, (0, 0, 0), (255, 255, 255))
SEARCH_PATH = "/html/images/search.png"
DETAIL_PATH = "/html/images/detail.png"


class Site(UiSites):
    images = {SEARCH_PATH: SEARCH.png(), DETAIL_PATH: DETAIL.png()}
    routes = dict(UiSites.routes)
    routes["/html/search"] = routes["/html/search"].replace(
        'href="book"', 'href="stories/book"').replace(
        '</div>', '<img src="./images/search.png"></div>')
    routes["/html/stories/book"] = ('<img class="jacket" src="../images/detail.png">' +
                                    routes["/html/book"].replace('href="toc"', 'href="../toc"'))

    def do_GET(self):
        path = urlsplit(self.path).path
        if path not in self.images:
            return super().do_GET()
        self.server.visits.append(path)
        if self.headers.get("Authorization") or self.headers.get("Cookie"):
            self.server.leaks.append(path)
            return self.reply(403)
        return self.reply(200, self.images[path], **{"Content-Type": "image/png"})


def similar(pixel, expected):
    return all(abs(pixel[i] - expected[i]) <= 12 for i in range(3))


def bounds(image, art):
    # Search in the first third of this AVD's display, where the single hit,
    # details artwork and first shelf tile are rendered. No fixed y coordinate.
    pixels = image.load()
    points = [(x, y) for y in range(0, image.height, 3) for x in range(0, image.width//3, 3)
              if similar(pixels[x, y], art.sky) or similar(pixels[x, y], art.sea)]
    if len(points) < 500:
        return None
    xs, ys = zip(*points)
    w, h = max(xs)-min(xs)+3, max(ys)-min(ys)+3
    if abs(w/h - art.width/600) > .045 or len(points)*9 < w*h*.55:
        return None
    return min(xs), min(ys), w, h


def matches(image, box, art):
    x, y, w, h = box
    samples = [(0.85, 0.15, art.sky), (0.82, 0.85, art.sea),
               (0.25, 0.25, (255, 237, 175)), (0.67, 0.48, (255, 255, 255))]
    if art == CUSTOM:
        # The Kindle-compatible override is a grayscale thumbnail.
        samples[2] = (0.25, 0.25, (235, 235, 235))
    return all(similar(image.getpixel((round(x+a*w), round(y+b*h))), color) for a, b, color in samples)


def expect(name, art, original_box=None):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        raw = adb("exec-out", "screencap", "-p")
        with Image.open(BytesIO(raw)) as image:
            box = original_box or bounds(image, art)
            if box and matches(image, box, art):
                (OUT / f"ui-{name}.png").write_bytes(raw)
                print("PASS", name, "cover and aspect ratio", box, flush=True)
                return box
        time.sleep(.25)
    (OUT / f"ui-{name}-failed.png").write_bytes(raw)
    raise AssertionError((name, "missing or incorrect cover pixels", box))


def browse(dav):
    phone(dav, "connect", auto=True, sources=True)
    html, _ = make_sources(f"http://127.0.0.1:{dav.server_port}")
    html["bookSourceName"] = "海风书屋"
    html["ruleSearch"]["coverUrl"] = "@css:img@src"
    html["ruleBookInfo"].update(coverUrl="@css:.jacket@src", intro="@css:.intro@text")
    source(dav, "import", rules=[html])
    origin = html["bookSourceUrl"]
    binding = dict(source=sources(dav)[origin]["kindleSourceFile"],
                   bookUrl=origin+"/stories/book", tocUrl=origin+"/toc")
    key = binding_id(binding)
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    control("找到 1 本")
    expect("search", SEARCH)
    assert SEARCH_PATH in dav.visits and DETAIL_PATH not in dav.visits, dav.visits
    tap(BOOK)
    control("共 2 章")
    expect("detail", DETAIL)
    assert DETAIL_PATH in dav.visits, dav.visits
    tap("加入书架")
    control("继续阅读")
    wait_cloud(dav, SimpleNamespace(binding=binding, key=key))
    tap("返回搜索结果")
    control("找到 1 本")
    tap("返回发现")
    tap("书架")
    cards(BOOK)
    expect("shelf", DETAIL)
    assert not dav.leaks and not any("/chapter-" in p for p in dav.visits), dav.visits
    return "cloud://" + key


def offline(dav, book):
    launch()
    cards(BOOK)
    box = expect("offline", DETAIL)
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/sample-cover", data=CUSTOM.png())
    assert phone(dav, "cover", id=book, action="choose")["cover"]["custom"]
    expect("custom", CUSTOM, box)
    assert not phone(dav, "cover", id=book, action="reset")["cover"]["custom"]
    expect("restored", DETAIL)


if __name__ == "__main__":
    initialize()
    assert adb("shell", "getprop", "ro.build.version.sdk").strip() == b"35"
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav:
        dav.visits, dav.leaks, dav.site_down = [], [], False
        dav.RequestHandlerClass = Site
        try:
            with reverse(dav.server_port):
                book = browse(dav)
                adb("shell", "am", "force-stop", PACKAGE)
            offline(dav, book)
        finally:
            adb("shell", "am", "force-stop", PACKAGE)
