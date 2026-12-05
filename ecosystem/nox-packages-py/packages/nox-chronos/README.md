# nox-chronos

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Chronos](https://github.com/mburakmmm/chronos), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-chronos` provides native `CronField` matching/next-fire calculation, `OverlapPolicy` builders, and deterministic UTC cron job codec encoding.

## Installation

```bash
pip install nox-chronos
# or with uv
uv add nox-chronos
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_chronos

cf = nox_chronos.CronField("minute", 0, 59, [True] * 60, [0, 15, 30, 45], False)
assert cf.contains(15) is True
assert cf.first() == 0
assert cf.next_at_or_after(16) == 30

policy = nox_chronos.forbid_overlap()
assert policy is not None
cron_json = nox_chronos.encode_cron_utc("*/15 * * * *")
assert "*/15 * * * *" in cron_json
```

## Exported API

| Symbol | Signature | Description |
|---|---|---|
| `CronField` | `CronField(name, minimum, maximum, allowed, values, wildcard)` | Native cron schedule field (`contains()`, `first()`, `next_at_or_after()`) |
| `OverlapPolicy` | `OverlapPolicy(kind: str)` | Scheduler job overlap policy handle |
| `forbid_overlap` | `() -> OverlapPolicy` | Construct forbid-overlap policy |
| `queue_one_overlap` | `() -> OverlapPolicy` | Construct queue-one overlap policy |
| `encode_cron_utc` | `(expression: str) -> str` | Encode UTC cron schedule specification to JSON |

## Free-Threaded CPython (`3.15t`)

`nox-chronos` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and isolates native schedule handles under `instance_locked` synchronization for safe concurrent evaluation under `python3.15t`.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/chronos
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
