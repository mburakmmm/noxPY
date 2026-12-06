from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from noxpy.build import _compute_cache_key, _validate_native_policy_ir  # noqa: E402
from noxpy.config import load_pyproject, native_component_matches_platform, resolve_native_thread_policy  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402
from noxpy.ir import ConstructorIR, ExportedClassIR, ExportedFunctionIR, MethodIR, ModuleIR, SourceSpan  # noqa: E402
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

    def test_parses_serialized_and_main_thread_only_policies_when_free_threaded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pp_ser = _write_minimal_proj(
                root,
                free_threaded=True,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "fast_c"
language = "c"
thread-safety = "thread-safe"
sources = ["native/fast.c"]

[[tool.noxpy.native.components]]
name = "legacy_c"
language = "c"
thread-safety = "serialized"
sources = ["native/legacy.c"]
""",
            )
            cfg_ser = load_pyproject(pp_ser)
            self.assertEqual(resolve_native_thread_policy(cfg_ser.native), ("serialized", 1))

            pp_main = _write_minimal_proj(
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

[[tool.noxpy.native.components]]
name = "ui_shim"
language = "c"
thread-safety = "main-thread-only"
sources = ["native/ui.c"]
""",
            )
            cfg_main = load_pyproject(pp_main)
            self.assertEqual(resolve_native_thread_policy(cfg_main.native), ("main-thread-only", 2))

            pp_missing = _write_minimal_proj(
                root,
                free_threaded=True,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "bad_c"
language = "c"
sources = ["native/bad.c"]
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(pp_missing)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

            pp_invalid = _write_minimal_proj(
                root,
                free_threaded=True,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "bad_c"
language = "c"
thread-safety = "unsafe"
sources = ["native/bad.c"]
""",
            )
            with self.assertRaises(NoxPyError) as ctx2:
                load_pyproject(pp_invalid)
            self.assertEqual(ctx2.exception.code, "NPY-E-CONFIG")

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
language = "go"
thread-safety = "thread-safe"
sources = ["native/a.go"]
"""),
            ("cmake missing source-dir", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad_cm"
language = "c"
build-system = "cmake"
thread-safety = "thread-safe"
"""),
            ("cargo wrong language", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad_rs"
language = "c"
build-system = "cargo"
source-dir = "native"
thread-safety = "thread-safe"
"""),
            ("unsafe cmake-args", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad_cm2"
language = "c"
build-system = "cmake"
source-dir = "native"
cmake-args = ["-DCMAKE_C_COMPILER=/tmp/evil;rm"]
thread-safety = "thread-safe"
"""),
            ("path traversal in shared-libs", """
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad_sh"
language = "c"
linkage = "bundled"
shared-libs = ["../libevil.dylib"]
thread-safety = "thread-safe"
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

    def test_valid_phase8c_adapters_config_and_source_dir_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rs_crate" / "src").mkdir(parents=True)
            rs_lib = root / "rs_crate" / "src" / "lib.rs"
            rs_lib.write_text("#[no_mangle] pub extern \"C\" fn f() -> i64 { 1 }\n", encoding="utf-8")
            (root / "rs_crate" / "Cargo.toml").write_text("[package]\nname='r'\nversion='0.1.0'\n", encoding="utf-8")
            (root / "cm_proj").mkdir()
            (root / "cm_proj" / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.16)\n", encoding="utf-8")
            (root / "zig_proj").mkdir()
            (root / "zig_proj" / "mod.zig").write_text("export fn z() i64 { return 1; }\n", encoding="utf-8")
            pp = _write_minimal_proj(
                root,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "rs_comp"
language = "rust"
build-system = "cargo"
source-dir = "rs_crate"
artifact = "r"
thread-safety = "thread-safe"

[[tool.noxpy.native.components]]
name = "cm_comp"
language = "mixed"
build-system = "cmake"
source-dir = "cm_proj"
cmake-args = ["-DENABLE_X=1"]
thread-safety = "thread-safe"

[[tool.noxpy.native.components]]
name = "zig_comp"
language = "zig"
build-system = "zig"
sources = ["zig_proj/mod.zig"]
thread-safety = "thread-safe"
""",
            )
            cfg = load_pyproject(pp)
            self.assertEqual([c.build_system for c in cfg.native.components], ["cargo", "cmake", "zig"])
            k1 = collect_native_cache_inputs(root, cfg.native)
            rs_lib.write_text("#[no_mangle] pub extern \"C\" fn f() -> i64 { 2 }\n", encoding="utf-8")
            k2 = collect_native_cache_inputs(root, cfg.native)
            self.assertNotEqual(k1, k2)

    def test_bundled_shared_libs_config_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "libs").mkdir()
            shlib = root / "libs" / "libdemo.dylib"
            shlib.write_bytes(b"v1")
            pp = _write_minimal_proj(
                root,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "demo_dyn"
language = "c"
linkage = "bundled"
shared-libs = ["libs/libdemo.dylib"]
thread-safety = "thread-safe"
""",
            )
            cfg = load_pyproject(pp)
            self.assertEqual(cfg.native.components[0].linkage, "bundled")
            self.assertEqual(cfg.native.components[0].shared_libs, ("libs/libdemo.dylib",))
            c1 = collect_native_cache_inputs(root, cfg.native)
            shlib.write_bytes(b"v2")
            c2 = collect_native_cache_inputs(root, cfg.native)
            self.assertNotEqual(c1, c2)

    def test_objc_frameworks_and_platform_filtering_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "native" / "mac").mkdir(parents=True)
            (root / "native" / "mac" / "ui.m").write_text("// objc\n", encoding="utf-8")
            pp = _write_minimal_proj(
                root,
                free_threaded=True,
                extra_toml="""
[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "ui_mac"
language = "objc"
platforms = ["darwin"]
frameworks = ["Cocoa", "WebKit"]
thread-safety = "main-thread-only"
sources = ["native/mac/ui.m"]

[[tool.noxpy.native.components]]
name = "ui_linux"
language = "c"
platforms = ["linux"]
libraries = ["webkit2gtk-4.1"]
thread-safety = "serialized"
sources = ["native/linux_does_not_need_to_exist_on_mac.c"]
""",
            )
            cfg = load_pyproject(pp)
            self.assertEqual(cfg.native.components[0].language, "objc")
            self.assertEqual(cfg.native.components[0].platforms, ("darwin",))
            self.assertEqual(cfg.native.components[0].frameworks, ("Cocoa", "WebKit"))
            self.assertTrue(native_component_matches_platform(cfg.native.components[0], "darwin"))
            self.assertFalse(native_component_matches_platform(cfg.native.components[0], "linux"))
            self.assertTrue(native_component_matches_platform(cfg.native.components[1], "linux2"))
            self.assertEqual(resolve_native_thread_policy(cfg.native, platform="darwin"), ("main-thread-only", 2))
            self.assertEqual(resolve_native_thread_policy(cfg.native, platform="linux"), ("serialized", 1))
            self.assertEqual(resolve_native_thread_policy(cfg.native, platform="win32"), ("thread-safe", 0))

            bad_plat = _write_minimal_proj(
                root,
                extra_toml="""
[tool.noxpy.native]
enabled = true
[[tool.noxpy.native.components]]
name = "bad_p"
language = "objc"
platforms = ["solaris"]
thread-safety = "main-thread-only"
sources = ["native/mac/ui.m"]
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(bad_plat)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

    def test_async_exports_rejected_for_serialized_and_main_thread_only_policies(self) -> None:
        span = SourceSpan(file="src/lib.nox", line=1, column=1)
        async_fn = ExportedFunctionIR(
            export_id="fn:bg_op",
            name="bg_op",
            c_symbol="c_bg_op",
            params=(),
            return_type="int",
            return_marshal="scalar",
            doc=None,
            thread_policy="concurrent",
            span=span,
            is_async=True,
        )
        ir_fn = ModuleIR(
            schema_version=2,
            compiler_name="noxc",
            compiler_version="2.2.137",
            compiler_commit="0" * 40,
            module_name="natdemo",
            leaf_name="natdemo",
            source="src/lib.nox",
            abi="abi3t",
            free_threaded=True,
            functions=(async_fn,),
        )
        async_cls = ExportedClassIR(
            export_id="cls:Worker",
            name="Worker",
            doc=None,
            thread_policy="instance_locked",
            constructor=ConstructorIR(c_symbol="c_new", params=(), doc=None),
            methods=(
                MethodIR(
                    name="step",
                    method_kind="instance",
                    has_self=True,
                    c_symbol="c_step",
                    params=(),
                    return_type="int",
                    return_marshal="scalar",
                    doc=None,
                    thread_policy="instance_locked",
                    is_async=True,
                    span=span,
                ),
            ),
            span=span,
        )
        ir_cls = ModuleIR(
            schema_version=2,
            compiler_name="noxc",
            compiler_version="2.2.137",
            compiler_commit="0" * 40,
            module_name="natdemo",
            leaf_name="natdemo",
            source="src/lib.nox",
            abi="abi3t",
            free_threaded=True,
            functions=(),
            classes=(async_cls,),
        )

        # Allowed when thread-safe
        _validate_native_policy_ir(ir_fn, "thread-safe", 0)
        _validate_native_policy_ir(ir_cls, "thread-safe", 0)

        # Rejected for serialized & main-thread-only (functions and methods)
        for policy_name, code in (("serialized", 1), ("main-thread-only", 2)):
            for ir_obj in (ir_fn, ir_cls):
                with self.assertRaises(NoxPyError) as ctx:
                    _validate_native_policy_ir(ir_obj, policy_name, code)
                self.assertEqual(ctx.exception.code, "NPY-E-THREAD")


if __name__ == "__main__":
    unittest.main()
