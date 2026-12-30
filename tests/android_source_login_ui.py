"""Exercise both source login entries and review labels on isolated LegadoLab."""
import json
import time
from android_groups_ui import nodes
from android_sources_replay import initialize, manifest, phone, source
from android_sources_ui import FIRST, SECOND, THIRD, OUT, adb, control, enter, reverse, server, snap, tap


def labels():
    return [s for n, _ in nodes() for s in (n.get("text"), n.get("content-desc")) if s]


def check_form():
    # The login window deliberately blocks screenshots. Check visible controls,
    # including the first action's position relative to the next account.
    rows = {}
    for node, (_, y) in nodes():
        if node.get("class") == "android.widget.EditText":
            name = node.get("content-desc")
            if name == "密码":
                assert node.get("password") == "true"
            rows[name] = int(y)
        elif node.get("text") in ("登录", "备用登录") and node.get("clickable") == "true":
            rows[node.get("text")] = int(y)
    assert rows["账号"] < rows["密码"] < rows["登录"] < rows["备用账号"] < rows["备用登录"]
    print("PASS masked password and separate actions directly under each account")


def edit(dav, field, old, value, **expected):
    before = manifest(dav)["sources"][SECOND]
    tap("分项编辑")
    tap(field)
    enter("规则内容", value, old)
    tap("保存")
    control("书源详情")
    end = time.monotonic() + 14
    while time.monotonic() < end:
        if manifest(dav)["sources"][SECOND] == dict(before, **expected):
            return
        time.sleep(.2)
    raise AssertionError(f"Field change or preservation failed: {field}")


def run(dav):
    phone(dav, "connect", sources=True, auto=True, library=False,
          groups=False, stats=False, annotations=False)
    chapter = dict(chapterReviewUrl="/comments", contentRule="$.text")
    both = dict(chapter, reviewSummaryUrl="/summary", summaryListRule="$.counts",
                summaryMap=True, paragraphReviewUrl="/reply/{{paraIndex}}",
                detailListRule="$.rows[*]", detailContentRule="$.content")
    rules = [
        dict(bookSourceUrl=FIRST, bookSourceName="Atlas", loginUrl="function login(){}",
             loginUi=[dict(name="账号", type="text"), dict(name="密码", type="password"),
                      dict(name="登录", type="button", action="login()"),
                      dict(name="备用账号", type="text"),
                      dict(name="备用登录", type="button", action="login()")],
             ruleReview=both),
        dict(bookSourceUrl=SECOND, bookSourceName="Beacon", loginUrl=SECOND+"/account",
             ruleSearch=dict(vendor="保留原值", name="book", bookList="article"),
             ruleChapterName="old", ruleContent='{"vendor":123,"content":"abc"}',
             jsLib="/*"+"x"*140000+"*/",
             ruleReview=json.dumps(chapter)),
        dict(bookSourceUrl=THIRD, bookSourceName="Cloud", loginCheckJs="check()",
             ruleReview=dict(chapterReviewUrl="/broken")),
        dict(bookSourceUrl="https://delta.example.test", bookSourceName="Delta",
             loginUrl="https://delta.example.test/login", enabled=False),
    ]
    source(dav, "import", rules=rules)
    tap("发现")
    tap("书源管理")
    control("Delta")
    snap("source-login-list")
    row = labels()
    assert row.count("段评") == 1 and row.count("章评") == 2, row
    assert sorted(x for x in row if x.startswith("登录 ")) == ["登录 Atlas", "登录 Beacon"], row
    tap("多选")
    control("全选")
    assert not any(x.startswith("登录 ") for x in labels())
    tap("取消")
    tap("登录 Atlas")
    control("请输入账号")
    control("请输入密码")
    control("登录")
    assert "扫描配对码" not in labels()
    check_form()
    tap("取消")
    tap("Beacon")
    control("章评")
    assert "段评" not in labels()
    snap("source-login-detail")
    tap("在本机登录")
    control("beta.example.test")
    assert "扫描配对码" not in labels()
    tap("取消")
    tap("帮 Kindle 登录")
    control("Beacon")
    control("手动输入地址和访问码")
    snap("source-login-web")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    control("书源详情")
    control("编辑规则")
    print("PASS scoped login from list and details, selection, disabled sources and review tags")
    edit(dav, "搜索 · 书名", "book", "title", ruleSearch=dict(vendor="保留原值", name="title", bookList="article"))
    edit(dav, "目录 · 章节名", "old", "heading", ruleChapterName="heading")
    edit(dav, "详情 · 目录地址", "", "href", ruleBookInfo=dict(tocUrl="href"))
    edit(dav, "正文 · 内容", "abc", "article", ruleContent='{"vendor":123,"content":"article"}')
    print("PASS field edits preserve nested, string and legacy rules, large scripts and WebDAV identity")


if __name__ == "__main__":
    initialize()
    OUT.mkdir(parents=True, exist_ok=True)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        run(dav)
