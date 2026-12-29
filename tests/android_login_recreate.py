"""Destroy the calling activity during an isolated website login on LegadoLab."""
from collections import Counter
import time

from android_groups_ui import ENTRY, PACKAGE, adb, control, nodes, phone, tap, verify_emulator
from android_login_resume import Expiring, fixture, initialize, reverse, server, source
from android_sources_ui import enter
from source_replay import BOOK


def destroyed(caller):
    lines = adb("logcat", "-b", "events", "-d", "-s", "wm_on_destroy_called").splitlines()
    return sum(("org.legado.plus."+caller).encode() in line for line in lines)


def prompt(label, caller="HomeActivity"):
    before = destroyed(caller)
    tap(label)
    control("完成")
    until = time.monotonic()+5
    while destroyed(caller) <= before:
        assert time.monotonic() < until, caller+" was not destroyed"
        time.sleep(.2)
    print("Verified", caller, "destruction")


def confirm(dav):
    old = dav.signed
    adb("shell", "input", "tap", "420", "400")
    time.sleep(1)
    assert dav.signed == old+1
    tap("完成")


def begin(dav):
    rules = fixture(dav)
    dav.RequestHandlerClass = Expiring
    dav.hits = Counter()
    dav.required = {"/html/search": 1, "/html/book": 2, "/html/toc": 3}
    source(dav, "import", rules=list(rules))
    tap("发现")
    tap("在线搜书")
    enter("书名或作者", "beacon")
    tap("搜索")
    control("海港手记")


def exercise(dav):
    begin(dav)
    prompt("登录后重试")
    tap("取消")
    control("登录后重试")
    control("海港手记")
    assert not dav.signed and dav.hits["/html/search"] == 1
    prompt("登录后重试")
    confirm(dav)
    control("找到 2 本")
    assert dav.hits["/json/search"] == 1 and dav.hits["/html/search"] == 2
    print("PASS cancel, restore and retry one source after caller recreation")
    tap(BOOK)
    prompt("登录后继续")
    confirm(dav)
    prompt("登录后继续")
    confirm(dav)
    control("共 2 章")
    tap("返回搜索结果")
    control("找到 2 本")
    assert dav.hits["/html/book"] == dav.hits["/html/toc"] == 2
    assert dav.hits["/json/search"] == 1 and dav.hits["/html/search"] == 2
    assert not dav.leaks and not dav.files
    print("PASS independent detail and TOC recovery with no duplicate reads")


def no_replay(dav):
    control("在线搜书")
    labels = {n.get("text") for n, _ in nodes()}
    assert not {"beacon", "海港手记", BOOK}.intersection(labels), labels
    assert dav.hits["/html/search"] == dav.hits["/json/search"] == 1
    assert not dav.leaks


def changed_owner(dav):
    begin(dav)
    prompt("登录后重试")
    # Another screen configures a new owner while login is in the background.
    with server(nutstore=True) as other, reverse(other.server_port):
        # The standard launcher brings the existing WebView back to the front.
        # Use NEW_TASK | MULTIPLE_TASK for the second reader window.
        adb("shell", "am", "start", "-W", "-f", "0x18000000", "-n", f"{PACKAGE}/{ENTRY}")
        control("开源阅读plus")
        phone(other, "connect", auto=False)
        adb("shell", "input", "keyevent", "BACK")
        control("书源或账号已变化，请重新打开")
        tap("取消")
        no_replay(dav)
        assert dav.opened == 1 and not dav.signed
        print("PASS owner switch invalidates the old login and results")


def lost_process(dav):
    begin(dav)
    prompt("登录后重试")
    pid = adb("shell", "pidof", PACKAGE).strip()
    adb("shell", "input", "keyevent", "HOME")
    time.sleep(2)
    adb("shell", "am", "kill", PACKAGE)
    time.sleep(1)
    # Match initialize()'s base intent so Android resumes the task's login activity.
    adb("shell", "am", "start", "-W", "--activity-single-top", "-n", f"{PACKAGE}/{ENTRY}")
    assert adb("shell", "pidof", PACKAGE).strip() != pid
    control("完成")
    confirm(dav)
    no_replay(dav)
    print("PASS lost process cannot automatically send the old query")


def check(case):
    verify_emulator()
    assert adb("shell", "settings", "get", "global", "always_finish_activities").strip() == b"1", (
        "Enable Don't keep activities in the disposable AVD's Developer options UI")
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        case(dav)


if __name__ == "__main__":
    for case in (exercise, changed_owner, lost_process):
        check(case)
