# `UR-014`: Host ABI `v3-rc` → `v3-stable` Promotion Package

**Status:** NoxPy-side validation **COMPLETE** (`NoxPy v0.7.0a1`, `noxc 2.2.132`, CI 10/10 green across macOS ARM64, Linux x86-64, Windows x64).  
**Target upstream repository:** `/Users/melihburakmemis/Documents/nox-lang` (read-only boundary respected — apply this patch in `nox-lang`).

## 1. Completed Verification Evidence

- **Phase 0–7D (`v0.7.0a1`):** `UR-001`–`UR-017` verified end-to-end on CPython `3.15.2` and unforced free-threaded CPython `3.15.0b3+freethreaded`.
- **CI (`main`):** [Run `46631051762`](https://github.com/mburakmmm/noxPY/actions/runs/46631051762) (10/10 `success`: macOS ARM64, Linux x86-64, Windows x64 `.pyd` `abi3`+`abi3t` via `noxrt.lib`, ASan/UBSan, `UR-015` overflow + Host OOM barrier, `UR-016` compiler-owned public API & generic specialization, pinned `noxen`/`atlas`/`nova` E2E).
- **Release (`v0.7.0a1`):** [Run `46635080280`](https://github.com/mburakmmm/noxPY/actions/runs/46635080280) (8/8 `success`, PyPI OIDC published).

## 2. Ready-to-Apply Patch for `nox-lang`

Run inside `/Users/melihburakmemis/Documents/nox-lang`:

```diff
--- a/docs/apis/stability.md
+++ b/docs/apis/stability.md
@@ -12,7 +12,7 @@ This page is the single compatibility matrix for Nox 2.x. The long-form policy i
 | `nox.json` manifest, `nox.lock` format | compatible; new optional fields may be added | file formats |
 | `noxc` subcommands and documented flags | existing behaviour kept; new flags may be added | CLI |
 | **NNI v1** | **binary compatibility** — a plugin built against NNI v1 loads on every Nox implementing NNI v1; members are only appended to `NoxApiV1` | C ABI |
-| **Host ABI v3-rc (`nox_host.h`)** | **frozen, append-only (release candidate)** — layouts, status codes `0..11`, value kinds `0..11`, dtype/capability ids and every v1/v2/v3 function signature are fixed (`_Static_assert` gate `tests/compat/host_abi/abi_layout.c`); hosts built against v1 or v2 keep working (`abi_version` 1..3). Future releases may only *append* functions, constants, capability bits and new structs. It is promoted to **v3-stable** once NoxPy phases 3–6 have validated it end to end; until then an incompatible fix is possible only for a defect that cannot be worked around, and would be announced as such in the changelog | C ABI |
+| **Host ABI v3-stable (`nox_host.h`)** | **frozen, append-only (binary compatible)** — layouts, status codes `0..11`, value kinds `0..11`, dtype/capability ids and every v1/v2/v3 function signature are fixed (`_Static_assert` gate `tests/compat/host_abi/abi_layout.c`); hosts built against v1, v2 or v3 keep working (`abi_version` 1..3). Future 2.x releases may only *append* functions, constants, capability bits and new structs (validated end to end by NoxPy `v0.7.0a1` Phases 0–7D) | C ABI |
 | **Plugin API 1** | manifest format and `nox.plugin` semantics fixed; optional fields may be added | manifest + Nox module |
 | `extern def` C-ABI type mapping | fixed | FFI |
 | **Internal runtime ABI**, IR, generated symbols | **none** | — |
@@ -27,7 +27,7 @@ Everything below is additive: a program, library or plugin written for 2.0 build
 |---|---|
 | **NNI v1** | no change: `NOX_NNI_ABI_VERSION` is still 1 and `NoxApiV1` has the same members in the same order. The documentation is checked against `include/nox_nni.h` on every change (`scripts/check_docs.py`). Fuzzing found and fixed three bugs in the host side in 2.1.149; none changed the ABI. |
 | **Plugin API 1** | no change to the manifest or to `nox.plugin`. |
-| **Host ABI (`nox_host.h`)** | v2 → v3 (UR-008 … UR-015): classes, callbacks, async tasks, pinned buffers, typed arrays, a host allocator, capability probing and recoverable integer overflow, all additive (`NOX_HOST_ABI_VERSION` is 3; `abi_version` 1 and 2 are still accepted). Frozen as **v3-rc**; see [Host ABI](host-abi.md). The Nox-side `nox.host` module is part of the standard library and follows its source-compatibility promise only after v3-stable. |
+| **Host ABI (`nox_host.h`)** | v2 → v3 (UR-008 … UR-015): classes, callbacks, async tasks, pinned buffers, typed arrays, a host allocator, capability probing and recoverable integer overflow/OOM, all additive (`NOX_HOST_ABI_VERSION` is 3; `abi_version` 1 and 2 are still accepted). Promoted to **v3-stable** after NoxPy `v0.7.0a1` validation; see [Host ABI](host-abi.md). The Nox-side `nox.host` module is part of the standard library and follows its source-compatibility promise. |
 | **NAPI (language and standard library)** | additions only: variadic and implicit-`None` functions documented, new builtins (`pow` with a modulus, `hex`, `oct`, `bin`, `int(text, base)`, `min`/`max` `default=`), new modules (`nox.lz4`, `nox.xxhash`, `nox.yyjson`, `nox.pcre2`, `nox.brotli`, and `compress` in `nox.zstd`), and the package `source` label. See [What's new in 2.2](../whatsnew/2.2.md). |
 | **Platforms** | Windows x86-64 and Linux riscv64 cross-compilation from any host with `zig`; iOS and Android remain experimental. |
 
--- a/docs/apis/host-abi.md
+++ b/docs/apis/host-abi.md
@@ -1,9 +1,9 @@
-# Host ABI (`nox_host.h`) — v3 release candidate (frozen, append-only)
+# Host ABI (`nox_host.h`) — v3-stable (frozen, append-only)
 
 The Host ABI lets a **C or Python host** call Nox code: it is the reverse direction of [NNI](nni.md) (where Nox calls native plugins). A Nox library marked with
 `@export` is compiled with `--host-abi`; the host then talks to it through a small, versioned C header, `include/nox_host.h`.
 
-> **Frozen as v3-rc (append-only).** Struct layouts, status/value/dtype/capability numbers and function signatures are fixed and checked by a C11 `_Static_assert` gate (`tests/compat/host_abi/abi_layout.c`). Hosts built against v1 (`abi_version = 1`) or v2 keep working;
-> v3 only *adds*. The ABI becomes **v3-stable** after NoxPy phases 3–6 have validated it end to end (see [Stability](stability.md)). Native code called this way runs with full native authority — the host is outside Nox's type and ownership guarantees ([trust boundary](../language/ffi.md)).
+> **Frozen as v3-stable (append-only).** Struct layouts, status/value/dtype/capability numbers and function signatures are fixed and checked by a C11 `_Static_assert` gate (`tests/compat/host_abi/abi_layout.c`). Hosts built against v1 (`abi_version = 1`), v2, or v3 keep working;
+> v3 only *adds* (promoted after NoxPy `v0.7.0a1` Phases 0–7D validation; see [Stability](stability.md)). Native code called this way runs with full native authority — the host is outside Nox's type and ownership guarantees ([trust boundary](../language/ffi.md)).
```
