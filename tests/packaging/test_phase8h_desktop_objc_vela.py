"""Phase 8H E2E: Desktop/UI Objective-C ARC, framework linking, OS filtering, and Vela macOS pilot."""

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

from noxpy.audit import audit_wheel_archive  # noqa: E402
from noxpy.build import build_project_wheel  # noqa: E402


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
VELA_NATIVE = ROOT.parent / "vela" / "native"
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


def _run_dual_mode(wheel_path: Path, verify_script: str) -> None:
    assert UV is not None and PY315T is not None
    with tempfile.TemporaryDirectory(prefix="noxpy-p8h-venv-") as td:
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
                    f"Phase 8H dual-mode check failed on {label}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                )


@unittest.skipUnless(sys.platform == "darwin", "Objective-C AppKit/WebKit pilot runs on macOS")
@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None), "requires noxc and uv")
class TestPhase8hDesktopObjcVela(unittest.TestCase):
    def test_vela_macos_objc_pilot_main_thread_only_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc, uv, and python3.15t")
        vela_m = VELA_NATIVE / "macos" / "vela_macos.m"
        vela_h = VELA_NATIVE / "include" / "vela_platform.h"
        if not vela_m.is_file() or not vela_h.is_file():
            self.skipTest(f"sibling vela/native repo not present at {VELA_NATIVE}")

        with tempfile.TemporaryDirectory(prefix="noxpy-p8h-vela-") as td:
            tmp = Path(td)
            proj = tmp / "vela_pilot"
            (proj / "src").mkdir(parents=True)
            (proj / "native" / "include").mkdir(parents=True)
            (proj / "native" / "macos").mkdir(parents=True)
            shutil.copy2(vela_h, proj / "native" / "include" / "vela_platform.h")
            shutil.copy2(vela_m, proj / "native" / "macos" / "vela_macos.m")

            (proj / "native" / "vela_bridge.c").write_text(
                """
#include "include/vela_platform.h"
#include <stdint.h>

int64_t pilot_vela_abi(void) {
    return (int64_t)vela_platform_abi_version();
}

int64_t pilot_vela_caps(void) {
    return (int64_t)vela_platform_probe_capabilities_u32();
}

int64_t pilot_vela_host_roundtrip(void) {
    uint64_t h = vela_platform_create(VELA_PLATFORM_ABI_VERSION);
    if (h == 0) {
        return -1;
    }
    int32_t ev = vela_platform_poll_event(h);
    int32_t rc = vela_platform_destroy(h);
    if (rc != VELA_OK || ev != 0) {
        return -2;
    }
    return 0;
}
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def pilot_vela_abi() -> i64 from "native/vela_bridge.o"\n'
                'extern def pilot_vela_caps() -> i64 from "native/vela_bridge.o"\n'
                'extern def pilot_vela_host_roundtrip() -> i64 from "native/vela_bridge.o"\n\n'
                "@export\n"
                "def abi_version() -> int:\n"
                "    return int(pilot_vela_abi())\n\n"
                "@export\n"
                "def capabilities() -> int:\n"
                "    return int(pilot_vela_caps())\n\n"
                "@export\n"
                "def host_lifecycle_roundtrip() -> int:\n"
                "    return int(pilot_vela_host_roundtrip())\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps(
                    {"name": "vela_pilot", "version": "0.1.0", "source": "c", "entry": "src/lib.nox", "requires": []},
                    indent=2,
                ),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "vela-pilot"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "vela_pilot"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "vela_macos"
language = "objc"
platforms = ["darwin"]
linkage = "static"
thread-safety = "main-thread-only"
sources = ["native/macos/vela_macos.m"]
include-dirs = ["native/include"]
frameworks = ["Cocoa", "WebKit", "Security"]

[[tool.noxpy.native.components]]
name = "vela_bridge"
language = "c"
linkage = "static"
thread-safety = "main-thread-only"
sources = ["native/vela_bridge.c"]
include-dirs = ["native", "native/include"]

[[tool.noxpy.native.components]]
name = "vela_linux_skipped_on_darwin"
language = "c"
platforms = ["linux"]
linkage = "static"
thread-safety = "main-thread-only"
sources = ["native/does_not_exist_on_macos.c"]
""".lstrip(),
                encoding="utf-8",
            )

            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            self.assertEqual(wres.audit.exports, ("_PyModExport_vela_pilot",))
            self.assertTrue(
                any("/System/Library/Frameworks/Cocoa.framework/" in d for d in wres.audit.dependencies),
                f"Expected Cocoa framework linkage in {wres.audit.dependencies}",
            )
            self.assertTrue(
                any("/System/Library/Frameworks/WebKit.framework/" in d for d in wres.audit.dependencies),
                f"Expected WebKit framework linkage in {wres.audit.dependencies}",
            )
            waud = audit_wheel_archive(wres.wheel_path)
            self.assertEqual(len(waud.extensions), 1)

            verify = r"""
import sys, threading, vela_pilot as vp
exp_gil = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil

assert vp.abi_version() == 1
assert vp.capabilities() > 0
assert vp.host_lifecycle_roundtrip() == 0

worker_err = []
def worker() -> None:
    try:
        vp.abi_version()
    except BaseException as exc:
        worker_err.append(exc)

t = threading.Thread(target=worker)
t.start()
t.join()

assert len(worker_err) == 1 and isinstance(worker_err[0], RuntimeError)
assert "main-thread" in str(worker_err[0]).lower()
assert vp.host_lifecycle_roundtrip() == 0
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify)


if __name__ == "__main__":
    unittest.main()
