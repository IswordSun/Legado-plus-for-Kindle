"""Foreground Wi-Fi transfer on LegadoLab, emulator-5576, with only synthetic data.

Install --plus-lab first. Uses 127.0.0.1 on both sides of a temporary ADB
forward. Neither the fresh access code nor the screen dump is logged.
"""
import http.client
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.parse import quote

from android_groups_replay import PACKAGE, initialize, reverse, server
from android_groups_ui import adb, cards, control, launch, nodes, tap
from android_companion_replay import ANDROID
from android_formats_guest import epub, palm
from android_sources_replay import sources
from android_words_replay import words
from dictionary_replay import star_fixture
from source_replay import make_sources


@contextmanager
def receive():
    tap("导入书籍")
    tap("Wi-Fi 传书")
    control("访问码")
    labels = [n.get("text", "") for n, _ in nodes()]
    address, = [s for s in labels if re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+", s)]
    pin, = [s for s in labels if re.fullmatch("[0-9]{6}", s)]
    port = int(address.rsplit(":", 1)[-1])
    assert 1024 < port <= 65535
    local = f"tcp:{port}"
    adb("forward", "--no-rebind", local, local)

    def send(kind, *files, status=200, cut=False, wrong=False):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=25)
        try:
            if kind == "page":
                c.request("GET", "/")
            else:
                payload = b"".join(raw for name, raw in files)
                headers = {
                    "Origin": address,
                    "X-Plus-Code": "wrong" if wrong else pin,
                    "X-Plus-Files": ",".join(quote(name) + ":" + str(len(raw)) for name, raw in files),
                    "Content-Length": str(len(payload)),
                }
                c.request("POST", "/" + kind, payload[:12] if cut else payload, headers)
                if cut:
                    # ADB tears down both halves when its client closes a
                    # write end. Check the phone's result, not a lost reply.
                    c.sock.shutdown(socket.SHUT_WR)
                    control("传输或导入失败，请检查文件和手机剩余空间")
                    return
            result = c.getresponse()
            body = result.read().decode()
            assert result.status == status, (kind, result.status, body[:100])
            return body
        finally:
            c.close()

    try:
        yield send
        tap("停止接收")
        control("开源阅读plus")
        try:
            send("page")
        except (OSError, http.client.HTTPException):
            pass
        else:
            raise AssertionError("Wi-Fi receiver remained active after leaving")
    finally:
        adb("forward", "--remove", local)


def replay():
    initialize()
    book = ("风与潮.txt", "第一章 初见\n海岸很远，潮水漫过来。\n第二章 日出\n沿着栈道向前。\n".encode())
    font = (ANDROID / "app/src/main/assets/fonts/LegadoRareHan.ttf").read_bytes()
    dictionary = ("岛屿.tsv", "远行\t去往遥远的地方\n晨光\t清晨的阳光\n".encode())
    star = [("海港." + k, v) for k, v in star_fixture(True).items()]
    source = make_sources("http://127.0.0.1:19888")[0]
    source.update(enabled=False)

    with receive() as send:
        assert "选择" in send("page")
        send("connect", wrong=True, status=403)
        send("connect")
        send("books", ("不完整.txt", book[1]), cut=True)
        send("books", ("不支持.bin", b"noop"), status=422)
        for data in (book, book, ("星图.epub", epub("星图")),
                     ("潮汐.mobi", palm("mobi", "潮汐")), ("港湾.azw3", palm("azw3", "港湾"))):
            assert "书架" in send("books", data)
        print("PASS interrupted TXT, retry, duplicate, EPUB, MOBI, AZW3")
        send("fonts", ("无效.ttf", b"invalid font" * 128), status=422)
        assert "远山字体" in send("fonts", ("远山字体.ttf", font))
        assert "远山字体" in send("fonts", ("重复字体.ttf", font))
        assert "同名" in send("dictionary", ("海港.ifo", star[0][1]), status=422)
        assert "2 条" in send("dictionary", dictionary)
        assert "已有" in send("dictionary", (dictionary[0], "远行\t不应覆盖\n".encode()), status=422)
        assert "7 条" in send("dictionary", *reversed(star))
        print("PASS font validation, deduplication and dictionary components")

        send("sources", ("空.json", b"[]"), status=422)
        with ThreadPoolExecutor(max_workers=1) as worker:
            for name, button in (("取消新增", "取消"), ("海岛书屋", "确认导入"),
                                 ("取消修改", "取消"), ("远山书院", "确认覆盖")):
                rule = dict(source, bookSourceName=name)
                upload = worker.submit(send, "sources", ("书源.json", json.dumps(rule).encode()),
                                       status=422 if button == "取消" else 200)
                control(name)
                tap(button)
                upload.result()
        print("PASS source review, cancellation, confirmation and replacement")

    cards("星图", "风与潮", "潮汐", "港湾", absent=("不完整",))
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    cards("星图", "风与潮", "潮汐", "港湾", absent=("不完整",))
    saved = adb("shell", "-T", "run-as", PACKAGE, "cat", "shared_prefs/local-fonts.xml").decode()
    assert "远山字体" in saved and "重复字体" not in saved and "无效" not in saved
    with server(nutstore=True) as dav, reverse(dav.server_port):
        catalog = words(dav, "catalog")["items"]
        assert {x["name"] for x in catalog} == {"航海", "岛屿"}
        assert "去往遥远的地方" in words(dav, "lookup", term="远行")["card"]["meaning"]
        assert "灯塔" in words(dav, "lookup", term="beacon")["card"]["meaning"]
        accepted = sources(dav)
        assert len(accepted) == 1 and accepted[source["bookSourceUrl"]]["bookSourceName"] == "远山书院"
    print("PASS receiver stopped, shelf, font, source and both dictionaries after restart")


if __name__ == "__main__":
    replay()
