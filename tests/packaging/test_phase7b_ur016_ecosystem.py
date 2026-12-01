"""Phase 7B E2E: UR-016 direct `--export-public`, `--specialize`, and real Atlas/Noxen/Nova dual-mode wheels."""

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
from noxpy.pkg_bridge import generate_package_wrapper, inspect_nox_package  # noqa: E402


def _find_noxc() -> str | None:
    on_path = shutil.which("noxc")
    if on_path:
        return on_path
    home_bin = Path.home() / ".nox-lang" / "bin" / "noxc"
    if home_bin.is_file():
        return str(home_bin)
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


NOXC = _find_noxc()
UV = shutil.which("uv")
PY315T = _find_315t()
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None), "requires noxc >= 2.2.116 and uv")
class TestPhase7bUr016Ecosystem(unittest.TestCase):
    def test_direct_export_public_and_specialize_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            if REQUIRE_NATIVE:
                self.fail(f"NOXPY_REQUIRE_NATIVE=1 set, but missing toolchain (NOXC={NOXC}, UV={UV}, PY315T={PY315T})")
            self.skipTest("requires noxc >= 2.2.116, uv, and python3.15t")
        assert UV is not None and PY315T is not None

        with tempfile.TemporaryDirectory(prefix="noxpy-p7b-direct-") as td:
            tmp = Path(td)
            proj = tmp / "unmodified_pub"
            (proj / "src").mkdir(parents=True)
            (proj / "nox.json").write_text(
                json.dumps({"name": "pubdemo", "version": "0.1.0", "source": "nox", "entry": "src/core.nox"}),
                encoding="utf-8",
            )
            (proj / "src" / "errors.nox").write_text(
                """
class MathError(ValueError):
    pass
""",
                encoding="utf-8",
            )
            # Zero @export decorators anywhere!
            (proj / "src" / "core.nox").write_text(
                """
import errors
from errors import MathError

def safe_div(a: int, b: int) -> int:
    if b == 0:
        raise MathError("division by zero")
    return a // b

def identity[T](x: T) -> T:
    return x

class Box:
    val: int
    def __init__(self, v: int = 10) -> None:
        self.val = v
    def add(self, d: int) -> int:
        self.val = self.val + d
        return self.val

class Pair[T]:
    first: T
    second: T
    def __init__(self, a: T, b: T) -> None:
        self.first = a
        self.second = b
    def get_first(self) -> T:
        return self.first
""",
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """[build-system]
requires = ["noxpy>=0.1.0a1"]
build-backend = "noxpy.build"

[project]
name = "noxpy-pubdemo"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "pubdemo"
source = "src/core.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true
generate-stubs = true
export = "public"
specialize = ["identity[int]=id_i64", "Pair[float]=FloatPair"]
""",
                encoding="utf-8",
            )

            wheel_res = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            check_script = """
import sys
import pubdemo as p

assert p.safe_div(20, 4) == 5
try:
    p.safe_div(1, 0)
    raise AssertionError("expected ValueError/RuntimeError")
except (ValueError, RuntimeError) as exc:
    assert "division by zero" in str(exc)

assert p.id_i64(42) == 42
b = p.Box(10)
assert b.add(5) == 15
fp = p.FloatPair(1.5, 2.5)
assert fp.get_first() == 1.5

expect_gil = sys.argv[1] == "1"
assert sys._is_gil_enabled() is expect_gil
print("DIRECT_PUB_OK", sys._is_gil_enabled())
"""
            for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0")):
                vdir = tmp / f"venv-{label}"
                subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True)
                vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
                subprocess.run([UV, "pip", "install", "--python", str(vpy), str(wheel_res.wheel_path)], check=True)
                env = os.environ.copy()
                env["PATH"] = ""
                run = subprocess.run([str(vpy), "-c", check_script, expect_gil], env=env, capture_output=True, text=True)
                if run.returncode != 0:
                    self.fail(f"Direct --export-public failed on {label}:\nstdout:\n{run.stdout}\nstderr:\n{run.stderr}")
                self.assertIn("DIRECT_PUB_OK", run.stdout)

    def test_real_unmodified_atlas_noxen_and_nova_if_present(self) -> None:
        sibling_atlas = ROOT.parent / "atlas"
        sibling_noxen = ROOT.parent / "noxen"
        sibling_nova = ROOT.parent / "nova"
        if not sibling_atlas.is_dir() or not sibling_noxen.is_dir() or not sibling_nova.is_dir():
            self.skipTest("sibling atlas/noxen/nova repositories not present alongside noxPY")
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc >= 2.2.116, uv, and python3.15t")
        assert UV is not None and PY315T is not None

        atlas_rep = inspect_nox_package(sibling_atlas, modules=["values", "stats"])
        noxen_rep = inspect_nox_package(sibling_noxen, modules=["validators", "errors"])
        nova_rep = inspect_nox_package(sibling_nova)
        self.assertEqual(atlas_rep["discovery_backend"], "noxc")
        self.assertEqual(noxen_rep["discovery_backend"], "noxc")
        self.assertEqual(nova_rep["discovery_backend"], "noxc")
        self.assertGreaterEqual(nova_rep["summary"]["exportable_count"], 25)

        with tempfile.TemporaryDirectory(prefix="noxpy-p7b-eco-") as td:
            tmp = Path(td)
            dist_dir = tmp / "dist"

            # 1. Atlas (values.nox uses bare `import errors` -> UR-016.1!)
            at_wrap = tmp / "atlas_wrap"
            generate_package_wrapper(
                sibling_atlas,
                at_wrap,
                module_name="atlas_upstream",
                modules=["values"],
                select=["checked_add_int64", "checked_mul_int64", "is_nan", "is_inf"],
                fetch=True,
            )
            at_whl = build_project_wheel(at_wrap, dist_dir, release=True, use_cache=False)

            # 2. Noxen (validators + errors.FieldError class)
            nx_wrap = tmp / "noxen_wrap"
            generate_package_wrapper(
                sibling_noxen,
                nx_wrap,
                module_name="noxen_upstream",
                modules=["validators", "errors"],
                select=["is_valid_email", "is_valid_uuid", "FieldError"],
                include_classes=True,
                fetch=True,
            )
            nx_whl = build_project_wheel(nx_wrap, dist_dir, release=True, use_cache=False)

            # 3. Nova (codec.normalize_encoding)
            nv_wrap = tmp / "nova_wrap"
            generate_package_wrapper(
                sibling_nova,
                nv_wrap,
                module_name="nova_upstream",
                modules=["codec"],
                select=["normalize_encoding"],
                fetch=True,
            )
            nv_whl = build_project_wheel(nv_wrap, dist_dir, release=True, use_cache=False)

            verify = """
import math, sys
import atlas_upstream as au
import noxen_upstream as nu
import nova_upstream as nvu

assert au.checked_add_int64(20, 22) == 42
assert au.checked_mul_int64(6, 7) == 42
assert au.is_nan(float("nan")) is True
assert au.is_inf(float("inf")) is True
try:
    au.checked_add_int64((1 << 63) - 1, 1)
except (OverflowError, RuntimeError):
    pass
else:
    raise AssertionError("expected OverflowError/RuntimeError from checked_add_int64 overflow")

assert nu.is_valid_email("alice@example.org") is True
assert nu.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
fe = nu.FieldError("email", "bad", "invalid email", "email", "str")
assert '"code":"bad"' in fe.to_json()
assert "[bad]" in str(fe)

assert nvu.normalize_encoding("GZIP") == "gzip"
assert sys._is_gil_enabled() is (sys.argv[1] == "1")
print("ECO_TRIO_OK", sys._is_gil_enabled())
"""
            for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0")):
                vdir = tmp / f"venv-{label}"
                subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True)
                vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
                subprocess.run(
                    [
                        UV,
                        "pip",
                        "install",
                        "--python",
                        str(vpy),
                        str(at_whl.wheel_path),
                        str(nx_whl.wheel_path),
                        str(nv_whl.wheel_path),
                    ],
                    check=True,
                )
                env = os.environ.copy()
                env["PATH"] = ""
                run = subprocess.run([str(vpy), "-c", verify, expect_gil], env=env, capture_output=True, text=True)
                if run.returncode != 0:
                    self.fail(f"Ecosystem trio test failed on {label}:\nstdout:\n{run.stdout}\nstderr:\n{run.stderr}")
                self.assertIn("ECO_TRIO_OK", run.stdout)


if __name__ == "__main__":
    unittest.main()
