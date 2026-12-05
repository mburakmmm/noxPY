# nox-atlas

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [atlas](https://github.com/mburakmmm/atlas).

```python
import nox_atlas

assert nox_atlas.checked_add_int64(20, 22, "ok") == 42
assert nox_atlas.checked_mul_int64(6, 7, "ok") == 42
assert nox_atlas.is_nan(float("nan")) is True
assert nox_atlas.parse_datetime_ms("2026-12-01T00:00:00Z") > 0
```
