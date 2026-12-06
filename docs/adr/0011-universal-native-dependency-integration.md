# ADR-0011: Universal Native Dependency Integration (Phase 8)

- **Status:** Accepted (Phase 8A, 8C–8H implemented; Phase 8B `UR-020` awaiting upstream `noxc`)
- **Date:** 2026-12-06
- **Context:** Pure-Nox frameworks (`noxen`, `nova`, `pulse`, `rune`, `feather`, `chronos`, `atlas`) compile to single-object LLVM output and link cleanly with NoxPy's audited CPython `3.15+` `abi3t` shim (`noxpy_shim.c`) and `noxrt`. However, ecosystem packages that declare C/C++/Zig/CMake native shims via `extern def ... from "..."` and `nox.json` `"source": "c" | "mixed"` (starting with `cipher/native/cipher_openssl_shim.c`, `prism/native/`, and desktop frameworks `aura` / `vela`) cannot run those native codepaths in Python unless NoxPy also compiles, links, isolates, and audits external native components.

## Decisions

### 1. Phased Roadmap (Phase 8A – 8H)

| Phase | Scope | Status |
|---|---|---|
| **8A** | `[tool.noxpy.native]` schema v1 (`language = "c"`), C shim compilation (`-fPIC -fvisibility=hidden`), static lib/system lib/framework linking, fail-closed `thread-safety` policy, cache key hashing, `audit.py` single-export check | **Done (`tests/packaging/test_phase8a_native_c_shim.py`)** |
| **8B** | Compiler-owned native dependency manifest (`UR-020`: `noxc expand --native-deps --json`), eliminating duplicated native configuration in `pyproject.toml` and OS-specific `.o` paths | Specified (`docs/upstream/ur020-compiler-native-dependency-manifest.md`) |
| **8C** | Build system adapters for `cpp`, `zig` (`build-lib` / `build.zig`), `cmake`, and `cargo` (`staticlib`), targeting same CPython/target triplet | **Done (`tests/packaging/test_phase8c_build_adapters.py`)** |
| **8D** | Portable shared library bundling (`.so` / `.dylib` / `.dll`), `@loader_path` / `$ORIGIN` rpath rewriting, cache restoration, and `audit.py` allowlisted wheel-local dependency validation | **Done (`tests/packaging/test_phase8d_bundled_libs.py`)** |
| **8E** | Automatic wrapper serialization for `thread-safety = "serialized"` and main-thread affinity enforcement for `"main-thread-only"` components | **Done (`tests/packaging/test_phase8e_thread_policies.py`)** |
| **8F** | Multi-OS CI & PyPI wheel distribution for native-enabled packages | **Done (`audit_wheel_archive`, `noxpy audit`, `ci_templates.py`, `.github/workflows/ci.yml`)** |
| **8G** | Full native pilots: `nox-cipher` (OpenSSL shim: HS/Ed25519/RSA/ES256) and `nox-prism` (libjpeg/libwebp C codecs) | **Done (`tests/packaging/test_phase8g_ecosystem_pilots.py`)** |
| **8H** | Desktop/UI host-loop integration (`objc`/`objcpp` ARC, `platforms` filtering, `main-thread-only` Vela macOS Cocoa/WebKit pilot, architecture guide) | **Done (`tests/packaging/test_phase8h_desktop_objc_vela.py`)** |

### 2. Closed `[tool.noxpy.native]` Schema v1

```toml
[tool.noxpy.native]
schema-version = 1
enabled = true

[[tool.noxpy.native.components]]
name = "cipher_openssl"
language = "c"                  # Phase 8A: "c"
linkage = "static"              # "static" | "system"
thread-safety = "thread-safe"   # Required: "thread-safe" | "serialized" | "main-thread-only"
sources = ["native/cipher_openssl_shim.c"]
include-dirs = ["native"]
static-libs = []
defines = []
cflags = []
libraries = []
library-dirs = []
frameworks = []
```

Strict validation rules:
- Unknown keys in `[tool.noxpy.native]` or `[[tool.noxpy.native.components]]` fail closed (`NPY-E-CONFIG`).
- Every path (`sources`, `include-dirs`, `static-libs`, `library-dirs`) is resolved via `_resolve_safe_relpath` inside `project_root` (no `..` escape, no absolute paths).
- `defines`, `cflags`, `libraries`, `frameworks` reject shell metacharacters and linker/output flag smuggling (`-o`, `-Wl,`, `@file`).
- Duplicate component names and empty components (neither `sources` nor `static-libs`) are rejected.

### 3. Symbol Isolation & Binary Audit Contract

- External C sources MUST be compiled with `-fPIC -fvisibility=hidden` on Unix-like hosts and linked behind NoxPy's strict export list/version script so **only `PyModExport_<leaf>`** is exported from the final `.abi3t.so` / `.pyd`.
- Statically linked helper shims MUST NOT leak C symbols (`cipher_ossl_*`, OpenSSL stubs, codec symbols) into Python's dynamic symbol namespace where they could collide with `ssl`, `cryptography`, `Pillow`, or another NoxPy extension.

### 4. Free-Threaded Safety Contract

- `thread-safety` is mandatory per component; it defaults to fail-closed rather than silently claiming free-threaded safety.
- While `[tool.noxpy].free-threaded = true` (the default `abi3t` path), Phase 8E enforces component policies at runtime in `noxpy_shim.c` (`noxpy_module_ctx_acquire`/`noxpy_module_ctx_release*`): `"serialized"` acquires a per-module mutex (releasing the GIL while waiting) and `"main-thread-only"` rejects off-main-thread calls with `RuntimeError`.
- External C code cannot be rescued from `abort()` or segmentation faults by Nox's OOM/overflow containment (`UR-015`).

### 5. Deterministic Caching

- `_compute_cache_key` MUST hash all declared `sources`, `static-libs`, and `.h`/`.hpp` headers inside `include-dirs` in addition to `pyproject.toml`, `.nox` sources, and `nox.lock`. Editing a C header or shim automatically invalidates `.noxpy-cache/`.
