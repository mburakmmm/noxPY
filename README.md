# NoxPy

[![CI](https://github.com/mburakmmm/noxPY/actions/workflows/ci.yml/badge.svg)](https://github.com/mburakmmm/noxPY/actions/workflows/ci.yml)
[![Release](https://github.com/mburakmmm/noxPY/actions/workflows/release.yml/badge.svg)](https://github.com/mburakmmm/noxPY/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.15+](https://img.shields.io/badge/Python-3.15%2B-3776AB.svg)](https://docs.python.org/3.15/)
[![ABI: abi3t](https://img.shields.io/badge/ABI-abi3t%20%28free--threaded%29-2EA44F.svg)](docs/adr/0001-cpython-315-dual-abi3t.md)

**Write once in [Nox](https://github.com/mburakmmm/nox-lang). Use natively in Nox and Python — free-threaded first (`abi3t`), safe by design.**

NoxPy combines a CPython 3.15+ native binding layer, a PEP 517/660 build backend (`noxpy.build`), and a universal Nox package bridge (`noxpy.pkg_bridge`). You can author `@export` Nox extensions **or** expose existing unmodified Nox packages (`atlas`, `noxen`, `nova`) directly to Python as audited `cp315-abi3.abi3t` wheels that run in both ordinary CPython `3.15` and unforced free-threaded CPython `3.15t` without requiring wheel consumers to install `noxc`, Zig, or a C compiler.

---

## Architecture

```text
Python package / user code
  -> CPython native module (.abi3t.so / .pyd) via PyModExport_<leaf>
     -> deterministic C adapters + audited abi3t shim (native/cpython/noxpy_shim.c)
        -> versioned Nox Host Export ABI v3 (include/nox_host.h)
           -> compiled Nox modules (--host-abi, --export-public, --specialize) + hidden runtime
```

Core invariants ([`AGENTS.md`](AGENTS.md)):
- **Minimum Python:** CPython `3.15+` (`Py_TARGET_ABI3T=0x030F0000`, `_Py_OPAQUE_PYOBJECT`, `PyModExport_*`, `Py_MOD_GIL_NOT_USED`, `Py_MOD_PER_INTERPRETER_GIL_SUPPORTED`).
- **True free-threaded concurrency:** Per-module atomic lifecycle leases (`NEW -> INITIALIZING -> READY -> CLOSING -> CLOSED`) and per-thread `NoxHostContext` pooling; `sys._is_gil_enabled()` stays `False` on `3.15t`.
- **Zero-copy & bulk data:** PEP 3118 `F64Buffer`/`I64Buffer`/`I32Buffer`/`U8Buffer` (`memoryview`, `numpy_adapter`, `arrow_adapter` C Data & C Stream PyCapsules) with `weakref`-guarded `writable_array`, plus single-pass `TYPED_ARRAY` C-packing for plain `list[float|int|bool]`.
- **Subinterpreter isolation:** Interpreter-affine handles, `PyThreadState_New`/`PyEval_AcquireThread` attachment, and per-interpreter `atexit` shutdown barrier.
- **Universal Nox Package Bindings (`UR-016`):** Compiler-owned `noxc expand --public-api --json`, direct `[tool.noxpy] export = "public"` / `export-modules` / `export-select` / `specialize` / `strict-export`, and `noxpy check --compatibility` + `noxpy init --from-nox-package` (`--portable`, `--multi-module`).

---

## Platform & Feature Matrix (`noxc v2.2.116`)

| Capability | macOS arm64 | Linux x86-64 (`manylinux`) | Windows x64 (`.pyd`) |
|---|---|---|---|
| `cp315` (`abi3`) + `cp315t` (`abi3t`) native extensions | Dual-tag `.abi3t.so` | Dual-tag `.abi3t.so` (`NOXPY_MAX_GLIBC`) | `python3.dll` (`abi3`) / `python3t.dll` (`abi3t`) via `noxrt.lib` |
| Symbol & dependency audit (`noxpy.audit`) | `nm` / `otool` | `nm` / `ldd` / glibc cap | Pure-Python PE32+ export/import parser |
| Functions, containers, classes, callbacks, async, buffers | Verified | Verified | Toolchain + `hello.pyd` E2E in CI |
| Universal bindings (`--export-public`, `--specialize`) | Verified (`atlas`, `noxen`, `nova`) | Verified (`atlas`, `noxen`) | Supported via `noxc 2.2.116` |

---

## Quickstart

### 1. Bind an Existing Unmodified Nox Package
```sh
# Inspect compatibility using compiler-owned `noxc expand --public-api --json`
noxpy check --compatibility ../atlas --modules values,stats

# Scaffold a portable multi-module Python wrapper wheel and lock dependencies
noxpy init --from-nox-package ../noxen --out ./noxen-py --module-name noxen_py --portable --multi-module --fetch
noxpy build ./noxen-py --release
```

Or enable direct public exports in `pyproject.toml` without writing `@export`:
```toml
[tool.noxpy]
module-name = "pubdemo"
source = "src/core.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true
export = "public"
specialize = ["Series[float]=FloatSeries"]
```

### 2. Local Verification
```sh
PYTHONPATH=python python3.15 -m noxpy doctor
noxc test tests/nox
./tests/reproducers/ur016_universal_package_bindings.sh
python3.15 -m unittest discover -s tests/unit -v
python3.15 -m unittest discover -s tests/codegen -v
python3.15 -m unittest discover -s tests/fuzz -v
NOXPY_REQUIRE_NATIVE=1 python3.15 -m unittest discover -s tests/packaging -v
NOXPY_REQUIRE_NATIVE=1 python3.15 -m unittest tests/stress/test_phase7a_soak.py -v
```

---

## Repository Map

- [`AGENTS.md`](AGENTS.md) — Normative engineering charter, CPython 3.15 `abi3t` rules, and phase gates.
- [`TODO.md`](TODO.md) — Phased implementation checklist (Phases 0–7).
- [`UPSTREAM_REQUIREMENTS.md`](UPSTREAM_REQUIREMENTS.md) — Upstream `nox-lang` contract matrix (`UR-001`–`UR-017`) with [`tests/reproducers/`](tests/reproducers/).
- [`docs/RELEASE.md`](docs/RELEASE.md) — Release runbook, immutable artifact pipeline, and OIDC publishing.
- [`docs/PUBLISHING.md`](docs/PUBLISHING.md) — Downstream library publishing (`noxpy publish`, `noxpy init --ci github --publish`, `[tool.noxpy.publish]`).
- [`docs/adr/`](docs/adr/) & [`docs/evidence/`](docs/evidence/) — Architectural Decision Records and recorded verification evidence.
- [`native/`](native/) — Audited CPython 3.15 `abi3t` C shim (`noxpy_shim.c`, `noxpy_abi.h`) and `nox_host.h`.
- [`src/`](src/) & [`python/noxpy/`](python/noxpy/) — Nox core, Binding IR, `.pyi`/C codegen, PEP 517/660 backend, PE32+/ELF/Mach-O auditors, `pkg_bridge`, and optional `numpy_adapter` / `arrow_adapter`.
- [`examples/`](examples/) — `hello`, `fastmath`, `mixed_package`, `classes`, `callbacks_async`, `atlas`, `noxen`.
- [`.github/workflows/`](.github/workflows/) — SHA-pinned CI and tag-gated release automation.

---

## Contributing, Security & License

- Contributions: see [`CONTRIBUTING.md`](CONTRIBUTING.md).
- Security & trust boundary: see [`SECURITY.md`](SECURITY.md).
- Release history: see [`CHANGELOG.md`](CHANGELOG.md).
- License: [MIT](LICENSE).
