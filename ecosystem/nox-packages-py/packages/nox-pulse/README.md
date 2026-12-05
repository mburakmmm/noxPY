# nox-pulse

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Pulse](https://github.com/mburakmmm/pulse), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-pulse` exposes native W3C `TraceId` / `SpanId` generation, deterministic `TestClock` and `SystemClock`, attribute sanitization checks, and `AttributeLimits` configuration.

## Installation

```bash
pip install nox-pulse
# or with uv
uv add nox-pulse
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_pulse

tid = nox_pulse.generate_trace_id()
sid = nox_pulse.generate_span_id()
limits = nox_pulse.default_attribute_limits()

assert nox_pulse.is_lower_hex("0123456789abcdef", 8) is True
assert nox_pulse.is_sensitive_key("authorization") is True

clock = nox_pulse.TestClock(1000, 2000)
clock.advance(500, 500)
assert clock.wall_time_ns() == 1500
assert clock.monotonic_time_ns() == 2500
```

## Exported API

| Symbol | Signature | Description |
|---|---|---|
| `TraceId` | `TraceId(value: str)` | 16-byte lowercase-hex W3C trace identifier handle |
| `SpanId` | `SpanId(value: str)` | 8-byte lowercase-hex W3C span identifier handle |
| `TestClock` | `TestClock(wall_ns: int, monotonic_ns: int)` | Deterministic clock (`wall_time_ns()`, `monotonic_time_ns()`, `advance(...)`) |
| `SystemClock` | `SystemClock()` | System wall + monotonic nanosecond clock |
| `AttributeLimits` | `AttributeLimits(max_attributes, max_key_bytes, ...)` | Attribute size/cardinality policy configuration |
| `generate_trace_id` | `() -> TraceId` | Generate a new `TraceId` |
| `generate_span_id` | `() -> SpanId` | Generate a new `SpanId` |
| `default_attribute_limits` | `() -> AttributeLimits` | Return default attribute limits |
| `is_lower_hex` | `(value: str, expected_bytes: int) -> bool` | Validate fixed-byte lowercase hex string |
| `hex_nibble` | `(byte_value: int) -> int` | Decode single ASCII hex nibble |
| `is_finite` | `(value: float) -> bool` | Check float finiteness |
| `is_sensitive_key` | `(key: str) -> bool` | Check if attribute key should be redacted |

## Free-Threaded CPython (`3.15t`)

`nox-pulse` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and isolates clock/id instances under `instance_locked` synchronization for safe `python3.15t` concurrency.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/pulse
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
