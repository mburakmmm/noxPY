# nox-feather

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Feather](https://github.com/mburakmmm/feather), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-feather` provides native query expression helpers (`JoinClause`, SQL aggregates), UUID syntax validation, and database error classification/sanitization.

## Installation

```bash
pip install nox-feather
# or with uv
uv add nox-feather
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_feather

jc = nox_feather.JoinClause(0, "users", "id", "user_id")
assert nox_feather.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
assert nox_feather.sum_col("amount") == "SUM(amount)"
assert nox_feather.count_all() == "COUNT(*)"
assert nox_feather.is_retryable_message("deadlock detected") is True
```

## Exported API

| Symbol | Signature | Description |
|---|---|---|
| `JoinClause` | `JoinClause(join_type: int, target_table: str, left_col: str, right_col: str)` | Native SQL join specification handle |
| `count_all` | `() -> str` | Build `COUNT(*)` SQL projection |
| `sum_col` | `(col: str) -> str` | Build `SUM(<col>)` SQL projection |
| `is_valid_uuid` | `(s: str) -> bool` | Validate UUID identifier format |
| `sanitize_error_message` | `(msg: str) -> str` | Strip sensitive details from database error strings |
| `is_retryable_message` | `(msg: str) -> bool` | Detect transient errors (deadlock, serialization failure, etc.) |

## Free-Threaded CPython (`3.15t`)

`nox-feather` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and runs safely across concurrent OS threads under free-threaded CPython.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/feather
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
