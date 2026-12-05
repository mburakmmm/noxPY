# nox-prism

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Prism](https://github.com/mburakmmm/prism), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-prism` exposes Prism's native sRGB/linear color math, GIF LZW compression/decompression, and PNG Paeth scanline predictor compiled directly to machine code via LLVM.

## Installation

```bash
pip install nox-prism
# or with uv
uv add nox-prism
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_prism

assert nox_prism.clamp_u8(300) == 255
assert nox_prism.clamp_u8(-5) == 0

lin = nox_prism.srgb_to_linear_channel(128)
assert nox_prism.linear_to_srgb_channel(lin) in (127, 128, 129)

compressed = nox_prism.gif_lzw_compress([0, 1, 2, 0, 1, 2], 2)
assert nox_prism.gif_lzw_decompress(compressed, 2, 6) == [0, 1, 2, 0, 1, 2]
assert nox_prism.paeth_predictor(10, 20, 15) == 15
```

## Exported API

| Function | Signature | Description |
|---|---|---|
| `clamp_u8` | `(val: int) -> int` | Clamp integer value to unsigned 8-bit `0..255` |
| `srgb_to_linear_channel` | `(c_u8: int) -> float` | Convert 8-bit sRGB channel to linear `[0.0, 1.0]` |
| `linear_to_srgb_channel` | `(lin: float) -> int` | Convert linear `[0.0, 1.0]` channel to 8-bit sRGB |
| `gif_lzw_compress` | `(indices: list[int], min_code_size: int) -> list[int]` | Compress GIF color-index stream with LZW |
| `gif_lzw_decompress` | `(compressed: list[int], min_code_size: int, expected_pixels: int) -> list[int]` | Decompress GIF LZW stream back to color indices |
| `paeth_predictor` | `(a: int, b: int, c: int) -> int` | Compute PNG Paeth filter predictor |

## Free-Threaded CPython (`3.15t`)

`nox-prism` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and executes color conversions and codec compression safely in parallel across OS threads without re-enabling the GIL.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/prism
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
