"""Foreground time and statistics UI, only on the disposable Android 15 AVD."""
from contextlib import ExitStack
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import time

from android_webdav_replay import (PACKAGE, ENTRY, adb, control, phone, server, verify_emulator, OTHER, OTHER_URL)
from android_stats_replay import STATS

OUT = Path(".build/lifecycle-evidence/reading-stats-mobile")
TITLES = ("极光邮局", "风穿过山谷", "路灯下的旅人", "湖边的七个夏天", "没有寄出的信",
          "沿海岸线慢慢走", "一座岛的地图", "云端的帆船", "树梢间的月亮", "雨后的老街", "迁徙的候鸟", "山海之间")


def tap(label):
    control(label, tap=True)


def snap(name):
    time.sleep(.55)
    (OUT / (name+".png")).write_bytes(adb("exec-out","screencap","-p"))


def swipe():
    adb("shell", "input", "swipe", "490", "1290", "490", "325", "420")
    time.sleep(.45)


def back():
    adb("shell","input","keyevent","BACK")


def fixture(today):
    row=dict(total=0,days={},years={},books={})
    for i in range(185):
        if i % 13 in (2,5,6,9): continue
        d=today-timedelta(days=i)
        day,year=d.strftime("%Y%m%d"),str(d.year)
        slot=(i%8 if i<30 else i%len(TITLES))
        n=120+((i*113+17)%23)*210
        entry=row["books"].setdefault(f"{slot+1:032x}",dict(title=TITLES[slot],seconds=0,days={}))
        entry["days"][day]=n
        entry["seconds"]+=n
        row["days"][day]=n
        row["years"][year]=row["years"].get(year,0)+n
        row["total"]+=n
    return row


def wait_own(dav):
    end=time.monotonic()+12
    while time.monotonic()<end:
        devices=json.loads(dav.files.get(STATS,b"{}"))
        if devices:
            assert len(devices)==1
            return next(iter(devices.values()))
        time.sleep(.2)
    raise AssertionError("Android did not upload after returning to the shelf")


def run():
    assert __debug__ and PACKAGE=="org.legado.plus.lab"
    verify_emulator()
    assert adb("shell","wm","size").strip().endswith(b"840x1640")
    OUT.mkdir(parents=True,exist_ok=True)
    adb("shell","run-as",PACKAGE,"id")
    assert b"Success" in adb("shell","pm","clear",PACKAGE)
    adb("shell","am","start","-W","-n",f"{PACKAGE}/{ENTRY}")
    control("开源阅读plus")
    with ExitStack() as stack:
        dav=stack.enter_context(server(nutstore=True))
        port=f"tcp:{dav.server_port}"
        adb("reverse","--no-rebind",port,port)
        stack.callback(adb,"reverse","--remove",port)
        phone(dav,"connect")
        phone(dav,"import",id=OTHER_URL,raw=OTHER)
        tap("我的")
        tap("阅读统计")
        control("今日阅读")
        tap("阅读排行")
        control("近期暂无单本阅读记录")
        snap("empty")
        tap("返回我的")
        tap("书架")
        tap("星港样书")
        control("第一章 晨雾")
        time.sleep(3.2)
        tap("书签与笔记")
        control("知道了")
        time.sleep(.4)
        before=json.loads(adb("shell","run-as",PACKAGE,"cat","no_backup/reading-local.json"))
        time.sleep(4)
        assert json.loads(adb("shell","run-as",PACKAGE,"cat","no_backup/reading-local.json"))==before
        tap("知道了")
        time.sleep(2.4)
        back()
        row=wait_own(dav)
        active=row["total"]-next(iter(before.values()))["total"]
        assert row["total"]>=5 and 2<=active<=5 and len(row["books"])==1,(row,active)
        assert next(iter(row["books"].values()))["title"]=="星港样书"
        print("PASS visible page timed, dialog excluded, auto-upload on exit",row["total"],active)
        raw=dav.files[STATS]
        tap("山野手记")
        control("第一章 松针落在纸上")
        time.sleep(2)
        back()
        time.sleep(.7)
        samples=json.loads(adb("shell","run-as",PACKAGE,"cat","no_backup/reading-samples.json"))
        trial=next(iter(samples.values()))
        assert trial["total"]>=2 and dav.files[STATS]==raw
        print("PASS trial stayed local",trial["total"])
        today=date.fromisoformat(adb("shell","date","+%Y-%m-%d").decode().strip())
        peer=fixture(today)
        devices=json.loads(raw)
        devices["c"*32]=peer
        with dav.lock:
            data=json.dumps(devices,ensure_ascii=False).encode()
            dav.files[STATS]=data
            dav.etags[STATS]="revision-"+sha256(data).hexdigest()
        # Restart without any explicit sync command.
        adb("shell","am","force-stop",PACKAGE)
        adb("shell","am","start","-W","-n",f"{PACKAGE}/{ENTRY}")
        control("开源阅读plus")
        tap("我的")
        tap("阅读统计")
        control("近半年阅读热力图")
        snap("overview")
        tap("前一天")
        snap("yesterday")
        swipe()
        for tab in ("月","年","累计","周"):
            tap(tab)
            snap({"月":"month","年":"year","累计":"five-years","周":"week"}[tab])
        tap("阅读排行")
        control("单本阅读时长 TOP 10")
        snap("recent")
        tap("全部")
        snap("all")
        back()
        control("阅读偏好")
        back()
        total=phone(dav,"snapshot",id=OTHER_URL)["stats"]
        assert total["total"]==row["total"]+peer["total"]+trial["total"],total["total"]
        assert len(total["books"])==len(peer["books"])+2
        assert dav.files[STATS]==data
        print("PASS restart, remote merge, heatmap, four charts, both rankings, no repeated upload")


if __name__=="__main__":
    run()
