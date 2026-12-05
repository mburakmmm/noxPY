# nox-rune

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Rune](https://github.com/mburakmmm/rune), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-rune` provides fast ANSI styling, RGB/256-color sequence generation, ANSI stripping/sanitization, and Unicode character display width calculation.

## Installation

```bash
pip install nox-rune
# or with uv
uv add nox-rune
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_rune

style = nox_rune.Style(fg="red", bold=True)
assert style.is_plain() is False
styled = style.apply("hello nox")
assert nox_rune.strip_ansi(styled) == "hello nox"

rgb = nox_rune.color_rgb(255, 128, 0)
assert nox_rune.char_width("A") == 1
assert nox_rune.clamp_byte(300) == 255
```

## Exported API

| Symbol | Signature | Description |
|---|---|---|
| `Style` | `Style(fg="", bg="", bold=False, dim=False, italic=False, underline=False, reverse=False)` | Composable terminal style (`is_plain()`, `to_ansi()`, `apply(text)`) |
| `esc_code` | `() -> str` | Return ANSI escape introducer |
| `reset_code` | `() -> str` | Return SGR reset escape sequence |
| `clamp_byte` | `(val: int) -> int` | Clamp integer to `0..255` |
| `color_256` / `bg_256` | `(n: int) -> str` | Build 256-color foreground/background SGR code |
| `color_rgb` / `bg_rgb` | `(r: int, g: int, b: int) -> str` | Build truecolor RGB foreground/background SGR code |
| `hex_to_rgb` / `hex_to_bg_rgb` | `(hex_str: str) -> str` | Convert hex color (`#RRGGBB`) to SGR code |
| `strip_ansi` | `(s: str) -> str` | Strip ANSI escape sequences from text |
| `sanitize_ansi` | `(s: str) -> str` | Sanitize unsafe terminal control sequences |
| `char_width` | `(c: str) -> int` | Return terminal column width for a character |

## Free-Threaded CPython (`3.15t`)

`nox-rune` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and executes concurrently across OS threads without re-enabling the GIL.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/rune
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
