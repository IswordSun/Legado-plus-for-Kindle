"""One painted badge per distinct footnote, including split inline styles."""
from unittest.mock import patch
import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_groups_replay import initialize, phone
from android_groups_ui import control, tap, press
from android_page_turn_ui import OUT, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


def markup(fmt, i):
    if i:
        return "<p>另一页</p>"
    def ref(n):
        return ('<sup style="font-size:0.75em;vertical-align:super">'
                f'<a epub:type="noteref" href="#f{n}"> <img src="map.png" '
                f'alt="本条注释{n}" zy-footnote="本条注释{n}" class="epub-footnote1"/></a></sup>')
    definitions = ''.join(f'<aside epub:type="footnote" id="f{n}"><p>本条注释{n}</p></aside>'
                          for n in range(1,4))
    return (f'<p>独立脚注。{ref(1)}后面的文字。</p>'
            f'<p>相邻脚注。{ref(2)}{ref(3)}后面的文字。</p>'+definitions)


def badges(image):
    groups = []
    # The chapter heading uses the same accent. A round badge has equal
    # horizontal and vertical extents, unlike the title strokes in this area.
    pixels = image.load()
    for y in range(185, image.height-110):
        xs = [x for x in range(50,image.width-50)
              if pixels[x,y][1]-pixels[x,y][0]>48 and pixels[x,y][1]<160]
        if not xs:
            continue
        if not groups or y>groups[-1][-1][0]+2:
            groups.append([])
        groups[-1].append((y,xs))
    result = []
    for rows in groups:
        if len(rows)<16:
            continue
        y = rows[len(rows)//2][0]
        columns = sorted(set(x for _,xs in rows for x in xs))
        starts = [0]+[i for i in range(1,len(columns)) if columns[i]>columns[i-1]+2]
        diameter = rows[-1][0]-rows[0][0]+1
        centres = [((columns[a]+columns[b-1])//2,y)
                   for a,b in zip(starts,starts[1:]+[len(columns)])
                   if abs(columns[b-1]-columns[a]+1-diameter)<=2]
        if centres:
            result.append(centres)
    return result


def run(dav):
    phone(dav, "connect", auto=False)
    with patch.object(formats, "section", markup):
        key = add(dav, "epub", formats.make_book("epub"), 3)
    data = phone(dav, "probe", id=key, index=0)["page"]
    notes = data["notes"]
    raw = data["text"].encode()
    print("Marker ranges", [raw[n["start"]:n["end"]].decode() for n in notes])
    assert len(notes) == 3
    assert all(raw[n["start"]:n["end"]].decode() == " 注" for n in notes)
    dav.offline = True
    press(formats.NAMES["epub"])
    wait_for("marked prose", lambda t: "相邻脚注" in text(t))
    points = badges(snap("note-badges"))
    print("Badge centres", points)
    assert [len(row) for row in points] == [1,2], points
    for n,pt in enumerate(points[0]+points[1],1):
        touch(*pt)
        tree = wait_for("popup",lambda t:"注释" in text(t))
        assert f"本条注释{n}" in text(tree), text(tree)
        tap("关闭")
        wait_for("back to text",lambda t:"相邻脚注" in text(t))
    print("PASS one marker, adjacent independent markers and three distinct popups")


if __name__ == "__main__":
    OUT.mkdir(parents=True,exist_ok=True)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        run(fixture)
