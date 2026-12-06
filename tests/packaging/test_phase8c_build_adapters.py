"""Phase 8C E2E: C++, Zig, CMake (Prism C shim), and Cargo/Rust dual-mode adapters."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.build import build_project_wheel  # noqa: E402


def _find_bin(name: str, extra: tuple[Path, ...] = ()) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for p in extra:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _find_315t() -> str | None:
    candidates = [
        os.environ.get("NOXPY_PYTHON_315T", ""),
        shutil.which("python3.15t") or "",
        str(Path.home() / ".local" / "bin" / "python3.15t"),
        "/Library/Frameworks/PythonT.framework/Versions/3.15/bin/python3.15t",
    ]
    uv = shutil.which("uv")
    if uv:
        probe = subprocess.run([uv, "python", "find", "3.15t"], capture_output=True, text=True)
        if probe.returncode == 0 and probe.stdout.strip():
            candidates.append(probe.stdout.strip())
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


NOXC = _find_bin("noxc", (Path.home() / ".nox-lang" / "bin" / "noxc",))
UV = shutil.which("uv")
PY315T = _find_315t()
ZIG = _find_bin("zig", (Path("/opt/homebrew/opt/zig@0.16/bin/zig"),))
CMAKE = shutil.which("cmake")
CARGO = _find_bin("cargo", (Path.home() / ".cargo" / "bin" / "cargo",))
PRISM_NATIVE = ROOT.parent / "prism" / "native"
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


def _run_dual_mode(wheel_path: Path, verify_script: str) -> None:
    assert UV is not None and PY315T is not None
    with tempfile.TemporaryDirectory(prefix="noxpy-p8c-venv-") as td:
        tmp = Path(td)
        for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0")):
            vdir = tmp / f"venv-{label}"
            subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
            vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            subprocess.run(
                [UV, "pip", "install", "--python", str(vpy), str(wheel_path)],
                check=True,
                capture_output=True,
            )
            env = os.environ.copy()
            env["PATH"] = ""
            res = subprocess.run([str(vpy), "-c", verify_script, expect_gil], env=env, capture_output=True, text=True)
            if res.returncode != 0:
                raise AssertionError(
                    f"Dual-mode check failed on {label}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                )


def _assert_single_export(wheel_res, leaf: str) -> None:
    expected = f"_PyModExport_{leaf}" if sys.platform == "darwin" else f"PyModExport_{leaf}"
    if wheel_res.audit.exports != (expected,):
        raise AssertionError(f"Expected exports ({expected},), got {wheel_res.audit.exports}")


@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None), "requires noxc and uv")
class TestPhase8cBuildAdapters(unittest.TestCase):
    def test_cpp_extern_c_shim_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc, uv, and python3.15t")
        with tempfile.TemporaryDirectory(prefix="noxpy-p8c-cpp-") as td:
            tmp = Path(td)
            proj = tmp / "cpp_ext"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)
            (proj / "native" / "cpp_shim.cpp").write_text(
                """
#include <cstdint>
#include <numeric>
#include <vector>

extern "C" int64_t cpp_prefix_sum(int64_t n) {
    std::vector<int64_t> v(static_cast<size_t>(n > 0 ? n : 0));
    std::iota(v.begin(), v.end(), 1);
    return std::accumulate(v.begin(), v.end(), int64_t{0});
}
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def cpp_prefix_sum(n: i64) -> i64 from "native/cpp_shim.o"\n\n'
                "@export\n"
                "def tri_sum(n: int) -> int:\n"
                "    return int(cpp_prefix_sum(i64(n)))\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps({"name": "cpp_ext", "version": "0.1.0", "source": "c", "entry": "src/lib.nox", "requires": []}),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "cpp-ext"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "cpp_ext"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "cpp_shim"
language = "cpp"
thread-safety = "thread-safe"
sources = ["native/cpp_shim.cpp"]
""".lstrip(),
                encoding="utf-8",
            )
            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            _assert_single_export(wres, "cpp_ext")
            _run_dual_mode(
                wres.wheel_path,
                r"""
import concurrent.futures, sys, cpp_ext
exp = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
assert cpp_ext.tri_sum(10) == 55
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(lambda _: cpp_ext.tri_sum(100), range(8))) == 8 * 5050
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
""",
            )

    def test_zig_staticlib_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None or ZIG is None:
            self.skipTest("requires noxc, uv, python3.15t, and zig")
        with tempfile.TemporaryDirectory(prefix="noxpy-p8c-zig-") as td:
            tmp = Path(td)
            proj = tmp / "zig_ext"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)
            (proj / "native" / "zig_shim.zig").write_text(
                "export fn zig_mul_add(a: i64, b: i64, c: i64) i64 {\n    return a * b + c;\n}\n",
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def zig_mul_add(a: i64, b: i64, c: i64) -> i64 from "native/libzig_shim.a"\n\n'
                "@export\n"
                "def mul_add(a: int, b: int, c: int) -> int:\n"
                "    return int(zig_mul_add(i64(a), i64(b), i64(c)))\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps({"name": "zig_ext", "version": "0.1.0", "source": "c", "entry": "src/lib.nox", "requires": []}),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "zig-ext"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "zig_ext"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "zig_shim"
language = "zig"
build-system = "zig"
thread-safety = "thread-safe"
sources = ["native/zig_shim.zig"]
""".lstrip(),
                encoding="utf-8",
            )
            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            _assert_single_export(wres, "zig_ext")
            _run_dual_mode(
                wres.wheel_path,
                r"""
import concurrent.futures, sys, zig_ext
exp = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
assert zig_ext.mul_add(6, 7, 2) == 44
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(lambda i: zig_ext.mul_add(i, 3, 1), range(8))) == sum(i * 3 + 1 for i in range(8))
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
""",
            )

    def test_cmake_prism_native_shim_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None or CMAKE is None:
            self.skipTest("requires noxc, uv, python3.15t, and cmake")

        with tempfile.TemporaryDirectory(prefix="noxpy-p8c-cmake-") as td:
            tmp = Path(td)
            proj = tmp / "prism_cm"
            (proj / "src").mkdir(parents=True)
            (proj / "native" / "include").mkdir(parents=True)
            (proj / "native" / "bindings").mkdir(parents=True)
            (proj / "native" / "include" / "prism_native_abi.h").write_text(
                "#ifndef PRISM_NATIVE_ABI_H\n#define PRISM_NATIVE_ABI_H\n#include <stdint.h>\nuint32_t prism_native_abi_version(void);\n#endif\n",
                encoding="utf-8",
            )
            (proj / "native" / "bindings" / "prism_native_shim.c").write_text(
                '#include "prism_native_abi.h"\nuint32_t prism_native_abi_version(void) { return 1u; }\n',
                encoding="utf-8",
            )
            (proj / "native" / "CMakeLists.txt").write_text(
                """
cmake_minimum_required(VERSION 3.16)
project(prism_native C)
set(CMAKE_C_STANDARD 11)
add_library(prism_native STATIC bindings/prism_native_shim.c)
target_include_directories(prism_native PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_compile_definitions(prism_native PRIVATE PRISM_HAVE_JPEG=0 PRISM_HAVE_WEBP=0 PRISM_HAVE_TIFF=0)
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def prism_native_abi_version() -> i32 from "native/libprism_native.a"\n\n'
                "@export\n"
                "def abi_version() -> int:\n"
                "    return int(prism_native_abi_version())\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps({"name": "prism_cm", "version": "0.1.0", "source": "mixed", "entry": "src/lib.nox", "requires": []}),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "prism-cm"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "prism_cm"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "prism_native"
language = "c"
build-system = "cmake"
source-dir = "native"
artifact = "prism_native"
thread-safety = "thread-safe"
""".lstrip(),
                encoding="utf-8",
            )
            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            _assert_single_export(wres, "prism_cm")
            _run_dual_mode(
                wres.wheel_path,
                r"""
import concurrent.futures, sys, prism_cm
exp = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
assert prism_cm.abi_version() == 1
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(lambda _: prism_cm.abi_version(), range(8))) == 8
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
""",
            )

    def test_cargo_rust_staticlib_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None or CARGO is None:
            self.skipTest("requires noxc, uv, python3.15t, and cargo")
        with tempfile.TemporaryDirectory(prefix="noxpy-p8c-cargo-") as td:
            tmp = Path(td)
            proj = tmp / "rust_ext"
            (proj / "src").mkdir(parents=True)
            (proj / "native_rs" / "src").mkdir(parents=True)
            (proj / "native_rs" / "Cargo.toml").write_text(
                """
[package]
name = "rust_shim"
version = "0.1.0"
edition = "2021"

[lib]
crate-type = ["staticlib"]
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "native_rs" / "src" / "lib.rs").write_text(
                "#[no_mangle]\npub extern \"C\" fn rust_quad_sum(a: i64, b: i64) -> i64 {\n    (a + b) * 4\n}\n",
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def rust_quad_sum(a: i64, b: i64) -> i64 from "native_rs/librust_shim.a"\n\n'
                "@export\n"
                "def quad_sum(a: int, b: int) -> int:\n"
                "    return int(rust_quad_sum(i64(a), i64(b)))\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps({"name": "rust_ext", "version": "0.1.0", "source": "c", "entry": "src/lib.nox", "requires": []}),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "rust-ext"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "rust_ext"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "rust_shim"
language = "rust"
build-system = "cargo"
source-dir = "native_rs"
artifact = "rust_shim"
thread-safety = "thread-safe"
""".lstrip(),
                encoding="utf-8",
            )
            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            _assert_single_export(wres, "rust_ext")
            _run_dual_mode(
                wres.wheel_path,
                r"""
import concurrent.futures, sys, rust_ext
exp = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
assert rust_ext.quad_sum(10, 5) == 60
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(lambda i: rust_ext.quad_sum(i, 1), range(8))) == sum((i + 1) * 4 for i in range(8))
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
""",
            )


if __name__ == "__main__":
    unittest.main()
