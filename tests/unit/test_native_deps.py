from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from noxpy.build import _compute_cache_key  # noqa: E402
from noxpy.config import load_pyproject  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402
from noxpy.native_deps import collect_native_cache_inputs  # noqa: E402


def _write_minimal_proj(root: Path, *, extra_toml: str, free_threaded: bool = True) -> Path:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "lib.nox").write_text("@export\ndef ping() -> int:\n    return 1\n", encoding="utf-8")
    pp = root / "pyproject.toml"
    pp.write_text(
        f"""
[project]
name = "natdemo"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "natdemo"
source = "src/lib.nox"
free-threaded = {"true" if free_threaded else "false"}

{extra_toml}
""".lstrip(),
        encoding="utf-8",
    )
    return pp


class TestNativeDepsConfigAndCache(unittest.TestCase):
    def test_valid_native_c_config_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "native").mkdir()
            (root / "native" / "shim.c").write_text("int64_t f(void){return 7;}\n", encoding="utf-8")
            (root / "native" / "shim.h").write_text("#define X 1\n", encoding="utf-8")
            pp = _write_minimal_proj(
                root,
                extra_toml="""
[tool.noxpy.native]
schema-version = 1
enabled = true

[[tool.noxpy.native.components]]
name = "math_shim"
language = "c"
linkage = "static"
thread-safety = "thread-safe"
sources = ["native/shim.c"]
include-dirs = ["native"]
defines = ["ENABLE_FAST=1", "NDEBUG"]
cflags = ["-fno-strict-aliasing"]
libraries = ["m"]
""",
            )
            cfg = load_pyproject(pp)
            self.assertTrue(cfg.native.enabled)
            self.assertEqual(len(cfg.native.components), 1)
            comp = cfg.native.components[0]
            self.assertEqual(comp.name, "math_shim")
            self.assertEqual(comp.sources, ("native/shim.c",))
            self.assertEqual(comp.include_dirs, ("native",))
            self.assertEqual(comp.defines, ("ENABLE_FAST=1", "NDEBUG"))
            self.assertEqual(comp.cflags, ("-fno-strict-aliasing",))
            self.assertEqual(comp.libraries, ("m",))
            self.assertEqual(comp.thread_safety, "thread-safe")

            inputs = dict(collect_native_cache_inputs(root, cfg.native))
            self.assertIn("native/shim.c", inputs)
            self.assertIn("native/shim.h", inputs)

    def test_rejects_non_thread_safe_when_free_threaded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pp = _write_minimal_proj(
                root,
                free_threaded=True,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "legacy_c"
language = "c"
thread-safety = "serialized"
sources = ["native/legacy.c"]
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(pp)
            self.assertEqual(ctx.exception.code, "NPY-E-THREAD")

    def test_rejects_main_thread_only_when_free_threaded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pp = _write_minimal_proj(
                root,
                free_threaded=True,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "ui_shim"
language = "c"
thread-safety = "main-thread-only"
sources = ["native/ui.c"]
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(pp)
            self.assertEqual(ctx.exception.code, "NPY-E-THREAD")

    def test_rejects_unknown_keys_traversal_unsafe_flags_duplicates_and_bad_lang(self) -> None:
        cases = [
            ("unknown native key", """
[tool.noxpy.native]
enabled = true
bogus = 1
"""),
            ("path traversal in sources", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad"
thread-safety = "thread-safe"
sources = ["../escape.c"]
"""),
            ("unsafe linker cflag", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad"
thread-safety = "thread-safe"
sources = ["native/a.c"]
cflags = ["-Wl,-rpath,/tmp"]
"""),
            ("unsupported language", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad"
language = "rust"
thread-safety = "thread-safe"
sources = ["native/a.rs"]
"""),
            ("duplicate component name", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "dup"
thread-safety = "thread-safe"
sources = ["native/a.c"]
[[tool.noxpy.native.components]]
name = "dup"
thread-safety = "thread-safe"
sources = ["native/b.c"]
"""),
        ]
        for label, extra in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as td:
                pp = _write_minimal_proj(Path(td), extra_toml=extra)
                with self.assertRaises(NoxPyError) as ctx:
                    load_pyproject(pp)
                self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

    def test_cache_key_invalidates_on_native_source_or_header_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "native").mkdir()
            c_file = root / "native" / "s.c"
            h_file = root / "native" / "s.h"
            c_file.write_text('#include "s.h"\nint f(void){return VAL;}\n', encoding="utf-8")
            h_file.write_text("#define VAL 1\n", encoding="utf-8")
            pp = _write_minimal_proj(
                root,
                extra_toml="""
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "s"
thread-safety = "thread-safe"
sources = ["native/s.c"]
include-dirs = ["native"]
""",
            )
            cfg = load_pyproject(pp)
            native_root = Path(__file__).resolve().parents[2] / "native"
            base_kw = dict(
                noxc_sha="a",
                noxrt_sha="b",
                cc_version="clang",
                upstream_host_h_bytes=b"h",
                pyproject_bytes=pp.read_bytes(),
                nox_sources=(),
                lock_digest="lock",
                native_root=native_root,
                release=True,
                plat_tag="macosx_14_0_arm64",
                abi_tag="abi3.abi3t",
            )
            k1 = _compute_cache_key(**base_kw, native_inputs=collect_native_cache_inputs(root, cfg.native))
            h_file.write_text("#define VAL 2\n", encoding="utf-8")
            k2 = _compute_cache_key(**base_kw, native_inputs=collect_native_cache_inputs(root, cfg.native))
            self.assertNotEqual(k1, k2)


if __name__ == "__main__":
    unittest.main()
