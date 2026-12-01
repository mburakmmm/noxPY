#!/usr/bin/env python3
"""End-to-end experiment: build, install, and run ALL 10 nox-packages frameworks in Python 3.15 & 3.15t via NoxPy."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOX_PACKAGES = ROOT.parent
sys.path.insert(0, str(ROOT / "python"))

from noxpy.build import build_project_wheel  # noqa: E402
from noxpy.pkg_bridge import generate_package_wrapper, inspect_nox_package  # noqa: E402

FRAMEWORKS: list[dict] = [
    {
        "name": "atlas",
        "modules": ["values"],
        "select": ["checked_add_int64", "checked_mul_int64", "parse_datetime_ms", "is_nan", "is_inf"],
        "include_classes": False,
    },
    {
        "name": "chronos",
        "modules": ["cron", "policy", "job_codec"],
        "select": ["CronField", "OverlapPolicy", "forbid_overlap", "queue_one_overlap", "encode_cron_utc"],
        "include_classes": True,
    },
    {
        "name": "cipher",
        "modules": ["encoding"],
        "select": ["encode_base64url", "decode_base64url", "bytes_to_hex", "hex_to_bytes", "is_valid_hex"],
        "include_classes": False,
    },
    {
        "name": "ember",
        "modules": ["ember.codec.json_codec"],
        "select": ["canonical_json", "payload_hash"],
        "include_classes": False,
    },
    {
        "name": "feather",
        "modules": ["types", "errors", "query"],
        "select": ["JoinClause", "is_valid_uuid", "sanitize_error_message", "is_retryable_message", "count_all", "sum_col"],
        "include_classes": True,
    },
    {
        "name": "nova",
        "modules": ["httpdate", "codec"],
        "select": ["parse_http_date", "days_from_civil", "normalize_encoding"],
        "include_classes": False,
    },
    {
        "name": "noxen",
        "modules": ["validators", "errors"],
        "select": ["is_valid_email", "is_valid_uuid", "is_valid_date", "is_valid_ipv4", "FieldError"],
        "include_classes": True,
    },
    {
        "name": "prism",
        "modules": ["core.color", "codecs.gif", "codecs.png"],
        "select": ["clamp_u8", "srgb_to_linear_channel", "linear_to_srgb_channel", "gif_lzw_compress", "gif_lzw_decompress", "paeth_predictor"],
        "include_classes": False,
    },
    {
        "name": "pulse",
        "modules": ["core.ids", "core.attributes", "core.clock"],
        "select": ["is_lower_hex", "generate_trace_id", "generate_span_id", "TraceId", "SpanId", "TestClock", "is_sensitive_key"],
        "include_classes": True,
    },
    {
        "name": "rune",
        "modules": ["core"],
        "select": ["color_rgb", "reset_code", "strip_ansi", "char_width", "clamp_byte"],
        "include_classes": False,
    },
]

PYTHON_VERIFY_SCRIPT = r"""
import concurrent.futures
import json
import math
import sys
import time

expect_gil = sys.argv[1] == "1"
gil_before = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_before is expect_gil, f"GIL mismatch before: {gil_before} != {expect_gil}"

import atlas_exp as atlas
import chronos_exp as chronos
import cipher_exp as cipher
import ember_exp as ember
import feather_exp as feather
import nova_exp as nova
import noxen_exp as noxen
import prism_exp as prism
import pulse_exp as pulse
import rune_exp as rune

results = {}

# 1. Atlas
assert atlas.checked_add_int64(20, 22, "ok") == 42
assert atlas.checked_mul_int64(6, 7, "ok") == 42
assert atlas.is_nan(float("nan")) is True
assert atlas.is_inf(float("inf")) is True
ts = atlas.parse_datetime_ms("2026-12-01T00:00:00Z")
assert ts > 0
results["atlas"] = {"add": 42, "parse_datetime_ms": ts}

# 2. Chronos
cf = chronos.CronField("minute", 0, 59, [True] * 60, [0, 15, 30, 45], False)
assert cf.contains(15) is True
assert cf.first() == 0
assert cf.next_at_or_after(16) == 30
ov = chronos.forbid_overlap()
assert ov is not None
cron_json = chronos.encode_cron_utc("*/15 * * * *")
assert "*/15 * * * *" in cron_json
results["chronos"] = {"next_at_or_after_16": 30, "encode_cron_utc": cron_json}

# 3. Cipher
b64 = cipher.encode_base64url("hello noxpy")
assert cipher.decode_base64url(b64) == "hello noxpy"
hx = cipher.bytes_to_hex("AB")
assert cipher.is_valid_hex(hx) is True
assert cipher.hex_to_bytes(hx) == "AB"
results["cipher"] = {"b64": b64, "hex": hx}

# 4. Ember
cj = ember.canonical_json('{"b": 2, "a": 1}')
ph = ember.payload_hash("send_email", 1, cj)
assert len(ph) > 0
results["ember"] = {"canonical_json": cj, "payload_hash_len": len(ph)}

# 5. Feather
jc = feather.JoinClause(0, "users", "id", "user_id")
assert jc is not None
assert feather.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
assert feather.sum_col("amount") == "SUM(amount)"
assert feather.count_all() == "COUNT(*)"
assert feather.is_retryable_message("deadlock detected") is True
results["feather"] = {"count_all": feather.count_all(), "sum_col": feather.sum_col("amount")}

# 6. Nova
assert nova.normalize_encoding("GZIP") == "gzip"
http_ts = nova.parse_http_date("Tue, 01 Dec 2026 12:00:00 GMT")
assert http_ts > 0
days = nova.days_from_civil(2026, 12, 1)
assert days > 20000
results["nova"] = {"days_from_civil": days, "http_ts": http_ts}

# 7. Noxen
assert noxen.is_valid_email("alice@example.org") is True
assert noxen.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
assert noxen.is_valid_date("2026-12-01") is True
assert noxen.is_valid_ipv4("192.168.1.1") is True
fe = noxen.FieldError("email", "bad", "invalid email", "email", "str")
assert '"code":"bad"' in fe.to_json()
results["noxen"] = {"field_error": fe.to_json()}

# 8. Prism
assert prism.clamp_u8(300) == 255
assert prism.clamp_u8(-5) == 0
lin = prism.srgb_to_linear_channel(128)
assert 0.20 < lin < 0.23
assert prism.linear_to_srgb_channel(lin) in (127, 128, 129)
comp = prism.gif_lzw_compress([0, 1, 2, 0, 1, 2], 2)
decomp = prism.gif_lzw_decompress(comp, 2, 6)
assert decomp == [0, 1, 2, 0, 1, 2]
assert prism.paeth_predictor(10, 20, 15) == 15
results["prism"] = {"clamp_300": 255, "lzw_roundtrip": decomp}

# 9. Pulse
tid = pulse.generate_trace_id()
sid = pulse.generate_span_id()
assert tid is not None and sid is not None
assert pulse.is_lower_hex("0123456789abcdef", 8) is True
assert pulse.is_sensitive_key("authorization") is True
clk = pulse.TestClock(1000, 2000)
clk.advance(500, 500)
assert clk.wall_time_ns() == 1500
assert clk.monotonic_time_ns() == 2500
results["pulse"] = {"clock_wall": clk.wall_time_ns(), "is_sensitive_auth": True}

# 10. Rune
colored = "\x1b[" + rune.color_rgb(255, 128, 0) + "mnoxpy" + rune.reset_code()
assert rune.strip_ansi(colored) == "noxpy"
assert rune.char_width("A") == 1
assert rune.clamp_byte(300) == 255
results["rune"] = {"stripped": rune.strip_ansi(colored), "clamp_300": rune.clamp_byte(300)}

# 8-thread 10-way concurrent stress test
def _worker(tid: int) -> int:
    ok = 0
    for i in range(100):
        assert atlas.checked_add_int64(i, tid, "mt") == i + tid
        assert chronos.forbid_overlap() is not None
        assert cipher.decode_base64url(cipher.encode_base64url("mt")) == "mt"
        assert ember.canonical_json('{"b": 2, "a": 1}') == cj
        assert feather.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
        assert nova.normalize_encoding("GZIP") == "gzip"
        assert noxen.is_valid_email("alice@example.org") is True
        assert prism.clamp_u8(200 + i) == (255 if 200 + i > 255 else 200 + i)
        assert pulse.is_lower_hex("0123456789abcdef", 8) is True
        assert rune.strip_ansi("\x1b[" + rune.color_rgb(10, 20, 30) + "mok" + rune.reset_code()) == "ok"
        ok += 1
    return ok

t0 = time.perf_counter_ns()
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    futs = [pool.submit(_worker, w) for w in range(8)]
    counts = [f.result() for f in futs]
stress_ms = round((time.perf_counter_ns() - t0) / 1e6, 3)
assert sum(counts) == 800

gil_after = getattr(sys, "_is_gil_enabled", lambda: True)()
assert gil_after is expect_gil, f"GIL mismatch after: {gil_after} != {expect_gil}"

print(json.dumps({
    "python_version": sys.version.split()[0],
    "gil_before": gil_before,
    "gil_after": gil_after,
    "frameworks_verified": len(results),
    "stress_8t_800x10_ms": stress_ms,
    "samples": results,
}, indent=2))
"""


def _audit_package(pkg_dir: Path, name: str) -> dict:
    has_git = (pkg_dir / ".git").exists()
    modules_override = None
    note = None
    if name == "chronos":
        # chronos/integrations/* imports external packages (aether/nyx) not declared in chronos/nox.json
        modules_override = [
            "clock", "cron", "errors", "events", "executor",
            "handler_registry", "job", "job_codec", "local_cron",
            "persistent_scheduler", "policy",
        ]
        note = "core modules scanned (integrations/* skipped due to undeclared external aliases aether/nyx)"
    elif not has_git:
        note = "no .git directory (temp git snapshot); ember/ember/* nested layout collides with alias='ember' on cross-module imports"

    rep = inspect_nox_package(pkg_dir, modules=modules_override)
    reasons = Counter(u.get("reason_code", "UNKNOWN") for u in rep.get("unsupported", []))
    return {
        "package": rep.get("package"),
        "version": rep.get("version"),
        "has_git": has_git,
        "modules_scanned": len(rep.get("modules_scanned", [])),
        "subinterpreter_safe": rep.get("subinterpreter_safe"),
        "summary": rep.get("summary", {}),
        "top_skip_reasons": reasons.most_common(4),
        "note": note,
    }


def main() -> int:
    noxc = shutil.which("noxc") or str(Path.home() / ".nox-lang" / "bin" / "noxc")
    uv = shutil.which("uv")
    py315t = os.environ.get("NOXPY_PYTHON_315T") or shutil.which("python3.15t") or str(Path.home() / ".local" / "bin" / "python3.15t")
    if not Path(noxc).is_file() or not uv or not Path(py315t).is_file():
        raise RuntimeError("Requires noxc, uv, and python3.15t")

    noxc_ver = subprocess.check_output([noxc, "--version"], text=True).strip()
    cpu_brand = platform.processor()
    try:
        cpu_brand = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    except Exception:
        pass

    audits = []
    for fw in FRAMEWORKS:
        audits.append(_audit_package(NOX_PACKAGES / fw["name"], fw["name"]))

    builds = []
    built_wheels: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="noxpy-eco10-") as td:
        tmp = Path(td)
        dist_dir = tmp / "dist"
        dist_dir.mkdir()

        # Prepare read-only temp git snapshot for ember (no .git in source dir)
        ember_copy = tmp / "ember_src"
        shutil.copytree(NOX_PACKAGES / "ember", ember_copy)
        subprocess.run(["git", "init", "-q"], cwd=ember_copy, check=True)
        subprocess.run(["git", "config", "user.email", "exp@noxpy.local"], cwd=ember_copy, check=True)
        subprocess.run(["git", "config", "user.name", "NoxPy Experiment"], cwd=ember_copy, check=True)
        subprocess.run(["git", "add", "-A"], cwd=ember_copy, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "temp snapshot"], cwd=ember_copy, check=True)

        for fw in FRAMEWORKS:
            name = fw["name"]
            src_dir = ember_copy if name == "ember" else (NOX_PACKAGES / name)
            wrap_dir = tmp / f"wrap_{name}"
            t0 = time.perf_counter_ns()
            try:
                gen = generate_package_wrapper(
                    src_dir,
                    wrap_dir,
                    module_name=f"{name}_exp",
                    modules=fw["modules"],
                    select=fw["select"],
                    include_classes=fw["include_classes"],
                    fetch=True,
                )
                wres = build_project_wheel(wrap_dir, dist_dir, release=True, use_cache=False)
                dt_s = round((time.perf_counter_ns() - t0) / 1e9, 2)
                wbytes = wres.wheel_path.read_bytes()
                with zipfile.ZipFile(wres.wheel_path) as zf:
                    names = zf.namelist()
                    has_pyi = any(n.endswith(".pyi") for n in names)
                    has_so = any(n.endswith(".so") or n.endswith(".pyd") for n in names)
                built_wheels.append(wres.wheel_path)
                builds.append({
                    "name": name,
                    "status": "PASS",
                    "build_sec": dt_s,
                    "wheel": wres.wheel_path.name,
                    "wheel_bytes": len(wbytes),
                    "wheel_sha256": hashlib.sha256(wbytes).hexdigest()[:16],
                    "has_pyi": has_pyi,
                    "has_native_ext": has_so,
                    "exported_symbols": len(fw["select"]),
                })
            except Exception as exc:
                dt_s = round((time.perf_counter_ns() - t0) / 1e9, 2)
                builds.append({
                    "name": name,
                    "status": "FAIL",
                    "build_sec": dt_s,
                    "error": f"{type(exc).__name__}: {exc}",
                })

        runtime_results = {}
        if len(built_wheels) == len(FRAMEWORKS):
            for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", py315t, "0")):
                vdir = tmp / f"venv-{label}"
                subprocess.run([uv, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
                vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
                pip_res = subprocess.run(
                    [uv, "pip", "install", "--python", str(vpy), *[str(w) for w in built_wheels]],
                    capture_output=True,
                    text=True,
                )
                if pip_res.returncode != 0:
                    runtime_results[label] = {
                        "status": "FAIL",
                        "stdout": pip_res.stdout,
                        "stderr": pip_res.stderr,
                    }
                    continue
                env = os.environ.copy()
                env["PATH"] = ""
                run = subprocess.run(
                    [str(vpy), "-c", PYTHON_VERIFY_SCRIPT, expect_gil],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                if run.returncode != 0:
                    runtime_results[label] = {
                        "status": "FAIL",
                        "stdout": run.stdout,
                        "stderr": run.stderr,
                    }
                else:
                    runtime_results[label] = {
                        "status": "PASS",
                        **json.loads(run.stdout),
                    }

    print(json.dumps({
        "environment": {
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "cpu": cpu_brand,
            "noxc_version": noxc_ver,
        },
        "audits": audits,
        "builds": builds,
        "runtime": runtime_results,
    }, indent=2))
    return 0 if all(b["status"] == "PASS" for b in builds) and all(r.get("status") == "PASS" for r in runtime_results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
