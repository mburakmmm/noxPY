# nox-noxen

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Noxen](https://github.com/mburakmmm/noxen), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-noxen` compiles Noxen's strict string, date/time, network, and structured validation primitives directly to native machine code via LLVM—without requiring `noxc` or a C toolchain at runtime.

## Installation

```bash
pip install nox-noxen
# or with uv
uv add nox-noxen
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_noxen

assert nox_noxen.is_valid_email("alice@example.org") is True
assert nox_noxen.is_valid_url("https://github.com/mburakmmm/noxen") is True
assert nox_noxen.is_valid_date("2026-12-01") is True
assert nox_noxen.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
assert nox_noxen.is_valid_ipv4("192.168.1.1") is True
assert nox_noxen.is_valid_timezone("Europe/Istanbul") is True

# Batch packed newline-delimited validation
count = nox_noxen.validate_emails_packed("a@b.co\nc@d.org\ninvalid")
assert count == 2

# Structured validation error handle
err = nox_noxen.FieldError("email", "bad", "invalid email", "email", "str")
print(err.to_json())
```

## Exported API

| Symbol | Signature | Description |
|---|---|---|
| `FieldError` | `FieldError(path: str, code: str, message: str, expected: str, actual: str)` | Structured field validation error (`to_json()`, `__str__()`) |
| `is_valid_email` | `(s: str) -> bool` | Validate email address format |
| `is_valid_url` | `(s: str) -> bool` | Validate HTTP/HTTPS URL format |
| `is_valid_date` | `(s: str) -> bool` | Validate ISO-8601 calendar date (`YYYY-MM-DD`) |
| `is_valid_time` | `(s: str) -> bool` | Validate ISO-8601 time (`HH:MM:SS`) |
| `is_valid_datetime` | `(s: str) -> bool` | Validate ISO-8601 date-time string |
| `is_valid_uuid` | `(s: str) -> bool` | Validate canonical UUID string |
| `is_valid_uuid7` | `(s: str) -> bool` | Validate UUIDv7 format |
| `is_valid_ipv4` | `(s: str) -> bool` | Validate IPv4 address |
| `is_valid_timezone` | `(s: str) -> bool` | Validate IANA timezone identifier |
| `validate_emails_packed` | `(payload: str) -> int` | Count valid emails in a `\n`-delimited payload |
| `validate_uuids_packed` | `(payload: str) -> int` | Count valid UUIDs in a `\n`-delimited payload |
| `validate_ipv4s_packed` | `(payload: str) -> int` | Count valid IPv4 addresses in a `\n`-delimited payload |

## Free-Threaded CPython (`3.15t`)

`nox-noxen` declares `Py_MOD_GIL_NOT_USED` (`abi3t`), keeps module state per-interpreter, and runs stateless validator calls concurrently across OS threads without re-enabling the GIL.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/noxen
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
