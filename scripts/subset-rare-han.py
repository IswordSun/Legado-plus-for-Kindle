"""Regenerate the optional last-resort face from a local HanaMinB (2017-09-04).

Run with fontTools 4.66.1. The Android project uses the same TTF and notice.
No network or books are needed. Keep regular Han out of this typeface.
"""
import argparse
import hashlib
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SHA256 = '829543436cdf7b4c6730e2af5806fa406f8ddf0d4b656e0cd49c58d4db1c8d3c'


def repertoire():
    # Include both sides of the reader's simplified/traditional conversions
    # plus supplementary characters observed in classical text.
    points = set(map(ord, '𤫫𠞆𠳐'))
    for filename in ('android-s2t.txt', 'android-t2s.txt'):
        data = (ROOT / 'engine/data' / filename).read_text(encoding='utf-8')
        points.update(ord(c) for c in data if 0x20000 <= ord(c) <= 0x323af)
    return points


def generate(source, output):
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise ValueError('Expected the 2017-09-04 HanaMinB.ttf')
    points = repertoire()
    with TTFont(source, recalcTimestamp=False) as font:
        options = subset.Options()
        options.drop_tables += ['FFTM', 'BASE']
        part = subset.Subsetter(options=options)
        part.populate(unicodes=points)
        part.subset(font)
        names = font['name']
        names.names.clear()
        for key, value in {
            0: 'Created by GlyphWiki (http://glyphwiki.org/). Modified subset.',
            1: 'Legado Rare Han', 2: 'Regular', 3: 'LegadoRareHan-Regular-1.0',
            4: 'Legado Rare Han Regular', 5: 'Version 1.0', 6: 'LegadoRareHan-Regular',
            13: 'Hanazono Font License. See LegadoRareHan-NOTICE.txt.',
        }.items():
            names.setName(value, key, 3, 1, 0x409)
        if set(font.getBestCmap()) != points:
            raise ValueError('Incomplete coverage of reader characters')
        font.save(output)
    print(len(points), 'glyphs', output.stat().st_size, 'bytes',
          hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, default=ROOT / 'device/data/LegadoRareHan.ttf')
    args = parser.parse_args()
    generate(args.source, args.output)
