# nox-chronos

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [chronos](https://github.com/mburakmmm/chronos).

```python
import nox_chronos

cf = nox_chronos.CronField("minute", 0, 59, [True] * 60, [0, 15, 30, 45], False)
assert cf.next_at_or_after(16) == 30
ov = nox_chronos.forbid_overlap()
assert "*/15 * * * *" in nox_chronos.encode_cron_utc("*/15 * * * *")
```
