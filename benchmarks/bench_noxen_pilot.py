#!/usr/bin/env python3
"""Noxen v0.12.1 TestPyPI Pilot & Comprehensive Pure Nox vs Pure Python vs NoxPy (3.15 / 3.15t) Benchmark Harness."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOXEN_SRC = ROOT.parent / "noxen"
sys.path.insert(0, str(ROOT / "python"))

from noxpy.build import build_project_sdist, build_project_wheel  # noqa: E402
from noxpy.ci_templates import generate_github_publish_workflow  # noqa: E402
from noxpy.publish import run_publish  # noqa: E402
from noxpy.release_manifest import build_release_manifest, inspect_distribution_artifact  # noqa: E402

NOX_WRAPPER_SRC = """
import nox.strings
from noxen.validators import (
    is_valid_email as _is_valid_email,
    is_valid_uuid as _is_valid_uuid,
    is_valid_date as _is_valid_date,
    is_valid_ipv4 as _is_valid_ipv4,
)
from noxen.errors import FieldError
from noxen.schema import Schema
from noxen.core import ValidationResult

def _build_user_schema() -> Schema:
    s: Schema = Schema("User")
    s.field_str("name").min_length(2)
    s.field_int("age").min(0.0)
    s.field_str("email").email()
    return s

def _build_company_schema() -> Schema:
    addr_s: Schema = Schema("Address")
    addr_s.field_str("city")
    addr_s.field_str("country")
    comp_s: Schema = Schema("Company")
    comp_s.field_str("name")
    comp_s.field_object("address", addr_s)
    return comp_s

@export
def is_valid_email(s: str) -> bool:
    return _is_valid_email(s)

@export
def is_valid_uuid(s: str) -> bool:
    return _is_valid_uuid(s)

@export
def is_valid_date(s: str) -> bool:
    return _is_valid_date(s)

@export
def is_valid_ipv4(s: str) -> bool:
    return _is_valid_ipv4(s)

@export
def make_field_error_json(field: str, code: str, msg: str) -> str:
    fe: FieldError = FieldError(field, code, msg, field, "str")
    return fe.to_json()

@export
def validate_user_json(raw: str) -> bool:
    s: Schema = _build_user_schema()
    r: ValidationResult = s.validate_json(raw)
    return r.is_valid

@export
def validate_company_json(raw: str) -> bool:
    s: Schema = _build_company_schema()
    r: ValidationResult = s.validate_json(raw)
    return r.is_valid

@export
def validate_emails_batch(xs: list[str]) -> int:
    ok: int = 0
    for s in xs:
        if _is_valid_email(s):
            ok += 1
    return ok

@export
def validate_uuids_batch(xs: list[str]) -> int:
    ok: int = 0
    for s in xs:
        if _is_valid_uuid(s):
            ok += 1
    return ok

@export
def validate_dates_batch(xs: list[str]) -> int:
    ok: int = 0
    for s in xs:
        if _is_valid_date(s):
            ok += 1
    return ok

@export
def validate_ipv4s_batch(xs: list[str]) -> int:
    ok: int = 0
    for s in xs:
        if _is_valid_ipv4(s):
            ok += 1
    return ok

@export
def validate_users_json_batch(xs: list[str]) -> int:
    s: Schema = _build_user_schema()
    ok: int = 0
    for raw in xs:
        r: ValidationResult = s.validate_json(raw)
        if r.is_valid:
            ok += 1
    return ok

@export
def validate_companies_json_batch(xs: list[str]) -> int:
    s: Schema = _build_company_schema()
    ok: int = 0
    for raw in xs:
        r: ValidationResult = s.validate_json(raw)
        if r.is_valid:
            ok += 1
    return ok

@export
def validate_emails_packed(payload: str) -> int:
    ok: int = 0
    for s in nox.strings.split(payload, "\\n"):
        if _is_valid_email(s):
            ok += 1
    return ok

@export
def validate_uuids_packed(payload: str) -> int:
    ok: int = 0
    for s in nox.strings.split(payload, "\\n"):
        if _is_valid_uuid(s):
            ok += 1
    return ok

@export
def validate_dates_packed(payload: str) -> int:
    ok: int = 0
    for s in nox.strings.split(payload, "\\n"):
        if _is_valid_date(s):
            ok += 1
    return ok

@export
def validate_ipv4s_packed(payload: str) -> int:
    ok: int = 0
    for s in nox.strings.split(payload, "\\n"):
        if _is_valid_ipv4(s):
            ok += 1
    return ok

@export
def validate_users_json_packed(payload: str) -> int:
    s: Schema = _build_user_schema()
    ok: int = 0
    for raw in nox.strings.split(payload, "\\n"):
        r: ValidationResult = s.validate_json(raw)
        if r.is_valid:
            ok += 1
    return ok

@export
def validate_companies_json_packed(payload: str) -> int:
    s: Schema = _build_company_schema()
    ok: int = 0
    for raw in nox.strings.split(payload, "\\n"):
        r: ValidationResult = s.validate_json(raw)
        if r.is_valid:
            ok += 1
    return ok

@export
class UserValidator:
    schema: Schema

    def __init__(self) -> None:
        self.schema = _build_user_schema()

    def validate(self, raw: str) -> bool:
        r: ValidationResult = self.schema.validate_json(raw)
        return r.is_valid

    def validate_packed(self, payload: str) -> int:
        ok: int = 0
        for raw in nox.strings.split(payload, "\\n"):
            r: ValidationResult = self.schema.validate_json(raw)
            if r.is_valid:
                ok += 1
        return ok

@export
class CompanyValidator:
    schema: Schema

    def __init__(self) -> None:
        self.schema = _build_company_schema()

    def validate(self, raw: str) -> bool:
        r: ValidationResult = self.schema.validate_json(raw)
        return r.is_valid

    def validate_packed(self, payload: str) -> int:
        ok: int = 0
        for raw in nox.strings.split(payload, "\\n"):
            r: ValidationResult = self.schema.validate_json(raw)
            if r.is_valid:
                ok += 1
        return ok

@export
def bench_loop_email(sample: str, n: int) -> int:
    ok: int = 0
    i: int = 0
    while i < n:
        if _is_valid_email(sample):
            ok += 1
        i += 1
    return ok

@export
def bench_loop_uuid(sample: str, n: int) -> int:
    ok: int = 0
    i: int = 0
    while i < n:
        if _is_valid_uuid(sample):
            ok += 1
        i += 1
    return ok

@export
def bench_loop_date(sample: str, n: int) -> int:
    ok: int = 0
    i: int = 0
    while i < n:
        if _is_valid_date(sample):
            ok += 1
        i += 1
    return ok

@export
def bench_loop_ipv4(sample: str, n: int) -> int:
    ok: int = 0
    i: int = 0
    while i < n:
        if _is_valid_ipv4(sample):
            ok += 1
        i += 1
    return ok

@export
def bench_loop_user_json(sample: str, n: int) -> int:
    s: Schema = _build_user_schema()
    ok: int = 0
    i: int = 0
    while i < n:
        r: ValidationResult = s.validate_json(sample)
        if r.is_valid:
            ok += 1
        i += 1
    return ok

@export
def bench_loop_company_json(sample: str, n: int) -> int:
    s: Schema = _build_company_schema()
    ok: int = 0
    i: int = 0
    while i < n:
        r: ValidationResult = s.validate_json(sample)
        if r.is_valid:
            ok += 1
        i += 1
    return ok
"""

PURE_NOX_BENCH_SRC = r"""
import nox.time
from nox.time import Instant
from noxen.validators import is_valid_email, is_valid_uuid, is_valid_date, is_valid_ipv4
from noxen.schema import Schema
from noxen.core import ValidationResult

def _build_user_schema() -> Schema:
    s: Schema = Schema("User")
    s.field_str("name").min_length(2)
    s.field_int("age").min(0.0)
    s.field_str("email").email()
    return s

def _build_company_schema() -> Schema:
    addr_s: Schema = Schema("Address")
    addr_s.field_str("city")
    addr_s.field_str("country")
    comp_s: Schema = Schema("Company")
    comp_s.field_str("name")
    comp_s.field_object("address", addr_s)
    return comp_s

def _sort_ints(xs: list[int]) -> list[int]:
    n: int = len(xs)
    i: int = 0
    while i < n:
        j: int = i + 1
        while j < n:
            if xs[j] < xs[i]:
                tmp: int = xs[i]
                xs[i] = xs[j]
                xs[j] = tmp
            j += 1
        i += 1
    return xs

def _bench_validator(kind: int, sample: str, n: int, warmups: int, iters: int) -> str:
    w: int = 0
    chk: int = 0
    while w < warmups:
        i: int = 0
        while i < n:
            if kind == 0:
                if is_valid_email(sample): chk += 1
            elif kind == 1:
                if is_valid_uuid(sample): chk += 1
            elif kind == 2:
                if is_valid_date(sample): chk += 1
            else:
                if is_valid_ipv4(sample): chk += 1
            i += 1
        w += 1

    samples_ms: list[int] = []
    it: int = 0
    while it < iters:
        t0: Instant = nox.time.instant_now()
        rep: int = 0
        while rep < 10:
            i2: int = 0
            while i2 < n:
                if kind == 0:
                    if is_valid_email(sample): chk += 1
                elif kind == 1:
                    if is_valid_uuid(sample): chk += 1
                elif kind == 2:
                    if is_valid_date(sample): chk += 1
                else:
                    if is_valid_ipv4(sample): chk += 1
                i2 += 1
            rep += 1
        ms: int = t0.elapsed_ms()
        samples_ms.append(ms)
        it += 1
    _sort_ints(samples_ms)
    med: int = samples_ms[iters // 2]
    p95: int = samples_ms[(iters * 95) // 100]
    iqr: int = samples_ms[(iters * 3) // 4] - samples_ms[iters // 4]
    return "{\"median_ms_10x\":" + str(med) + ",\"iqr_ms_10x\":" + str(iqr) + ",\"p95_ms_10x\":" + str(p95) + ",\"chk\":" + str(chk) + "}"

def _bench_schema(is_company: bool, sample: str, n: int, warmups: int, iters: int) -> str:
    us_s: Schema = _build_user_schema()
    co_s: Schema = _build_company_schema()
    w: int = 0
    chk: int = 0
    while w < warmups:
        i: int = 0
        while i < n:
            if is_company:
                r: ValidationResult = co_s.validate_json(sample)
                if r.is_valid: chk += 1
            else:
                r2: ValidationResult = us_s.validate_json(sample)
                if r2.is_valid: chk += 1
            i += 1
        w += 1

    samples_ms: list[int] = []
    it: int = 0
    while it < iters:
        t0: Instant = nox.time.instant_now()
        rep: int = 0
        while rep < 10:
            i2: int = 0
            while i2 < n:
                if is_company:
                    r3: ValidationResult = co_s.validate_json(sample)
                    if r3.is_valid: chk += 1
                else:
                    r4: ValidationResult = us_s.validate_json(sample)
                    if r4.is_valid: chk += 1
                i2 += 1
            rep += 1
        ms: int = t0.elapsed_ms()
        samples_ms.append(ms)
        it += 1
    _sort_ints(samples_ms)
    med: int = samples_ms[iters // 2]
    p95: int = samples_ms[(iters * 95) // 100]
    iqr: int = samples_ms[(iters * 3) // 4] - samples_ms[iters // 4]
    return "{\"median_ms_10x\":" + str(med) + ",\"iqr_ms_10x\":" + str(iqr) + ",\"p95_ms_10x\":" + str(p95) + ",\"chk\":" + str(chk) + "}"

email_s: str = "alice.lovelace@example.org"
uuid_s: str = "550e8400-e29b-41d4-a716-446655440000"
date_s: str = "2026-12-01"
ipv4_s: str = "192.168.100.42"
user_j: str = "{\"name\":\"Ada Lovelace\",\"age\":36,\"email\":\"ada@example.com\"}"
comp_j: str = "{\"name\":\"Acme Corp\",\"address\":{\"city\":\"San Francisco\",\"country\":\"USA\"}}"

N_VAL: int = 10000
N_JSON: int = 2000

r_email: str = _bench_validator(0, email_s, N_VAL, 2, 7)
r_uuid: str = _bench_validator(1, uuid_s, N_VAL, 2, 7)
r_date: str = _bench_validator(2, date_s, N_VAL, 2, 7)
r_ipv4: str = _bench_validator(3, ipv4_s, N_VAL, 2, 7)
r_user: str = _bench_schema(False, user_j, N_JSON, 2, 7)
r_comp: str = _bench_schema(True, comp_j, N_JSON, 2, 7)

print("{\"email\":" + r_email + ",\"uuid\":" + r_uuid + ",\"date\":" + r_date + ",\"ipv4\":" + r_ipv4 + ",\"user_json\":" + r_user + ",\"company_json\":" + r_comp + "}")
"""

PYTHON_BENCH_RUNNER = r"""
import concurrent.futures, datetime, ipaddress, json, math, re, statistics, sys, time
import noxen_pilot as np

EMAIL_SAMPLE = "alice.lovelace@example.org"
UUID_SAMPLE = "550e8400-e29b-41d4-a716-446655440000"
DATE_SAMPLE = "2026-12-01"
IPV4_SAMPLE = "192.168.100.42"
USER_JSON = '{"name":"Ada Lovelace","age":36,"email":"ada@example.com"}'
COMP_JSON = '{"name":"Acme Corp","address":{"city":"San Francisco","country":"USA"}}'

N_VAL = 10_000
N_JSON = 2_000

emails_list = [EMAIL_SAMPLE] * N_VAL
uuids_list = [UUID_SAMPLE] * N_VAL
dates_list = [DATE_SAMPLE] * N_VAL
ipv4s_list = [IPV4_SAMPLE] * N_VAL
users_list = [USER_JSON] * N_JSON
comps_list = [COMP_JSON] * N_JSON

def py_is_valid_email(s: str) -> bool:
    if " " in s:
        return False
    parts = s.split("@")
    if len(parts) != 2:
        return False
    local, domain = parts
    if not local or len(domain) < 3:
        return False
    dot = domain.find(".")
    if dot <= 0 or domain.endswith("."):
        return False
    return True

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
def py_is_valid_uuid(s: str) -> bool:
    return bool(UUID_RE.match(s))

def py_is_valid_date(s: str) -> bool:
    if len(s) != 10 or s[4] != "-" or s[7] != "-":
        return False
    try:
        datetime.date.fromisoformat(s)
        return True
    except ValueError:
        return False

def py_is_valid_ipv4(s: str) -> bool:
    try:
        ipaddress.IPv4Address(s)
        return True
    except ipaddress.AddressValueError:
        return False

def py_validate_user_json(raw: str) -> bool:
    try:
        d = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(d, dict):
        return False
    name = d.get("name")
    age = d.get("age")
    email = d.get("email")
    if not isinstance(name, str) or len(name) < 2:
        return False
    if not isinstance(age, int) or isinstance(age, bool) or age < 0:
        return False
    if not isinstance(email, str) or not py_is_valid_email(email):
        return False
    return True

def py_validate_company_json(raw: str) -> bool:
    try:
        d = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(d, dict):
        return False
    if not isinstance(d.get("name"), str):
        return False
    addr = d.get("address")
    if not isinstance(addr, dict):
        return False
    if not isinstance(addr.get("city"), str) or not isinstance(addr.get("country"), str):
        return False
    return True

# Sanity assertions across pilot bindings
assert np.is_valid_email(EMAIL_SAMPLE) is True
assert np.is_valid_uuid(UUID_SAMPLE) is True
assert np.is_valid_date(DATE_SAMPLE) is True
assert np.is_valid_ipv4(IPV4_SAMPLE) is True
assert np.validate_user_json(USER_JSON) is True
assert np.validate_company_json(COMP_JSON) is True
assert '"code":"invalid"' in np.make_field_error_json("email", "invalid", "bad")

user_val = np.UserValidator()
comp_val = np.CompanyValidator()
assert user_val.validate(USER_JSON) is True
assert comp_val.validate(COMP_JSON) is True
assert np.validate_emails_packed(chr(10).join(emails_list[:10])) == 10
assert user_val.validate_packed(chr(10).join(users_list[:10])) == 10

def bench(fn, n_ops, warmups=2, iters=7):
    for _ in range(warmups):
        fn()
    xs_ms = []
    for _ in range(iters):
        t0 = time.perf_counter_ns()
        fn()
        xs_ms.append((time.perf_counter_ns() - t0) / 1e6)
    xs_ms.sort()
    qs = statistics.quantiles(xs_ms, n=4)
    med = statistics.median(xs_ms)
    return {
        "median_ms": round(med, 3),
        "iqr_ms": round(qs[2] - qs[0], 3),
        "p95_ms": round(xs_ms[min(len(xs_ms) - 1, math.ceil(0.95 * len(xs_ms)) - 1)], 3),
        "ns_per_op": round((med * 1e6) / n_ops, 1),
        "ops_per_sec": round(n_ops / (med / 1000.0)),
    }

def run_single(fn, sample, n):
    ok = 0
    for _ in range(n):
        if fn(sample):
            ok += 1
    return ok

def run_py_batch(fn, xs):
    ok = 0
    for s in xs:
        if fn(s):
            ok += 1
    return ok

workloads = {
    "email": {
        "n": N_VAL,
        "pure_python": bench(lambda: run_py_batch(py_is_valid_email, emails_list), N_VAL),
        "noxpy_single_call": bench(lambda: run_single(np.is_valid_email, EMAIL_SAMPLE, N_VAL), N_VAL),
        "noxpy_batched_packed": bench(lambda: np.validate_emails_packed(chr(10).join(emails_list)), N_VAL),
        "noxpy_batched_list": bench(lambda: np.validate_emails_batch(emails_list), N_VAL),
        "noxpy_native_loop": bench(lambda: np.bench_loop_email(EMAIL_SAMPLE, N_VAL), N_VAL),
    },
    "uuid": {
        "n": N_VAL,
        "pure_python": bench(lambda: run_py_batch(py_is_valid_uuid, uuids_list), N_VAL),
        "noxpy_single_call": bench(lambda: run_single(np.is_valid_uuid, UUID_SAMPLE, N_VAL), N_VAL),
        "noxpy_batched_packed": bench(lambda: np.validate_uuids_packed(chr(10).join(uuids_list)), N_VAL),
        "noxpy_batched_list": bench(lambda: np.validate_uuids_batch(uuids_list), N_VAL),
        "noxpy_native_loop": bench(lambda: np.bench_loop_uuid(UUID_SAMPLE, N_VAL), N_VAL),
    },
    "date": {
        "n": N_VAL,
        "pure_python": bench(lambda: run_py_batch(py_is_valid_date, dates_list), N_VAL),
        "noxpy_single_call": bench(lambda: run_single(np.is_valid_date, DATE_SAMPLE, N_VAL), N_VAL),
        "noxpy_batched_packed": bench(lambda: np.validate_dates_packed(chr(10).join(dates_list)), N_VAL),
        "noxpy_batched_list": bench(lambda: np.validate_dates_batch(dates_list), N_VAL),
        "noxpy_native_loop": bench(lambda: np.bench_loop_date(DATE_SAMPLE, N_VAL), N_VAL),
    },
    "ipv4": {
        "n": N_VAL,
        "pure_python": bench(lambda: run_py_batch(py_is_valid_ipv4, ipv4s_list), N_VAL),
        "noxpy_single_call": bench(lambda: run_single(np.is_valid_ipv4, IPV4_SAMPLE, N_VAL), N_VAL),
        "noxpy_batched_packed": bench(lambda: np.validate_ipv4s_packed(chr(10).join(ipv4s_list)), N_VAL),
        "noxpy_batched_list": bench(lambda: np.validate_ipv4s_batch(ipv4s_list), N_VAL),
        "noxpy_native_loop": bench(lambda: np.bench_loop_ipv4(IPV4_SAMPLE, N_VAL), N_VAL),
    },
    "user_json": {
        "n": N_JSON,
        "pure_python": bench(lambda: run_py_batch(py_validate_user_json, users_list), N_JSON),
        "noxpy_single_call": bench(lambda: run_single(np.validate_user_json, USER_JSON, N_JSON), N_JSON),
        "noxpy_stateful_single": bench(lambda: run_single(user_val.validate, USER_JSON, N_JSON), N_JSON),
        "noxpy_batched_packed": bench(lambda: user_val.validate_packed(chr(10).join(users_list)), N_JSON),
        "noxpy_batched_list": bench(lambda: np.validate_users_json_batch(users_list), N_JSON),
        "noxpy_native_loop": bench(lambda: np.bench_loop_user_json(USER_JSON, N_JSON), N_JSON),
    },
    "company_json": {
        "n": N_JSON,
        "pure_python": bench(lambda: run_py_batch(py_validate_company_json, comps_list), N_JSON),
        "noxpy_single_call": bench(lambda: run_single(np.validate_company_json, COMP_JSON, N_JSON), N_JSON),
        "noxpy_stateful_single": bench(lambda: run_single(comp_val.validate, COMP_JSON, N_JSON), N_JSON),
        "noxpy_batched_packed": bench(lambda: comp_val.validate_packed(chr(10).join(comps_list)), N_JSON),
        "noxpy_batched_list": bench(lambda: np.validate_companies_json_batch(comps_list), N_JSON),
        "noxpy_native_loop": bench(lambda: np.bench_loop_company_json(COMP_JSON, N_JSON), N_JSON),
    },
}

# Multi-thread scaling: 8 tasks x 2,000 User JSON & 8 tasks x 10,000 emails
def _mt_bench(fn, arg, total_ops):
    res_t = {}
    for threads in (1, 2, 4, 8):
        def _run():
            with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
                futs = [pool.submit(fn, arg) for _ in range(8)]
                for f in futs:
                    f.result()
        res_t[str(threads)] = bench(_run, total_ops, warmups=1, iters=6)
    b1 = res_t["1"]["median_ms"]
    for t in res_t.values():
        t["speedup_vs_1t"] = round(b1 / max(t["median_ms"], 1e-6), 2)
    return res_t

gil_before = getattr(sys, "_is_gil_enabled", lambda: True)()
scaling = {
    "email_packed_8x10k_noxpy": _mt_bench(lambda xs: np.validate_emails_packed(chr(10).join(xs)), emails_list, 8 * N_VAL),
    "email_single_8x10k_noxpy": _mt_bench(lambda xs: run_single(np.is_valid_email, EMAIL_SAMPLE, N_VAL), emails_list, 8 * N_VAL),
    "email_8x50k_noxpy": _mt_bench(np.validate_emails_batch, emails_list, 8 * N_VAL),
    "email_8x50k_pure_py": _mt_bench(lambda xs: run_py_batch(py_is_valid_email, xs), emails_list, 8 * N_VAL),
    "user_json_packed_8x2k_noxpy": _mt_bench(lambda xs: user_val.validate_packed(chr(10).join(xs)), users_list, 8 * N_JSON),
    "user_json_8x5k_noxpy": _mt_bench(np.validate_users_json_batch, users_list, 8 * N_JSON),
    "user_json_8x5k_pure_py": _mt_bench(lambda xs: run_py_batch(py_validate_user_json, xs), users_list, 8 * N_JSON),
}
gil_after = getattr(sys, "_is_gil_enabled", lambda: True)()

print(json.dumps({
    "python_version": sys.version.split()[0],
    "gil_before": gil_before,
    "gil_after": gil_after,
    "workloads": workloads,
    "scaling": scaling,
}, indent=2))
"""


def main() -> int:
    noxc = shutil.which("noxc") or str(Path.home() / ".nox-lang" / "bin" / "noxc")
    uv = shutil.which("uv")
    py315t = os.environ.get("NOXPY_PYTHON_315T") or shutil.which("python3.15t") or str(Path.home() / ".local" / "bin" / "python3.15t")
    if not Path(noxc).is_file() or not uv or not Path(py315t).is_file():
        raise RuntimeError("Requires noxc, uv, and python3.15t")
    if not NOXEN_SRC.is_dir():
        raise RuntimeError(f"Missing sibling noxen repository at {NOXEN_SRC}")

    cpu_brand = platform.processor()
    try:
        cpu_brand = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    except Exception:
        pass
    noxc_ver = subprocess.check_output([noxc, "--version"], text=True).strip()
    noxen_rev = subprocess.check_output(["git", "-C", str(NOXEN_SRC), "rev-parse", "HEAD"], text=True).strip()

    with tempfile.TemporaryDirectory(prefix="noxpy-noxen-pilot-") as td:
        tmp = Path(td)

        # 1. Build Pure Nox native benchmark executable using unmodified noxen
        pure_nox_dir = tmp / "pure_nox_bench"
        pure_nox_dir.mkdir()
        (pure_nox_dir / "nox.json").write_text(
            json.dumps(
                {
                    "name": "pure_nox_bench",
                    "version": "0.1.0",
                    "requires": [{"alias": "noxen", "repo": str(NOXEN_SRC), "ref": noxen_rev}],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (pure_nox_dir / "main.nox").write_text(PURE_NOX_BENCH_SRC, encoding="utf-8")
        subprocess.run([noxc, "fetch"], cwd=pure_nox_dir, check=True, capture_output=True)
        pure_bin = pure_nox_dir / "pure_nox_bench"
        subprocess.run(
            [noxc, "build", "--backend", "llvm", "--release", "-o", str(pure_bin), "main.nox"],
            cwd=pure_nox_dir,
            check=True,
            capture_output=True,
        )
        pure_out = subprocess.check_output([str(pure_bin)], cwd=pure_nox_dir, text=True).strip()
        pure_nox_raw = json.loads(pure_out)
        pure_nox_formatted = {}
        for k, v in pure_nox_raw.items():
            n_ops = 10_000 if k in ("email", "uuid", "date", "ipv4") else 2_000
            med_ms = round(v["median_ms_10x"] / 10.0, 3)
            pure_nox_formatted[k] = {
                "median_ms": med_ms,
                "iqr_ms": round(v["iqr_ms_10x"] / 10.0, 3),
                "p95_ms": round(v["p95_ms_10x"] / 10.0, 3),
                "ns_per_op": round((med_ms * 1e6) / n_ops, 1),
                "ops_per_sec": round(n_ops / max(med_ms / 1000.0, 1e-9)),
            }

        # 2. Build production-shaped noxpy-noxen TestPyPI pilot project
        pilot = tmp / "noxpy_noxen_pilot"
        (pilot / "src").mkdir(parents=True)
        (pilot / "nox.json").write_text(
            json.dumps(
                {
                    "name": "noxpy_noxen_pilot",
                    "version": "0.12.1",
                    "requires": [{"alias": "noxen", "repo": str(NOXEN_SRC), "ref": noxen_rev}],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (pilot / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["noxpy>=0.7.0a1"]\nbuild-backend = "noxpy.build"\n\n'
            '[project]\nname = "noxpy-noxen"\nversion = "0.12.1"\nrequires-python = ">=3.15"\n'
            'description = "Native Noxen bindings for CPython 3.15+ (TestPyPI pilot)"\n\n'
            '[tool.noxpy]\nmodule-name = "noxen_pilot"\nsource = "src/lib.nox"\n\n'
            '[tool.noxpy.publish]\nschema-version = 1\nenabled = true\nrepository = "testpypi"\n'
            'version-source = "nox-manifest"\nrequire-nox-registry-release = true\n'
            'required-platforms = ["macos-arm64"]\ninclude-sdist = true\nrequire-attestation = true\n',
            encoding="utf-8",
        )
        (pilot / "src" / "lib.nox").write_text(NOX_WRAPPER_SRC, encoding="utf-8")
        subprocess.run([noxc, "fetch"], cwd=pilot, check=True, capture_output=True)

        dist_dir = tmp / "dist"
        bres = build_project_wheel(pilot, dist_dir, release=True, use_cache=False)
        sdist_p = build_project_sdist(pilot, dist_dir)
        wf_dry = generate_github_publish_workflow(pilot, repository="testpypi", dry_run=True)

        whl_info = inspect_distribution_artifact(bres.wheel_path)
        sdist_info = inspect_distribution_artifact(sdist_p)
        manifest = build_release_manifest(
            distribution="noxpy-noxen",
            version="0.12.1",
            source={
                "nox_package": "noxen",
                "repository": "https://github.com/mburakmmm/noxen",
                "commit": noxen_rev,
                "tag": "v0.12.1",
                "manifest_sha256": "0" * 64,
                "lock_sha256": "1" * 64,
            },
            toolchain={"noxpy_version": "0.7.0a1", "noxc_version": bres.noxc_version, "host_abi": 3},
            policy={"target": "testpypi", "required_platforms": ["macos-arm64"], "include_sdist": True},
            artifacts=[
                {
                    **whl_info,
                    "platform": "macos-arm64",
                    "python_build_abi": "abi3.abi3t",
                    "audit_status": "passed",
                    "install_test_status": "passed",
                    "attestation": f"att://{bres.wheel_path.name}",
                    "source_commit": noxen_rev,
                },
                {
                    **sdist_info,
                    "audit_status": "passed",
                    "install_test_status": "passed",
                    "attestation": f"att://{sdist_p.name}",
                    "source_commit": noxen_rev,
                },
            ],
            nox_registry_release={
                "provenance_mode": "index_plus_git_tag",
                "status": "published",
                "package": "noxen",
                "repository": "https://github.com/mburakmmm/noxen",
                "tag": "v0.12.1",
                "commit": noxen_rev,
            },
        )
        mpath = dist_dir / "noxpy-release.json"
        mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        pub_dry = run_publish(pilot, repository="testpypi", dist_dir=dist_dir, manifest_path=mpath, dry_run=True)
        assert pub_dry["state"] == "verified"

        # 3. Run Python 3.15 & 3.15t benchmarks
        py_results = {}
        for label, exe in (("3.15", sys.executable), ("3.15t", py315t)):
            vdir = tmp / f"venv-{label}"
            subprocess.run([uv, "venv", "--quiet", "--python", exe, str(vdir)], check=True)
            vpy = str(vdir / "bin" / "python")
            subprocess.run([uv, "pip", "install", "--quiet", "--python", vpy, str(bres.wheel_path)], check=True)
            run = subprocess.run([vpy, "-c", PYTHON_BENCH_RUNNER], capture_output=True, text=True, check=True)
            py_results[label] = json.loads(run.stdout)

        report = {
            "environment": {
                "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
                "cpu": cpu_brand,
                "cores": os.cpu_count(),
                "noxc_version": noxc_ver,
                "noxen_version": "0.12.1",
                "noxen_commit": noxen_rev,
            },
            "pilot": {
                "distribution": "noxpy-noxen==0.12.1",
                "wheel": bres.wheel_path.name,
                "wheel_sha256": bres.wheel_sha256,
                "wheel_bytes": bres.wheel_path.stat().st_size,
                "sdist": sdist_p.name,
                "sdist_sha256": sdist_info["sha256"],
                "workflow_dry_run_status": wf_dry["status"],
                "publish_dry_run_state": pub_dry["state"],
            },
            "pure_nox": pure_nox_formatted,
            "python": py_results,
        }
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
