"""Vertical selection grips on the isolated 840 x 1640, 320 dpi Android emulator."""
import time
from unittest.mock import patch

import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_groups_replay import initialize, phone
from android_groups_ui import adb, control, nodes, press, tap
from android_page_turn_ui import OUT, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_vertical_labels import clusters
from android_webdav_guest import server


def section(fmt, i):
    if i:
        return '<p>另一章</p>'
    return ('<style>body{writing-mode:vertical-rl}.base{color:#0000cf}'
            'sup{color:#aa0000;font-size:.625em;vertical-align:super}</style>'
            + '<p>望春風</p>'*5 + '<p>' + '山'*12
            + '雲水<span class="base">娘</span><sup>〔三〕</sup>，方知秋天明月。</p>'
              '<p>遠方月亮。</p>')


def drag(a, b, dx, dy, ms=610):
    adb('shell','input','swipe',*map(str,(a,b,a+dx,b+dy,ms)))
    time.sleep(.32)


def grip(name):
    return next(tuple(map(int,point)) for node,point in nodes()
                if node.get('content-desc')=='选区'+name)


def run(dav, cross):
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('vertical label',lambda t:'〔三〕' in text(t))
    x,y,z=clusters(snap('drag-before'),False)[0]
    drag(x,(y+z)//2,0,0,850)
    control('划线')
    if cross:
        drag(*grip('起点'),0,-41)
        drag(*grip('终点'),-56,-530)
        expected='水娘〔三〕，方知秋天明月。\n遠方'
    else:
        # Include the comma and retract one body cell. Each small glyph
        # occupies 26 pixels, so the new end is inside a replacement run.
        drag(*grip('终点'),0,119)
        drag(*grip('终点'),0,-41)
        expected='娘〔三〕'
    snap('drag-cross' if cross else 'drag-label')
    tap('划线')
    time.sleep(1)
    touch()
    tap('书架')
    saved=phone(dav,'snapshot',id=key)['marks']
    assert [mark['quote'] for mark in saved]==[expected],saved
    print('PASS vertical grips',repr(expected))


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    for cross in (False,True):
        initialize()
        with server() as dav, reader_reverse(dav.server_port):
            run(dav,cross)
