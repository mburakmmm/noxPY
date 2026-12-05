#!/usr/bin/env python3
"""End-to-end local verification for all 3 Wave 2 packages in `ecosystem/nox-packages-py`."""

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

WAVE2 = [
    ("nox-prism", "prism"),
    ("nox-feather", "feather"),
    ("nox-chronos", "chronos"),
]

VERIFY_PY = r"""
import concurrent.futures
import json
import sys

expect_gil = sys.argv[1] == "1"
gil_before = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_before is expect_gil, f"GIL mismatch before: {gil_before} != {expect_gil}"

import nox_prism
import nox_feather
import nox_chronos

# 1. nox-prism
assert nox_prism.clamp_u8(300) == 255
assert nox_prism.clamp_u8(-5) == 0
lin = nox_prism.srgb_to_linear_channel(128)
assert 0.20 < lin < 0.23
assert nox_prism.linear_to_srgb_channel(lin) in (127, 128, 129)
comp = nox_prism.gif_lzw_compress([0, 1, 2, 0, 1, 2], 2)
assert nox_prism.gif_lzw_decompress(comp, 2, 6) == [0, 1, 2, 0, 1, 2]
assert nox_prism.paeth_predictor(10, 20, 15) == 15

# 2. nox-feather
jc = nox_feather.JoinClause(0, "users", "id", "user_id")
assert jc is not None
assert nox_feather.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
assert nox_feather.sum_col("amount") == "SUM(amount)"
assert nox_feather.count_all() == "COUNT(*)"
assert nox_feather.is_retryable_message("deadlock detected") is True
assert "ok" in nox_feather.sanitize_error_message("ok")

# 3. nox-chronos
cf = nox_chronos.CronField("minute", 0, 59, [True] * 60, [0, 15, 30, 45], False)
assert cf.contains(15) is True
assert cf.first() == 0
assert cf.next_at_or_after(16) == 30
assert nox_chronos.forbid_overlap() is not None
assert nox_chronos.queue_one_overlap() is not None
assert "*/15 * * * *" in nox_chronos.encode_cron_utc("*/15 * * * *")

# 8-thread concurrent co-residency check
def _worker(tid: int) -> int:
    for i in range(100):
        assert nox_prism.clamp_u8(200 + i) == (255 if 200 + i > 255 else 200 + i)
        assert nox_feather.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
        assert nox_chronos.forbid_overlap() is not None
        assert nox_chronos.queue_one_overlap() is not None
    return 100

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    total = sum(f.result() for f in [pool.submit(_worker, i) for i in range(8)])
assert total == 800

gil_after = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_after is expect_gil, f"GIL mismatch after: {gil_after} != {expect_gil}"
print(json.dumps({"status": "PASS", "python": sys.version.split()[0], "gil_before": gil_before, "gil_after": gil_after}))
"""


def main() -> int:
    noxc = shutil.which("noxc") or str(Path.home() / ".nox-lang" / "bin" / "noxc")
    uv = shutil.which("uv")
    py315t = os.environ.get("NOXPY_PYTHON_315T") or shutil.which("python3.15t") or str(Path.home() / ".local" / "bin" / "python3.15t")
    if not Path(noxc).is_file() or not uv or not Path(py315t).is_file():
        raise RuntimeError("Requires noxc, uv, and python3.15t")

    summary: dict = {"packages": [], "runtime": {}}
    with tempfile.TemporaryDirectory(prefix="noxpy-wave2-") as td:
        tmp = Path(td)
        dist_dir = tmp / "dist"
        dist_dir.mkdir()
        wheels: list[Path] = []

        for pkg_dir_name, local_repo_name in WAVE2:
            src_pkg = MONOREPO / "packages" / pkg_dir_name
            work_pkg = tmp / pkg_dir_name
            shutil.copytree(src_pkg, work_pkg)

            # Swap GitHub URL to local sibling git repo for offline/local verification
            nj_path = work_pkg / "nox.json"
            nj = json.loads(nj_path.read_text(encoding="utf-8"))
            nj["requires"][0]["repo"] = str(NOX_PACKAGES / local_repo_name)
            nj_path.write_text(json.dumps(nj, indent=2) + "\n", encoding="utf-8")

            subprocess.run([noxc, "fetch"], cwd=work_pkg, check=True, capture_output=True)
            pkg_dist = dist_dir / pkg_dir_name
            pkg_dist.mkdir()
            wres = build_project_wheel(work_pkg, pkg_dist, release=True, use_cache=False)
            sres = build_project_sdist(work_pkg, pkg_dist)
            pub = run_publish(work_pkg, repository="pypi", dist_dir=pkg_dist, dry_run=True)
            assert pub.get("mode") == "dry-run" and pub.get("state") in ("planned", "verified")
            wheels.append(wres.wheel_path)
            summary["packages"].append({
                "package": pkg_dir_name,
                "wheel": wres.wheel_path.name,
                "sdist": sres.name,
                "publish_dry_run": pub.get("state", "verified"),
            })

        for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", py315t, "0")):
            vdir = tmp / f"venv-{label}"
            subprocess.run([uv, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
            vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            subprocess.run([uv, "pip", "install", "--python", str(vpy), *[str(w) for w in wheels]], check=True, capture_output=True)
            env = os.environ.copy()
            env["PATH"] = ""
            res = subprocess.run([str(vpy), "-c", VERIFY_PY, expect_gil], env=env, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"Wave 2 verification failed on {label}:\n{res.stdout}\n{res.stderr}")
            summary["runtime"][label] = json.loads(res.stdout)

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
