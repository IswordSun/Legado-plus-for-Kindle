"""Measure the rendered glyphs, not just Android layout boxes."""
import time
from android_appearance import OUT, shot
from android_groups_replay import initialize
from android_groups_ui import adb, tap
from android_reader_find_ui import bounds, wait_for

NAMES = ("森系", "海盐", "琥珀", "紫藤")


def check(name):
    tree = wait_for("Color swatches", lambda rows:
                    all(any(n.get("content-desc")==s for n,_ in rows) for s in NAMES))
    image = shot(name).convert("L")
    metrics = []
    for title in NAMES:
        cell, = [n for n,_ in tree if n.get("content-desc")==title]
        left, top, right, bottom = bounds(cell)
        assert bottom-top == 168, (title, bounds(cell))
        centers = []
        for low, high in [(12,86),(94,150)]:
            pts = [(x,y) for y in range(top+low,top+high) for x in range(left+8,right-8)
                   if image.getpixel((x,y)) < 155]
            assert pts, title
            xs,ys = zip(*pts)
            centers.append((min(xs)+max(xs)+1)/2)
            assert abs(centers[-1]-(left+right)/2) <= 3, (title, centers, bounds(cell))
        metrics.append((title,centers,max(ys)-min(ys)+1,min(ys)))
    for idx in (2,3):
        values = [m[idx] for m in metrics]
        assert max(values)-min(values) <= 3, metrics
    print("PASS", name, metrics)


if __name__ == "__main__":
    initialize()
    OUT.mkdir(exist_ok=True, parents=True)
    assert adb("shell","wm","size").strip().endswith(b"840x1640")
    scale=adb("shell","settings","get","system","font_scale").decode().strip()
    try:
        tap("我的")
        tap("外观")
        check("labels")
        tap("取消")
        adb("shell","wm","size","640x1600")
        adb("shell","settings","put","system","font_scale","1.35")
        time.sleep(1.2)
        tap("外观")
        tap("琥珀")
        check("labels-narrow")
    finally:
        if scale=="null":
            adb("shell","settings","delete","system","font_scale")
        else:
            adb("shell","settings","put","system","font_scale",scale)
        adb("shell","wm","size","840x1640")
