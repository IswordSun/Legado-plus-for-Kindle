"""Check the actual launcher inputs on the host, without building an archive."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = runpy.run_path(str(ROOT / "scripts/package-test.py"))
TITLE = "开源阅读plus"
CARD = "apps/tech.isword.legado"
EXTENSION = "extensions/kindle-legado"
START = "/mnt/us/kindle-legado/start.sh"


class Launchers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files, _ = PACKAGE["launcher_inputs"](ROOT, None)

    def read(self, path):
        return self.files[path][0]

    def check_script(self, path, title, args=""):
        data, mode = self.files[path]
        self.assertEqual(mode, 0o755)
        lines = data.decode("utf-8").splitlines()
        self.assertEqual(lines[:2], ["#!/bin/sh", f"# Name: {title}"])
        self.assertEqual(sum(line.startswith("# Name:") for line in lines), 1)
        self.assertIn("# DontUseFBInk", lines)
        self.assertEqual(lines[-1], f"exec /bin/sh {START}{args}")
        subprocess.run(["/bin/sh", "-n"], input=data, check=True)

    def test_existing_paths_get_new_titles(self):
        self.assertEqual({name for name in self.files if name.startswith("documents/")},
                         {"documents/开源阅读.sh", "documents/开源阅读恢复.sh"})
        self.check_script("documents/开源阅读.sh", TITLE)
        self.check_script("documents/开源阅读恢复.sh", TITLE + "恢复", " --recover")
        self.check_script(f"{CARD}/start-store.sh", TITLE)
        manifest = json.loads(self.read(f"{CARD}/manifest.json"))
        self.assertEqual(manifest["name"], TITLE)
        self.assertIn(f"<title>{TITLE}</title>", self.read(f"{CARD}/index.html").decode())
        PACKAGE["check_launch_assets"](self.read, plus=True)

    def test_kual(self):
        def source(name):
            return (ROOT / PACKAGE["LAUNCHER_FILES"][f"{EXTENSION}/{name}"]).read_bytes()
        config = ElementTree.fromstring(source("config.xml"))
        self.assertEqual(config.findtext("information/name"), TITLE)
        self.assertEqual(config.findtext("information/id"), "kindle-legado")
        menu = json.loads(source("menu.json"))["items"]
        self.assertEqual([(i["name"], i["action"], i["params"]) for i in menu],
                         [(TITLE, "/bin/sh", START), (TITLE + " 恢复原厂界面", "/bin/sh", START + " --recover")])

    def test_artwork_is_versioned(self):
        schemas = PACKAGE["INSTALL_SCHEMAS"]
        legacy = "kindle-legado/assets/document-cover-v2.png"
        revised = {"kindle-legado/assets/document-cover-v3.png",
                   "kindle-legado/assets/developer-avatar.png"}
        self.assertEqual(self.files[legacy], self.files[PACKAGE["PLUS_COVER"]])
        for version, old in schemas.items():
            if version < 3:
                continue
            new = PACKAGE["with_plus_artwork"](old)
            self.assertEqual(old.keys() - new.keys(), set())
            self.assertEqual(new.keys() - old.keys(), revised)
            for name in revised:
                self.assertEqual(self.files[name][1], new[name])
                self.assertEqual(new[name], 0o644)

    def test_web_and_mobile_mark(self):
        svg = ElementTree.parse(ROOT / "docs/brand/legado-plus.svg")
        shape = svg.find("{http://www.w3.org/2000/svg}path").get("d")
        for site in ("authorize.html", "upload.html"):
            page = (ROOT / "engine" / "transfer" / site).read_text(encoding="utf-8")
            self.assertIn(TITLE, page)
            self.assertIn('d="' + shape + '"', page)
        android = Path(os.environ.get("KL_ANDROID_PROJECT", ROOT.parent / "Legado-plus-for-Android"))
        if not android.is_dir():
            return  # Kindle checkouts can be built independently.
        res = android / "assistant/src/main/res"
        ns = "{http://schemas.android.com/apk/res/android}"
        mark = ElementTree.parse(res / "drawable/plus_book.xml").find("path")
        self.assertEqual(mark.get(ns + "pathData"), shape)
        manifest = ElementTree.parse(android / "app/src/main/AndroidManifest.xml").find("application")
        self.assertEqual(manifest.get(ns + "label"), TITLE)
        self.assertEqual(manifest.get(ns + "icon"), "@mipmap/plus_launcher")
        self.assertEqual(manifest.get(ns + "roundIcon"), manifest.get(ns + "icon"))
        for version in (26, 33):
            launcher = ElementTree.parse(res / f"mipmap-anydpi-v{version}/plus_launcher.xml")
            self.assertEqual(launcher.find("foreground").get(ns + "drawable"), "@drawable/plus_foreground")
            if version == 33:
                self.assertEqual(launcher.find("monochrome").get(ns + "drawable"), "@drawable/plus_foreground")


if __name__ == "__main__":
    unittest.main()
