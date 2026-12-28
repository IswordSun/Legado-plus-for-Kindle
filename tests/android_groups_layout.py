"""Phone layouts, state restoration and the WebDAV group toggle on the isolated AVD."""
import time
from android_groups_replay import initialize, organize, phone, SHELF, server
from android_groups_ui import OUT, tap, snap, cards, control, adb, reverse, launch, PACKAGE, nodes

SAMPLES=["plus-story-"+str(i) for i in range(1,7)]
LONG="一组名字很长的书，海风与山野"


def size(value):
    adb("shell","wm","size",value)
    time.sleep(.8)


def check_switch(expected):
    for node,_ in nodes():
        if node.get("text")=="书架分组和置顶":
            assert node.get("checked")==expected
            return
    raise AssertionError("missing group toggle")


def run(dav):
    assert adb("shell","wm","size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True,exist_ok=True)
    phone(dav,"connect",auto=False,groups=True)
    first=organize(dav,"create",name=LONG,books=SAMPLES[:1])["movedTo"]
    second=organize(dav,"create",name="山川纪行",books=SAMPLES[1:4])["movedTo"]
    organize(dav,"create",name="待整理")
    organize(dav,"set_group_pinned",group=first,enabled=True)
    cards("山川纪行","一组名字很长的书")
    snap("variety")
    organize(dav,"move_to_group",group=second,books=SAMPLES[4:5])
    organize(dav,"set_group_pinned",group=second,enabled=True)
    try:
        size("690x1430")
        cards("山川纪行","一组名字很长的书")
        control("管理")
        snap("compact")
        tap("管理")
        tap("山野手记")
        tap("橘子汽水")
        control("已选 2 本")
        size("1430x690")
        control("已选 2 本")
        control("移入分组")
        snap("landscape")
    finally:
        size("840x1640")
    control("已选 2 本")
    tap("取消")
    print("PASS 320 dp shelf, landscape and portrait retained both selected books")
    tap("我的")
    tap("WebDAV")
    control("书架分组和置顶")
    check_switch("true")
    tap("书架分组和置顶")
    adb("shell","input","swipe","405","1290","405","530","370")
    control("保存并同步")
    snap("options")
    start=len(dav.calls)
    tap("保存并同步")
    tap("继续")
    control("立即同步")
    check_switch("false")
    adb("shell","am","force-stop",PACKAGE)
    launch()
    tap("我的")
    tap("WebDAV")
    check_switch("false")
    assert not any(p==SHELF for _,p,_ in dav.calls[start:])
    print("PASS group switch saved after restart, no group requests while off")


if __name__=="__main__":
    initialize()
    with server(nutstore=True) as dav, reverse(dav.server_port):
        run(dav)
