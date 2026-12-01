# 10-Framework Ecosystem Experiment & PyPI Readiness Report — 2026-12-01

**Status:** **10/10 PASS** — All 10 frameworks in `nox-packages` (`atlas`, `chronos`, `cipher`, `ember`, `feather`, `nova`, `noxen`, `prism`, `pulse`, `rune`) built into `cp315-abi3.abi3t` native wheels, installed simultaneously into clean CPython `3.15.2` and `3.15.0b3+freethreaded` environments, imported together with `PATH=""`, functionally verified, and stress-tested across 8 concurrent threads (`GIL=False` preserved before and after).

---

## 1. Environment & Toolchain

| Component | Value |
|---|---|
| OS / CPU | `Darwin 27.2.0 (arm64)` · `Apple M4` |
| Upstream Compiler | `noxc 2.2.137` |
| Classic Python | CPython `3.15.2` (`sys._is_gil_enabled() == True`) |
| Free-Threaded Python | CPython `3.15.0b3+freethreaded` (`sys._is_gil_enabled() == False`) |
| Co-Residency Stress Test | 8 threads × 100 iterations × 10 frameworks (8,000 concurrent native calls) |
| Stress Test Duration | `46.43 ms` (`3.15.2`) / **`36.095 ms`** (`3.15.0b3t`, unforced `GIL=False`) |

---

## 2. Table 1 — 10-Framework Native Wheel Build & Runtime Matrix

| Framework | Version | Build (s) | Wheel (`cp315-abi3.abi3t`) | Size (KB) | Symbols | `.pyi` + `.so` | `3.15` | `3.15t` (`GIL=False`) |
|---|---|---|---|---|---|---|---|---|
| `atlas` | `1.2.0` | `0.91s` | `noxpy_atlas-1.2.0-...whl` | `122.2 KB` | `5` (fns) | Yes | PASS | PASS |
| `chronos` | `0.6.0.dev0` | `1.04s` | `noxpy_chronos-0.6.0.dev0-...whl` | `144.6 KB` | `5` (fns + `CronField`, `OverlapPolicy`) | Yes | PASS | PASS |
| `cipher` | `1.2.0` | `0.69s` | `noxpy_cipher-1.2.0-...whl` | `118.7 KB` | `5` (fns) | Yes | PASS | PASS |
| `ember` | `0.1.0.dev0` | `0.79s` | `noxpy_ember-0.1.0.dev0-...whl` | `178.1 KB` | `2` (fns) | Yes | PASS | PASS |
| `feather` | `0.4.0` | `1.58s` | `noxpy_feather-0.4.0-...whl` | `152.7 KB` | `6` (fns + `JoinClause`) | Yes | PASS | PASS |
| `nova` | `0.8.0` | `1.22s` | `noxpy_nova-0.8.0-...whl` | `143.9 KB` | `3` (fns) | Yes | PASS | PASS |
| `noxen` | `0.12.1` | `1.41s` | `noxpy_noxen-0.12.1-...whl` | `159.4 KB` | `5` (fns + `FieldError`) | Yes | PASS | PASS |
| `prism` | `0.9.6` | `2.56s` | `noxpy_prism-0.9.6-...whl` | `133.9 KB` | `6` (fns) | Yes | PASS | PASS |
| `pulse` | `0.2.0` | `0.85s` | `noxpy_pulse-0.2.0-...whl` | `145.4 KB` | `7` (fns + `TraceId`, `SpanId`, `TestClock`) | Yes | PASS | PASS |
| `rune` | `2.1.0` | `0.86s` | `noxpy_rune-2.1.0-...whl` | `120.8 KB` | `5` (fns) | Yes | PASS | PASS |

---

## 3. Table 2 — Whole-Package Public-API Audit (`noxc expand --public-api --json`)

| Framework | Modules | Exportable Fns | Exportable Classes | Exceptions | Generics | Unsupported | Top Skip Reasons | `subinterpreter_safe` |
|---|---|---|---|---|---|---|---|---|
| `atlas` | `56` | `98` | `44` | `18` | `0` | `610` | `UNSUPPORTED_PARAM_TYPE` (437), `UNSUPPORTED_RETURN_TYPE` (93) | `False` |
| `chronos` | `11` (core) | `3` | `8` | `19` | `0` | `36` | `UNSUPPORTED_METHOD_SIGNATURE` (17), `UNSUPPORTED_PARAM_TYPE` (16) | `True` |
| `cipher` | `32` | `29` | `13` | `20` | `0` | `48` | `UNSUPPORTED_PARAM_TYPE` (28), `UNSUPPORTED_METHOD_SIGNATURE` (13) | `False` |
| `ember` | `20` | `7` | `20` | `3` | `0` | `34` | `UNSUPPORTED_METHOD_SIGNATURE` (16), `UNSUPPORTED_PARAM_TYPE` (11), `ENUM_UNSUPPORTED` (6) | `False` |
| `feather` | `28` | `35` | `7` | `19` | `3` | `105` | `UNSUPPORTED_PARAM_TYPE` (57), `UNSUPPORTED_RETURN_TYPE` (28) | `False` |
| `nova` | `42` | `29` | `16` | `12` | `0` | `39` | `UNSUPPORTED_METHOD_SIGNATURE` (16), `UNSUPPORTED_RETURN_TYPE` (15) | `False` |
| `noxen` | `28` | `21` | `6` | `1` | `10` | `45` | `UNSUPPORTED_PARAM_TYPE` (23), `UNSUPPORTED_RETURN_TYPE` (12) | `False` |
| `prism` | `71` | `27` | `11` | `14` | `0` | `257` | `UNSUPPORTED_PARAM_TYPE` (192), `UNSUPPORTED_METHOD_SIGNATURE` (37), `ENUM_UNSUPPORTED` (21) | `False` |
| `pulse` | `44` | `59` | `21` | `2` | `0` | `162` | `UNSUPPORTED_METHOD_SIGNATURE` (73), `UNSUPPORTED_PARAM_TYPE` (67), `ENUM_UNSUPPORTED` (16) | `False` |
| `rune` | `33` | `34` | `11` | `9` | `0` | `72` | `UNSUPPORTED_METHOD_SIGNATURE` (38), `UNSUPPORTED_PARAM_TYPE` (19) | `False` |

---

## 4. Table 3 — Concrete Findings for Regular PyPI Publishing

### 4.1 Fixed in NoxPy During This Experiment
- **Package-relative class types & factory returns ([`pkg_bridge.py`](../../python/noxpy/pkg_bridge.py)):** Fixed `generate_package_wrapper` so `<mod>.<Class>` types (e.g. `policy.OverlapPolicy`, `core.ids.TraceId`) are rewritten to exported wrapper types, returned inner handles are boxed via private `_Raw_<Class>` subclasses, and class parameters are unwrapped via `._inner`.
- **PEP 440 wheel version normalization ([`pkg_bridge.py`](../../python/noxpy/pkg_bridge.py)):** Normalized SemVer pre-releases (`0.6.0-dev` → `0.6.0.dev0`) so `uv pip install` accepts wheels generated from `-dev` `nox.json` versions.

### 4.2 NoxPy / Compiler Edge Cases Surfaced
1. **C reserved keyword `default` as parameter/method name:** `nova.Headers.get(..., default=...)` and `prism.ResourceLimits.default()` hit `[NPY-E-TYPE] C reserved keyword cannot be exported: 'default'` in `codegen` (can be solved by mangling C parameter/method identifiers like `noxpy_p_default` while keeping Python signature `default`).
2. **Cross-context handle parameters & instance methods returning handles:** `feather.Decimal.equals(other: Decimal)`, `rune.highlight_line(theme: SyntaxTheme)`, and `pulse.SecureSpanIdSource.next_trace_id()` hit `[NPY-E-TYPE]` Phase 3 single-context handle limits (currently only constructors/top-level functions/staticmethods can return class handles, and non-buffer handle parameters are rejected on top-level functions/methods).
3. **`noxc --public-api` vs `__all__`:** `rune.markdown.repeat_str` and `rune.syntax.is_ident_start` were marked `exportable` by `--public-api` even though `rune` excludes them from `__all__`, causing `noxc expand --json` to reject them later.

### 4.3 Framework Repo Housekeeping Before Regular PyPI Publishing
1. **`ember`:** Lacks a `.git` repository (`git=False`) and nests modules under `ember/ember/...`, which collides with `alias="ember"` when modules do `from ember.core.model import ...` from a consumer package.
2. **`chronos`:** `chronos/integrations/*` imports undeclared external aliases (`aether`/`nyx`) not present in `chronos/nox.json`, causing unfiltered whole-package discovery to fail unless scoped to core modules.
3. **High-level APIs (`DataFrame`, `Image`, `Schema`, `CronSchedule`, `JwtIssuer`, `Table`):** Most skipped symbols (`UNSUPPORTED_PARAM_TYPE` / `ENUM_UNSUPPORTED` / `UNSUPPORTED_METHOD_SIGNATURE`) are due to `enum` types, `Result` / union returns, or non-Host-ABI internal structs. Publishing rich PyPI packages cleanly works best with thin, idiomatic `@export` / `pyproject.toml` `[tool.noxpy]` facade modules inside each repo (already supported by NoxPy Phase 7D `noxpy publish` & CI templates).
4. **Infrastructure notes:** `UR-018` (`manylinux_2_39_x86_64` baseline until `noxrt.o` drops `arc4random_buf` for `2_28`) and `UR-019` (`runtime/host.zig` `page_allocator` fix for fast `list[str]`).

*Reproducer:* [`benchmarks/experiment_all_10_frameworks.py`](../../benchmarks/experiment_all_10_frameworks.py).
