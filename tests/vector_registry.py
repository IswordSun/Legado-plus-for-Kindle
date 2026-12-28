"""Check both Cargo locks against a temporary offline registry. No release ZIPs."""

import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PKG = runpy.run_path(str(ROOT / "scripts/package-test.py"))
VECTOR = PKG["VECTOR_CRATE"]
LOCK = PKG["VECTOR_LOCK_PATH"]
CRATES = PKG["CRATE_DIRECTORY"]
digest = PKG["digest"]


class Sources(dict):
    def read(self, name):
        return self[name][0]


class VectorRegistry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = (ROOT / "scripts/build-worker.sh").read_text()
        revision = re.search(r"^revision=([0-9a-f]{40})$", script, re.M)[1]
        engine = Path(os.getenv("LEGADO_BUILD_DIR", ROOT / ".build")) / f"legado-{revision}"
        if not (engine / "Cargo.lock").exists():
            raise RuntimeError("Prepare the pinned worker sources with scripts/build-worker.sh host first")
        files, rows, notices, resolution = PKG["cargo_sources"](engine, ROOT / VECTOR)
        cls.files = Sources(files)
        cls.files.update(PKG["source_tree"](ROOT / VECTOR, f"project/{VECTOR}", {".build", "target"}))
        cls.files.update({
            "project/engine/epub_reference.rs": ((ROOT / "engine/epub_reference.rs").read_bytes(), 0o644),
            f"dependencies/legado-{revision}.tar.gz": (engine.with_suffix(".tar.gz").read_bytes(), 0o644),
            PKG["CARGO_LOCK_PATH"]: ((engine / "Cargo.lock").read_bytes(), 0o644),
            PKG["CARGO_CONFIG_PATH"]: (PKG["CARGO_CONFIG"], 0o644),
            "rebuild/Rust-components.json": (PKG["json_bytes"](rows), 0o644),
            "rebuild/Rust-resolution-crates.json": (PKG["json_bytes"](resolution), 0o644),
            "rebuild/Rust-notices.txt": (notices, 0o644),
        })
        cls.manifest = {
            "schema": 8, "engineRevision": revision,
            "engineArchiveSha256": re.search(r"^archive_sha=([0-9a-f]{64})$", script, re.M)[1],
            "cargoLockSha256": digest(cls.files.read(PKG["CARGO_LOCK_PATH"])),
            "vectorCargoLockSha256": digest(cls.files.read(LOCK)),
            "files": {k: {"bytes": len(v), "sha256": digest(v)} for k, (v, _) in cls.files.items()},
        }
        cls.rows = rows

    def test_inventory(self):
        PKG["verify_cargo_registry"](self.files, self.manifest)
        for name in ("resvg", "usvg", "tiny-skia", "fontdb", "zune-jpeg"):
            row, = [row for row in self.rows if row["name"] == name]
            self.assertCountEqual(row["targets"], PKG["TARGETS"])
            self.assertTrue(row["notices"])
            for path in row["notices"]:
                self.assertIn(path.encode(), self.files.read("rebuild/Rust-notices.txt"))

    def test_rejects_mismatch(self):
        with self.assertRaisesRegex(ValueError, "conflicting"):
            PKG["merge_registry"]({("shared", "1"): "a"}, {("shared", "1"): "b"})
        with patch.dict(self.manifest, vectorCargoLockSha256="0" * 64):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                PKG["verify_cargo_registry"](self.files, self.manifest)
        with patch.dict(self.manifest["files"]):
            del self.manifest["files"][f"project/{VECTOR}/src/font_face.rs"]
            with self.assertRaisesRegex(ValueError, "missing the SVG renderer"):
                PKG["verify_cargo_registry"](self.files, self.manifest)

    def test_offline_build(self):
        with tempfile.TemporaryDirectory() as d:
            for name, (content, _) in self.files.items():
                if name.startswith(("project/", CRATES + "/")):
                    path = Path(d) / name
                    path.parent.mkdir(exist_ok=True, parents=True)
                    path.write_bytes(content)
            home = Path(d) / ".cargo"
            home.mkdir()
            (home / "config.toml").write_bytes(PKG["CARGO_CONFIG"])
            env = dict(os.environ, CARGO_HOME=str(home), CARGO_TARGET_DIR=str(Path(d) / "target"))
            for target, _ in PKG["TARGETS"].values():
                subprocess.run(["cargo", "check", "--quiet", "--locked", "--offline", "--lib",
                                "--manifest-path", f"project/{VECTOR}/Cargo.toml", "--target", target],
                               cwd=d, env=env, check=True)


if __name__ == "__main__":
    unittest.main()
