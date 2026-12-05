# nox-cipher

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Cipher](https://github.com/mburakmmm/cipher), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-cipher` provides strict, zero-dependency Base64URL and hexadecimal validation and transcoding compiled to native machine code via LLVM.

## Installation

```bash
pip install nox-cipher
# or with uv
uv add nox-cipher
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`).

## Quick Start

```python
import nox_cipher

encoded = nox_cipher.encode_base64url("hello noxpy")
assert nox_cipher.decode_base64url(encoded) == "hello noxpy"

hx = nox_cipher.bytes_to_hex("AB")
assert nox_cipher.is_valid_hex(hx) is True
assert nox_cipher.hex_to_bytes(hx) == "AB"

# Direct hex <-> Base64URL helpers
b64_from_hex = nox_cipher.encode_base64url_from_hex("4142")
assert nox_cipher.decode_base64url_hex(b64_from_hex) == "4142"
```

## Exported API

| Function | Signature | Description |
|---|---|---|
| `validate_base64url_syntax` | `(s: str) -> None` | Validate strict unpadded Base64URL syntax |
| `encode_base64url` | `(raw: str) -> str` | Encode UTF-8 text to Base64URL |
| `decode_base64url` | `(encoded: str) -> str` | Decode Base64URL back to string |
| `is_valid_hex` | `(hex_str: str) -> bool` | Return `True` if string is valid even-length hex |
| `hex_to_bytes` | `(hex_str: str) -> str` | Decode hex string |
| `bytes_to_hex` | `(raw: str) -> str` | Encode string bytes as lowercase hex |
| `encode_base64url_from_hex` | `(hex_str: str) -> str` | Transcode hex directly to Base64URL |
| `decode_base64url_hex` | `(encoded: str) -> str` | Decode Base64URL directly to lowercase hex |

## Free-Threaded CPython (`3.15t`)

`nox-cipher` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and runs all encoding/decoding routines concurrently across OS threads without re-enabling the GIL.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/cipher
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
