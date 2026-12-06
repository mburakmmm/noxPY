"""Phase 8D E2E: portable bundled shared libraries inside wheels with @loader_path / $ORIGIN audit."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.audit import audit_wheel_archive  # noqa: E402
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
CMAKE = shutil.which("cmake")
PY315T = _find_315t()
PRISM_NATIVE = ROOT.parent / "prism" / "native"
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None and CMAKE is not None), "requires noxc, uv, cmake")
class TestPhase8dBundledSharedLibs(unittest.TestCase):
    def test_cmake_bundled_shared_lib_portable_wheel_dual_mode(self) -> None:
        if NOXC is None or UV is None or CMAKE is None or PY315T is None:
            self.skipTest("requires noxc, uv, cmake, and python3.15t")

        dist_dir = Path(tempfile.mkdtemp(prefix="noxpy-p8d-dist-"))
        try:
            with tempfile.TemporaryDirectory(prefix="noxpy-p8d-src-") as src_td:
                proj = Path(src_td) / "prism_dyn"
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
add_library(prism_native SHARED bindings/prism_native_shim.c)
target_include_directories(prism_native PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_compile_definitions(prism_native PRIVATE PRISM_HAVE_JPEG=0 PRISM_HAVE_WEBP=0 PRISM_HAVE_TIFF=0)
set_target_properties(prism_native PROPERTIES C_VISIBILITY_PRESET default)
""".lstrip(),
                    encoding="utf-8",
                )
                (proj / "src" / "lib.nox").write_text(
                    'extern def prism_native_abi_version() -> i32 from "native/libprism_native.so"\n\n'
                    "@export\n"
                    "def abi_version() -> int:\n"
                    "    return int(prism_native_abi_version())\n",
                    encoding="utf-8",
                )
                (proj / "nox.json").write_text(
                    json.dumps({"name": "prism_dyn", "version": "0.1.0", "source": "mixed", "entry": "src/lib.nox", "requires": []}),
                    encoding="utf-8",
                )
                (proj / "pyproject.toml").write_text(
                    """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "prism-dyn"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "prism_dyn"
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
linkage = "bundled"
thread-safety = "thread-safe"
""".lstrip(),
                    encoding="utf-8",
                )

                # Build with cache enabled first, then second call tests cache hit restoration of bundled libs too.
                wres1 = build_project_wheel(proj, dist_dir, release=True, use_cache=True)
                self.assertFalse(wres1.cache_hit)
                wres2 = build_project_wheel(proj, dist_dir, release=True, use_cache=True)
                self.assertTrue(wres2.cache_hit)

                expected_sym = "_PyModExport_prism_dyn" if sys.platform == "darwin" else "PyModExport_prism_dyn"
                self.assertEqual(wres1.audit.exports, (expected_sym,))
                waud = audit_wheel_archive(wres2.wheel_path)
                self.assertEqual(len(waud.bundled_libs), 1)

                with zipfile.ZipFile(wres1.wheel_path) as zf:
                    names = zf.namelist()

                if sys.platform == "darwin":
                    self.assertIn("prism_dyn.libs/libprism_native.dylib", names)
                    self.assertIn("@loader_path/prism_dyn.libs/libprism_native.dylib", wres1.audit.dependencies)
                    for dep in wres1.audit.dependencies:
                        self.assertNotIn("/opt/homebrew", dep)
                        self.assertNotIn(src_td, dep)
                elif sys.platform.startswith("linux"):
                    self.assertIn("prism_dyn.libs/libprism_native.so", names)

            # Source directory is now DELETED — wheel must still install and load its bundled shared library cleanly.
            verify = r"""
import concurrent.futures, sys, prism_dyn
exp = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
assert prism_dyn.abi_version() == 1
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(lambda _: prism_dyn.abi_version(), range(8))) == 8
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp
"""
            assert UV is not None and PY315T is not None
            with tempfile.TemporaryDirectory(prefix="noxpy-p8d-venv-") as venv_td:
                for label, py_exe, exp_gil in (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0")):
                    vdir = Path(venv_td) / f"venv-{label}"
                    subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
                    vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
                    subprocess.run(
                        [UV, "pip", "install", "--python", str(vpy), str(wres2.wheel_path)],
                        check=True,
                        capture_output=True,
                    )
                    env = os.environ.copy()
                    env["PATH"] = ""
                    res = subprocess.run([str(vpy), "-c", verify, exp_gil], env=env, capture_output=True, text=True)
                    if res.returncode != 0:
                        raise AssertionError(
                            f"Bundled shared lib failed after source deletion on {label}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                        )
        finally:
            shutil.rmtree(dist_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
