"""Limit and rollback tests on an isolated Android emulator, no external files."""
from pathlib import Path
from tempfile import TemporaryDirectory

from android_groups_replay import PACKAGE, adb, initialize, server
from android_words_replay import write, words
from dictionary_replay import large_fixture


def run(lab):
    with TemporaryDirectory() as temp:
        folder = Path(temp) / "synthetic"
        large_fixture(folder)
        files = sorted(o.name for o in folder.iterdir())
        for name in files:
            write(name, (folder / name).read_bytes())
        result = words(lab, "install", files=files)
        assert result["count"] == 500000 and result["skipped"] == 0
        for term, value in (("ALIAS00000", "399999"), ("alias99999", "000003"), ("word000000", "000000")):
            found = words(lab, "lookup", term=term)["card"]
            assert "meaning" + value in found["meaning"]
        write("Large.syn", (folder / "Large.syn").read_bytes() + b"extra\0\0\0\0\0")
        write("Large.ifo", (folder / "Large.ifo").read_text().replace("synwordcount=100000", "synwordcount=100001"))
        assert words(lab, "install", files=files, overwrite=True, bad=True)["items"] == result["items"]
    root = "no_backup/dictionaries"
    assert adb("shell", "run-as", PACKAGE, "ls", "-1", root).decode().split() == [result["items"][0]["id"]]
    write("wrong.tsv", "bad\t" + "x" * 262144)
    words(lab, "install", files=["wrong.tsv"], bad=True)
    assert words(lab, "lookup", term="alias99999")["card"]["hits"] == 2
    assert not lab.calls
    print("PASS Android 400000 headwords + 100000 aliases, limit+1, overlong line, no partial indexes")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as lab:
        run(lab)
