# nox-rune

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [rune](https://github.com/mburakmmm/rune).

```python
import nox_rune

st = nox_rune.Style(fg="red", bold=True)
styled = st.apply("hello")
assert nox_rune.strip_ansi(styled) == "hello"
```
