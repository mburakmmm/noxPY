#!/usr/bin/env python3
"""End-to-end local verification for all 5 Wave 1 packages in `ecosystem/nox-packages-py`."""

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

WAVE1 = [
    ("nox-noxen", "noxen"),
    ("nox-cipher", "cipher"),
    ("nox-nova", "nova"),
    ("nox-pulse", "pulse"),
    ("nox-rune", "rune"),
]

VERIFY_PY = r"""
import concurrent.futures
import json
import sys

expect_gil = sys.argv[1] == "1"
gil_before = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_before is expect_gil, f"GIL mismatch before: {gil_before} != {expect_gil}"

import nox_noxen
import nox_cipher
import nox_nova
import nox_pulse
import nox_rune

# 1. nox-noxen
assert nox_noxen.is_valid_email("alice@example.org") is True
assert nox_noxen.validate_emails_packed("a@b.co\nc@d.org\nbad") == 2
fe = nox_noxen.FieldError("email", "bad", "invalid email", "email", "str")
assert '"code":"bad"' in fe.to_json()

# 2. nox-cipher
b64 = nox_cipher.encode_base64url("noxpy wave1")
assert nox_cipher.decode_base64url(b64) == "noxpy wave1"
assert nox_cipher.hex_to_bytes(nox_cipher.bytes_to_hex("AB")) == "AB"

# 3. nox-nova (including `default` C-keyword param on Headers.get!)
h = nox_nova.Headers()
h.set("Content-Type", "application/json")
assert h.get("content-type") == "application/json"
assert h.get("x-missing", default="fallback") == "fallback"
assert h.get_opt("x-missing") is None
assert nox_nova.normalize_encoding("GZIP") == "gzip"
assert nox_nova.parse_http_date("Tue, 01 Dec 2026 12:00:00 GMT") > 0

# 4. nox-pulse
assert nox_pulse.generate_trace_id() is not None
assert nox_pulse.generate_span_id() is not None
clk = nox_pulse.TestClock(1000, 2000)
clk.advance(500, 500)
assert clk.wall_time_ns() == 1500
assert nox_pulse.default_attribute_limits() is not None

# 5. nox-rune
st = nox_rune.Style(fg="red", bold=True)
assert st.is_plain() is False
styled = st.apply("hello")
assert nox_rune.strip_ansi(styled) == "hello"
assert nox_rune.char_width("A") == 1

# 8-thread concurrent co-residency check
def _worker(tid: int) -> int:
    for _ in range(100):
        assert nox_noxen.is_valid_email("alice@example.org") is True
        assert nox_cipher.decode_base64url(nox_cipher.encode_base64url("mt")) == "mt"
        lh = nox_nova.Headers()
        assert lh.get("x-missing", default="ok") == "ok"
        assert nox_pulse.is_lower_hex("0123456789abcdef", 8) is True
        assert nox_rune.strip_ansi(st.apply("x")) == "x"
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
    with tempfile.TemporaryDirectory(prefix="noxpy-wave1-") as td:
        tmp = Path(td)
        dist_dir = tmp / "dist"
        dist_dir.mkdir()
        wheels: list[Path] = []

        for pkg_dir_name, local_repo_name in WAVE1:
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
                raise RuntimeError(f"Wave 1 verification failed on {label}:\n{res.stdout}\n{res.stderr}")
            summary["runtime"][label] = json.loads(res.stdout)

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
