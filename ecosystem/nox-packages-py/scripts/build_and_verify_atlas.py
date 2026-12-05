#!/usr/bin/env python3
"""End-to-end local verification for `nox-atlas` in `ecosystem/nox-packages-py`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MONOREPO = Path(__file__).resolve().parents[1]
NOXPY_ROOT = MONOREPO.parents[1]
NOX_PACKAGES = NOXPY_ROOT.parent
sys.path.insert(0, str(NOXPY_ROOT / "python"))

from noxpy.build import build_project_sdist, build_project_wheel  # noqa: E402
from noxpy.publish import run_publish  # noqa: E402

VERIFY_PY = r"""
import concurrent.futures
import json
import sys

expect_gil = sys.argv[1] == "1"
gil_before = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_before is expect_gil, f"GIL mismatch before: {gil_before} != {expect_gil}"

import nox_atlas

assert nox_atlas.checked_add_int64(20, 22, "ok") == 42
assert nox_atlas.checked_mul_int64(6, 7, "ok") == 42
assert nox_atlas.is_nan(float("nan")) is True
assert nox_atlas.is_inf(float("inf")) is True
ts = nox_atlas.parse_datetime_ms("2026-12-01T00:00:00Z")
assert ts > 0

def _worker(tid: int) -> int:
    for i in range(100):
        assert nox_atlas.checked_add_int64(i, tid, "mt") == i + tid
        assert nox_atlas.checked_mul_int64(i, 2, "mt") == i * 2
    return 100

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    total = sum(f.result() for f in [pool.submit(_worker, i) for i in range(8)])
assert total == 800

gil_after = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_after is expect_gil, f"GIL mismatch after: {gil_after} != {expect_gil}"
print(json.dumps({"status": "PASS", "python": sys.version.split()[0], "gil_before": gil_before, "gil_after": gil_after, "parse_datetime_ms": ts}))
"""


def main() -> int:
    noxc = shutil.which("noxc") or str(Path.home() / ".nox-lang" / "bin" / "noxc")
    uv = shutil.which("uv")
    py315t = os.environ.get("NOXPY_PYTHON_315T") or shutil.which("python3.15t") or str(Path.home() / ".local" / "bin" / "python3.15t")
    if not Path(noxc).is_file() or not uv or not Path(py315t).is_file():
        raise RuntimeError("Requires noxc, uv, and python3.15t")

    summary: dict = {"runtime": {}}
    with tempfile.TemporaryDirectory(prefix="noxpy-atlas-") as td:
        tmp = Path(td)
        dist_dir = tmp / "dist"
        dist_dir.mkdir()

        src_pkg = MONOREPO / "packages" / "nox-atlas"
        work_pkg = tmp / "nox-atlas"
        shutil.copytree(src_pkg, work_pkg)

        nj_path = work_pkg / "nox.json"
        nj = json.loads(nj_path.read_text(encoding="utf-8"))
        nj["requires"][0]["repo"] = str(NOX_PACKAGES / "atlas")
        nj_path.write_text(json.dumps(nj, indent=2) + "\n", encoding="utf-8")

        subprocess.run([noxc, "fetch"], cwd=work_pkg, check=True, capture_output=True)
        wres = build_project_wheel(work_pkg, dist_dir, release=True, use_cache=False)
        sres = build_project_sdist(work_pkg, dist_dir)
        pub = run_publish(work_pkg, repository="pypi", dist_dir=dist_dir, dry_run=True)
        assert pub.get("mode") == "dry-run" and pub.get("state") in ("planned", "verified")
        summary["package"] = {
            "package": "nox-atlas",
            "wheel": wres.wheel_path.name,
            "sdist": sres.name,
            "publish_dry_run": pub.get("state", "verified"),
        }

        for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", py315t, "0")):
            vdir = tmp / f"venv-{label}"
            subprocess.run([uv, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
            vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            subprocess.run([uv, "pip", "install", "--python", str(vpy), str(wres.wheel_path)], check=True, capture_output=True)
            env = os.environ.copy()
            env["PATH"] = ""
            res = subprocess.run([str(vpy), "-c", VERIFY_PY, expect_gil], env=env, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"nox-atlas verification failed on {label}:\n{res.stdout}\n{res.stderr}")
            summary["runtime"][label] = json.loads(res.stdout)

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
