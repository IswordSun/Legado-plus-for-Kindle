"""Check the shared supplementary face without an EPUB or a release build."""
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import runpy
import zipfile

from fontTools.ttLib import TTFont


def check(full=None, apk=None):
    root = Path(__file__).resolve().parents[1]
    builder = runpy.run_path(str(root / "scripts/subset-rare-han.py"))
    package = runpy.run_path(str(root / "scripts/package-test.py"))
    files = {name: package["checked_bytes"](root / "device/data" / name, sha)
             for name, sha in package["RARE_HAN"].items()}
    if apk:
        with zipfile.ZipFile(apk) as archive:
            for name, data in files.items():
                assert archive.read("assets/fonts/" + name) == data, name
    font = root / "device/data/LegadoRareHan.ttf"
    with TTFont(font) as face:
        codes = set(face.getBestCmap())
        assert codes == builder["repertoire"]()
        assert {ord(c) for c in '𤫫𠞆𠳐'} <= codes
        assert all(0x20000 <= cp <= 0x323af for cp in codes)
        assert face["name"].getDebugName(1) == "Legado Rare Han"
        assert all(face["glyf"][name].numberOfContours != 0 for name in face.getBestCmap().values())
    if full:
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / font.name
            builder["generate"](full, output)
            assert output.read_bytes() == files[font.name]
    print("PASS", len(codes), "supplementary Han glyphs and notice")


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError("Run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", type=Path, help="regenerate using HanaMinB.ttf and fontTools 4.66.1")
    parser.add_argument("--apk", type=Path, help="also verify Android assets")
    opts = parser.parse_args()
    check(opts.full, opts.apk)
