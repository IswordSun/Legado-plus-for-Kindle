"""Check mixed writing directions and the geometry of vertical Chinese text in the lab AVD."""
import re
from unittest.mock import patch

from PIL import ImageChops

import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_groups_replay import initialize, phone
from android_groups_ui import adb, control, press, tap
from android_page_turn_ui import OUT, same, snap, swipe, touch
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


def section(fmt, i):
    if i:
        return '<p>横排章节</p>'
    return ('<style>body{writing-mode:vertical-rl}.seal{width:1em}'
            '.comment{font-size:.75em;color:#8c0000}</style>'
            '<p>江上清風<span class="comment">側批小字</span><img class="seal" src="map.png" alt="批"/>滿船星月。</p>'
            + ''.join(f'<p>第{i}行。海上明月，潮來潮去。</p>' for i in range(40)))


def heading_clauses(dav):
    from android_vertical_labels import clusters, select_one

    def titles(fmt,i):
        suffix='<sup>〔一〕</sup>' if i else ''
        return ('<style>body{writing-mode:vertical-rl}h2{font-size:1.5em}span{color:#a00000}</style>'
                '<h2>第十一回　湖畔春風送遠舟　<span>山間秋月照歸人</span>'+suffix+'</h2><p>正文開始</p>')

    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',titles):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    def openings(height):
        rows=phone(dav,'columns',id=key,index=0,limit=2,height=height)['result']
        return [row['opening'] for row in rows]

    # Stops are UTF-16 source positions. Android may keep the delimiter
    # on either side of a wrap. Never split a clause that fits by itself.
    assert openings(1440)[0]==[0,21]
    for height in (1150,760):
        for starts,body in zip(openings(height),(21,24)):
            assert starts[-1]==body and starts[-2] in (12,13),starts
            assert all(start in (0,4,5,12,13) for start in starts[:-1]),starts
    assert any(5<start<12 for start in openings(370)[0])
    title=formats.NAMES['epub']
    press(title)
    wait_for('回目',lambda t:'山間秋月' in text(t))
    frame=snap('heading-clause')
    (x,top,bottom),=clusters(frame,True)
    select_one(dav,key,title,'月',frame,x,(top+bottom)//2,60)
    print('PASS vertical titles, short and tall columns, raised suffix and single-character mark')


def heading_seals(dav):
    from io import BytesIO
    from PIL import Image
    from android_vertical_labels import clusters, select_one

    def titles(fmt,i):
        if i==2:
            return '<p>正文</p>'
        # Some editions split the illustrations and gloss across two spans.
        split='</span><span>' if i else ''
        return ('<style>body{writing-mode:vertical-rl}h2{font-size:1.5em}'
                'span{font-size:.75em;color:#a00000}img{width:1em}</style>'
                '<h2>第十一回　湖畔春風送遠舟　山間秋月<span>'
                '<img src="map.png" alt="圖章　長說明"/><img src="map.png" alt="側批"/>'
                +split+'如此方見此間妙處！</span>照歸人</h2><p>正文開始</p>')

    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(32,32),'blue').save(art,'PNG')
    with patch.object(formats,'section',titles),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    source=phone(dav,'probe',id=key,index=0)['page']['text']
    gloss,body=source.index('如此方見'),source.index('正文開始')
    dav.offline=True
    for height in (1440,510):
        rows=phone(dav,'columns',id=key,index=0,limit=2,height=height)['result']
        assert rows[0]['digest']==rows[1]['digest']
        for row in rows:
            starts=row['opening']
            assert row['pictures']==2 and not row['breaks'],row
            if height==1440:
                assert starts[1] in (12,13) and starts[2]==body,starts
            else:
                assert len(starts)==4 and gloss<starts[-1]<body,(starts,gloss,body)
    title=formats.NAMES['epub']
    press(title)
    wait_for('批语',lambda t:'如此方見' in text(t))
    frame=snap('title-seals')
    (x,top,bottom),=clusters(frame,True)
    (sx,sy,ey),=clusters(frame,False)
    assert abs(x-sx)<=2 and 50<=ey-sy<=65 and 0<top-ey<24,(x,top,sx,sy,ey)
    assert bottom-top>340
    same(frame,snap('title-seals-stable'))
    for y in (sy+12,ey-12):
        adb('shell','input','swipe',str(sx),str(y),str(sx),str(y),'850')
        tree=wait_for('图章',lambda t:'如此方見' in text(t))
        assert '划线' not in text(tree) and '写笔记' not in text(tree)
    same(frame,snap('title-seals-pressed'))
    select_one(dav,key,title,'如',frame,x,top+17,45)
    print('PASS title seals, inline gloss, narrow fallback, first glyph and reopen')


def publisher_colors(dav):
    from android_appearance import system

    def glosses(fmt,i):
        return ('<style>body{writing-mode:vertical-rl}.note{color:ReD}</style>'
                '<p><span class="note">朱批文字</span></p>'
                '<p><span style="color:#8c0000">深紅小字</span></p>'
                '<p><span style="color:rgb(0, 0, 255)">原書校注</span></p>')

    def level(rgb):
        def linear(v):
            return v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4
        return .05+sum(k*linear(v/255) for k,v in zip((.2126,.7152,.0722),rgb))

    def frame(name):
        wait_for('朱批文字',lambda t:'朱批文字' in text(t) and '1 / 1 页' in text(t))
        image=snap('vertical-ink-'+name)
        paper=level(image.getpixel((20,355)))
        # Sample solid stroke interiors, ignoring antialiasing around the edges.
        palette=image.crop((40,147,800,1516)).getcolors(840*1640)
        red=[(count,c) for count,c in palette if c[0]>c[1]+80 and c[0]>c[2]+80]
        blue=[(count,c) for count,c in palette if c[2]>c[1]+80 and c[2]>c[0]+80]
        assert len(red)>=2 and blue
        inks=[c for _,c in sorted(red,reverse=True)[:2]]+[max(blue)[1]]
        for ink in inks:
            ratio=level(ink)/paper
            assert max(ratio,1/ratio)>=4.49,(name,ink,ratio)
        if name!='night':
            assert (140,0,0) in inks,inks
        return image

    old=adb('shell','cmd','uimode','night').decode().strip().split()[-1]
    assert old in ('yes','no','auto')
    try:
        system('no')
        phone(dav,'connect',auto=False)
        with patch.object(formats,'section',glosses):
            key=add(dav,'epub',formats.make_book('epub'),3)
        page=phone(dav,'probe',id=key,index=0)['page']
        assert page['verticalLayout']>=8
        assert [s['rgb']&0xffffffff for s in page['styles'] if s['flags']&16]==[
            0xffff0000,0xff8c0000,0xff0000ff]
        dav.offline=True
        press(formats.NAMES['epub'])
        first=frame('day')
        system('yes')
        frame('night')
        system('no')
        same(first,frame('return'))
    finally:
        system(old)
    print('PASS publisher red, dark red and blue, contrast and day/night round trip')


def mixed_section(fmt, i):
    outer,inner=('v','h') if i==0 else ('h','v')
    return ('<style>.v{writing-mode:vertical-rl}.h{-webkit-writing-mode:horizontal-tb}'
            'span{color:#0000cf}</style>'
            f'<div class="{outer}"><p><span>正文第一段落</span></p>'
            f'<div class="{inner}"><p><span>校勘說明文字</span></p>'
            '<p>下一行說明</p></div><p><span>卷末批語結束</span></p></div>')


def mixed(dav):
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',mixed_section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    for index in (0,1):
        data=phone(dav,'probe',id=key,index=index)['page']
        assert data['verticalRl']==(index==0) and len(data['flowBreaks'])==2
    dav.offline=True
    title=formats.NAMES['epub']
    press(title)
    def frame(i):
        target=['正文第一段落','校勘說明文字','卷末批語結束'][i%3]
        wait_for(target,lambda t:target in text(t) and f'{i%3+1} / 3 页' in text(t))
        image=snap('direction-'+str(i))
        # Vertical editions retain publisher color. Horizontal prose uses the reader theme.
        def visible(rgb):
            r,g,b=rgb
            return b>135 and r<66 and g<66 if i%2==0 else max(rgb)<100
        ink=[(x,y) for y in range(147,1516) for x in range(40,800)
             if visible(image.getpixel((x,y)))]
        assert ink
        xs,ys=zip(*ink)
        width,height=max(xs)-min(xs),max(ys)-min(ys)
        assert (height>3*width if i%2==0 else width>1.5*height),(i,width,height)
        return image
    frame(0)
    touch(740,800)
    middle=frame(1)
    touch()
    tap('书架')
    press(title)
    same(middle,frame(1))
    for i in (2,3,4,5):
        touch(740,800)
        frame(i)
    for i in (4,3,2,1,0):
        touch(70,800)
        frame(i)
    print('PASS mixed directions, nested CSS, two chapters, reverse and reopen')


def verse_section(fmt, i):
    mode='horizontal-tb' if i else 'vertical-rl'
    return ('<style>body{writing-mode:'+mode+'}p{text-indent:0}'
            '.verse{padding:2em 0 0}.end{text-align:right}.reset{padding-top:0}'
            '.byline{margin:10em 0 0;padding:0}.combined{margin-inline-start:2em;padding-top:1em}'
            '.deep{margin-top:32em!important}'
            'span{color:#0000cf}</style>'
            '<p><span>木木</span></p><p class="verse"><span>'+'木'*46+'</span></p>'
            '<p class="verse reset"><span>木木</span></p>'
            '<p class="byline"><span>木木</span></p>'
            '<p class="combined"><span>木木</span></p>'
            '<p class="deep" style="margin:0"><span>木木</span></p>'
            '<p class="end"><span>木木</span></p>')


def legacy_indent(dav):
    from android_vertical_labels import clusters
    pair='\ue5e5\ue5e5'
    def section(fmt,i):
        if i:
            return '<p>横排章节</p>'
        return ('<style>body{writing-mode:vertical-rl}p{color:#a00000}</style>'
                '<p>　　春風</p><p>'+pair+'春風</p><p>'+pair+'「秋」</p>'
                '<p>\ue5e5春風</p><p>春'+pair+'風</p><p>'+pair+'\ue5e5春風</p>')
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    page=phone(dav,'probe',id=key,index=0)['page']
    assert page['verticalRl'] and page['text'].count('\ue5e5')==10
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('indent',lambda t:'春風' in text(t))
    frame=snap('vertical-legacy-indent')
    cols=clusters(frame,True)[::-1]
    print('Legacy indent columns',cols)
    assert len(cols)==6 and cols[0][1:]==cols[1][1:],cols
    assert abs(cols[2][1]-cols[1][1])<38
    assert cols[3][2]>cols[1][2] and cols[4][2]>cols[3][2] and cols[5][2]>cols[4][2]
    touch()
    tap('书架')
    press(formats.NAMES['epub'])
    wait_for('restored indent',lambda t:'春風' in text(t))
    same(frame,snap('vertical-legacy-restored'))
    print('PASS legacy indent, retained private glyphs and restore')


def verse(dav):
    from android_vertical_labels import clusters
    phone(dav, 'connect', auto=False)
    with patch.object(formats, 'section', verse_section):
        key=add(dav, 'epub', formats.make_book('epub'), 3)
    page=phone(dav,'probe',id=key,index=0)['page']
    assert page['verticalRl'] and [b.get('columnInset',0) for b in page['blocks']]==[0,-2000,0,0,-1000,0,0]
    assert [b.get('columnMargin',0) for b in page['blocks']]==[0,0,0,-10000,-2000,-32000,0]
    assert page['blocks'][-1]['align']==2
    horizontal=phone(dav,'probe',id=key,index=1)['page']
    assert not horizontal['verticalRl'] and all('columnInset' not in b and 'columnMargin' not in b
                                               for b in horizontal['blocks'])
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('verse',lambda t:'木木' in text(t))
    frame=snap('verse-columns')
    cols=clusters(frame,False)[::-1]
    print('Verse column bounds',cols)
    assert len(cols)==8
    top=cols[0][1]
    assert 72<=cols[1][1]-top<=80 and cols[2][1]==cols[1][1]
    assert cols[3][1]==top and cols[7][1]>1300
    assert 378<=cols[4][1]-top<=382 and 112<=cols[5][1]-top<=116
    assert 620<cols[6][1]-top<735
    touch()
    tap('书架')
    press(formats.NAMES['epub'])
    wait_for('reopened verse',lambda t:'木木' in text(t))
    same(frame,snap('verse-restored'))
    print('PASS verse, continuation, reset, signature and horizontal chapter isolation')


def run(dav):
    phone(dav, 'connect', auto=False)
    with patch.object(formats, 'section', section):
        key=add(dav, 'epub', formats.make_book('epub'), 3)
    data=phone(dav,'probe',id=key,index=0)['page']
    assert data['verticalRl'] and data['images'][0]['glyphEm']==1000
    assert any(s['scale']==750 and s['rgb']==0xff8c0000 for s in data['styles'])
    assert not phone(dav,'probe',id=key,index=1)['page']['verticalRl']
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('vertical chapter',lambda t: '江上清風' in text(t))
    first=snap('vertical-first')
    red=[(x,y) for y in range(120,1480) for x in range(35,806)
         if (lambda r,g,b: r>100 and g<55 and b<55)(*first.getpixel((x,y)))]
    assert red and min(x for x,y in red)>620
    assert max(y for x,y in red)-min(y for x,y in red)>70
    swipe(740,100)
    second=snap('vertical-second')
    assert ImageChops.difference(first,second).crop((50,160,780,1480)).getbbox()
    touch(70,800)
    same(first,snap('vertical-back'))
    x=str((min(x for x,y in red)+max(x for x,y in red))//2)
    y=str(min(y for x,y in red)+12)
    adb('shell','input','swipe',x,y,x,y,'800')
    control('划线')
    control('写笔记')
    snap('vertical-selection')
    print('PASS vertical CJK, small red annotation, seal, swipe, tap back and text selection')


def long_section(fmt, i):
    if i:
        return '<p>横排章节</p>'
    # Unique CJK code points let us verify the exact join without OCR.
    body = ''.join(chr(0x4e00+i) for i in range(3580))
    # With the Pixel 6 inset, 1384 cells plus indent fill exactly three
    # sheets. Counting the trailing newline's spacing adds a one-column page.
    paragraphs = (body[:1384], body[1384:1774], body[1774:])
    return '<style>body{writing-mode:vertical-rl}</style><p>'+'</p><p>'.join(paragraphs)+'</p>'


def long_chapter(dav):
    phone(dav, 'connect', auto=False)
    with patch.object(formats, 'section', long_section):
        key = add(dav, 'epub', formats.make_book('epub'), 3)
    source = phone(dav,'probe',id=key,index=0)['page']['text']
    dav.offline = True
    title = formats.NAMES['epub']
    press(title)
    footer = re.compile(r'章\s*·\s*(\d+) / (\d+) 页')

    def page(number):
        def ready(tree):
            match = footer.search(text(tree))
            return match and int(match[1]) == number
        tree = wait_for('column page '+str(number), ready, 18)
        total = int(footer.search(text(tree))[2])
        window = max((n.get('text','') for n,_ in tree), key=len)
        assert len(window)>60 and window in source
        return total, window

    total, first = page(1)
    assert 3 < total < 25
    windows = [first]
    frames = []
    seam = None
    for number in range(1,total+1):
        if number>1:
            touch(755,805)
            count, window = page(number)
            assert count == total
            if window != windows[-1]:
                seam = number
                windows.append(window)
        frame = snap('vertical-long-'+str(number))
        frames.append(frame)
        if number<total:
            # These paragraph lengths fill all but the final page.
            ink = frame.crop((0,210,840,1430)).convert('L').point(lambda x:255 if x<154 else 0)
            assert ink.getbbox() and ink.getbbox()[0]<165, (number,ink.getbbox())
    assert seam and ''.join(windows) == source
    for number in range(total-1,seam-2,-1):
        touch(65,805)
        page(number)
        same(frames[number-1],snap('vertical-long-back-'+str(number)))
    touch(755,805)
    page(seam)
    touch()
    tap('书架')
    press(title)
    page(seam)
    same(frames[seam-1],snap('vertical-long-resumed'))
    print('PASS complete columns, exact text join, stable chapter count, backward and restored',total,seam)


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        run(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        long_chapter(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        verse(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        legacy_indent(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        mixed(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        publisher_colors(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        heading_clauses(fixture)
    initialize()
    with server() as fixture, reader_reverse(fixture.server_port):
        heading_seals(fixture)
