# nox-nova

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [nova](https://github.com/mburakmmm/nova).

```python
import nox_nova

h = nox_nova.Headers()
h.set("Content-Type", "application/json")
assert h.get("content-type") == "application/json"
assert h.get("x-missing", default="fallback") == "fallback"
```
