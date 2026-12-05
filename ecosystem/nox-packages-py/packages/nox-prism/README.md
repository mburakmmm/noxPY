# nox-prism

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [prism](https://github.com/mburakmmm/prism).

```python
import nox_prism

assert nox_prism.clamp_u8(300) == 255
lin = nox_prism.srgb_to_linear_channel(128)
comp = nox_prism.gif_lzw_compress([0, 1, 2, 0, 1, 2], 2)
assert nox_prism.gif_lzw_decompress(comp, 2, 6) == [0, 1, 2, 0, 1, 2]
```
