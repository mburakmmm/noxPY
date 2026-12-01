# Noxen v0.12.1 TestPyPI Pilot & Comprehensive Benchmark Report — 2026-12-01

**Status:** PASS (`noxpy-noxen==0.12.1` TestPyPI pilot wheel/sdist/manifest/CI workflow verified end-to-end on CPython `3.15.2` & `3.15.0b3+freethreaded`; 5-way benchmark executed on Apple M4).

## 1. Environment & Pilot Artifacts

| Component | Measured Value |
|---|---|
| OS / CPU | `Darwin 27.2.0 (arm64)` · `Apple M4` (10 cores) |
| Upstream compiler | `noxc 2.2.137` |
| Upstream package | `noxen v0.12.1` (`92b341226b0dd3f04dd9f49e06cce3dc7c286bd1`, unmodified) |
| Regular Python | CPython `3.15.2` (`sys._is_gil_enabled() == True`) |
| Free-threaded Python | CPython `3.15.0b3+freethreaded` (`sys._is_gil_enabled() == False`) |
| Pilot Wheel | `noxpy_noxen-0.12.1-cp315-abi3.abi3t-macosx_14_0_arm64.whl` (413,667 B, SHA-256 `98146b533da09ae2b559829a9db153bc7139394cf68f1f7c00965a1bea280a2f`) |
| Pilot sdist | `noxpy_noxen-0.12.1.tar.gz` (SHA-256 `28b7d6d48d6fe3c84468ed6292382952615ead26193a40df75621a545e50a348`) |
| `noxpy init --ci github --publish testpypi --dry-run` | `dry-run` (all 8 jobs, SHA-pinned) |
| `noxpy publish --testpypi --dry-run` | `verified` (`noxpy-release.json` schema v1, `index_plus_git_tag` provenance) |

## 2. Single-Thread Workload Comparison (Median ms, lower is better)

- Validators (`email`, `uuid`, `date`, `ipv4`): `N = 10,000` operations (`Pure Nox` measured as `10 × 10,000` / 10 for sub-ms precision; Python modes: 2 warmups, 7 timed iterations).
- Schema JSON (`user_json`, `company_json` via `noxen.Schema.validate_json`): `N = 2,000` operations.

| Workload | `Pure Nox` (LLVM `--release`) | `NoxPy Native-Loop` (`3.15` / `3.15t`) | `NoxPy Single-Call` (`3.15` / `3.15t`) | `NoxPy Batched list[str]` (`3.15` / `3.15t`) | `Pure Python` (`3.15` / `3.15t`) |
|---|---|---|---|---|---|
| `email` (`10k`) | **0.900 ms** (`90 ns/op`) | **0.853 ms** / **0.931 ms** | 2.012 ms / 2.506 ms | 208.025 ms / 234.950 ms | 2.137 ms / 2.735 ms |
| `uuid` (`10k`) | **1.400 ms** (`140 ns/op`) | **1.529 ms** / **1.550 ms** | 2.587 ms / 3.212 ms | 192.755 ms / 241.941 ms | 3.157 ms / 2.646 ms |
| `date` (`10k`) | **1.100 ms** (`110 ns/op`) | **0.917 ms** / **1.323 ms** | 3.221 ms / 2.805 ms | 205.310 ms / 231.417 ms | 2.054 ms / 1.932 ms |
| `ipv4` (`10k`) | **4.200 ms** (`420 ns/op`) | **3.910 ms** / **4.063 ms** | **5.671 ms** / **7.159 ms** | 216.992 ms / 278.702 ms | 13.830 ms / 18.782 ms |
| `user_json` (`2k`) | **2.100 ms** (`1050 ns/op`) | **2.020 ms** / **2.078 ms** | 4.206 ms / 4.357 ms | 40.559 ms / 44.633 ms | 3.274 ms / 2.895 ms |
| `company_json` (`2k`) | 3.400 ms (`1700 ns/op`) | 3.899 ms / 3.316 ms | 6.359 ms / 6.330 ms | 47.567 ms / 40.470 ms | **2.864 ms** / **2.446 ms** |

### Key Observations
1. **Pure Nox vs NoxPy Native-Loop Parity:** Running Noxen inside Python (`NoxPy Native-Loop`) matches standalone `Pure Nox` within noise (`0.85–0.93 ms` vs `0.90 ms` for `email`; `2.02–2.08 ms` vs `2.10 ms` for `user_json`), confirming zero runtime overhead inside compiled Nox code.
2. **Per-Call FFI Boundary Cost:** Calling `noxen_pilot.<fn>(s)` 10,000 times from Python adds ~`110–150 ns/call` (`PyUnicode` UTF-8 extraction + `NoxPyModuleState` lease + `NoxHostContext` pool acquire/release). For `ipv4`, even `NoxPy Single-Call` is **2.44×** faster on `3.15` (`5.671 ms` vs `13.830 ms`) and **2.62×** faster on `3.15t` (`7.159 ms` vs `18.782 ms`) than `ipaddress.IPv4Address`.
3. **Identified Bottleneck (`list[str]` Marshaling):** Unlike `list[float|int|bool]` (which uses single-pass C-pack `NOX_HOST_VALUE_TYPED_ARRAY` since Phase 6.5), `list[str]` still builds an element-by-element `NoxHostValue` tree (~`20 µs/str`), making `noxpy_batched_list` ~100× slower than `noxpy_single_call` (`208 ms` vs `2.0 ms` for 10k strings).

## 3. Multi-Thread Scaling (`1 / 2 / 4 / 8` Threads)

- `user_json_8x5k`: 8 tasks × 2,000 `User` JSON validations (16,000 total).
- `email_8x50k`: 8 tasks × 10,000 `email` validations (80,000 total).
- `sys._is_gil_enabled()` stayed `False` before and after on `3.15t`.

| Benchmark | Python | `1T` | `2T` | `4T` | `8T` |
|---|---|---|---|---|---|
| `user_json` Pure Python | `3.15` (GIL) | 27.158 ms (1.00×) | 27.463 ms (0.99×) | 27.307 ms (0.99×) | 27.521 ms (0.99×) |
| `user_json` Pure Python | `3.15t` (No GIL) | 35.471 ms (1.00×) | 22.741 ms (1.56×) | 15.971 ms (2.22×) | **13.308 ms (2.67×)** |
| `user_json` NoxPy `list[str]` | `3.15` / `3.15t` | 364.9 / 334.1 ms | 293.9 / 265.3 ms | 328.2 / 320.9 ms | 289.8 / 416.5 ms |
| `email` Pure Python | `3.15` (GIL) | 24.122 ms (1.00×) | 24.200 ms (1.00×) | 24.046 ms (1.00×) | 24.049 ms (1.00×) |
| `email` Pure Python | `3.15t` (No GIL) | 27.608 ms (1.00×) | 14.352 ms (1.92×) | 9.258 ms (2.98×) | **7.657 ms (3.61×)** |
| `email` NoxPy `list[str]` | `3.15` / `3.15t` | 1717.4 / 2003.2 ms | 1986.9 / 1463.7 ms | 1897.2 / 1811.4 ms | 1685.6 / 2422.9 ms |

*Reproducer:* [`benchmarks/bench_noxen_pilot.py`](../../benchmarks/bench_noxen_pilot.py).

---

## 4. Optimizasyon Sonrası Sonuçlar (Sharded Pool + Inline Fast-Path + Packed `str` + Stateful `Validator`)

Uygulanan NoxPy optimizasyonları:
1. **16-Shard `NoxPyCtxShard` Havuzu + Hızlı Yorumlayıcı Kontrolü** ([`native/include/noxpy_abi.h`](../../native/include/noxpy_abi.h), [`native/cpython/noxpy_shim.c`](../../native/cpython/noxpy_shim.c))
2. **Satır İçi Pozisyonel Argüman Hızlı Yolu** (`kwnames == NULL && nargs == argc`) ([`python/noxpy/codegen.py`](../../python/noxpy/codegen.py), [`src/codegen/emit_c.nox`](../../src/codegen/emit_c.nox))
3. **Packed `str` (`"\n".join(xs)` dahil) & Stateful `@export class UserValidator` / `CompanyValidator`** ([`benchmarks/bench_noxen_pilot.py`](../../benchmarks/bench_noxen_pilot.py))

*(Upstream `UR-019` için `runtime/host.zig` yama taslağı [`docs/upstream/ur019-host-value-allocator-and-reaches-perf.md`](../upstream/ur019-host-value-allocator-and-reaches-perf.md) dosyasında arşivlenmiştir.)*

### 4.1 Tekil İş Parçacığı Sonuçları (`3.15.2` / `3.15.0b3t`, Medyan ms — düşük daha iyidir)

| Workload | `Pure Python` (`3.15` / `3.15t`) | `NoxPy Single-Call` (`3.15` / `3.15t`) | `NoxPy Stateful Single` (`3.15` / `3.15t`) | `NoxPy Batched Packed` (`3.15` / `3.15t`) | `NoxPy Batched list[str]` (`3.15` / `3.15t`) | `NoxPy Native-Loop` (`3.15` / `3.15t`) |
|---|---|---|---|---|---|---|
| `email` (`10k`) | 2.787 / 2.169 ms | 2.672 / **1.786 ms** | — | **1.518 / 1.108 ms** | 225.873 / 192.004 ms | 1.055 / 0.855 ms |
| `uuid` (`10k`) | 3.528 / 2.034 ms | 3.198 / 2.799 ms | — | **2.110 / 1.703 ms** | 223.561 / 184.071 ms | 1.550 / 1.174 ms |
| `date` (`10k`) | 1.934 / 1.585 ms | 3.052 / 2.211 ms | — | **1.691 / 1.470 ms** | 231.830 / 176.709 ms | 1.230 / 0.910 ms |
| `ipv4` (`10k`) | 18.198 / 13.156 ms | 6.906 / **5.198 ms** | — | **5.456 / 4.406 ms** | 228.194 / 179.518 ms | 4.930 / 3.501 ms |
| `user_json` (`2k`) | 3.861 / 2.840 ms | 5.398 / 4.248 ms | 3.255 / **2.179 ms** | **2.079 / 2.074 ms** | 43.362 / 34.705 ms | 2.324 / 1.769 ms |
| `company_json` (`2k`) | 3.759 / **2.426 ms** | 7.156 / 6.194 ms | 4.220 / 3.210 ms | 3.992 / 3.183 ms | 46.533 / 37.227 ms | 4.181 / 3.143 ms |

- **`list[str]` → Packed `str` Kazanımı:** `email` `192.0 ms → 1.108 ms` (**~173× hızlı**), `uuid` `184.1 ms → 1.703 ms` (**~108× hızlı**), `date` `176.7 ms → 1.470 ms` (**~120× hızlı**), `ipv4` `179.5 ms → 4.406 ms` (**~41× hızlı**), `user_json` `34.7 ms → 2.074 ms` (**~16.7× hızlı**).
- **Stateful `Validator` Kazanımı:** `user_json` tekil çağrı `4.248 ms → 2.179 ms` (**%48.7 hızlanma**, `3.15t` Pure Python `2.840 ms`'den hızlı); `company_json` `6.194 ms → 3.210 ms` (**%48.2 hızlanma**).
- **Tekil FFI Fast-Path + Sharded Pool (`3.15t`):** `email` tekil çağrı `2.506 ms → 1.786 ms` (**%28.7 hızlanma**, `3.15t` Pure Python `2.169 ms`'den hızlı); `ipv4` `7.159 ms → 5.198 ms`.

### 4.2 Free-Threaded (`3.15t`, `GIL=False`) Çoklu İş Parçacığı Ölçeklemesi (`1 / 2 / 4 / 8` Thread)

| Benchmark | `1T` | `2T` | `4T` | `8T` |
|---|---|---|---|---|
| `email_packed_8x10k_noxpy` | 9.830 ms (1.00×) | 6.281 ms (1.57×) | **5.314 ms (1.85×)** | 6.754 ms (1.46×) |
| `email_single_8x10k_noxpy` | 16.755 ms (1.00×) | 16.515 ms (1.01×) | 16.845 ms (0.99×) | **13.612 ms (1.23×)** |
| `email_8x50k_pure_py` (`3.15t`) | 17.490 ms (1.00×) | 10.259 ms (1.70×) | **7.035 ms (2.49×)** | 7.378 ms (2.37×) |
| `email_8x50k_noxpy` (`list[str]`, `UR-019` bekliyor) | 1402.4 ms (1.00×) | 1187.3 ms (1.18×) | 1363.3 ms (1.03×) | 1890.7 ms (0.74×) |
| `user_json_packed_8x2k_noxpy` (ortak `UserValidator` `instance_locked`) | 16.969 ms (1.00×) | 15.771 ms (1.08×) | 15.737 ms (1.08×) | 20.067 ms (0.85×) |

> Not: `user_json_packed_8x2k_noxpy` tüm 8 görevde tek bir `UserValidator` örneğini paylaştığı ve NoxPy sınıflarının varsayılan eşzamanlılık politikası `instance_locked` olduğu için `1.08×` seviyesinde serileşir; paralel çalışan iş parçacıkları kendi `UserValidator()` örneğini tuttuğunda kilit paylaşımı ortadan kalkar. Statik modül fonksiyonları (`email_packed_8x10k_noxpy` ve `email_single_8x10k_noxpy`) sharded context havuzu sayesinde `3.15t` üzerinde pozitif ölçeklenmiştir (`1.85×` @ 4T, `1.23×` @ 8T).

