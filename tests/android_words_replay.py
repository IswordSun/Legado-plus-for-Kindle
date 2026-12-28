"""Local-only Android dictionary integration, with optional four-device byte comparison."""
import argparse
from hashlib import sha256
from pathlib import Path

from android_groups_replay import OTHER, OTHER_URL, PACKAGE, adb, initialize, phone, reverse, server
from dictionary_replay import star_fixture

LAB = Path(".build/mobile-reader-words-lab")


def write(name, data):
    assert "/" not in name and not name.startswith(".")
    adb("shell", "run-as", PACKAGE, "mkdir", "-p", "files/word-inbox")
    raw = data.encode() if isinstance(data, str) else data
    assert adb("shell", "-T", "run-as", PACKAGE, "tee", "files/word-inbox/" + name, data=raw) == raw


def words(lab, action, bad=False, **options):
    result = phone(lab, "words", action=action, **options)["result"]
    assert ("error" in result) == bad, result
    return result


def verify(lab, compare):
    def run(action, **params):
        return words(lab, action, **params)

    def lookup(term, **params):
        return run("lookup", term=term, **params)["card"]

    assert not run("catalog")["items"]
    run("manual", value=True)
    builtin = lookup("海", following="風吹来。")
    assert builtin["term"] == "海风" and "sea breeze" in builtin["meaning"] and not builtin["hits"], builtin
    assert lookup("ZZZ_notfound") is None
    assert "80" in run("lookup", term="测"*27, bad=True)["error"]
    assert not run("list")["cards"]

    write("sea.tsv", "\ufeff海风\t第一义\r\nOne word\t词语\n海风\t第二义\n坏行\n")
    result = run("install", files=["sea.tsv"])
    assert result["skipped"] == 1 and result["count"] == 3
    first = result["items"][0]["id"]
    write("cc.u8", "# CC-CEDICT\n辭典 词典 [ci2 dian3] /synthetic definition/\n")
    run("install", files=["cc.u8"])
    for term in ["辭典", "词典"]:
        assert "synthetic definition" in lookup(term)["meaning"]
    assert lookup("ONE WORD")["term"] == "one word"
    write("short.tab", "海\t短词\n海风\t同长词\n")
    second = run("install", files=["short.tab"])["items"][0]["id"]
    assert "同长词" in lookup("海", following="風起。")["meaning"]
    run("manage", key=first, operation="prefer")
    run("manual", value=False)
    before = lookup("海", following="風穿过港口。", book="夜航手记", example="海風穿过港口。")
    assert before["meaning"] == "第一义\n第二义\n\nsea" and before["hits"] == 1, before
    after = lookup("海风", example="海风吹帆。", book="夜航手记")
    assert after["hits"] == 2 and after["term"] == "海风" and after["example"] == "海风吹帆。"
    run("master", card=before, value=True, bad=True)
    learned = run("master", card=after, value=True)["card"]
    assert learned["mastered"] and learned["hits"] == 2
    assert not run("list", filter=1)["cards"]
    for text in ["海风", "夜航", "吹帆", "第二义", "SEA"]:
        assert run("list", filter=2, query=text)["cards"] == [learned]
    run("manual", value=True)
    assert lookup("海風")["mastered"] and run("list")["cards"] == [learned]
    run("manage", key=first, operation="enable")
    assert "同长词" in lookup("海风")["meaning"]
    run("manage", key=second, operation="remove")
    assert "sea breeze" in lookup("海风")["meaning"]
    run("manage", key=first, operation="prefer")
    assert run("install", files=["sea.tsv"], bad=True)["exists"]
    write("sea.tsv", b"\xff\x00")
    assert run("install", files=["sea.tsv"], overwrite=True, bad=True)["items"][0]["id"] == first
    assert "第一义" in lookup("海風")["meaning"]
    print("PASS builtin, TSV/CC-CEDICT, longest match, priority, duplicate hits and stale edits")

    for wide in (False, True):
        files = star_fixture(wide)
        for ext, data in files.items():
            write("Star." + ext, data)
        names = ["Star." + ext for ext in reversed(files)]
        result = run("install", files=names, overwrite=wide)
        assert result["name"] == "航海" and result["count"] == 7 and result["skipped"] == 2, result
        assert lookup("FLARE")["meaning"] == "灯塔\n火炬\n\n航海"
        assert lookup("Lamp")["meaning"].startswith("光亮")
        assert lookup("灯", following="火。")["meaning"] == "火炬\n\n航海"
        assert lookup("灯", following="火通明")["term"] == "灯火通明"
        assert lookup("coast") is None
    key = result["items"][0]["id"]
    binary = adb("exec-out", "run-as", PACKAGE, "cat", "no_backup/dictionaries/" + key)
    assert binary[:4] == b"KLD1" and len(binary) == 209
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "android.kld").write_bytes(binary)
    if compare:
        for model in ("pw2", "kpw3", "kv", "pw6"):
            assert (LAB / f"kindle-{model}.kld").read_bytes() == binary, model
        print("PASS Android/PW2/KPW3/KV/PW6 identical KLD1 bytes", sha256(binary).hexdigest())
    write("Star.syn", files["syn"][:-1])
    for selection in [names, names[1:], ["Star.ifo"], ["Star.idx", "sea.tsv"], ["Star.idx"] * 2]:
        assert run("install", files=selection, overwrite=True, bad=True)["items"][0]["id"] == key
    card = lookup("flare", example="Test flare at night", book="LexiconPrivateFixture")
    assert not card["hits"] and run("list")["total"] == 1
    saved = run("collect", card=card)["card"]
    assert saved["hits"] == 1 and run("collect", card=card)["card"] == saved
    assert run("list", limit=1)["cards"] == [saved]
    assert run("list", offset=1)["cards"] == [learned]
    restored = run("master", card=learned, value=False)["card"]
    assert not restored["mastered"] and restored["hits"] == 2
    run("remove", card=restored)
    again = run("collect", card=lookup("海风"))["card"]
    assert again["revision"] > restored["revision"]
    run("remove", card=restored, bad=True)
    run("remove", card=again)
    assert run("manage", key=key, operation="remove")["cards"] == [saved]
    assert not lab.calls
    print("PASS 32/64-bit aliases, damaged replacements, explicit saves, filtered review and deletion")

    with reverse(lab.server_port):
        phone(lab, "connect", auto=False, sources=True)
        phone(lab, "import", id=OTHER_URL, raw=OTHER)
        phone(lab, "organize", action="create", books=[OTHER_URL], name="TestNavigation")
        phone(lab, "sync")
        assert lab.calls and any(b"TestNavigation" in body for body in lab.files.values()), list(lab.files)
        for path, body in lab.files.items():
            assert b"LexiconPrivateFixture" not in body and b"Test flare" not in body and b"KLD1" not in body, path
        assert run("list")["cards"] == [saved]
    print("PASS no word traffic offline; local-only vocabulary survives isolated WebDAV sync")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--compare", action="store_true", help="Require files from android_words_kindle.py")
    options = parser.parse_args()
    initialize()
    with server(nutstore=True) as lab:
        verify(lab, options.compare)
