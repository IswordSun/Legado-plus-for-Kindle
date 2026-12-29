"""Both valid extremes must remain operable on a narrow Android screen."""
from android_groups_replay import initialize, phone, server
from android_groups_ui import IMPORTED, adb, cards, press, tap
from android_reader_themes_ui import KEY, OUT, RAW, body, panel, snap


def run(lab):
    phone(lab, "import", id=KEY, raw=RAW, local=True)
    assert phone(lab, "themes", limits=True)["result"]["slots"] == [42, 12, None]
    press(IMPORTED)
    adb("shell", "wm", "size", "640x1430")
    initial, _ = body("narrow-original")
    for slot, size, font in [(1, 42, "等宽"), (2, 12, "系统默认")]:
        adb("shell", "input", "tap", "320", "715")
        tap("阅读排版")
        tap(f"自定义 {slot}")
        panel(f"自定义 {slot}", size, font)
        snap(f"narrow-preview-{size}")
        tap("应用")
        box, _ = body(f"narrow-body-{size}")
        w = box[2] - box[0]
        assert w >= size * 5 * 2, (box, size)
        assert (box[0] > initial[0]) == (slot == 1), box
        print(f"PASS {size} sp applied on a 320 dp screen, readable width {w} px", flush=True)
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    adb("shell", "wm", "size", "840x1640")
    cards(IMPORTED)
    saved = phone(lab, "themes")["result"]
    assert saved["size"] == 12 and saved["slots"] == [42, 12, None]
    assert not lab.calls


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    try:
        assert adb("shell","wm","density").strip().endswith(b"320")
        with server(nutstore=True) as fixture:
            run(fixture)
    finally:
        adb("shell", "wm", "size", "840x1640")
