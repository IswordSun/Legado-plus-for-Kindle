"""Opening feedback on a disposable Android guest, with an intentionally stalled DAV."""
from io import BytesIO
from pathlib import Path
from threading import Event
import time
from PIL import Image

from android_companion_replay import reader_reverse
from android_groups_ui import adb, cards, IMPORTED
from android_reader_spacing import initialize, phone, server, wait_for, text
from android_webdav_guest import Dav
from android_webdav_replay import OTHER_URL, OTHER

OUT = Path(".build/lifecycle-evidence/android-reader-open")


class Slow(Dav):
    def do_GET(self):
        if not self.server.release.is_set():
            self.server.waiting.set()
            self.server.release.wait(5)
        super().do_GET()


def snapshot(name):
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name+".png")).write_bytes(raw)
    return Image.open(BytesIO(raw)).convert("RGB")


def run():
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav, reader_reverse(dav.server_port):
        phone(dav, "connect", auto=True)
        phone(dav, "import", id=OTHER_URL, raw=OTHER)
        dav.release, dav.waiting = Event(), Event()
        dav.release.set()
        dav.RequestHandlerClass = Slow
        for cancel in (True, False):
            _, point = cards(IMPORTED)[IMPORTED]
            scale = adb("shell","settings","get","global","animator_duration_scale").decode().strip()
            dav.waiting.clear()
            try:
                # Slow down only the disposable guest's property animator so
                # that screencap sees the actual book icon unfolding.
                adb("shell","settings","put","global","animator_duration_scale","6" if cancel else "0")
                time.sleep(.5)
                dav.release.clear()
                before = time.monotonic()
                adb("shell", "input", "tap", *point)
                assert dav.waiting.wait(.6), dav.calls[-4:]
                if cancel:
                    moving = snapshot("opening")
                    adb("shell", "input", "keyevent", "4")
                else:
                    adb("shell", "input", "tap", *point)
                    time.sleep(.23)
                    image = snapshot("preview")
                    print("Captured while DAV was stalled at", round(time.monotonic()-before, 3), flush=True)
                    # Account for different status-bar insets and leading whitespace.
                    # Only the actual prose line extends this far right below the title.
                    assert image.crop((300,310,600,530)).convert("L").getextrema()[0] < 80
                    page = wait_for("local fallback", lambda ui: "从星港出发" in text(ui))
                    assert "正在核对" not in text(page)
                    snapshot("ready")
            finally:
                dav.release.set()
                if scale=="null":
                    adb("shell","settings","delete","global","animator_duration_scale")
                else:
                    adb("shell","settings","put","global","animator_duration_scale",scale)
            if cancel:
                time.sleep(1.4)
                cards(IMPORTED)
                snapshot("cancel")
            else:
                adb("shell", "input", "keyevent", "4")
                cards(IMPORTED)
        def width(frame):
            icon = frame.crop((35,115,108,254)).convert("RGB")
            # Exclude the darker book title when status bar insets are small.
            for y in range(icon.height):
                for x in range(icon.width):
                    r,g,b = icon.getpixel((x,y))
                    icon.putpixel((x,y), (255,255,255) if g-r>48 and r<90 else (0,0,0))
            l, _, r, _ = icon.getbbox()
            return r-l
        print("Book icon width during opening and with motion off",width(moving),width(image))
        assert width(moving)<width(image)
        print("PASS local preview, back ignores late callback, double tap opens only one reader")


if __name__ == "__main__":
    run()
