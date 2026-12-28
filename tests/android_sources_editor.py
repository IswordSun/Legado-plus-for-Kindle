"""Edit a real JSON field in the isolated Android UI, then check both copies."""
import json
import shlex
import time

from android_sources_replay import initialize, manifest, phone, source, sources
from android_sources_ui import FIRST, OUT, PACKAGE, adb, control, launch, nodes, reverse, server, snap, tap


def run(dav):
    phone(dav, "connect", sources=True, auto=True, library=False,
          groups=False, stats=False, annotations=False)
    rule = dict(bookSourceUrl=FIRST, bookSourceName="云海书屋", enabled=False,
                vendorOption={"color": "蓝"})
    source(dav, "import", rules=[rule])
    before = manifest(dav)["sources"][FIRST]
    tap("发现")
    tap("书源管理")
    tap(rule["bookSourceName"])
    tap("编辑规则")
    control("书源 JSON")
    (field, point), = [(n, pt) for n, pt in nodes() if n.get("class") == "android.widget.EditText"]
    assert json.loads(field.get("text")) == before
    adb("shell", "input", "tap", *point)
    adb("shell", "input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_MOVE_END")
    adb("shell", "input", "keyevent", "KEYCODE_DEL")
    suffix = ',"ruleContent":{"content":"article"}}'
    adb("shell", "input text " + shlex.quote(suffix))
    expected = dict(before, ruleContent=dict(content="article"))
    snap("editor-save")
    tap("保存")
    control("书源详情")
    end = time.monotonic() + 10
    while time.monotonic() < end and manifest(dav)["sources"][FIRST] != expected:
        time.sleep(.2)
    assert manifest(dav)["sources"][FIRST] == expected
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    assert sources(dav)[FIRST] == expected
    print("PASS JSON editor saved a content rule, retained binding, disabled state and vendor field after restart")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        run(dav)
