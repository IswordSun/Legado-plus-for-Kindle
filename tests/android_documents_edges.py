"""Malformed and oversized original files; Android's real system file chooser."""
from hashlib import sha256
from pathlib import Path
import secrets
import time
from PIL import Image

from android_companion_replay import PACKAGE, adb, reverse
from android_covers_ui import pick
from android_groups_replay import initialize
from android_groups_ui import cards, press, tap
from android_illustrated_ui import marker
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server
from android_webdav_replay import phone
from local_documents_replay import html
from local_fb2_replay import fb2, zipped_fb2


OUT = Path(".build/lifecycle-evidence/android-documents")


def invalid(dav):
    before = dict(dav.files)
    def entries():
        return set(adb("shell", "run-as", PACKAGE, "ls", "-A", "app_books").splitlines())
    # The lab flavor includes its own generated shelf before any imports.
    original = entries()
    for fmt, raw in [("fb2", b"<other/>"), ("fbz", zipped_fb2(fb2(), fb2())),
                     ("fbz", zipped_fb2(b" " * (16 * 1024**2 + 1))),
                     ("docx", b"not a document"), ("html", b"<script>ignored</script>"),
                     ("rtf", br"{\rtf1\ansi {unclosed"),
                     ("html", html() + b" " * (16 * 1024**2))]:
        key = "local://" + sha256(raw).hexdigest()
        adb("shell", "-T", "run-as", PACKAGE, "sh", "-c",
            f"'cat > files/sample.{fmt}'", data=raw)
        failed = phone(dav, "file", id=key, format=fmt, expect=False)
        assert "name" not in failed and before == dav.files
        if len(raw) > 16 * 1024**2:
            assert "16 MiB" in failed["status"], failed
    assert entries() == original, entries() ^ original
    print("PASS invalid documents, multi-book FBZ, oversized entry and original, no shelf or DAV residue")


def import_ui(suffix, raw, title, phrase):
    name = "Book-" + secrets.token_hex(3) + suffix
    path = "/sdcard/Download/" + name
    adb("shell", "-T", f"set -C; cat >{path}", data=raw)
    adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + path)
    tap("导入书籍")
    tap("导入本地书")
    pick(name)
    cards(title)
    press(title)
    if suffix == ".FB2.ZIP":
        wait_for(title, lambda ui: "第一章" in text(ui) and "1 / 3 章" in text(ui))
        adb("shell", "input", "tap", "765", "800")
    wait_for(title, lambda ui: phrase in text(ui))
    time.sleep(.6)
    image = OUT / (suffix[1:] + ".png")
    image.write_bytes(adb("exec-out", "screencap", "-p"))
    with Image.open(image) as frame:
        x, y = marker(frame.convert("RGB"), 330)
    adb("shell", "input", "tap", str(x), str(y))
    wait_for("footnote", lambda ui: "题记。" in text(ui) and "关闭" in text(ui))
    (OUT / (suffix[1:] + "-note.png")).write_bytes(adb("exec-out", "screencap", "-p"))
    tap("关闭")
    wait_for(title, lambda ui: phrase in text(ui) and "关闭" not in text(ui))
    adb("shell", "input", "tap", "420", "150")
    tap("书架")
    cards(title)
    assert adb("exec-out", "cat", path) == raw
    print("PASS document picker", suffix, title)


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server() as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False)
        invalid(dav)
        dav.offline = True
        before = len(dav.calls)
        import_ui(".FB2.ZIP", zipped_fb2(fb2()), "夜雨 & 灯", "窗外落雨")
        import_ui(".HTM", html(), "雨中的灯", "窗外落雨")
        assert before == len(dav.calls)
