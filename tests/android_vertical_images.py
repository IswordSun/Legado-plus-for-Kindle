"""Test physical em sizing of vertical EPUB images on the isolated 320 dpi AVD."""
from io import BytesIO
import time
from unittest.mock import patch

from PIL import Image
import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_groups_replay import initialize, phone
from android_groups_ui import press, tap
from android_page_turn_ui import OUT, snap, touch, same
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


def section(fmt, i):
    if i:
        return '<p>横排章节</p>'
    return ('<style>body{writing-mode:vertical-rl}.strip{width:1em;height:auto}'
            '.small{height:1em;width:auto}.figure{width:4em}</style>'
            '<p>首列<img class="strip" src="map.png" alt="长字图"/>末字</p>'
            '<p>次列<img class="small" src="map.png" alt="小字图"/>末字</p>'
            '<p><img class="figure" src="map.png" alt="插图"/></p>'
            '<p><span style="font-size:.75em">夾批<span><img class="strip" src="map.png"/></span></span></p>'
            '<p><span style="font-size:.75em"><img class="small" src="map.png" style="font-size:.8em"/></span></p>'
            '<p>末列<img class="strip" src="map.png"/></p>')


def dimensions(frame):
    # Keep each red strip in a separate column. Neither a following character
    # nor a neighboring illustration should be painted over these pixels.
    pixels = frame.load()
    runs = []
    for x in range(35,805):
        ys = [y for y in range(90,1520)
              if pixels[x,y][0]>200 and max(pixels[x,y][1:])<60]
        if not ys:
            continue
        if not runs or x>runs[-1][-1][0]+1:
            runs.append([])
        runs[-1].append((x,ys))
    return [(len(run),max(len(ys) for _,ys in run)) for run in reversed(runs)]


def viewport(dav):
    def page(fmt,i):
        width='50%' if i==2 else '100%'
        svg=(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="100%">'
             '<g><image href="map.png" width="84" height="112"/></g></svg>')
        return svg+('<p>圖版題注</p>' if i==1 else '')

    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(84,112),(255,0,0)).save(art,'PNG')
    with patch.object(formats,'section',page),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    for i in range(3):
        data=phone(dav,'probe',id=key,index=i)['page']
        assert bool(data.get('viewportSvg'))==(i==0), (i,data.keys())
    dav.offline=True
    press(formats.NAMES['epub'])
    time.sleep(2)
    frame=snap('viewport-svg-sample')
    for x in (4,420,835):
        ys=[y for y in range(90,1520) if frame.getpixel((x,y))==(255,0,0)]
        assert abs(len(ys)-1120)<=2,(x,len(ys))
    # No orphaned progress chip in the letterbox below the image.
    assert frame.getpixel((100,1560))==frame.getpixel((750,1560))
    touch(740,800)
    wait_for('visible caption',lambda t:'圖版題注' in text(t))
    snap('viewport-svg-caption')
    touch(70,800)
    time.sleep(1)
    same(frame,snap('viewport-svg-return'))
    print('PASS standalone viewport, caption, narrower SVG and return')


def inset_figure(dav):
    # Map the last 1/30 of the picture to blue. Losing the paragraph inset
    # from the fit calculation cuts off this band at the bottom of the column.
    def page(fmt,i):
        if i:
            return '<p>下一章</p>'
        return ('<style>body{writing-mode:vertical-rl}.figure{padding-top:2em}img{width:14em}</style>'
                '<p>前文</p><p class="figure"><img src="map.png" alt="圖版"/></p><p>後文</p>')
    phone(dav,'connect',auto=False)
    art=BytesIO()
    im=Image.new('RGB',(420,1200),(255,0,0))
    im.paste((0,0,255),(0,1160,420,1200))
    im.save(art,'PNG')
    with patch.object(formats,'section',page),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    data=phone(dav,'probe',id=key,index=0)['page']
    assert data['blocks'][1]['columnInset']==-2000
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('figure and adjacent text',lambda t:all(s in text(t) for s in ('前文','後文')))
    frame=snap('plate-inset')
    pixels=frame.load()
    red=[y for y in range(90,1560) if pixels[400,y]==(255,0,0)]
    blue=[y for y in range(90,1560) if pixels[400,y]==(0,0,255)]
    width=sum(pixels[x,800]==(255,0,0) for x in range(840))
    assert red and blue and 41<=len(blue)<=46,(len(red),len(blue))
    height=blue[-1]-red[0]+1
    assert abs(width-height*420/1200)<=2,(width,height)
    assert 1290<=height<=1360 and blue[-1]<1540,(height,blue[-1])
    touch()
    tap('书架')
    press(formats.NAMES['epub'])
    wait_for('reopened figure',lambda t:'後文' in text(t))
    same(frame,snap('plate-inset-restored'))
    print('PASS inset illustration',width,height,'bottom band',len(blue))


def run(dav):
    phone(dav,'connect',auto=False)
    art = BytesIO()
    Image.new('RGB',(42,205),(255,0,0)).save(art,'PNG')
    with patch.object(formats,'section',section),patch.object(formats,'ART',art.getvalue()):
        key = add(dav,'epub',formats.make_book('epub'),3)
    data = phone(dav,'probe',id=key,index=0)['page']
    dav.offline = True
    title = formats.NAMES['epub']
    press(title)
    wait_for('vertical strips',lambda t:'首列' in text(t))
    frame = snap('vertical-dimensions')
    sizes = dimensions(frame)
    print('width 1em, height 1em, width 4em, inherited, nested, restored',sizes)
    assert len(sizes)==6
    for actual,expected in zip(sizes,[(38,185),(8,38),(152,742),(29,142),(5,23),(38,185)]):
        assert all(abs(a-b)<=1 for a,b in zip(actual,expected)), (actual,expected)
    first,second,third,small,nested,restored = data['images']
    assert first['widthEm']==second['heightEm']==1000 and third['widthEm']==4000
    assert first['glyphEm']==second['glyphEm']==1000 and 'glyphEm' not in third
    assert small['widthEm']==750 and nested['heightEm']==600 and restored['widthEm']==1000
    touch()
    tap('书架')
    press(title)
    wait_for('reopened strips',lambda t:'首列' in text(t))
    same(frame,snap('vertical-dimensions-restored'))
    print('PASS vertical image axes, scaling and reopen')


def night_glyphs(dav):
    from android_appearance import system
    from android_groups_ui import adb

    def sample(fmt,i):
        if i:
            return '<p>下一章</p>'
        # Reuse the same transparent image as a glyph, a calligraphic strip
        # and a larger illustration. They must not share a recoloured bitmap.
        return ('<style>body{writing-mode:vertical-rl}</style>'
                '<p>正文<img src="map.png" style="width:1em"/>批語</p>'
                '<p><img src="map.png" style="width:3em"/></p>'
                '<p><img src="map.png" style="width:5em"/></p>')

    def bands(frame,night):
        strips=[]
        # Red coverage survives compositing over either page colour. A fixed
        # RGB cutoff loses a different number of antialiased pixels in each.
        pixels=frame.load()
        for x in range(35,805):
            ys=[y for y in range(100,1510)
                if pixels[x,y][0]-max(pixels[x,y][1:3])>128]
            if ys:
                if not strips or x>strips[-1][-1][0]+1:
                    strips.append([])
                strips[-1].append((x,ys))
        assert len(strips)==3, [len(s) for s in strips]
        widths=[]
        for i,strip in enumerate(reversed(strips)):
            x,ys=strip[len(strip)//2]
            widths.append(len(strip))
            red=pixels[x,ys[len(ys)//2]]
            assert red[0]>200 and max(red[1:3])<60,(i,red)
            ink=frame.getpixel((x,min(ys)-len(strip)))
            if night and i<2:
                assert min(ink)>175,(i,ink)
            else:
                assert max(ink)<12,(i,ink)
        assert widths[0]<widths[1]<widths[2]
        return widths

    original=adb('shell','cmd','uimode','night').decode().strip().split()[-1]
    assert original in ('auto','yes','no')
    try:
        system('yes')
        phone(dav,'connect',auto=False)
        art=BytesIO()
        im=Image.new('RGBA',(40,160))
        im.paste((0,0,0,255),(5,20,35,100))
        im.paste((255,0,0,255),(5,100,35,125))
        im.save(art,'PNG')
        with patch.object(formats,'section',sample),patch.object(formats,'ART',art.getvalue()):
            add(dav,'epub',formats.make_book('epub'),3)
        dav.offline=True
        press(formats.NAMES['epub'])
        wait_for('night glyph',lambda t:'批語' in text(t))
        time.sleep(1)
        widths=bands(snap('vertical-night-glyphs'),True)
        system('no')
        wait_for('light glyph',lambda t:'批語' in text(t))
        light=bands(snap('vertical-light-glyphs'),False)
        assert light==widths,(light,widths)
        print('PASS night ink, preserved red, original plate and light mode',widths)
    finally:
        system(original)


def corrections(dav):
    from android_vertical_labels import clusters,select_one
    glyph='<img src="map.png" alt="字"/>'
    def chapter(fmt,i):
        sample=['(張)[此]', '(坎坎)['+glyph*2+']', '('+glyph+')[濫]<sup>〔一〕</sup>'][i]
        return ('<style>body{writing-mode:vertical-rl}img{height:1em}'
                'sup{font-size:.625em;vertical-align:super}span{color:#a00000}</style>'
                +'<p>'+'木'*22+'<span>'+sample+'</span>春</p>')
    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(42,42),(0,0,210)).save(art,'PNG')
    with patch.object(formats,'section',chapter),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    samples=['(張)[此]','(坎坎)['+'【图片：字】'*2+']','(【图片：字】)[濫]〔一〕']
    failed=[]
    seen=[set() for _ in samples]
    for height in (1180,1220,1260,1300,1340,1380,1420,1460,1500,1540):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert [row['pictures'] for row in rows]==[0,2,1]
        assert all(row['pairs']==1 and row['splitPairs']==0 for row in rows),height
        for i,row in enumerate(rows):
            turns=row['opening']
            if turns not in ([0,22],[0,22+len(samples[i])],[0]):
                failed.append((height,i,turns))
            seen[i].add(tuple(turns))
    assert not failed,failed
    assert all((0,22) in options and (0,) in options for options in seen),seen
    title=formats.NAMES['epub']
    press(title)
    wait_for('paired correction',lambda t:'(張)[此]春' in text(t))
    frame=snap('vertical-correction')
    (x,a,b),=clusters(frame,True)
    select_one(dav,key,title,'此',frame,x,a+int((b-a)*.77),41)
    print('PASS correction pairs, pictures, superscript, single-character mark and restart')


def short_glosses(dav):
    from android_vertical_labels import clusters,select_one
    samples=['伏榮國府。','「或」字謙得好。　','《春秋》字法。']
    def chapter(fmt,i):
        return ('<style>body{writing-mode:vertical-rl}span{font-size:.75em;color:#a00000}'
                'img{height:1em}</style><p>'+'木'*23+'<span><img src="map.png"/>'
                '<img src="map.png"/>'+samples[i]+'</span>春</p>')
    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(40,40),(0,0,210)).save(art,'PNG')
    with patch.object(formats,'section',chapter),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    seen=[set() for _ in samples]
    for height in range(1180,1580,40):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert [r['pictures'] for r in rows]==[2,2,2]
        for i,row in enumerate(rows):
            turns=row['opening']
            end=23+2*len('【图片】')+len(samples[i].rstrip())
            assert turns in ([0],[0,23],[0,end],[0,end+int(samples[i].endswith('　'))]),(height,i,turns)
            seen[i].add(tuple(turns))
    assert all((0,23) in options and (0,) in options for options in seen),seen
    digests=[row['digest'] for row in rows]
    for height in (390,360,330,310):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height,checkGlosses=True)['result']
        assert [row['digest'] for row in rows]==digests
        assert all(not row['breaks'] and 24 not in row['turns'] for row in rows),(height,rows)
    assert any(25<edge<33 for edge in rows[1]['turns']),rows[1]['turns']
    title=formats.NAMES['epub']
    press(title)
    wait_for('short gloss',lambda t:samples[0] in text(t))
    frame=snap('vertical-short-gloss')
    (x,a,b),=clusters(frame,True)
    select_one(dav,key,title,'國',frame,x,(a+b)//2,31)
    print('PASS short glosses with two seals, quotes, work title and selection')


def work_titles(dav):
    from android_vertical_labels import clusters,select_one
    def section(fmt,i):
        samples=['<span>《紅樓夢》</span>','<img src="map.png"/><img src="map.png"/>《石頭記》，',
                 '〈月<span>下</span>讀書〉。']
        return ('<style>body{writing-mode:vertical-rl}span{color:#a00000}img{height:1em}</style>'
                +'<p>'+'木'*23+samples[i]+'春</p>')
    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(40,40),(0,0,210)).save(art,'PNG')
    with patch.object(formats,'section',section),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    seen=[set() for _ in range(3)]
    failed=[]
    lengths=[len('《紅樓夢》'),2*len('【图片】')+len('《石頭記》，'),len('〈月下讀書〉。')]
    for height in range(1180,1580,40):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert [r['pictures'] for r in rows]==[0,2,0]
        for i,row in enumerate(rows):
            turns=row['opening']
            if turns not in ([0],[0,23],[0,23+lengths[i]]):
                failed.append((height,i,turns))
            seen[i].add(tuple(turns))
    assert not failed,failed
    assert all((0,23) in options and (0,) in options for options in seen),seen
    title=formats.NAMES['epub']
    press(title)
    wait_for('work title',lambda t:'《紅樓夢》春' in text(t))
    frame=snap('vertical-work-title')
    (x,a,b),=clusters(frame,True)
    select_one(dav,key,title,'樓',frame,x,(a+b)//2,41)
    print('PASS short book titles, leading seals, mixed styles, individual mark and reopen')


def consecutive_comments(dav):
    from android_vertical_labels import clusters,select_one
    samples=['◇亦鑿。','◇「女兒」稱妙！','◇「方將不化，惡知已化哉！」']
    def section(fmt,i):
        return ('<style>body{writing-mode:vertical-rl}span{font-size:.75em;color:#a00000}</style>'
                +'<p>'+'木'*22+'前批。<span>'+samples[i]+'</span>春</p>')
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    seen=[set() for _ in samples]
    for height in range(1180,1580,40):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height,checkGlosses=True)['result']
        for i,row in enumerate(rows):
            edges=set(row['turns'])
            stop=25+(3 if i==2 else len(samples[i]))
            assert edges.isdisjoint(range(26,stop)),(height,i,edges)
            seen[i].update(edges)
    assert all(25 in cuts for cuts in seen) and any(28<=n<38 for n in seen[2]),seen
    digests=[row['digest'] for row in rows]
    for height in (330,310):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height,checkGlosses=True)['result']
        assert [row['digest'] for row in rows]==digests
        assert all(not row['breaks'] and 26 not in row['turns'] for row in rows),rows
    title=formats.NAMES['epub']
    press(title)
    wait_for('consecutive gloss',lambda t:samples[0] in text(t))
    frame=snap('vertical-consecutive-comments')
    (x,a,b),=clusters(frame,True)
    select_one(dav,key,title,'亦',frame,x,a+42,31)
    print('PASS consecutive comments, narrow columns, single mark and reopen')


def wrapped_comments(dav):
    # The seals and first quoted term are bound before the next marker.
    # Their replacement must leave the rest of the span in small type.
    prefix='「甲乙」與「丙丁」相對。'
    samples=['◇「芳齡永繼」','◇《天道篇》','◇𠮷字妙。']
    def section(fmt,i):
        return ('<style>body{writing-mode:vertical-rl}span{font-size:.75em}'
                'img{height:1em}</style><p>'+'木'*14+'<span><img src="map.png"/>'
                '<img src="map.png"/>'+prefix+samples[i]+'此處另起一批。</span>春</p>')
    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(40,40),(0,0,210)).save(art,'PNG')
    with patch.object(formats,'section',section),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    mark=14+2+len(prefix)
    seen=[set() for _ in samples]
    for height in range(1140,1540,40):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height,checkGlosses=True)['result']
        for i,row in enumerate(rows):
            assert row['pictures']==2 and not row['breaks'],(i,height,row)
            edges=set(row['turns'])
            assert edges.isdisjoint(range(mark+1,mark+len(samples[i]))),(height,i,edges)
            seen[i].update(edges)
    assert all(mark in cuts for cuts in seen),seen
    print('PASS separators after illustrated terms with wrapped small-type styles')


def quoted_terms(dav):
    def section(fmt,i):
        sample=['「𤫫瓟斝」，','『甲<span>乙</span>丙丁』','「甲乙丙丁戊」'][i]
        return ('<style>body{writing-mode:vertical-rl}span{color:#a00000}</style>'
                +'<p>'+'木'*23+sample+'春</p>')

    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    starts=[set(),set(),set()]
    for height in range(1180,1580,40):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        for i,row in enumerate(rows):
            starts[i].update(row['opening'][1:] or [0])
    # Android reports UTF-16 indices. The rare character occupies two units.
    for cuts,end in zip(starts[:2],(30,29)):
        assert {0,23} <= cuts <= {0,23,end}, starts
    assert any(23 < at < 30 for at in starts[2]), starts
    print('PASS vertical quoted terms, mixed styles, rare Han and longer dialogue')


def quoted_titles(dav):
    def section(fmt,i):
        sample=['「《問菊》第一。','（〈洛神賦〉）。','《甲乙丙丁戊己庚辛壬癸》春'][i]
        return ('<style>body{writing-mode:vertical-rl}</style>'+
                ''.join('<p>'+'木'*j+sample+'</p>' for j in range(36)))
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',section):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    digests=None
    for height in (1440,1024,640,390):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert [r['workTitles'] for r in rows]==[36,36,0]
        assert not any(r['breaks'] for r in rows),(height,[r['breaks'] for r in rows])
        if height>=640:
            assert not any(r['splitTitles'] for r in rows),height
        else:
            assert rows[1]['splitTitles'] and len(rows[2]['opening'])>1
        current=[r['digest'] for r in rows]
        assert digests is None or current==digests
        digests=current
    print('PASS nested book-title marks, narrow columns and long title fallback')


def short_corrections(dav):
    def readings(fmt,i):
        sample=['(制) \n\t[治]法。','(坎坎)[嵌嵌]。','(張)[此]，'][i]
        return ('<style>body{writing-mode:vertical-rl}</style>'+
                ''.join('<p>'+'木'*j+sample+'</p>' for j in range(24)))
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',readings):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    digests=None
    for height in (1024,800,600,420,360,310):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert all(r['pairs']==24 and not r['breaks'] for r in rows),height
        if height>=600:
            assert all(r['splitPairs']==0 for r in rows),height
        if height==310:
            assert rows[1]['opening'][:3]==[0,4,6],rows[1]['opening']
        current=[r['digest'] for r in rows]
        assert digests is None or current==digests
        digests=current
    print('PASS spaced corrections and narrow-column punctuation at six heights')


def quoted_glyphs(dav):
    # Move an image glyph, mixed small type and nested stops across the edge.
    def quoted(fmt,i):
        sample = ['原作「<img src="map.png"/>」，校改。', '原作<span>校改</span>，本字。',
                  '原作「<span>校改</span>」，本字。'][i]
        return ('<style>body{writing-mode:vertical-rl}img{height:1em}'
                'span{font-size:.75em;color:#990000}</style>' +
                ''.join('<p>'+'木'*n+sample+'〔一〕原作[債]，『字』。」</p>' for n in range(42)))

    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(42,42),(255,0,0)).save(art,'PNG')
    with patch.object(formats,'section',quoted),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    digests=None
    for height in (1024,1440,1700):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert [r['pictures'] for r in rows]==[42,0,0]
        assert all(not r['breaks'] and r['pages']>1 for r in rows),rows
        current=[r['digest'] for r in rows]
        assert digests is None or current==digests
        digests=current
    print('PASS quoted image, styled punctuation and editorial stops at three heights')


def glyph_axes(dav):
    from android_vertical_labels import clusters
    from android_groups_ui import adb

    def sample(fmt,i):
        if i:
            return '<p>下一章</p>'
        return ('<style>body{writing-mode:vertical-rl}img{width:1em}'
                'span{color:#0000cf}.small{font-size:.75em}</style>'
                '<p>正文<span><img src="map.png" alt="版本"/>田</span></p>'
                '<p>小字<span class="small"><img src="map.png" alt="側批"/>田</span></p>'
                '<p>窄圖<span><img src="map.png" style="width:.5em" alt="補字"/>田</span></p>'
                '<p>末字<span>田<img src="map.png" alt="尾印"/></span></p>')

    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(42,42),(255,0,0)).save(art,'PNG')
    with patch.object(formats,'section',sample),patch.object(formats,'ART',art.getvalue()):
        add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    press(formats.NAMES['epub'])
    wait_for('glyph alignment',lambda t:'末字' in text(t))
    frame=snap('vertical-glyph-axes')
    red,blue=clusters(frame,True),clusters(frame,False)
    print('Glyph axes',red,blue)
    assert len(red)==len(blue)==4
    x,top,bottom=red[0]
    assert top>blue[0][2]
    y=(top+bottom)//2
    adb('shell','input','swipe',str(x),str(y),str(x),str(y),'850')
    tree=wait_for('尾印',lambda t:'末字' in text(t))
    assert '划线' not in text(tree) and '写笔记' not in text(tree)
    same(frame,snap('vertical-glyph-axes-pressed'))
    for (x,_,_),(letter,_,_) in zip(red,blue):
        assert abs(x-letter)<=2,(x,letter)
    print('PASS body, gloss, small and terminal glyph alignment')


def seal_section(fmt,i):
    if i:
        return '<p>另一章</p>'
    return ('<style>body{writing-mode:vertical-rl}img{width:1em}span{font-size:.75em;color:#0000cf}</style>'
            +''.join('<p>'+'木'*n+'<span><img src="map.png" alt="版本"/>'
                     '<img src="map.png" alt="側批"/>評語</span>末字</p>' for n in range(27,33)))


def illustrated_labels(dav):
    from android_vertical_labels import clusters,select_one
    def chapter(fmt,i):
        glyph='<img src="map.png" alt="字"/>'
        prefix=glyph*2 if i!=1 else '娘？」'
        label=['〔十四〕',' \n\t〔二〕','〔四〕'][i]
        return ('<style>body{writing-mode:vertical-rl}img{height:1em}'
                'sup{font-size:.625em;vertical-align:super;color:#a00000}</style>'
                +'<p>'+'木'*22+prefix+'<sup>'+label+'</sup>春</p>')

    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(42,42),(0,0,210)).save(art,'PNG')
    with patch.object(formats,'section',chapter),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    dav.offline=True
    # Read the layout's source offsets, not the number of paint cells.
    # A two-character pair of pictures occupies 12 UTF-16 code units.
    ends=[len('【图片：字】'*2+'〔十四〕'),len('娘？」 〔二〕'),len('【图片：字】'*2+'〔四〕')]
    seen=[set() for _ in ends]
    for height in (1220,1240,1260,1280,1300,1320,1340,1380):
        rows=phone(dav,'columns',id=key,index=0,limit=3,height=height)['result']
        assert [row['pictures'] for row in rows]==[2,0,2]
        for i,row in enumerate(rows):
            turns=row['opening']
            assert turns in ([0,22],[0,22+ends[i]],[0]),(height,i,turns)
            seen[i].add(tuple(turns))
    assert all(len(options)==3 for options in seen),seen
    title=formats.NAMES['epub']
    press(title)
    wait_for('illustrated label',lambda t:'〔十四〕春' in text(t))
    frame=snap('vertical-illustrated-label')
    (x,a,b),=clusters(frame,False)
    (xx,y,z),=clusters(frame,True)
    assert abs(x-xx)<18 and 73<=b-a<=77 and 0<y-b<32 and z-y>56,(x,a,b,xx,y,z)
    select_one(dav,key,title,'四',frame,xx,z-14,26)
    print('PASS image bases and raised labels, source breaks, selection and reload')


def seals(dav):
    from android_vertical_labels import clusters,select_one
    phone(dav,'connect',auto=False)
    art=BytesIO()
    Image.new('RGB',(42,42),(255,0,0)).save(art,'PNG')
    with patch.object(formats,'section',seal_section),patch.object(formats,'ART',art.getvalue()):
        key=add(dav,'epub',formats.make_book('epub'),3)
    data=phone(dav,'probe',id=key,index=0)['page']
    assert len(data['images'])==12 and all(row['glyphEm']==750 for row in data['images'])
    dav.offline=True
    title=formats.NAMES['epub']
    press(title)
    wait_for('paired seals',lambda t:'評語' in text(t))
    frame=snap('vertical-edition-seals')
    red,blue=clusters(frame,True),clusters(frame,False)
    print('Seals and comments',red,blue)
    # Only 評 is glued to the preceding images. 語 can start a new column.
    assert len(red)==6
    for x,a,b in red:
        assert 55<=b-a<=59
        assert any(abs(x-xx)<=2 and 0<c-b<12 for xx,c,d in blue)
    x,y,_=next(col for col in blue if abs(col[0]-red[1][0])<=2)
    select_one(dav,key,title,'評',frame,x,y+10,31)
    print('PASS paired seals, first glyph, exact annotation and reload')


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        illustrated_labels(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        glyph_axes(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        night_glyphs(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        quoted_glyphs(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        corrections(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        short_corrections(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        work_titles(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        short_glosses(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        consecutive_comments(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        wrapped_comments(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        quoted_terms(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        quoted_titles(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        viewport(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        inset_figure(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        run(fixture)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        seals(fixture)
