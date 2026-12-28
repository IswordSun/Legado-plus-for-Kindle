"""Offline note filtering and export against generated books in LegadoLab only."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import re
from zipfile import ZipFile

from android_groups_replay import initialize
from android_companion_replay import PACKAGE, adb, reverse
from android_formats_edges import fixed
from android_reader_find_formats import add
from android_webdav_replay import phone, server


def at_limit(value, limit):
    tail = "🌙"
    n, rest = divmod(limit - len((value + tail).encode()), 3)
    full = value + "航" * n + "A" * rest + tail
    assert len(full.encode()) == limit
    return full


LONG_QUOTE = at_limit("𠮷野🌊 [航海](#图) *雨* & 风\n# 新航线\n<img src=x>\n> 归途\n", 2048)
LONG_NOTE = at_limit("PortLog_🧭\r\n---\r1. ![图](x)\n<script>一</script>\n\\浪 | ~潮~\n", 256)
TITLES = ["第1章 近岸", "第2章 https://invalid.test/part?token=NOT_FOR_EXPORT", "第3章 FogHarbor"]
FIXED_TITLE = "海/岸:*?.|" + "湖" * 27 + "🌊尾"


def sample():
    entries, lines = [], []
    for index, title in enumerate(TITLES):
        lines.append(title)
        for n in range(30):
            marker = f"航标{index}-{n:02}🪶"
            quote = LONG_QUOTE if index == n == 0 else marker
            note = LONG_NOTE if index == n == 0 else ("" if n % 2 else "记下" + marker)
            entries.append(dict(index=index, quote=quote, note=note))
            lines.append(quote)
    lines.append("末尾书签🗺")
    entries.append(dict(index=2, quote=lines[-1], bookmark=True))
    return "\n".join(lines), entries


def album():
    # A 93-byte filename prefix followed by a four-byte character must not
    # be split when the Kindle-compatible 96-byte stem limit is applied.
    out = BytesIO()
    with ZipFile(BytesIO(fixed())) as source, ZipFile(out, "w") as dest:
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "package.opf":
                assert data.count("群岛画册".encode()) == 1
                data = data.replace("群岛画册".encode(), FIXED_TITLE.encode())
            dest.writestr(entry, data)
    return out.getvalue()


def read_original(key, suffix):
    path = "app_books/" + sha256(key.encode()).hexdigest() + suffix
    return adb("exec-out", "run-as", PACKAGE, "cat", path)


def notes(dav, key, count, **args):
    result = phone(dav, "notes", id=key, **args)["result"]
    rows = result["rows"]
    assert result["count"] == len(rows) == count, (args.get("query"), result["count"], count)
    revisions = {row["revision"] for row in rows}
    assert len(revisions) == count and all(re.fullmatch("[a-f0-9]{64}", rev) for rev in revisions)
    raw = b64decode(result["data"], validate=True)
    text = raw.decode("utf-8")
    assert not text.startswith("\ufeff") and "\r" not in text and "\ufffd" not in text
    assert bool(text) == bool(count)
    if count:
        assert f"{args.get('kind', '全部')} · {count} 条\n\n" in text
    assert not any(secret in text for secret in (
        key, "local://", "NOT_FOR_EXPORT", "invalid.test", "app_books/", "syncNonce", *revisions))
    return result["name"], rows, text


def check_text(dav, key, entries):
    total = len(entries)
    _, first, _ = notes(dav, key, total, action="seed", items=list(reversed(entries)))
    assert [r["chapter"] for r in first] == [0] * 30 + [1] * 30 + [2] * 31
    assert [r["title"] for r in first] == [TITLES[0]] * 30 + ["第 2 章"] * 30 + [TITLES[2]] * 31
    assert first[1]["kind"] == "划线" and first[-1]["kind"] == "书签"
    # The same selection gains a note without retaining the old line.
    upgraded = dict(entries[1], note="新增一条")
    _, second, _ = notes(dav, key, total, action="seed", items=[upgraded])
    assert second[1]["kind"] == "笔记" and second[1]["revision"] != first[1]["revision"]
    assert first[:1] + first[2:] == second[:1] + second[2:]
    old = second[1]["revision"]
    _, current, _ = notes(dav, key, total, action="edit", revision=old, note="更新后的版本", checkStale=True)
    assert current[1]["revision"] != old
    assert current[:1] + current[2:] == second[:1] + second[2:]
    assert notes(dav, key, 1, query="更新后的版本")[1] == [current[1]]
    notes(dav, key, 0, query="新增一条")
    print("PASS line upgraded in place, stale edit and deletion rejected", flush=True)

    before = phone(dav, "snapshot", id=key)
    name, rows, text = notes(dav, key, total)
    assert name == "星港样书-阅读笔记.md" and rows == current
    assert text.startswith("# 星港样书\n\n全部 · 91 条\n\n## 第1章 近岸\n\n")
    assert re.findall(r"^## (.*)$", text, re.M) == [TITLES[0], "第 2 章", TITLES[2]]
    assert re.findall(r"^### (.*)$", text, re.M) == [
        f"{i} · {row['kind']}" for i, row in enumerate(current, 1)]
    assert re.findall(r"^> (航标\d-\d\d🪶)$", text, re.M) == [
        e["quote"] for e in entries[1:-1]]
    assert "> 𠮷野🌊 \\[航海\\](\\#图) \\*雨\\* \\& 风\n> \\# 新航线\n" in text
    assert "> \\<img src=x\\>\n> \\> 归途\n> " in text
    assert "笔记　PortLog\\_🧭\n\\---\n1\\. \\!\\[图\\](x)\n" in text
    assert "\\<script\\>一\\</script\\>\n\\\\浪 \\| \\~潮\\~" in text
    # Both tags remain readable as escaped literals, never as raw HTML.
    assert not re.search(r"(?<!\\)(?:\\\\)*</?(?:img|script)\b", text, re.I)
    assert text.count("🌙") == 2 and text.count("末尾书签🗺") == 1
    assert notes(dav, key, total) == (name, rows, text)

    filename, chosen, txt = notes(dav, key, 1, kind="笔记", query="  pORTlOG  ", markdown=False)
    assert filename == "星港样书-阅读笔记.txt" and chosen == current[:1]
    normalized = LONG_NOTE.replace("\r\n", "\n").replace("\r", "\n")
    assert txt == ("星港样书\n\n笔记 · 1 条\n\n第1章 近岸\n\n1 · 笔记\n\n" +
                   LONG_QUOTE + "\n\n笔记　" + normalized + "\n\n")
    assert notes(dav, key, 1, query="𠮷野🌊")[1] == current[:1]
    assert notes(dav, key, 31, query="fogHARBOR")[1] == current[60:]
    assert notes(dav, key, 1, kind="书签")[1] == current[-1:]
    assert notes(dav, key, 46, kind="笔记")[1] == [r for r in current if r["kind"] == "笔记"]
    assert notes(dav, key, 15, kind="划线", query="fogharbor")[1] == current[61:90:2]
    notes(dav, key, 0, kind="书签", query="portlog")
    after = phone(dav, "snapshot", id=key)
    for field in ("position", "marks", "readingState", "stats"):
        assert before[field] == after[field], field
    print("PASS 91 ordered annotations, UTF-8 byte limits, plain TXT and escaped Markdown, "
          "chapter / quote / note filters, stable snapshots", flush=True)


def check_album(dav, key):
    entries = [dict(index=i, quote="", bookmark=True) for i in (2, 0, 1)]
    name, rows, text = notes(dav, key, 3, action="seed", items=entries)
    assert name == "海_岸_____" + "湖" * 27 + "-阅读笔记.md", name
    assert [row["chapter"] for row in rows] == [0, 1, 2]
    assert all(row["kind"] == "书签" for row in rows)
    assert text.count(" · 书签\n\n") == 3 and "\n> " not in text and "【图片" not in text
    assert notes(dav, key, 3, kind="书签", markdown=False)[1] == rows
    print("PASS fixed pages export only bookmarks, safe 96-byte filename boundary", flush=True)


def run(dav):
    phone(dav, "connect", auto=False)
    raw, entries = sample()
    txt = "local://" + sha256(raw.encode()).hexdigest()
    assert phone(dav, "import", id=txt, raw=raw)["count"] == 3
    epub = album()
    pictures = add(dav, "epub", epub, 3)
    dav.offline = True
    start = len(dav.calls)
    files = dict(dav.files)
    check_text(dav, txt, entries)
    check_album(dav, pictures)
    assert read_original(txt, ".txt") == raw.encode()
    assert read_original(pictures, ".publication/book.epub") == epub
    assert not dav.calls[start:] and files == dav.files, dav.calls[start:]
    print("PASS original TXT and EPUB unchanged byte-for-byte, no synchronization during notes operations")


if __name__ == "__main__":
    initialize()
    with server(nutstore=True) as fixture, reverse(fixture.server_port):
        run(fixture)
