"""Exercise the Android shelf and embedded helper on the isolated LegadoLab AVD."""
import os
from pathlib import Path
import time

os.environ['KL_PLUS_LAB'] = '1'
from android_companion_replay import adb, control, verify_emulator, PACKAGE, ENTRY

OUTPUT = Path(__file__).resolve().parent.parent / '.build/lifecycle-evidence/android-plus'


def launch():
    adb('shell', 'am', 'start', '-W', '-n', PACKAGE+'/'+ENTRY)
    control('开源阅读plus')


def tap(text):
    control(text, tap=True)


def snap(name):
    time.sleep(.45)
    (OUTPUT/(name+'.png')).write_bytes(adb('exec-out', 'screencap', '-p'))


def back():
    adb('shell', 'input', 'keyevent', 'BACK')


def exercise():
    verify_emulator()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    launch()
    snap('bookshelf')
    tap('列表视图')
    control('封面视图')
    snap('list')
    tap('封面视图')
    tap('书架排序')
    tap('书名')
    control('书名')
    tap('书架排序')
    tap('最近阅读')
    tap('搜索书架')
    tap('山野手记')
    control('第一章 松针落在纸上')
    back()
    tap('继续阅读')
    control('第一章 松针落在纸上')
    tap('下一章')
    control('第二章 午后的阴面')
    snap('reading')
    back()
    control('继续阅读')
    time.sleep(.6)
    adb('shell', 'am', 'force-stop', PACKAGE)
    launch()
    tap('继续阅读')
    control('第二章 午后的阴面')
    snap('restored')
    tap('目录')
    tap('第一章 松针落在纸上')
    control('1 / 2')
    back()
    tap('发现')
    control('书源管理')
    snap('discover')
    tap('书源助手')
    control('扫描配对码')
    snap('assistant')
    tap('‹  返回开源阅读plus')
    control('书源管理')
    tap('Kindle')
    control('连接 Kindle')
    snap('kindle')
    tap('手动配对')
    control('访问码')
    tap('‹  返回开源阅读plus')
    control('连接 Kindle')
    tap('我的')
    control('阅读偏好')
    snap('mine')
    tap('关于开源阅读plus')
    control('关闭')
    snap('about')
    tap('关闭')
    control('阅读偏好')
    back()
    control('开源阅读plus')
    print('Shelf, reading, restore, four tabs and embedded assistant routes passed.')


if __name__ == '__main__':
    exercise()
