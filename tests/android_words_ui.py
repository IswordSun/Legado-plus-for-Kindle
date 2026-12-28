"""Offline dictionary management and vocabulary review on disposable LegadoLab.

Only the first dictionary is seeded through the bridge. The second is a unique
generated document selected by its exact name in the Android document picker.
"""
import argparse
from contextlib import contextmanager
from pathlib import Path
import secrets
import time

from android_groups_replay import initialize, phone, server
from android_groups_ui import PACKAGE, adb, control, launch, tap
from android_reader_find_ui import bounds, text, wait_for
from android_sources_ui import enter
from android_covers_ui import pick
from android_words_replay import words, write

OUT = Path(".build/lifecycle-evidence/android-words")
SEARCH = "查找词语、释义、书名或原句"
TERM = "输入要查询的词语"


def snap(name):
    time.sleep(.25)
    (OUT / (name + ".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def contains(*parts, absent=()):
    return wait_for(parts, lambda ui: all(k in text(ui) for k in parts)
                    and not any(k in text(ui) for k in absent))


def switches(*names):
    def order(ui):
        return [n.get("content-desc") for n, _ in ui if n.get("class") == "android.widget.Switch"
                and n.get("content-desc", "").startswith("启用词典 ")]
    return wait_for(names, lambda ui: order(ui) == ["启用词典 " + k for k in names])


def checked(label, value):
    return wait_for((label, value), lambda ui: any(n.get("checkable") == "true"
                    and label in (n.get("text"), n.get("content-desc"))
                    and n.get("checked") == str(value).lower() for n, _ in ui))


def profile():
    tap("我的")
    tap("词典与生词本")
    control("导入词典")


@contextmanager
def document():
    name = "LP" + secrets.token_hex(3) + ".txt"
    path = "/sdcard/Download/" + name
    raw = "harbor\t海岸避风处\nbeacon\t灯塔\n".encode()

    def scan():
        adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
            "-d", "file://" + path)

    adb("shell", "-T", f"set -C; cat >{path}", data=raw)
    try:
        assert adb("exec-out", "cat", path) == raw
        scan()
        yield name
    finally:
        # Never touch a document the test did not create, or one changed since creation.
        assert adb("exec-out", "cat", path) == raw
        adb("shell", "rm", path)
        scan()


def dictionaries(lab):
    phone(lab, "words", action="reset")
    adb("shell", "run-as", PACKAGE, "mkdir", "-p", "files/word-inbox")
    adb("shell", "-T", "run-as", PACKAGE, "tee", "files/word-inbox/english.tsv",
        data="harbor\t港湾\nsail\t船帆\n".encode())
    phone(lab, "words", action="install", files=["english.tsv"])
    profile()
    checked("自动收录", True)
    checked("启用词典 english", True)
    contains("CC-CEDICT · MDBG", "CC BY-SA 4.0")
    snap("catalog")
    with document() as name:
        custom = Path(name).stem
        for decision in (None, "取消", "确认覆盖"):
            tap("导入词典")
            pick(name)
            if decision:
                control("确认覆盖")
                if decision == "取消":
                    snap("confirm-import")
                tap(decision)
            if decision != "取消":
                contains("已导入 " + custom, "2 条")
            switches(custom, "english")
    snap("installed")
    print("PASS picker import, cancellation, overwrite and a single entry per dictionary", flush=True)
    return custom


def lookup(custom):
    enter(TERM, "harbor")
    tap("查词")
    contains("海岸避风处", custom, absent=("港湾",))
    snap("custom-result")
    tap("关闭")
    tap("优先")
    switches("english", custom)
    tap("查词")
    contains("港湾", "english", absent=("海岸避风处",))
    tap("关闭")
    tap("启用词典 english")
    checked("启用词典 english", False)
    tap("查词")
    contains("海岸避风处", custom, absent=("港湾",))
    tap("关闭")
    tap("启用词典 english")
    checked("启用词典 english", True)
    tap("自动收录")
    checked("自动收录", False)
    enter("harbor", "sail", old="harbor")
    tap("查词")
    contains("船帆", "加入生词本")
    tap("关闭")
    tap("生词本")
    contains("共 1 个词", "harbor", "查词 3 次", absent=("sail",))
    tap("词典")
    control("导入词典")
    tap("查词")
    contains("船帆", "加入生词本")
    snap("manual")
    tap("加入生词本")
    # The disabled "已入生词本" button is intentionally skipped by nodes().
    contains("已收录 1 次", absent=("加入生词本",))
    tap("关闭")
    print("PASS priority and enabled order change definitions, automatic hits and explicit collection", flush=True)


def review():
    tap("生词本")
    tap("待复习")
    contains("共 2 个词", "sail", "harbor", "查词 3 次", "查词 1 次")
    snap("pending")
    tap("开始复习")
    contains("本页复习   1 / 2", "sail", "查看释义", absent=("船帆",))
    snap("front")
    tap("查看释义")
    contains("船帆", "标记掌握", "下一个", "隐藏释义")
    tap("标记掌握")
    contains("重新学习", "已掌握", "船帆")
    try:
        for size, wide in (("690x1430", False), ("1430x690", True)):
            adb("shell", "wm", "size", size)
            tree = wait_for(size, lambda ui: max(bounds(n)[2] for n, _ in ui) == int(size.split("x")[0])
                            and all(key in text(ui) for key in ("本页复习   1 / 2", "sail", "船帆", "已掌握", "下一个", "隐藏释义")))
            if wide:
                term, = [bounds(n) for n, _ in tree if n.get("text") == "sail"]
                meaning, = [bounds(n) for n, _ in tree if "船帆" in n.get("text", "")]
                controls, = [bounds(n) for n, _ in tree if n.get("text") == "下一个"]
                assert term[2] < meaning[0] and meaning[3] < controls[1], (term, meaning, controls)
            snap("landscape" if wide else "compact")
    finally:
        adb("shell", "wm", "size", "840x1640")
    wait_for("portrait restored", lambda ui: max(bounds(n)[2] for n, _ in ui) == 840
             and "重新学习" in text(ui))
    tap("下一个")
    contains("本页复习   2 / 2", "harbor", "查看释义", absent=("海岸避风处",))
    tap("上一个")
    contains("sail", "已掌握", "查看释义", absent=("船帆",))
    tap("查看释义")
    contains("重新学习", "船帆")
    tap("隐藏释义")
    contains("查看释义", absent=("船帆",))
    tap("查看释义")
    tap("下一个")
    tap("查看释义")
    contains("海岸避风处", "完成复习")
    tap("完成复习")
    contains("共 1 个词", "harbor", absent=("sail",))
    tap("已掌握")
    contains("共 1 个词", "sail", absent=("harbor",))
    snap("learned")
    print("PASS review hides definitions, retains flip and mastery through rotation and filters changes", flush=True)


def persistent(custom):
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    profile()
    checked("自动收录", False)
    switches("english", custom)
    tap("移除")
    contains("english", "确认移除")
    tap("取消")
    switches("english", custom)
    tap("移除")
    tap("确认移除")
    switches(custom)
    tap("生词本")
    tap("已掌握")
    contains("共 1 个词", "sail", "船帆")
    tap("sail")
    contains("生词详情", "船帆", "重新学习")
    tap("重新学习")
    contains("标记掌握", "待复习")
    tap("返回")
    contains("还没有标记掌握的生词")
    tap("全部")
    contains("共 2 个词", "harbor", "sail")
    enter(SEARCH, "Har")
    adb("shell", "input", "keyevent", "KEYCODE_ENTER")
    contains("共 1 个词", "harbor", absent=("sail",))
    snap("filter")
    tap("harbor")
    contains("生词详情", "查词 3 次", "海岸避风处")
    tap("删除")
    control("确认删除")
    snap("confirm-delete")
    tap("取消")
    control("删除")
    tap("删除")
    tap("确认删除")
    contains("没有找到匹配的生词")
    print("PASS cold start, dictionary removal without losing saved cards, relearning, query and confirmed deletion", flush=True)


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--review", action="store_true", help="Only exercise review layout, using generated local cards")
    options = parser.parse_args()
    initialize()
    assert adb("shell", "wm", "size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as lab:
        if options.review:
            write("english.tsv", "harbor\t海岸避风处\nsail\t船帆\n")
            words(lab, "install", files=["english.tsv"])
            for term in ("harbor", "harbor", "harbor", "sail"):
                words(lab, "lookup", term=term)
            profile()
        else:
            custom = dictionaries(lab)
            lookup(custom)
        review()
        if not options.review:
            persistent(custom)
        assert not lab.calls, lab.calls


if __name__ == "__main__":
    run()
