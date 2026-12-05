# nox-atlas

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Atlas](https://github.com/mburakmmm/atlas), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-atlas` exposes Atlas's overflow-checked 64-bit integer arithmetic, IEEE-754 special-value checks, and ISO-8601 timestamp parsing compiled directly to native machine code via LLVM.

## Installation

```bash
pip install nox-atlas
# or with uv
uv add nox-atlas
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_atlas

assert nox_atlas.checked_add_int64(20, 22, "ok") == 42
assert nox_atlas.checked_mul_int64(6, 7, "ok") == 42
assert nox_atlas.is_nan(float("nan")) is True
assert nox_atlas.is_inf(float("inf")) is True
ts_ms = nox_atlas.parse_datetime_ms("2026-12-01T00:00:00Z")
assert ts_ms > 0
```

## Exported API

| Function | Signature | Description |
|---|---|---|
| `checked_add_int64` | `(a: int, b: int, context_msg: str = "") -> int` | Overflow-checked 64-bit signed addition |
| `checked_mul_int64` | `(a: int, b: int, context_msg: str = "") -> int` | Overflow-checked 64-bit signed multiplication |
| `parse_datetime_ms` | `(text: str) -> int` | Parse ISO-8601 timestamp into Unix epoch milliseconds |
| `is_nan` | `(f: float) -> bool` | Return `True` if IEEE-754 float is NaN |
| `is_inf` | `(f: float) -> bool` | Return `True` if IEEE-754 float is positive or negative infinity |

## Free-Threaded CPython (`3.15t`)

`nox-atlas` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and executes concurrently across OS threads without re-enabling the GIL.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/atlas
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
