"""Replay a locally supplied aggregation rule on isolated devices only.

Uses the unmodified scripted login form with fictional data. Every reader
must sign in on its own. No phone relay, public endpoint or bundled rule.
"""

import argparse
import json
from pathlib import Path
import time

from aggregate_http import AggregateSite, SPECIAL_TITLE, network_sample
from android_groups_ui import adb, control, nodes, tap
from android_sources_faults import restart
from android_sources_replay import device, initialize, phone, reverse, server, source
from android_webdav_replay import PACKAGE
from android_companion_replay import verify_stopped
from shushan_independent_replay import check_url
from source_login_replay import submit

FIELDS = {"邮箱": "demo@example.invalid", "密码": "only-local"}
TITLE = "海岛来信"
EVENTS = ["login", "search", "page2", "detail", "catalog", "chapter1", "chapter2"]


def prepare(http, sample, mobile=False):
    rule = network_sample(sample, f"http://127.0.0.1:{http.server_port}")
    assert rule["bookSourceUrl"] == "书山聚合"
    http.RequestHandlerClass = AggregateSite
    http.anonymous_status = 401
    http.mixed_sites = True
    http.standalone_reader = mobile
    http.calls.clear()
    return rule


def check_flow(label, http):
    expected = [("anonymous", 401)] + [(e, 200) for e in EVENTS]
    assert [c for c in http.calls if c[0] != "denied"] == expected, (label, http.calls)
    assert [status for event, status in http.calls if event == "denied"] == [401, 200] * 4
    print(
        "PASS",
        label,
        "aggregate login, distinct editions, page 2, TOC, online read, download, offline reopen, 8 denials",
    )


def denials(http, endpoint, invoke):
    http.blocked = "/api/" + endpoint
    try:
        for status in (401, 200):
            http.block_status = status
            count = len(http.calls)
            reply = invoke()
            assert http.calls[count:] == [("denied", status)], (endpoint, http.calls[count:])
            assert "private-response-detail" not in str(reply)
            if "status" in reply:
                assert "LoginRequired" in reply["status"], (endpoint, status, reply["status"])
            else:
                assert reply.get("errorCode") == "SOURCE_LOGIN_REQUIRED", (
                    endpoint,
                    status,
                    reply.get("errorCode"),
                )
    finally:
        http.blocked = None


def sign_in(name):
    tap("发现")
    tap("书源管理")
    tap("登录 " + name)
    for field, value in FIELDS.items():
        control(field)
        (point,) = [
            pos
            for node, pos in nodes()
            if node.get("class") == "android.widget.EditText" and node.get("content-desc") == field
        ]
        adb("shell", "input", "tap", *point)
        adb("shell", "input", "text", value)
    (button,) = [n.get("text") for n, _ in nodes() if "账号登录" in n.get("text", "")]
    tap(button)
    control("管理登录 " + name)


def select_edition(hits):
    first, selected = hits
    assert first["bookUrl"] != selected["bookUrl"]
    assert all((item["name"], item["author"]) == (TITLE, "测试作者") for item in hits)
    assert [item["lastChapter"] for item in hits] == ["灯塔书库 · 第1章 港湾", "番茄小说 · 第2章 灯塔"]
    return selected


def mobile(dav, http, rule):
    def search(key="海岛", page=1, expect=True):
        return phone(
            dav, "online", expect=expect, action="search", keyword=key, url=rule["bookSourceUrl"], page=page
        )

    source(dav, "import", rules=[rule])
    search(expect=False)
    assert http.calls == [("anonymous", 401)], http.calls
    restart()
    sign_in(rule["bookSourceName"])
    restart()
    denials(http, "search", lambda: search(expect=False))
    hit = select_edition(search()["result"]["items"])
    (second,) = search(SPECIAL_TITLE, 2)["result"]["items"]
    assert hit["name"] == second["name"] == TITLE
    check_url(hit["bookUrl"], "details", tab="novel", sing="synthetic")
    count = len(http.calls)
    for invalid in ["data:detailsUrl;base64,?", 'data:detailsUrl;base64,e30=,{"js":"true"}']:
        phone(dav, "online", expect=False, action="info", hit=dict(hit, bookUrl=invalid))
    assert len(http.calls) == count
    denials(http, "detail", lambda: phone(dav, "online", expect=False, action="info", hit=hit))
    info = phone(dav, "online", action="info", hit=hit)["result"]
    assert (info["name"], info["author"]) == (TITLE, "测试作者")
    check_url(info["tocUrl"], "catalog", title=TITLE, sing="synthetic")
    denials(http, "catalog", lambda: phone(dav, "online", expect=False, action="toc", info=info))
    chapters = phone(dav, "online", action="toc", info=info)["result"]
    assert [row["name"] for row in chapters] == ["第1章", "第2章"]
    book = phone(dav, "online", action="add", info=info, chapters=chapters)["result"]["id"]
    denials(http, "content", lambda: phone(dav, "online", expect=False, action="read", id=book, chapter=0))
    restart()
    first = phone(dav, "online", action="read", id=book, chapter=0)["result"]
    assert "海岛来信第1章。海风吹过灯塔。" in first["text"]
    phone(dav, "online", action="download", command="enqueue", id=book, first=0, last=1)
    until = time.monotonic() + 24
    while True:
        (task,) = phone(dav, "online", action="download", command="list")["result"]["tasks"]
        if task["state"] == "done" and task["done"] == 2:
            break
        assert time.monotonic() < until, (task["state"], task["done"], http.calls)
        time.sleep(0.25)
    assert http.calls[-2:] == [("chapter1", 200), ("chapter2", 200)]
    restart()
    for i, row in enumerate(chapters, 1):
        check_url(row["url"], "content", item_id=f"letter{i}", chapter_index=i)
        saved = phone(dav, "online", action="read", id=book, chapter=i - 1)["result"]
        assert f"海岛来信第{i}章。海风吹过灯塔。" in saved["text"]
    check_flow("Android", http)


def kindle(label, guest, http, rule):
    verify_stopped()
    http.phone_stopped = True
    root = guest.root
    env = (
        f"KL_SOURCE_AUTH={root}/private KL_SOURCE_SESSION={root}/session "
        f"KL_SOURCE_MEMORY={root}/memory KL_SOURCE_CACHE={root}/cache"
    )

    def call(op, expect=True, **args):
        data = json.dumps(dict(op=op, **args), ensure_ascii=False).encode()
        value = json.loads(guest.run(f"{env} {root}/worker {root}/state", data))
        assert value["ok"] == expect, (label, op, value.get("errorCode"), http.calls)
        return value["result"] if expect else value

    (file,) = call("import", sources=[rule])["files"]
    failure = call("search", source=file, key="海岛", page=1, expect=False)
    assert failure["errorCode"] == "SOURCE_LOGIN_REQUIRED", http.calls
    ui = call("source_login", source=file, action="open")
    assert ui["items"][2]["type"] == "button" and "账号登录" in ui["items"][2]["name"]
    assert call("source_login", **submit(file, ui, 2, FIELDS))["status"] == "signedIn"
    denials(http, "search", lambda: call("search", expect=False, source=file, key="海岛", page=1))
    hit = select_edition(call("search", source=file, key="海岛", page=1))
    (second,) = call("search", source=file, key=SPECIAL_TITLE, page=2)
    assert hit["name"] == second["name"] == TITLE
    url = hit["bookUrl"]
    check_url(url, "details", tab="novel", sing="synthetic")
    denials(http, "detail", lambda: call("detail", expect=False, source=file, url=url, from_search=True))
    info = call("detail", source=file, url=url, from_search=True)
    assert (info["name"], info["author"]) == (TITLE, "测试作者")
    toc = info["tocUrl"]
    check_url(toc, "catalog", title=TITLE, sing="synthetic")
    denials(http, "catalog", lambda: call("toc", expect=False, source=file, url=toc, book_url=url, refresh=True))
    chapters = call("toc", source=file, url=toc, book_url=url, refresh=True)
    assert [row["name"] for row in chapters] == ["第1章", "第2章"]
    for i, row in enumerate(chapters, 1):
        check_url(row["url"], "content", item_id=f"letter{i}", chapter_index=i)
        args = dict(
            source=file, url=row["url"], book_url=url, toc_url=toc, book_name=TITLE, chapter_name=row["name"]
        )
        if i == 1:
            denials(http, "content", lambda: call("content", expect=False, **args, refresh=True))
            call("content", **args, refresh=True)
        else:
            assert call("content", **args, cache_only=True)["cached"]
        cached = call("content", **args, offline_open=True)
        assert f"海岛来信第{i}章。海风吹过灯塔。" in cached["body"]
    check_flow(label, http)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--ports", type=int, nargs=3, metavar=("PW2", "KPW3", "KV"))
    args = parser.parse_args()
    assert args.sample.is_file()
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        phone(dav, "connect", auto=False, sources=True)
        with server() as http, reverse(http.server_port):
            mobile(dav, http, prepare(http, args.sample, mobile=True))
    adb("shell", "am", "force-stop", PACKAGE)
    if args.ports:
        assert len(set(args.ports)) == 3 and args.worker and args.key
        for label, port in zip(("PW2", "KPW3", "KV"), args.ports, strict=True):
            with server(nutstore=True) as http, device(port, args.key, args.worker, http) as guest:
                kindle(label, guest, http, prepare(http, args.sample))
