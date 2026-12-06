"""Phase 8E E2E: Runtime enforcement of `serialized` and `main-thread-only` native thread-safety policies."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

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
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


def _run_dual_mode(wheel_path: Path, verify_script: str) -> None:
    assert UV is not None
    if sys.platform == "win32":
        is_ft = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
        targets = (("win-ft" if is_ft else "win-gil", sys.executable, "0" if is_ft else "1"),)
    else:
        assert PY315T is not None
        targets = (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0"))
    with tempfile.TemporaryDirectory(prefix="noxpy-p8e-venv-") as td:
        tmp = Path(td)
        for label, py_exe, expect_gil in targets:
            vdir = tmp / f"venv-{label}"
            subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
            vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            subprocess.run(
                [UV, "pip", "install", "--python", str(vpy), str(wheel_path)],
                check=True,
                capture_output=True,
            )
            env = os.environ.copy()
            if sys.platform != "win32":
                env["PATH"] = ""
            res = subprocess.run([str(vpy), "-c", verify_script, expect_gil], env=env, capture_output=True, text=True)
            if res.returncode != 0:
                raise AssertionError(
                    f"Phase 8E dual-mode check failed on {label}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                )


@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None), "requires noxc and uv")
class TestPhase8eThreadPolicies(unittest.TestCase):
    def test_serialized_policy_prevents_data_race_on_315_and_315t(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc, uv, and python3.15t")

        with tempfile.TemporaryDirectory(prefix="noxpy-p8e-serial-") as td:
            tmp = Path(td)
            proj = tmp / "nat_serial"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)

            (proj / "native" / "serial_shim.c").write_text(
                """
#include <stdatomic.h>
#include <stdint.h>

static int64_t g_counter = 0;
static _Atomic int g_in_flight = 0;
static _Atomic int g_overlap_seen = 0;

int64_t c_bump_non_atomic(int64_t spin) {
    if (atomic_fetch_add_explicit(&g_in_flight, 1, memory_order_acq_rel) != 0) {
        atomic_store_explicit(&g_overlap_seen, 1, memory_order_release);
    }
    int64_t cur = g_counter;
    volatile int64_t sink = 0;
    for (int64_t i = 0; i < spin; i++) {
        sink += i;
    }
    (void)sink;
    g_counter = cur + 1;
    atomic_fetch_sub_explicit(&g_in_flight, 1, memory_order_release);
    return g_counter;
}

int64_t c_read_counter(void) {
    return g_counter;
}

int64_t c_overlap_seen(void) {
    return (int64_t)atomic_load_explicit(&g_overlap_seen, memory_order_acquire);
}
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'from nox.host import HostObject\n'
                'extern def c_bump_non_atomic(spin: i64) -> i64 from "native/serial_shim.o"\n'
                'extern def c_read_counter() -> i64 from "native/serial_shim.o"\n'
                'extern def c_overlap_seen() -> i64 from "native/serial_shim.o"\n\n'
                "@export\n"
                "def bump(spin: int) -> int:\n"
                "    return int(c_bump_non_atomic(i64(spin)))\n\n"
                "@export\n"
                "def count() -> int:\n"
                "    return int(c_read_counter())\n\n"
                "@export\n"
                "def overlaps() -> int:\n"
                "    return int(c_overlap_seen())\n\n"
                "@export\n"
                "def invoke_cb(cb: HostObject) -> int:\n"
                "    return cb.call0().as_int()\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps(
                    {
                        "name": "nat_serial",
                        "version": "0.1.0",
                        "source": "c",
                        "entry": "src/lib.nox",
                        "requires": [],
                    },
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
name = "nat-serial"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "nat_serial"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "serial_shim"
language = "c"
linkage = "static"
thread-safety = "serialized"
sources = ["native/serial_shim.c"]
""".lstrip(),
                encoding="utf-8",
            )

            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            self.assertEqual(len(wres.audit.exports), 1)
            expected_sym = "_PyModExport_nat_serial" if sys.platform == "darwin" else "PyModExport_nat_serial"
            self.assertEqual(wres.audit.exports[0], expected_sym)

            verify = r"""
import concurrent.futures, sys, nat_serial
exp_gil = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil

def worker(_: int) -> int:
    for _i in range(150):
        nat_serial.bump(2000)
    return 150

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(worker, range(8))) == 1200

assert nat_serial.overlaps() == 0, f"expected 0 overlaps, got {nat_serial.overlaps()}"
assert nat_serial.count() == 1200, f"expected 1200, got {nat_serial.count()}"
assert nat_serial.invoke_cb(lambda: 7) == 7
reent_exc = None
try:
    nat_serial.invoke_cb(lambda: nat_serial.bump(1))
except RuntimeError as exc:
    reent_exc = exc
assert reent_exc is not None and "reentrant" in str(reent_exc).lower(), f"expected reentrancy RuntimeError, got {reent_exc!r}"
assert nat_serial.count() == 1200
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify)

    def test_main_thread_only_policy_rejects_worker_threads_on_315_and_315t(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc, uv, and python3.15t")

        with tempfile.TemporaryDirectory(prefix="noxpy-p8e-main-") as td:
            tmp = Path(td)
            proj = tmp / "nat_mainui"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)

            (proj / "native" / "ui_shim.c").write_text(
                """
#include <stdint.h>

int64_t c_ui_ping(int64_t x) {
    return x + 1;
}
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def c_ui_ping(x: i64) -> i64 from "native/ui_shim.o"\n\n'
                "@export\n"
                "class Panel:\n"
                "    tag: int\n\n"
                "    def __init__(self, tag: int) -> None:\n"
                "        self.tag = tag\n\n"
                "    def ping(self) -> int:\n"
                "        return int(c_ui_ping(i64(self.tag)))\n\n"
                "@export\n"
                "def ui_ping(x: int) -> int:\n"
                "    return int(c_ui_ping(i64(x)))\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps(
                    {
                        "name": "nat_mainui",
                        "version": "0.1.0",
                        "source": "c",
                        "entry": "src/lib.nox",
                        "requires": [],
                    },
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
name = "nat-mainui"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "nat_mainui"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "ui_shim"
language = "c"
linkage = "static"
thread-safety = "main-thread-only"
sources = ["native/ui_shim.c"]
""".lstrip(),
                encoding="utf-8",
            )

            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            self.assertEqual(len(wres.audit.exports), 1)
            expected_sym = "_PyModExport_nat_mainui" if sys.platform == "darwin" else "PyModExport_nat_mainui"
            self.assertEqual(wres.audit.exports[0], expected_sym)

            verify = r"""
import sys, threading, nat_mainui
exp_gil = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil

assert nat_mainui.ui_ping(41) == 42
panel = nat_mainui.Panel(10)
assert panel.ping() == 11

worker_exc = []
def worker() -> None:
    try:
        nat_mainui.ui_ping(1)
    except BaseException as exc:
        worker_exc.append(exc)
    try:
        panel.ping()
    except BaseException as exc:
        worker_exc.append(exc)
    try:
        nat_mainui.Panel(2)
    except BaseException as exc:
        worker_exc.append(exc)

t = threading.Thread(target=worker)
t.start()
t.join()

assert len(worker_exc) == 3, f"expected 3 worker rejections (fn, method, ctor), got {worker_exc!r}"
for exc in worker_exc:
    assert isinstance(exc, RuntimeError), f"expected RuntimeError, got {type(exc)}: {exc!r}"
    assert "main-thread" in str(exc).lower(), f"unexpected error text: {exc!r}"

# Main thread still works after worker rejection
assert nat_mainui.ui_ping(99) == 100
assert panel.ping() == 11
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify)


if __name__ == "__main__":
    unittest.main()
