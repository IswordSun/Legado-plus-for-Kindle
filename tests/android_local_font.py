"""Select and import a local Chinese font on the isolated Android lab."""
from pathlib import Path
import secrets
from PIL import Image
from android_covers_ui import pick
from android_groups_ui import PACKAGE, launch, press, tap, IMPORTED, adb
from android_reader_spacing import setup, settings, readpage, wait_for, text, bounds, OUT


def preview(font, filename):
    ui = wait_for(font, lambda tree: "返回排版" in text(tree) and "应用" in text(tree)
                  and any(f"·  {font}  ·" in n.get("text", "") for n, _ in tree))
    box, = [bounds(n) for n, _ in ui if n.get("content-desc") == "排版预览"]
    apply, = [bounds(n) for n, _ in ui if n.get("text") == "应用"]
    path = OUT / (filename + ".png")
    path.write_bytes(adb("exec-out", "screencap", "-p"))
    with Image.open(path) as image:
        return (box, apply), image.crop(box).tobytes()


def page_pixels(name):
    readpage(name)
    with Image.open(OUT / (name + ".png")) as frame:
        # Exclude the clocks and chapter title, retain the actual glyphs.
        return frame.crop((0, 265, frame.width, frame.height-132)).tobytes()


def exercise():
    setup()
    # Start from a visibly different face before importing the same TTF as
    # the bundled default. Saved file IDs must survive a process restart.
    bundled = page_pixels("bundled-font")
    settings()
    tap("正文字体")
    tap("系统默认")
    tap("应用")
    initial = page_pixels("system-font")
    assert bundled != initial
    settings()
    tap("正文字体")
    name = "WenKai-" + secrets.token_hex(3)
    path = "/sdcard/Download/" + name + ".ttf"
    adb("push", str(Path(".build/native-deps/LXGWWenKai-Regular.ttf")), path)
    adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + path)
    tap("导入字体")
    pick(name + ".ttf")
    fixed, ink = preview(name, "font-preview")
    tap("衬线")
    same, serif = preview("衬线", "font-serif")
    assert fixed == same and ink != serif
    tap(name)
    assert preview(name, "font-again") == (fixed, ink)
    print("PASS repeated font previews change glyphs without moving the preview or footer")
    tap("取消")
    assert page_pixels("cancelled-font") == initial
    settings()
    tap("正文字体")
    wait_for("imported font row", lambda ui: name in text(ui))
    (OUT / "font-list.png").write_bytes(adb("exec-out", "screencap", "-p"))
    tap(name)
    tap("应用")
    current = page_pixels("custom-font")
    assert current == bundled and current != initial
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    press(IMPORTED)
    assert page_pixels("restored-font") == current
    print("PASS Chinese font import, cancel, select, apply and process restart")


if __name__ == "__main__":
    exercise()
