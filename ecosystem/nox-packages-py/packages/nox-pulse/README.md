# nox-pulse

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [pulse](https://github.com/mburakmmm/pulse).

```python
import nox_pulse

tid = nox_pulse.generate_trace_id()
clk = nox_pulse.TestClock(1000, 2000)
clk.advance(500, 500)
assert clk.wall_time_ns() == 1500
```
