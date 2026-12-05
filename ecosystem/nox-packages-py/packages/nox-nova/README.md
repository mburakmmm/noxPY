# nox-nova

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Nova](https://github.com/mburakmmm/nova), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-nova` exposes Nova's case-insensitive `Headers` map, HTTP-date (IMF-fixdate / RFC 9110) parser, and content-encoding normalizer compiled natively via LLVM.

## Installation

```bash
pip install nox-nova
# or with uv
uv add nox-nova
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_nova

headers = nox_nova.Headers()
headers.set("Content-Type", "application/json")
assert headers.get("content-type") == "application/json"
assert headers.get("x-missing", default="fallback") == "fallback"
assert headers.get_opt("x-missing") is None
assert headers.has("Content-Type") is True

ts = nox_nova.parse_http_date("Tue, 01 Dec 2026 12:00:00 GMT")
assert ts > 0
assert nox_nova.normalize_encoding("GZIP") == "gzip"
```

## Exported API

| Symbol | Signature | Description |
|---|---|---|
| `Headers` | `Headers()` | Native case-insensitive HTTP header container |
| `Headers.set` | `(name: str, value: str) -> None` | Set header value |
| `Headers.set_multi` | `(name: str, values: list[str]) -> None` | Set multiple values for a header |
| `Headers.get` | `(name: str, default: str = "") -> str` | Get first header value or `default` |
| `Headers.get_opt` | `(name: str) -> str \| None` | Get first header value or `None` |
| `Headers.get_all` | `(name: str) -> list[str]` | Get all header values |
| `Headers.has` | `(name: str) -> bool` | Check header existence |
| `validate_header_entry` | `(name: str, value: str) -> None` | Validate HTTP header name & value |
| `parse_http_date` | `(s_in: str) -> int` | Parse HTTP date string into Unix seconds |
| `days_from_civil` | `(year: int, month: int, day: int) -> int` | Convert civil Y/M/D date to days since Unix epoch |
| `normalize_encoding` | `(name: str) -> str` | Normalize content-encoding identifier |

## Free-Threaded CPython (`3.15t`)

`nox-nova` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and isolates native class handles behind instance-locked synchronization for safe execution under `python3.15t`.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/nova
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
