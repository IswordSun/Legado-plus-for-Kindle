"""Run on the isolated lab with HanaMinB.ttf, optionally --split for two partial fonts."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from PIL import ImageChops

import android_formats_guest as formats
from android_companion_replay import reader_reverse
from android_covers_ui import pick
from android_groups_replay import initialize, phone
from android_groups_ui import PACKAGE, adb, launch, press, tap
from android_page_turn_ui import same, snap
from android_reader_find_formats import add
from android_reader_find_ui import wait_for, text
from android_reader_spacing import settings
from android_webdav_guest import server


def split_fonts(font, directory):
    from fontTools import subset
    from fontTools.ttLib import TTFont
    files=[]
    for name,letter in [('HanaMinB.ttf','𤫬'),('CJK-Fallback.ttf','𤫭')]:
        path=Path(directory)/name
        with TTFont(font) as face:
            part=subset.Subsetter()
            part.populate(text=letter)
            part.subset(face)
            assert set(face.getBestCmap())=={ord(letter)}
            face.save(path)
        files.append(path)
    return files


def exercise(dav, fonts, bundled=False):
    # Test the builtin characters independently of those absent from the subset.
    sample='春𤫫秋𠞆冬' if bundled else '春𤫬秋𤫭冬'
    def chapter(fmt,i):
        if i:
            return '<p>次章</p>'
        return '<style>body{writing-mode:vertical-rl}</style><p>'+sample+'</p>'

    def open_sample(name):
        press(formats.NAMES['epub'])
        wait_for(name,lambda t:sample in text(t))
        return snap(name)

    phone(dav,'connect',auto=False)
    with patch.object(formats,'section',chapter):
        key=add(dav,'epub',formats.make_book('epub'),3)
    assert sample in phone(dav,'probe',id=key,index=0)['page']['text']
    dav.offline=True
    if bundled:
        row=phone(dav,'columns',id=key,index=0,limit=1,checkGlyphs=True)['result'][0]
        assert not row['missing'],row['missing']
    before=open_sample('supplement-bundled' if bundled else 'supplement-before')
    settings()
    tap('正文字体')
    for i,font in enumerate(fonts):
        name='HanaMinB.ttf' if not i else 'CJK-Fallback.ttf'
        dest='/sdcard/Download/'+name
        adb('push',str(font),dest)
        adb('shell','am','broadcast','-a','android.intent.action.MEDIA_SCANNER_SCAN_FILE',
            '-d','file://'+dest)
        tap('导入字体')
        pick(name)
        wait_for('supplement',lambda t:'竖排补字' in text(t) and name[:-4] in text(t))
    tap('取消')
    time.sleep(.8)
    suffix='-reference' if bundled else '-split' if len(fonts)>1 else ''
    after=snap('supplement-live'+suffix)
    if bundled:
        same(before,after)
        print('PASS bundled glyphs match full HanaMinB')
        return after
    delta=ImageChops.difference(before,after).crop((0,95,840,1514))
    box=delta.getbbox()
    # Only the second and fourth cells may change. The middle Han stays put.
    assert box and box[2]-box[0]<=42 and 105<=box[3]-box[1]<=124,box
    assert not delta.crop((0,box[1]+42,840,box[3]-42)).getbbox()
    adb('shell','am','force-stop',PACKAGE)
    launch()
    same(after,open_sample('supplement-restored'+suffix))
    print('PASS supplementary Han, live repaint, regular glyphs and offline restart')
    return after


def verify_fonts(path,split):
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        exercise(fixture,[path],bundled=True)
    initialize()
    with server() as fixture,reader_reverse(fixture.server_port):
        reference=exercise(fixture,[path])
    if split:
        initialize()
        with TemporaryDirectory() as directory,server() as fixture,reader_reverse(fixture.server_port):
            # A different missing-glyph box also changes pixels. Require both
            # smaller faces to reproduce the full font's actual glyphs.
            same(reference,exercise(fixture,split_fonts(path,directory)))
        print('PASS two partial fonts match the complete font pixel for pixel')


if __name__=='__main__':
    path=Path(sys.argv[1])
    assert path.is_file()
    verify_fonts(path,'--split' in sys.argv[2:])
