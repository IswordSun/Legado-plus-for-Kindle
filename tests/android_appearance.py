"""User-visible appearance, reader warmth and system night-mode changes in LegadoLab."""
from io import BytesIO
from pathlib import Path
import time
from PIL import Image
from android_groups_ui import adb, tap, control, press, launch, PACKAGE, IMPORTED
from android_reader_find_ui import wait_for, text
from android_reader_paper import adjusted, near, device, toggle
from android_reader_spacing import setup, readpage

OUT = Path(".build/lifecycle-evidence/android-appearance")


def shot(name, paper=None):
    time.sleep(.5)
    raw=adb("exec-out","screencap","-p")
    (OUT/(name+".png")).write_bytes(raw)
    image=Image.open(BytesIO(raw)).convert("RGB")
    if paper:
        c=image.getpixel((10,355))
        assert near(c,paper), (name,c,paper)
    return image


def system(mode):
    adb("shell","cmd","uimode","night",mode)
    time.sleep(1.3)


def run():
    OUT.mkdir(exist_ok=True,parents=True)
    setup()
    normal=readpage("before-appearance")
    adb("shell","input","keyevent","KEYCODE_BACK")
    control("开源阅读plus")
    shot("forest",(252,251,247))
    tap("我的")
    tap("外观")
    control("跟随系统")
    shot("chooser")
    tap("海盐")
    shot("sea-preview")
    tap("取消")
    control("森系 · 跟随系统")
    tap("外观")
    tap("琥珀")
    tap("深色")
    shot("amber-preview")
    tap("紫藤")
    tap("应用")
    control("紫藤 · 深色")
    shot("profile-dark",(30,25,36))
    tap("书架")
    control("开源阅读plus")
    shot("violet",(30,25,36))
    print("PASS four palettes, preview, cancel and apply dark mode")
    adb("shell","am","force-stop",PACKAGE)
    launch()
    shot("violet-restart",(30,25,36))
    press(IMPORTED)
    control("第一章 湖面")
    shot("reader-dark",(30,25,36))
    tree=device()
    assert not any(x in text(tree).splitlines() for x in ("浅色","深色","跟随系统"))
    toggle(True)
    shot("device-warm-dark")
    tap("完成")
    shot("reader-warm-dark",adjusted((30,25,36)))
    adb("shell","input","keyevent","KEYCODE_BACK")
    tap("我的")
    tap("外观")
    tap("浅色")
    tap("海盐")
    tap("应用")
    control("海盐 · 浅色")
    system("yes")
    shot("day-override",(247,250,254))
    tap("外观")
    tap("跟随系统")
    tap("应用")
    control("海盐 · 跟随系统")
    shot("auto-dark",(20,27,36))
    tap("书架")
    control("开源阅读plus")
    shot("sea-dark",(20,27,36))
    press(IMPORTED)
    control("第一章 湖面")
    shot("auto-reader-dark",adjusted((20,27,36)))
    system("no")
    assert readpage("after-appearance")==normal
    shot("auto-reader-light",adjusted((247,250,254)))
    adb("shell","input","keyevent","KEYCODE_BACK")
    control("开源阅读plus")
    shot("sea-light",(247,250,254))
    print("PASS persistent appearance, light override, live system changes, independent warmth and page layout")


if __name__=="__main__":
    from android_webdav_replay import verify_emulator
    verify_emulator()
    original=adb("shell","cmd","uimode","night").decode().strip().split()[-1]
    assert original in ("auto","yes","no"),original
    try:
        system("no")
        run()
    finally:
        system(original)
