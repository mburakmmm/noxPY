"""Pure-Python unit tests for wheel metadata, tags, RECORD integrity, and develop safety."""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.build import (  # noqa: E402
    _wheel_abi_tags,
    build_project_sdist,
    clean_project,
    compute_platform_tag,
    develop_install,
    init_project,
    normalize_dist_name,
    prepare_metadata_for_build_wheel,
    write_deterministic_wheel,
)
from noxpy.lockfile import compute_lock_digest, parse_nox_lock_json  # noqa: E402
from noxpy.config import load_pyproject  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402


class TestPackagingUnit(unittest.TestCase):
    def test_deterministic_wheel_metadata_and_record(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj = td_p / "proj"
            proj.mkdir()
            (proj / "pyproject.toml").write_text(
                '[project]\nname = "my-pkg"\nversion = "0.1.0a1"\nrequires-python = ">=3.15"\ndescription = "Demo"\n'
                '[tool.noxpy]\nmodule-name = "my_pkg"\nsource = "src/lib.nox"\n',
                encoding="utf-8",
            )
            cfg = load_pyproject(proj / "pyproject.toml")
            out_dir = td_p / "dist"
            files = {
                "my_pkg.abi3t.so": (b"\x7fELFdummy", 0o755),
                "my_pkg.pyi": (b"def add(a: int, b: int) -> int: ...\n", 0o644),
            }
            plat = compute_platform_tag()
            os.environ["SOURCE_DATE_EPOCH"] = "1790000000"
            try:
                whl1 = write_deterministic_wheel(out_dir / "r1", cfg, files, plat_tag=plat, summary="Demo")
                whl2 = write_deterministic_wheel(out_dir / "r2", cfg, files, plat_tag=plat, summary="Demo")
            finally:
                os.environ.pop("SOURCE_DATE_EPOCH", None)

            expected_abi, expected_tags = _wheel_abi_tags(plat)
            self.assertEqual(whl1.name, f"my_pkg-0.1.0a1-cp315-{expected_abi}-{plat}.whl")
            self.assertEqual(hashlib.sha256(whl1.read_bytes()).hexdigest(), hashlib.sha256(whl2.read_bytes()).hexdigest())

            with zipfile.ZipFile(whl1, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("my_pkg-0.1.0a1.dist-info/METADATA", names)
                self.assertIn("my_pkg-0.1.0a1.dist-info/WHEEL", names)
                self.assertIn("my_pkg-0.1.0a1.dist-info/RECORD", names)
                meta = zf.read("my_pkg-0.1.0a1.dist-info/METADATA").decode("utf-8")
                self.assertIn("Requires-Python: >=3.15", meta)
                wheel_txt = zf.read("my_pkg-0.1.0a1.dist-info/WHEEL").decode("utf-8")
                self.assertIn("Root-Is-Purelib: false", wheel_txt)
                for tag in expected_tags:
                    self.assertIn(f"Tag: {tag}", wheel_txt)

                record = zf.read("my_pkg-0.1.0a1.dist-info/RECORD").decode("utf-8")
                for line in record.strip().splitlines():
                    rel, h_field, size_s = line.split(",")
                    if rel.endswith("/RECORD"):
                        self.assertEqual(h_field, "")
                        self.assertEqual(size_s, "")
                    else:
                        data = zf.read(rel)
                        expected_h = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
                        self.assertEqual(h_field, expected_h)
                        self.assertEqual(int(size_s), len(data))

    def test_prepare_metadata_for_build_wheel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj = td_p / "proj"
            meta_out = td_p / "meta"
            proj.mkdir()
            meta_out.mkdir()
            (proj / "pyproject.toml").write_text(
                '[project]\nname = "demo.ext"\nversion = "0.1.0a1"\nrequires-python = ">=3.15"\n'
                '[tool.noxpy]\nmodule-name = "demo_ext"\nsource = "src/lib.nox"\n',
                encoding="utf-8",
            )
            old_cwd = Path.cwd()
            try:
                os.chdir(proj)
                dist_info = prepare_metadata_for_build_wheel(str(meta_out))
            finally:
                os.chdir(old_cwd)
            self.assertEqual(dist_info, f"{normalize_dist_name('demo.ext')}-0.1.0a1.dist-info")
            self.assertTrue((meta_out / dist_info / "METADATA").is_file())
            self.assertTrue((meta_out / dist_info / "WHEEL").is_file())
            self.assertTrue((meta_out / dist_info / "RECORD").is_file())

    def test_develop_refuses_system_python_outside_venv(self) -> None:
        if sys.prefix != sys.base_prefix:
            self.skipTest("Running inside a virtualenv; system Python guard tested only against base interpreter")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(NoxPyError) as ctx:
                develop_install(td, python_exe=sys.executable)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")
            self.assertIn("non-virtualenv system Python", ctx.exception.message)


    def test_bundled_native_assets_match_canonical_sources(self) -> None:
        pairs = [
            (ROOT / "native" / "include" / "nox_host.h", ROOT / "python" / "noxpy" / "_native" / "include" / "nox_host.h"),
            (ROOT / "native" / "include" / "noxpy_abi.h", ROOT / "python" / "noxpy" / "_native" / "include" / "noxpy_abi.h"),
            (ROOT / "native" / "cpython" / "noxpy_shim.c", ROOT / "python" / "noxpy" / "_native" / "cpython" / "noxpy_shim.c"),
        ]
        for src, bundled in pairs:
            self.assertTrue(bundled.is_file(), f"Missing bundled native asset: {bundled}")
            self.assertEqual(src.read_bytes(), bundled.read_bytes(), f"Bundled {bundled.name} drifted from {src}")

    def test_lockfile_init_clean_and_deterministic_sdist(self) -> None:
        import tarfile

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "demo_proj"
            proj.mkdir()
            created = init_project(proj)
            self.assertIn("pyproject.toml", created)
            self.assertIn("src/lib.nox", created)

            (proj / "nox.lock").write_text(
                '{"packages": [{"alias": "nyx", "repo": "github.com/mburakmmm/nyx", "ref": "v0.21.0", "resolved": "1e7388a908aa2ca0fcfc2810f78ad88fbff82d77"}]}',
                encoding="utf-8",
            )
            pkgs = parse_nox_lock_json({"packages": [{"alias": "nyx", "repo": "github.com/mburakmmm/nyx", "ref": "v0.21.0", "resolved": "1e7388a908aa2ca0fcfc2810f78ad88fbff82d77"}]})
            self.assertEqual(len(pkgs), 1)
            d1 = compute_lock_digest(proj)
            self.assertEqual(len(d1), 64)

            cache_dir = proj / ".noxpy-cache"
            cache_dir.mkdir()
            (cache_dir / "junk").write_text("x", encoding="utf-8")

            sdist_dir1 = Path(td) / "s1"
            sdist_dir2 = Path(td) / "s2"
            os.environ["SOURCE_DATE_EPOCH"] = "1790000000"
            try:
                t1 = build_project_sdist(proj, sdist_dir1)
                t2 = build_project_sdist(proj, sdist_dir2)
            finally:
                os.environ.pop("SOURCE_DATE_EPOCH", None)

            self.assertEqual(hashlib.sha256(t1.read_bytes()).hexdigest(), hashlib.sha256(t2.read_bytes()).hexdigest())
            with tarfile.open(t1, "r:gz") as tf:
                names = tf.getnames()
                self.assertTrue(any(n.endswith("/PKG-INFO") for n in names))
                self.assertTrue(any(n.endswith("/nox.lock") for n in names))
                self.assertFalse(any(".noxpy-cache" in n for n in names))

            removed = clean_project(proj)
            self.assertEqual(removed, [".noxpy-cache"])

    def test_windows_abi_uses_build_config_and_cache_key_separates_abi(self) -> None:
        from unittest.mock import patch
        from noxpy.audit import _resolve_linux_max_glibc
        from noxpy.build import _compute_cache_key
        from noxpy.errors import DiagnosticLocation

        with (
            patch("noxpy.build.sys.platform", "win32"),
            patch("noxpy.build.sysconfig.get_config_var", return_value=1),
            patch("noxpy.build.sys._is_gil_enabled", return_value=True, create=True),
        ):
            self.assertEqual(_wheel_abi_tags("win_amd64"), ("abi3t", ("cp315-abi3t-win_amd64",)))

        with (
            patch("noxpy.build.sys.platform", "win32"),
            patch("noxpy.build.sysconfig.get_config_var", return_value=0),
        ):
            self.assertEqual(_wheel_abi_tags("win_amd64"), ("abi3", ("cp315-abi3-win_amd64",)))

        native_root = ROOT / "native"
        common = dict(
            noxc_sha="a" * 64,
            noxrt_sha="b" * 64,
            cc_version="clang 19",
            upstream_host_h_bytes=b"/*h*/",
            pyproject_bytes=b"[project]\nname='x'\n",
            nox_sources=(("src/lib.nox", b"def f() -> int: return 1\n"),),
            lock_digest="c" * 64,
            native_root=native_root,
            release=True,
            plat_tag="win_amd64",
        )
        self.assertNotEqual(
            _compute_cache_key(**common, abi_tag="abi3"),
            _compute_cache_key(**common, abi_tag="abi3t"),
        )

        loc = DiagnosticLocation(file="test.so")
        self.assertEqual(_resolve_linux_max_glibc("manylinux_2_28_x86_64", "", loc), ((2, 28), "2.28"))
        self.assertEqual(_resolve_linux_max_glibc("manylinux_2_28_x86_64", "2.28", loc), ((2, 28), "2.28"))
        with self.assertRaises(NoxPyError):
            _resolve_linux_max_glibc("manylinux_2_28_x86_64", "2.39", loc)


if __name__ == "__main__":
    unittest.main()
