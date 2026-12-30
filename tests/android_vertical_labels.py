"""Column-end superscripts on the isolated 840 x 1640, 320 dpi Android emulator."""
from unittest.mock import patch
import time

from PIL import ImageChops

import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_groups_replay import initialize, phone
from android_groups_ui import adb, control, press, tap
from android_page_turn_ui import OUT, same, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


def sample(fmt, i):
    if i:
        return '<p>另一章</p>'
    # Put the blue base and the small red label on both sides of a column break.
    return ('<style>body{writing-mode:vertical-rl}sup{font-size:.625em;vertical-align:super;'
            'color:#a00000}.base{color:#0000cf}</style>' +
            ''.join('<p>'+'木'*j+'<span class="base">娘</span><sup>〔三〕</sup>，方知。</p>'
                    for j in range(28,34)))


def clusters(frame,red):
    pixels=frame.load()
    cols=[]
    for x in range(40,800):
        hits=[]
        for y in range(97,1516):
            r,g,b=pixels[x,y]
            if (red and r>115 and g<61 and b<61) or (not red and b>135 and r<66 and g<66):
                hits.append(y)
        if not hits: continue
        if not cols or x-cols[-1][-1][0]>7: cols.append([])
        cols[-1].append((x,hits))
    return [((c[0][0]+c[-1][0])//2,min(min(v) for x,v in c),max(max(v) for x,v in c)) for c in cols]


def punctuation_section(fmt, i):
    if i:
        return '<p>另一章</p>'
    return ('<style>body{writing-mode:vertical-rl}span{color:#a00000}</style>' +
            ''.join('<p>'+'木'*n+'<span>「風。」</span>春</p>' for n in range(27,33)))


def select_one(dav,key,title,quote,frame,x,y,length):
    adb('shell','input','swipe',str(x),str(y),str(x),str(y),'850')
    control('划线')
    control('写笔记')
    snap('single-selected-'+quote)
    tap('划线')
    time.sleep(1)
    marked=snap('single-marked-'+quote)
    region=(x-35,max(95,y-80),x+50,min(1520,y+165))
    diff=ImageChops.difference(marked,frame).crop(region).getbbox()
    print('Mark near',quote,diff)
    assert diff and diff[2]-diff[0]<=4 and abs(diff[3]-diff[1]-length)<=1,diff
    assert diff[1]+region[1]<=y<diff[3]+region[1]
    if quote in ('娘','三'):
        # A raised character has its own axis. Its rule must stay beside
        # the small character, not at the far edge of the parent column.
        distance=diff[2]+region[0]-x
        assert abs(distance-length/2)<=4,(quote,distance,length)
    touch()
    tap('书架')
    saved=phone(dav,'snapshot',id=key)['marks']
    assert [mark['quote'] for mark in saved]==[quote],saved
    press(title)
    wait_for('saved reference',lambda t:quote in text(t))
    time.sleep(1)
    restored=snap('single-restored-'+quote)
    assert not ImageChops.difference(marked,restored).crop(region).getbbox()
    return restored


def double_dash(dav):
    def chapter(fmt,i):
        if i:
            return '<p>次章</p>'
        return ('<style>body{writing-mode:vertical-rl}span{color:#a00000}</style>' +
                ''.join('<p>'+'木'*n+'<span>——</span>春</p>' for n in range(27,33)))

    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',chapter):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    title=formats.NAMES['epub']
    press(title)
    wait_for('双破折号',lambda t:'——春' in text(t))
    frame=snap('column-dashes')
    bars=clusters(frame,True)
    assert len(bars)==6,bars
    for x,top,bottom in bars:
        assert 73<=bottom-top<=81,(x,top,bottom)
        assert all(frame.getpixel((x,y))[1]<61 for y in range(top,bottom+1))
    x,top,bottom=bars[2]
    # Mark only the lower half of the continuous stroke and reopen offline.
    select_one(dav,key,title,'—',frame,x,bottom-18,41)
    print('PASS six uninterrupted double dashes, second cell selectable')


def punctuation(dav):
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',punctuation_section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    page=phone(dav,'probe',id=key,index=0)['page']
    assert page['text'].count('「風。」春')==6
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('vertical punctuation',lambda t:'「風。」春' in text(t))
    frame=snap('verse-quotation')
    groups=clusters(frame,True)
    print('Quoted runs',groups)
    assert len(groups)==6 and all(bottom-top>100 for _,top,bottom in groups)
    x,y,_=groups[2]
    select_one(dav,key,formats.NAMES['epub'],'風',frame,x,y+38,41)
    # A tap on the adjacent stop must still toggle the menu in the middle
    # third. The precise highlight itself opens its own detail.
    touch(x,y+80)
    control('书架')
    touch()
    touch(x,y+38)
    # Details opened directly from the passage have no jump-back action.
    control('划线详情')
    control('風')
    control('添加笔记')
    snap('single-detail')
    print('PASS short quotation intact at six column positions')


def editorial(dav,label='[脂硯。]'):
    def section(fmt,i):
        if i:
            return '<p>另一章</p>'
        return ('<style>body{writing-mode:vertical-rl}.red{color:#a00000}</style>' +
                ''.join('<p>'+'木'*n+f'<span class="red">{label}</span>春</p>' for n in range(27,33)))
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('editorial brackets',lambda t:label in text(t))
    frame=snap('vertical-brackets' if label[0]=='[' else 'vertical-year')
    groups=clusters(frame,True)
    assert len(groups)==6 and all((len(label)-2)*41<bottom-top<len(label)*41+4
                                  for _,top,bottom in groups),groups
    if label[0]!='[':
        print('PASS intact bracketed years at six column positions')
        return
    x,y,bottom=groups[2]
    # The centre of the five-cell bracketed range is the second Han glyph.
    select_one(dav,key,formats.NAMES['epub'],'硯',frame,x,(y+bottom)//2,41)
    print('PASS six complete editorial notes and exact selection inside brackets')


def search_one(dav):
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',sample):
        add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('ready',lambda t:'〔三〕' in text(t))
    frame=snap('single-search-before')
    x,y,z=clusters(frame,False)[2]
    adb('shell','input','swipe',str(x),str((y+z)//2),str(x),str((y+z)//2),'850')
    tap('查全书')
    tree=wait_for('find selected base',lambda t:'找到 6 处' in text(t) and '娘〔三〕' in text(t))
    control('娘')
    point=next(pt for n,pt in tree if '娘〔三〕' in n.get('text',''))
    adb('shell','input','tap',*point)
    wait_for('reader result',lambda t:'返回原处' in text(t))
    result=snap('single-search-result')
    pixels=result.load()
    hits=[(x,y) for x in range(40,805) for y in range(100,1525) if pixels[x,y]==(138,219,196)]
    left,right=min(hits)[0],max(hits)[0]
    top,bottom=min(y for x,y in hits),max(y for x,y in hits)
    # A fractional screen translation can blend one edge pixel. Check
    # against the glyphs on this frame as well as the nominal cell size.
    assert abs(bottom-top+1-41)<=1,(top,bottom)
    (base,end),=[(y,z) for x,y,z in clusters(result,False) if left<=x<=right]
    assert top<=base<=bottom and top<=end<=bottom
    assert all(z<top or y>bottom for x,y,z in clusters(result,True) if left<=x<=right)
    print('PASS single glyph selection query and exact search highlight')


def run(dav,quote='娘'):
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',sample):
        key=add(dav,'epub',formats.make_book('epub'),3)
    data=phone(dav,'probe',id=key,index=0)['page']
    assert data['text'].count('娘〔三〕，方知。')==6
    dav.offline=True
    title=formats.NAMES['epub']
    press(title)
    wait_for('column end',lambda t:'〔三〕' in text(t))
    frame=snap('punct-after-label')
    bases=clusters(frame,False)
    labels=clusters(frame,True)
    assert len(bases)==len(labels)==6,(bases,labels)
    for (x,top,end),(sx,y,bottom) in zip(bases,labels):
        assert abs(x-sx)<18 and 0<y-end<33 and bottom-y>32,(bases,labels)
    touch()
    tap('书架')
    press(title)
    wait_for('reopened',lambda t:'〔三〕' in text(t))
    same(frame,snap('punct-restored'))
    x,y,z=(bases if quote=='娘' else labels)[2]
    select_one(dav,key,title,quote,frame,x,(y+z)//2,41 if quote=='娘' else 26)
    print('PASS six intact raised labels, source text, colour, reopen and selection')


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    for quote in ('娘','三'):
        initialize()
        with server() as fixture,reader_reverse(fixture.server_port):
            run(fixture,quote)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        punctuation(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        double_dash(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        editorial(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        editorial(fixture,'(一七六○)')
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        search_one(fixture)
