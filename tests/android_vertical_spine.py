"""Resume a vertical chapter on either side of the old 32 Ki character boundary."""
import argparse
from hashlib import sha256
import random
import re
import time
from io import BytesIO
from pathlib import Path
from statistics import median
from unittest.mock import patch
from xml.etree import ElementTree

import android_formats_guest as formats
from PIL import Image, ImageChops
from android_companion_replay import PACKAGE, adb, reader_reverse, verify_emulator
from android_groups_replay import initialize, phone
from android_groups_ui import cards, launch, press, tap
from android_page_turn_ui import OUT, same, snap, touch
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_webdav_guest import server


BODY = ''.join(random.Random(42).choices([chr(i) for i in range(0x4e00,0x6000)], k=38000))
BODY = BODY[:32500]+'\n'+BODY[32501:]
FOOTER = re.compile(r'章\s*·\s*(\d+) / (\d+) 页')


def section(fmt, i, length=len(BODY)):
    if i:
        return '<p>横排章节</p>'
    return '<style>body{writing-mode:vertical-rl}</style><p>'+BODY[:length].replace('\n','</p><p>')+'</p>'


def page(number=None):
    def ready(tree):
        match = FOOTER.search(text(tree))
        return match and (number is None or int(match[1]) == number)
    tree = wait_for('column page '+str(number), ready, 60)
    match = FOOTER.search(text(tree))
    window = max((n.get('text','') for n,_ in tree),key=len)
    start = BODY.index(window)
    print('page',match[1],match[2],'window',start,start+len(window))
    return int(match[1]),int(match[2]),start,start+len(window)


def prepare(dav, length=len(BODY), anchor=32490):
    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',lambda fmt,i:section(fmt,i,length)):
        key = add(dav,'epub',formats.make_book('epub'),3)
    phone(dav,'edit',id=key,index=0,quote=BODY[anchor:anchor+9])
    dav.offline = True
    return formats.NAMES['epub']


def benchmark(dav, expected):
    # Time from the tap through first matching body pixels and final footer.
    # Keep UIAutomator's slow hierarchy dump outside the timed interval.
    title = prepare(dav)
    _, point = cards(title)[title]
    body = (0,220,840,1430)
    footer = (410,1510,840,1592)
    target, label = expected.crop(body), expected.crop(footer)
    ready = None
    start = time.monotonic()
    touch(*point)
    while time.monotonic()-start<18:
        raw = adb('exec-out','screencap','-p')
        elapsed = time.monotonic()-start
        frame = Image.open(BytesIO(raw)).convert('RGB')
        if not ImageChops.difference(target,frame.crop(body)).getbbox():
            if ready is None:
                ready = elapsed
            if not ImageChops.difference(label,frame.crop(footer)).getbbox():
                return ready, elapsed
        time.sleep(.055)
    frame.save(OUT/'vertical-diff.png')
    raise AssertionError('Baseline mismatch. Check resolution, density and display cutout.')


def indexes():
    xml = adb('shell','run-as',PACKAGE,'cat','shared_prefs/reader-column-breaks.xml')
    values = {}
    for entry in ElementTree.fromstring(xml).findall('string'):
        key = entry.attrib['name']
        value = entry.text
        assert re.fullmatch(r'[a-f0-9]{64}',key)
        assert re.fullmatch(r'[a-f0-9]{64}(?:[0-9]+:[0-9]+,)+',value)
        assert sha256((key+value[64:]).encode()).hexdigest()==value[:64]
        parts = [tuple(map(int,pair.split(':'))) for pair in value[64:-1].split(',')]
        assert 0<len(parts)<=4096
        cuts = [end for end,count in parts]
        assert cuts==sorted(set(cuts))
        values[key]=parts
    assert 0<len(values)<=16
    return values


def medium(dav):
    # A typical chapter of a vertical EPUB is far shorter than the former
    # 32 Ki cutoff. It can still contain several expensive layout windows.
    length,anchor=14782,12590
    title=prepare(dav,length,anchor)
    calls=len(dav.calls)
    press(title)
    original=page()
    assert original[2]<=anchor<original[3]
    frame=snap('vertical-medium')
    first=indexes()
    parts,=first.values()
    assert parts[-1][0]==length and sum(n for _,n in parts)==original[1]
    # Move out of the window first opened, across a cut already found by the
    # footer worker. The displayed page count and the original anchor must agree.
    number,total,start,end=original
    assert end<length
    current=original
    while current[2]==start:
        assert current[0]<total
        touch(755,805)
        current=page(current[0]+1)
        assert current[1]==total
    assert current[2]==end
    while current[0]>number:
        touch(65,805)
        current=page(current[0]-1)
    assert current==original
    same(frame,snap('vertical-medium-back'))
    touch()
    tap('书架')
    adb('shell','am','force-stop',PACKAGE)
    launch()
    press(title)
    assert page()==original
    same(frame,snap('vertical-medium-process'))
    assert indexes()==first

    # Discard a damaged hint; rebuilding must not move the reading position.
    touch()
    tap('书架')
    adb('shell','am','force-stop',PACKAGE)
    path='shared_prefs/reader-column-breaks.xml'
    tree=ElementTree.fromstring(adb('shell','run-as',PACKAGE,'cat',path))
    entry=tree.find('string')
    entry.text='0'*64+'1:1,'
    adb('shell','-T','run-as',PACKAGE,'tee',path,data=ElementTree.tostring(tree))
    launch()
    press(title)
    assert page()==original
    same(frame,snap('vertical-medium-rebuilt'))
    assert indexes()==first

    touch()
    tap('书架')
    assert phone(dav,'themes',preset=2)['result']['size']==26
    press(title)
    enlarged=page()
    assert enlarged[1]>original[1]
    large=indexes()
    assert len(large)==2 and all(large.get(k)==v for k,v in first.items())
    counts,=[v for k,v in large.items() if k not in first]
    assert counts[-1][0]==length and sum(n for _,n in counts)==enlarged[1]
    assert len(dav.calls)==calls
    print('PASS process restart, invalid cache, layout isolation and offline counts')


def run(dav):
    title = prepare(dav)
    now = time.monotonic()
    press(title)
    number,total,start,end = page()
    print('cold UI check including navigation',round(time.monotonic()-now,2))
    frame = snap('vertical-spine-resume')
    ink = frame.crop((0,210,840,1430)).convert('L').point(lambda x:255 if x<154 else 0)
    print('ink',ink.getbbox())
    assert start<=32490<end and number<total
    assert ink.getbbox() and ink.getbbox()[0]<165
    assert start<32768<end
    # The activity gets a new page index when reopened. It must be able
    # to reach this window from persisted cuts and counts, without book text.
    parts, = indexes().values()
    cuts = [cut for cut,count in parts]
    assert start in cuts and end in cuts and cuts[-1]==len(BODY)
    assert all(count>0 for _,count in parts) and sum(count for _,count in parts)==total
    touch(755,805)
    following = page(number+1)
    assert following[1]==total
    touch(65,805)
    assert page(number)==(number,total,start,end)
    same(frame,snap('vertical-spine-back'))
    touch()
    tap('书架')
    now = time.monotonic()
    press(title)
    assert page(number)==(number,total,start,end)
    print('warm UI check including navigation',round(time.monotonic()-now,2))
    same(frame,snap('vertical-spine-restored'))
    # Both following horizontal chapters fit on one page each. Switching
    # counters must not change the page or leak the approximate scan's cuts.
    tap(f'1 / 3 章  ·  {number} / {total} 页')
    expected = f'{number} / {total+2} 页  ·  {100*number//(total+2)}%'
    tree = wait_for('whole-book index',lambda t:expected in text(t),30)
    label = next(n.get('text') for n,_ in tree if expected in n.get('text',''))
    print('whole book',label)
    same(frame,snap('vertical-spine-whole'))
    tap(label)
    assert page(number)==(number,total,start,end)
    print('PASS long spine resume, forward, backward and reopen')


def same_gloss_page(first, other):
    # At 1601 px the clock starts above the ordinary 1640 px crop boundary.
    diff=ImageChops.difference(first,other)
    assert not diff.crop((0,95,840,1516)).getbbox()
    assert not diff.crop((420,1516,840,1550)).getbbox()


def gloss_upgrade(book, seed):
    """Use the supplied vertical Red Chamber edition on LegadoLab at 840x1601, 320 dpi.

    Seed with the old wrapping rules, then install the new lab build in place.
    The chapter length stays at 34 pages but two window boundaries must move.
    """
    verify_emulator()
    title='红楼梦脂评汇校本'
    if seed:
        initialize()
        with server() as dav,reader_reverse(dav.server_port):
            phone(dav,'connect',auto=False)
            key=add(dav,'epub',book.read_bytes(),93)
            phone(dav,'edit',id=key,index=6,quote='年方三歲。')
    else:
        prior=indexes()
        old,=prior.values()
        assert old[3][0]==5559 and old[9][0]==15637,old

    def capture(number,label):
        def ready(tree):
            match=FOOTER.search(text(tree))
            return match and match.groups()==(str(number),'34')
        tree=wait_for(f'page {number}/34',ready,60)
        if number==12:
            assert '年方三歲。' in text(tree)
            if not seed:
                assert '設云「應憐」也。' in text(tree)
        frame=snap('gloss-upgrade-'+label)
        assert frame.size==(840,1601)
        return frame

    def close():
        touch()
        tap('书架')
        time.sleep(.7)
        adb('shell','am','force-stop',PACKAGE)

    launch()
    press(title)
    first=capture(12,'old' if seed else 'updated')
    if seed:
        close()
        old,=indexes().values()
        assert old[3][0]==5559 and old[9][0]==15637,old
        print('PASS previous layout saved')
        return
    updated=indexes()
    new,=[v for k,v in updated.items() if k not in prior]
    assert new[3][0]==5540 and new[9][0]==15587,new
    assert sum(count for _,count in new)==34
    touch(65,805)
    capture(11,'previous')
    touch(755,805)
    same_gloss_page(first,capture(12,'again'))
    close()
    launch()
    press(title)
    same_gloss_page(first,capture(12,'reopened'))
    assert indexes()==updated
    close()
    print('PASS refreshed gloss boundaries, retained position, reverse turn and restart')


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline',type=Path,help='Compare three cold opens against a previous vertical-spine-resume.png')
    migration=parser.add_mutually_exclusive_group()
    migration.add_argument('--seed-gloss',type=Path,help='Open the local vertical EPUB on the pre-gloss lab build')
    migration.add_argument('--verify-gloss',action='store_true',help='Check an in-place upgrade after --seed-gloss')
    args = parser.parse_args()
    if args.seed_gloss or args.verify_gloss:
        gloss_upgrade(args.seed_gloss,args.seed_gloss is not None)
    elif args.baseline:
        expected = Image.open(args.baseline).convert('RGB')
        assert expected.size==(840,1640)
        times = []
        for _ in range(3):
            initialize()
            with server() as fixture, reader_reverse(fixture.server_port):
                times.append(benchmark(fixture,expected))
                print('body %.3fs, indexed %.3fs' % times[-1])
        print('median body %.3fs, indexed %.3fs' % tuple(map(median,zip(*times))))
    else:
        initialize()
        with server() as fixture, reader_reverse(fixture.server_port):
            run(fixture)
        initialize()
        with server() as fixture, reader_reverse(fixture.server_port):
            medium(fixture)
