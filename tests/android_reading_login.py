"""Keep reading and offline retries bound to the original book after UI destruction."""
from android_login_recreate import begin, check, confirm, prompt
from android_groups_ui import ENTRY, PACKAGE, adb, control, tap
from source_replay import BOOK, CHAPTERS


def detail(dav):
    begin(dav)
    dav.required = {"/html/search": 1, "/html/chapter-1": 2, "/html/chapter-2": 3}
    prompt("登录后重试")
    confirm(dav)
    tap(BOOK)
    tap("加入书架")


def reading(dav):
    detail(dav)
    tap(CHAPTERS[0][0])
    prompt("登录后继续", "BookActivity")
    tap("取消")
    control("登录后继续")
    assert dav.hits["/html/chapter-1"] == 1, dav.hits
    prompt("登录后继续", "BookActivity")
    confirm(dav)
    control(CHAPTERS[0][0])
    assert dav.hits["/html/chapter-1"] == 2, dav.hits
    print("PASS opening chapter after cancellation and second login", dav.hits)
    adb("shell", "input", "tap", "760", "800")
    prompt("登录后继续", "BookActivity")
    tap("取消")
    control(CHAPTERS[0][0])
    control("登录后继续")
    assert dav.hits["/html/chapter-2"] == 1, dav.hits
    prompt("登录后继续", "BookActivity")
    confirm(dav)
    control(CHAPTERS[1][0])
    assert dav.hits["/html/chapter-1"] == dav.hits["/html/chapter-2"] == 2, dav.hits
    assert not dav.leaks and not dav.files
    print("PASS canceled turn keeps old page and success retries one turn", dav.hits)


def start_download(dav, reader=False):
    detail(dav)
    dav.required = {"/html/chapter-2": 2}
    if reader:
        tap(CHAPTERS[0][0])
        control("1 / 2 章  ·  1 / 1 页")
        adb("shell", "input", "tap", "420", "820")
    tap("离线下载")
    tap("整本书")
    tap("开始下载")


def download(dav, reader=False):
    start_download(dav, reader)
    caller = "BookActivity" if reader else "HomeActivity"
    prompt(BOOK+"，登录续传", caller)
    tap("取消")
    control(BOOK+"，登录续传")
    assert dav.hits["/html/chapter-2"] == 1, dav.hits
    prompt(BOOK+"，登录续传", caller)
    confirm(dav)
    control(BOOK+"，清除记录")
    control("已完成")
    assert dav.hits["/html/chapter-1"] == 1 and dav.hits["/html/chapter-2"] == 2, dav.hits
    assert not dav.leaks and not dav.files
    tap("关闭")
    control("1 / 2 章  ·  1 / 1 页" if reader else "共 2 章")
    assert dav.hits["/html/book"] == dav.hits["/html/toc"] == 1
    print("PASS", caller, "only missing chapter downloaded after login", dav.hits)


def reader_download(dav):
    download(dav, reader=True)


def removed(dav):
    start_download(dav)
    prompt(BOOK+"，登录续传")
    # A second window removes the task before the first one finishes logging in.
    adb("shell", "am", "start", "-W", "-f", "0x18000000", "-n", f"{PACKAGE}/{ENTRY}")
    tap("发现")
    tap("下载任务")
    tap(BOOK+"，清除记录")
    control("还没有下载任务\n打开在线书籍，选择「离线下载」")
    tap("关闭")
    tap("书架")
    adb("shell", "input", "keyevent", "BACK")
    control("完成")
    confirm(dav)
    control("关闭")
    tap("关闭")
    control("共 2 章")
    assert dav.hits["/html/chapter-2"] == 1, dav.hits
    assert not dav.leaks and not dav.files
    print("PASS removed task not restarted by successful login", dav.hits)


if __name__ == "__main__":
    for case in (reading, download, reader_download, removed):
        check(case)
