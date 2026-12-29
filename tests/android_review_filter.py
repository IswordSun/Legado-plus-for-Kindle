"""Filter sources locally on LegadoLab. No real catalog, site or device."""
import json
import time
from pathlib import Path

from android_groups_ui import adb, control, nodes, tap
from android_sources_replay import initialize, phone, source
from android_sources_ui import enter, reverse, server

OUT = Path(".build/lifecycle-evidence/android-jinjiang-reviews")
CHAPTER = dict(chapterReviewUrl="/reviews", contentRule="$.text")
PARA = dict(reviewSummaryUrl="/counts", summaryListRule="$.counts", summaryMap=True,
            paragraphReviewUrl="/discussion/{{paraIndex}}", detailListRule="$.comments",
            detailContentRule="$.body")
BOTH = dict(CHAPTER, **PARA)
NAMES = {"Atlas", "Beacon", "Cloud", "Delta", "Echo"}


def expect(*names):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        visible = NAMES.intersection(n.get("text") for n, _ in nodes())
        if visible == set(names):
            return
    raise AssertionError((visible, names))


def select(label):
    tap("筛选评论")
    tap(label)


def exercise(dav):
    phone(dav, "connect", auto=False, sources=True)
    rules = [dict(bookSourceName=name, bookSourceUrl=f"http://127.0.0.1:{dav.server_port}/fiction/{name}",
                  bookSourceGroup=group, enabled=enabled, ruleReview=rule)
             for name, group, enabled, rule in [
                 ("Atlas", "Travel", True, BOTH),
                 ("Beacon", "Travel", True, CHAPTER),
                 ("Cloud", "Science", False, PARA),
                 ("Delta", "Travel", False, json.dumps(BOTH)),
                 ("Echo", "Travel", True, dict(CHAPTER, deviceOrigin="https://example.test"))
             ]]
    source(dav, "import", rules=rules)
    tap("发现")
    tap("书源管理")
    expect(*NAMES)
    select("含段评")
    expect("Atlas", "Cloud", "Delta")
    tap("全部分组")
    tap("Travel")
    expect("Atlas", "Delta")
    tap("已停用")
    expect("Delta")
    tap("全部")
    select("含章评")
    expect("Atlas", "Beacon", "Delta")
    select("段评和章评都有")
    expect("Atlas", "Delta")
    (OUT / "filter.png").write_bytes(adb("exec-out", "screencap", "-p"))
    tap("多选")
    tap("全选")
    control("已选 2 个")
    tap("取消")
    expect("Atlas", "Delta")
    enter("搜索名称、网址或分组", "Atl")
    expect("Atlas")
    tap("清除")
    expect("Atlas", "Delta")
    select("不限评论")
    expect("Atlas", "Beacon", "Delta", "Echo")
    assert not [call for call in dav.calls if "/fiction/" in call[1]]
    print("PASS combined review, grouping, enablement, search and bulk filters with no book-site request")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        exercise(dav)
