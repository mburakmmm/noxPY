# nox-feather

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [feather](https://github.com/mburakmmm/feather).

```python
import nox_feather

jc = nox_feather.JoinClause(0, "users", "id", "user_id")
assert nox_feather.is_valid_uuid("550e8400-e29b-41d4-a716-446655440000") is True
assert nox_feather.sum_col("amount") == "SUM(amount)"
```
