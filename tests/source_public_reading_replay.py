"""Offline tests for attaching a read-only profile to an existing rule.

Use the host Kindle worker and optionally the Android host parser. No site,
account, sample chapter, real JavaScript library or book source is needed.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from source_replay import request

PROFILE = "legadoPlusPublicReading"
ATTACH = "legadoPlusAttach"
BUNDLE = "legadoPlusPublicProfiles"
SITE = "https://books.example"
ORIGIN = "https://mirror.example"
BOOK = "9223372036854775809"
CHAPTER = "9223372036854775810"


def sample(origin):
    library = f"/* {SITE}/api/author/search/search_book/v1 */"
    source = {
        "bookSourceUrl": origin, "bookSourceName": "测试 " + origin, "bookSourceType": 0,
        "bookSourceGroup": "测试组", "enabled": False,
        "jsLib": library, "searchUrl": "@js:fqBind(java,source);result=fqSearchApp(key,page)",
        "ruleSearch": {"bookList": "$.data.search_book_data_list[*]", "name": "$.book_name"},
        "ruleBookInfo": {"init": "$.data.book_info"},
        "ruleToc": {"chapterList": "$.data.item_data_list[*]", "chapterName": "$..title",
                    "chapterUrl": SITE + "/robots.txt?x={{$..item_id}}"},
        "ruleContent": {"content": "p"},
        "exploreUrl": "https://other.example/",
        "enabledCookieJar": True, "header": '{"Accept":"text/plain"}',
    }
    companion = {
        "bookSourceName": source["bookSourceName"], "bookSourceUrl": origin,
        ATTACH: {
            "version": 1, "website": SITE, "search": "https://find.example/books?aid=12",
            "librarySha256": sha256(library.encode()).hexdigest(),
            "comments": "https://discuss.example/public/",
        },
    }
    return source, companion


def check_import(worker, root):
    command = [worker, root / "state"]
    inbox = root / "inbox"
    inbox.mkdir()

    def apply(value):
        (inbox / "sources.json").write_text(json.dumps(value), encoding="utf-8")
        return request(command, "import_sources_file", inbox=str(inbox))

    def read(filename):
        return request(command, "source_edit", source=filename)["result"]["value"]

    first, config = sample(ORIGIN)
    second, other = sample("https://other-mirror.example")
    second["enabled"] = True
    original = [first, second]
    wrap = {BUNDLE: [config, other]}
    assert apply(wrap)["errorCode"] == "SOURCE_PUBLIC_MISSING"
    saved = apply(original)["result"]["files"]
    assert len(saved) == 2
    before = [read(name) for name in saved]
    changed = dict(other)
    changed[ATTACH] = dict(other[ATTACH], librarySha256="0" * 64)
    for bad in [[config], {BUNDLE: []}, {BUNDLE: [config, second]}, {BUNDLE: [config, config]},
                {BUNDLE: [config, changed]}, dict(wrap, unrelated=1)]:
        assert not apply(bad)["ok"]
    assert before == [read(name) for name in saved], "partial update on invalid input"
    result = apply(wrap)["result"]
    assert result["updated"] == 2 and result["added"] == 0
    assert saved == result["files"]
    assert apply(wrap)["result"]["unchanged"] == 2
    for name, old in zip(saved, before):
        current = read(name)
        assert current.pop(PROFILE) == config[ATTACH]
        assert current == old, "original source metadata or selectors changed"
    rows = request(command, "source_view")["result"]
    assert len(rows) == 2
    for row in rows:
        caps = set(row["capabilities"])
        assert {"publicReading", "paragraphReview", "toc", "content", "search"} <= caps
        assert not {"chapterReview", "personalShelf", "explore", "searchWebView"} & caps
    assert apply(original)["result"]["updated"] == 2
    assert before == [read(name) for name in saved]
    # An unrelated link is rejected before any HTTP request. Count selected
    # transports independently of search results, including disabled aliases.
    def combined():
        res = request(command, "search_sources", key="https://foreign.example/page/" + BOOK, page=1)
        summary = res["result"]
        assert summary["failed"] == summary["total"] and not summary["books"]
        return summary["total"]

    assert apply(wrap)["result"]["updated"] == 2
    assert combined() == 1
    assert request(command, "set_source", source=saved[0], enabled=True)["ok"]
    assert combined() == 1
    different = dict(other)
    different[ATTACH] = dict(other[ATTACH], comments="https://different.example/threads/")
    assert apply({BUNDLE: [different]})["result"]["updated"] == 1
    assert combined() == 2
    assert apply(wrap)["result"]["updated"] == 1
    assert combined() == 1
    print("Kindle read-only profile import, validation, combined search, capabilities and rollback passed")


def public_directory():
    entries = [
        dict(itemId=CHAPTER, title="开卷", isChapterLock=False),
        dict(itemId=str(int(CHAPTER) + 1), title="试读章", isChapterLock=True),
        dict(itemId=str(int(CHAPTER) + 2), title="未标明"),
    ]
    page = dict(bookId=BOOK, bookName="远山", author="甲", genre="0", chapterTotal=3,
                chapterListWithVolume=[entries[:1], entries[1:]])
    return "<script>window.__INITIAL_STATE__=" + json.dumps({"page": page}) + ";</script>"


def check_parser(parser):
    def encode(value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        data = text.encode()
        return struct.pack(">I", len(data)) + data

    def parse(stage, rule, address="", body=""):
        data = b"".join(map(encode, (stage, rule, address, body)))
        reply = subprocess.run([parser, "online"], input=data, capture_output=True,
                               check=True, timeout=15)
        return json.loads(reply.stdout)

    raw, config = sample(ORIGIN)
    profile = parse("publicAttach", raw, "", config)["profile"]
    assert profile == config[ATTACH]
    rule = parse("publicReading", {**raw, PROFILE: profile})
    assert rule["bookSourceUrl"] == ORIGIN and rule["enabledCookieJar"] is False
    alias, mirror = sample("https://another.example")
    alias["jsLib"] += " /* other library */"
    mirror[ATTACH]["librarySha256"] = sha256(alias["jsLib"].encode()).hexdigest()
    alias[PROFILE] = parse("publicAttach", alias, "", mirror)["profile"]
    route = rule["legadoPlusPublicRoute"]
    assert parse("publicReading", alias)["legadoPlusPublicRoute"] == route
    alias[PROFILE].pop("comments")
    assert parse("publicReading", alias)["legadoPlusPublicRoute"] != route
    assert not {"jsLib", "header", "loginUi", "loginUrl", "exploreUrl"} & rule.keys()
    url = parse("publicTarget", profile, "", {"key": "A & B", "page": 2})["link"]
    assert url == profile["search"] + "&offset=10&q=A+%26+B"
    book, chapter = SITE + "/page/" + BOOK, SITE + "/reader/" + CHAPTER
    html = public_directory()
    rows = parse("toc", rule, book, html)["items"]
    assert [row.get("webPreview", False) for row in rows] == [False, True, False]
    assert not any(row.get("isVip") or row.get("isPay") for row in rows)
    assert parse("publicTarget", profile, "", {"key": BOOK, "page": 1})["link"] == book
    assert parse("publicTarget", profile, chapter, {"key": "", "page": 1})["link"] == chapter
    for other in ["https://other.example/reader/" + CHAPTER, chapter + "?extra=x"]:
        assert parse("publicTarget", profile, other, {"key": "", "page": 1}).get("problem")
    spec = [ORIGIN, rule["ruleReview"]]
    query = {"book": book, "chapter": chapter, "page": 2, "paragraph": 1}
    plan = parse("reviewPlan", spec, query)
    expected = profile["comments"] + BOOK + "/" + CHAPTER + "/comments"
    assert plan["url"] == expected + "?para=0&cursor=20&sort=1"
    assert plan["publicReading"] is True
    assert not {"referer", "queryJson"} & plan.keys()
    for invalid in [dict(query, chapter=chapter + "?extra=x"),
                    dict(query, book=book.replace(SITE, ORIGIN))]:
        assert parse("reviewPlan", spec, invalid).get("problem")
    print("Android profile, canonical request targets and read-only comment pages passed")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("worker", type=Path)
    cli.add_argument("--parser", type=Path)
    args = cli.parse_args()
    if args.parser:
        check_parser(args.parser)
    with TemporaryDirectory(prefix="public-reading-") as tmp:
        check_import(args.worker, Path(tmp))


if __name__ == "__main__":
    main()
