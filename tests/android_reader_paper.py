"""Validate window white balance, including live preview and restoration."""
from io import BytesIO
import time

from PIL import Image
from android_groups_ui import IMPORTED, PACKAGE, adb, launch, press, tap
from android_reader_spacing import OUT, setup, readpage, wait_for, text, bounds

PAPER = (252, 251, 247)


def adjusted(rgb, strength=50):
    r, g, b = rgb
    return r, round(g*(1-.0016*strength)), round(b*(1-.0048*strength))


def near(actual, expected):
    return max(abs(a-b) for a,b in zip(actual,expected)) <= 2


def snap(name):
    time.sleep(.4)
    raw = adb("exec-out", "screencap", "-p")
    (OUT / (name+".png")).write_bytes(raw)
    return Image.open(BytesIO(raw)).convert("RGB")


def device():
    adb("shell", "input", "tap", "420", "815")
    tap("设备")
    tree = wait_for("reading preferences", lambda ui: "护眼模式" in text(ui))
    assert not any(n.get("text") == "亮度" for n, _ in tree)
    return tree


def toggle(on):
    tap("护眼模式")
    return wait_for("temperature switch", lambda ui: any(n.get("text") == "护眼模式" and
             n.get("checked") == str(on).lower() for n,_ in ui)
             and any(n.get("content-desc") == "色温滑杆" for n,_ in ui) == on)


def temperature(tree):
    bar, = [n for n,_ in tree if n.get("class") == "android.widget.SeekBar"]
    assert bar.get("content-desc") == "色温滑杆"
    return bounds(bar)


def change(tree, end, expected):
    l, t, r, b = temperature(tree)
    adb("shell", "input", "swipe", str((l+r)//2), str((t+b)//2),
        str(r-1 if end else l+1), str((t+b)//2), "420")
    return wait_for("slider", lambda ui: str(expected)+"%" in text(ui).splitlines())


def color(name):
    with Image.open(OUT / (name+".png")) as frame:
        return frame.convert("RGB").getpixel((16, 355))


def run():
    setup()
    original = readpage("normal")
    assert near(color("normal"), PAPER)
    assert "色温" not in text(device()).splitlines()
    tree = toggle(True)
    assert "50%" in text(tree)
    mid = snap("device-on")
    tree = change(tree, False, 0)
    neutral = snap("device-neutral")
    tree = change(tree, True, 100)
    high = snap("device-high")
    # Both the separate sheet and the dimmed reading surface update live.
    for pos in [(16, 200), (45, 1490)]:
        a, b, c = [i.getpixel(pos) for i in (neutral, mid, high)]
        assert a[2] > b[2] > c[2] and abs(a[0]-c[0]) <= 2, (pos, a, b, c)
        assert a[0] > 200, "reading preview is too dim"
    tap("完成")
    assert readpage("warm") == original
    assert near(color("warm"), adjusted(PAPER,100)), color("warm")
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    shelf = snap("shelf-original")
    assert near(shelf.getpixel((16,355)), PAPER)
    press(IMPORTED)
    assert readpage("warm-restart") == original and color("warm-restart") == color("warm")
    assert "100%" in text(device())
    toggle(False)
    snap("device-off")
    tap("完成")
    assert readpage("normal-again") == original and color("normal-again") == color("normal")
    device()
    assert "100%" in text(toggle(True))
    toggle(False)
    tap("完成")
    print("PASS temperature slider, live page and dialog, restart, shelf isolation and restoration")


if __name__ == "__main__":
    run()
