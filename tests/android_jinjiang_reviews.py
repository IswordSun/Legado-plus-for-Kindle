"""Offline replay of mobile and desktop Jinjiang chapter links on LegadoLab."""
from pathlib import Path
from io import BytesIO
from PIL import Image, ImageChops
import json
import time
from urllib.parse import parse_qs, urlsplit

from android_groups_ui import adb, control, nodes, press, tap
from android_online_replay import Sites, initialize, phone, reverse, server, source
from android_reader_reviews import menu, open_badge
from source_replay import BOOK, CHAPTERS, KEYWORD, make_sources

OUT = Path(".build/lifecycle-evidence/android-jinjiang-reviews")
ORIGIN = "https://m.jjwxc.net"
DESKTOP = "https://www.jjwxc.net/onebook.php?novelid=72&chapterid="
REVERSE = "tcp:18937"
LINES = "听见远方的汽笛。<br>岸边有一盏灯。" + "<br>夜航的船驶向远方。" * 23
CDN = "/i9-static.jjwxc.net/tmp/emoji/"
LIST = "/www.jjwxc.net/app.jjwxc/Pc/Emoji/getList"
THREAD = "/www.jjwxc.net/app.jjwxc/Pc/Comment/getCommentAndReplyList"


def emoji_png(width):
    data = BytesIO()
    Image.new("RGB", (width, 24), (249, 17, 157)).save(data, format="PNG")
    return data.getvalue()


class Replay(Sites):
    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if not path.startswith(("/www.jjwxc.net/", "/m.jjwxc.net/", "/i9-static.jjwxc.net/")):
            return super().do_GET()
        if self.headers.get("Cookie") or self.headers.get("Authorization"):
            self.server.leaks.append(path)
        if path == LIST or path.startswith(CDN):
            self.server.icons.append(path)
            if self.headers.get("X-Reader") or self.headers.get("Referer") != (
                    "https://www.jjwxc.net" if path == LIST else None):
                self.server.leaks.append(path)
            if path == LIST:
                icons = [dict(emoji_name=name, emoji_url="https:/"+CDN+filename)
                         for name, filename in [("花", "flower.png"), ("坏图", "bad.png"),
                          ("大图", "wide.png"), ("越界", "../other.png"), ("跳转", "jump.png"),
                          ("超限", "oversize.png")]]
                return self.reply(200, json.dumps(dict(code=200, data=[dict(emoji_list=icons)])).encode(),
                                  **{"Content-Type": "application/json"})
            if path == CDN+"jump.png":
                return self.reply(302, Location="https:/"+CDN+"unexpected.png")
            data = {"flower.png": emoji_png(24), "bad.png": b"broken", "wide.png": emoji_png(129),
                    "oversize.png": emoji_png(24)+bytes(65536)}.get(path.split("/")[-1], b"")
            return self.reply(200, data, **{"Content-Type": "image/png"})
        pages = {
            "/m.jjwxc.net/html/search": self.routes["/html/search"].replace('href="book"', 'href="/book2/72"'),
            "/m.jjwxc.net/book2/72": self.routes["/html/book"].replace('href="toc"', 'href="/contents"'),
            "/m.jjwxc.net/contents": self.routes["/html/toc"].replace("chapter-1", "/book2/72/1")
                .replace("chapter-2", DESKTOP + "2"),
            "/m.jjwxc.net/book2/72/1": "<article>" + LINES + "</article>",
        }
        if path in pages:
            return self.reply(200, pages[path].encode(), **{"Content-Type": "text/html;charset=utf-8"})
        query = parse_qs(url.query)
        if path == THREAD:
            expected = "https://www.jjwxc.net/comment.php?novelid=72&chapterid=1&page=1"
            if self.headers.get("X-Reader") or self.headers.get("Referer") != expected:
                self.server.leaks.append(path)
            offset = int(query["offset"][0])
            if query != dict(novelid=["72"], chapterid=["1"], commentid=["5"], limit=["20"],
                             offset=[str(offset)]) or offset not in (20, 40):
                self.server.leaks.append(self.path)
                return self.reply(400)
            self.server.thread.append(offset)
            if len(self.server.thread) == 1:
                return self.reply(503)
            rows = [dict(commentid="5", novelid="72", chapterid="1", replyid=i,
                         commentauthor="旅人", commentbody=f"章评回复 {i}")
                    for i in range(offset+1,min(46,offset+21))]
            return self.reply(200,json.dumps(dict(code=200,data=dict(reply_list=rows))).encode(),
                              **{"Content-Type":"application/json"})
        if path == "/www.jjwxc.net/onebook.php" and query.get("chapterid") == ["2"]:
            return self.reply(200, b"<article>Chapter two.</article>", **{"Content-Type": "text/html"})
        if self.headers.get("X-Reader") or self.headers.get("Referer") != DESKTOP + (
                "2" if query.get("chapterid") == ["2"] else "1"):
            self.server.leaks.append(path)
        self.server.reviews.append(self.path)
        if path == "/www.jjwxc.net/comment.php":
            if query["chapterid"] == ["2"]:
                html = "<div id='comments_72'></div>"
            else:
                first = query["page"] == ["1"]
                body = "书信里藏着伏笔。" if first else "第二页的章评。"
                replies = [dict(commentid="5", novelid="72", chapterid="1", replyid=i,
                                commentauthor="旅人", commentbody=f"章评回复 {i}") for i in range(1, 21)]
                replies[0]["commentbody"] = "章评回复 1<img src='https:/"+CDN+"unexpected.png' title='花'>"
                thread = ("<div class='replycontent' id='reply_5'><script>document.write(showReplyList("
                          +json.dumps(replies)+", 'reply_5', '45', '0', '72', '1', '5', 'moreReplyGet5', 1));"
                          "</script></div>") if first else ""
                html = ("<span id='comment_default_reply_limit' data-limit='20'></span>"
                        "<div id='comments_72'><div data-commentid='5'><p class='tdtitle'>"
                        "<span class='redcommentreaderid'>读者甲</span>2026-12-02 10:10:10</p>"
                        f"<div class='readbody'>{body}</div>{thread}</div>")
                if first:
                    html += "<div data-commentid='6'><div class='readbody'>[花][坏图][大图][跳转][越界][超限]</div></div>"
                html += "</div>"
                if first:
                    html += "<a href='?novelid=72&amp;chapterid=1&amp;page=2'>下一页</a>"
            return self.reply(200, html.encode("gb18030"), **{"Content-Type": "text/html"})
        if path == "/www.jjwxc.net/onebook.php":
            first = sum("/onebook.php?" in x for x in self.server.reviews) == 1
            content = "已经修订的章节" if first else LINES
            html = f"<div id='paragraph_comment_content'>{content}</div>"
            return self.reply(200, html.encode("gb18030"), **{"Content-Type": "text/html"})
        if path.endswith("/getNovelParagraphCommentNum"):
            value = [dict(paragraph_id="2", comment_total=1)]
        elif path.endswith("/getCommentList") and query["paragraph_id"] == ["2"]:
            value = dict(commentTotal=1, commentList=[dict(paragraph_id=2, commentId="61",
                         commentAuthor="青禾", replyTotal="11", commentBody="岸边的人是谁？")])
        elif path.endswith("/getReplyList") and query["commentid"] == ["61"]:
            start = int(query["offset"][0])
            value = dict(replyList=[dict(replyAuthor="青禾", replyBody=f"第 {i} 条回复")
                                    for i in range(start+1, min(12, start+11))])
        else:
            return self.reply(404)
        self.reply(200, json.dumps(dict(code=200, data=value)).encode(), **{"Content-Type": "application/json"})


def snap(name):
    time.sleep(.3)
    (OUT / (name+".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def test_reader(dav):
    dav.RequestHandlerClass = Replay
    dav.reviews, dav.leaks, dav.icons, dav.thread = [], [], [], []
    phone(dav, "connect", sources=True, auto=False)
    rule = make_sources(ORIGIN)[0]
    rule.update(bookSourceName="晋江样站", bookSourceUrl=ORIGIN, header='{"X-Reader":"lab"}')
    private = dict(bookSourceName="授权样站", bookSourceUrl="https://private.example",
                   ruleReview=dict(deviceOrigin="https://private.example", chapterReviewUrl="/talk", contentRule="$.body"))
    source(dav, "import", rules=[rule, private])
    item, = phone(dav, "online", action="search", url=ORIGIN, keyword=KEYWORD, page=1)["result"]["items"]
    info = phone(dav, "online", action="info", hit=item)["result"]
    rows = phone(dav, "online", action="toc", info=info)["result"]
    assert [r["url"] for r in rows] == [ORIGIN+"/book2/72/1", DESKTOP+"2"]
    phone(dav, "online", action="add", info=info, chapters=rows)
    press(BOOK)
    control(CHAPTERS[0][0])
    snap("prose")
    menu()
    assert [urlsplit(x).path.split("/")[-1] for x in dav.reviews] == [
        "getNovelParagraphCommentNum", "onebook.php"], dav.reviews
    tap("评论")
    control("书信里藏着伏笔。")
    for _ in range(50):
        if len(dav.icons)>=6:
            break
        time.sleep(.1)
    snap("chapter")
    def check_icons(name):
        with Image.open(OUT / (name+".png")) as image:
            colors = image.convert("RGB").getcolors(maxcolors=image.width*image.height)
            pixels = sum(n for n,(r,g,b) in colors if r>235 and g<35 and 140<b<170)
            assert 650 < pixels < 1500, (pixels, dav.icons)
    check_icons("chapter")
    tap("查看 45 条回复")
    control("共 45 条回复")
    snap("chapter-replies")
    check_icons("chapter-replies")
    assert not dav.thread
    tap("下一页")
    control("章评回复 2")
    assert dav.thread == [20], dav.thread
    tap("下一页")
    control("章评回复 21")
    tap("下一页")
    control("章评回复 45")
    snap("chapter-replies-last")
    assert not any(n.get("text") == "下一页" for n,_ in nodes())
    tap("上一页")
    control("章评回复 21")
    tap("上一页")
    control("章评回复 2")
    tap("返回")
    control("书信里藏着伏笔。")
    assert len(dav.reviews) == 3 and dav.thread == [20,20,40], dav.thread
    tap("下一页")
    control("第二页的章评。")
    tap("段评")
    control("评论与当前章节或书源规则不匹配")
    snap("mismatch")
    tap("重试")
    control("查看第 2 段评论")
    tap("关闭")
    control(CHAPTERS[0][0])
    snap("badges")
    requested = list(dav.reviews)
    adb("shell", "input", "tap", "750", "830")
    time.sleep(.6)
    snap("next-page")
    adb("shell", "input", "tap", "60", "830")
    time.sleep(.6)
    snap("back-page")
    # Derive the badge fill from the actual theme. Returning must restore
    # the same badge at the same place, without reloading or shifting text.
    region = (0, 105, 840, 1510)

    def body(name):
        with Image.open(OUT / (name + ".png")) as image:
            return image.convert("RGB").crop(region)

    marked = body("badges")
    box = ImageChops.difference(body("prose"), marked).getbbox()
    assert box and 12 <= box[2]-box[0] <= 80 and 12 <= box[3]-box[1] <= 45, box
    area, fill = max(marked.crop(box).getcolors(80 * 45))
    assert area > 400, area
    assert ImageChops.difference(marked, body("back-page")).getbbox() is None

    def assert_no_badge(name):
        image = body(name)
        assert all(rgb != fill for _, rgb in image.getcolors(image.width * image.height)), name

    assert_no_badge("next-page")
    assert dav.reviews == requested
    open_badge(OUT / "prose.png", OUT / "back-page.png")
    control("岸边的人是谁？")
    snap("paragraph")
    tap("查看 11 条回复")
    control("第 1 条回复")
    tap("下一页")
    control("第 11 条回复")
    snap("replies")
    tap("返回")
    control("岸边的人是谁？")
    tap("关闭")
    control(CHAPTERS[0][0])
    adb("shell", "input", "tap", "750", "830")
    time.sleep(.6)
    adb("shell", "input", "tap", "750", "830")
    control(CHAPTERS[1][0])
    snap("new-chapter")
    assert_no_badge("new-chapter")
    menu()
    tap("评论")
    control("暂无评论")
    tap("关闭")
    assert not dav.leaks and len(dav.reviews) == 11, (dav.leaks, dav.reviews)
    assert dav.icons == [LIST]+[CDN+x+".png" for x in ("flower","bad","wide","jump","oversize")], dav.icons
    control(CHAPTERS[1][0])
    adb("shell", "input", "keyevent", "BACK")
    tap("发现")
    tap("书源管理")
    control("晋江样站")
    labels = [n.get("text") for n, _ in nodes()]
    assert "授权样站" in labels and labels.count("段评") == labels.count("章评") == 1, labels
    snap("sources")
    print("PASS public Jinjiang labels, GB18030, alignment retry, chapter replies 20+20+5 with retry and cached back, paragraph replies, emoji cache and fallback")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        adb("reverse", "--no-rebind", REVERSE, f"tcp:{dav.server_port}")
        try:
            test_reader(dav)
        finally:
            adb("reverse", "--remove", REVERSE)
