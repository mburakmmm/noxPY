# nox-cipher

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [Cipher](https://github.com/mburakmmm/cipher), built with [NoxPy](https://github.com/mburakmmm/noxPY).

`nox-cipher` provides strict Base64URL and hexadecimal validation/transcoding alongside OpenSSL EVP cryptographic primitives (`HS256`, `HS384`, `HS512`, `EdDSA`, `RS256`, `PS256`, `ES256`) and compact JWS signing/verification compiled to native machine code via LLVM.

## Installation

```bash
pip install nox-cipher
# or with uv
uv add nox-cipher
```

Requires **CPython 3.15+** (supports both standard `3.15` and free-threaded `3.15t` with `GIL=False`). OpenSSL EVP operations load `libcrypto` dynamically at runtime when present (`openssl_available()`).

## Quick Start

```python
import nox_cipher

encoded = nox_cipher.encode_base64url("hello noxpy")
assert nox_cipher.decode_base64url(encoded) == "hello noxpy"

hx = nox_cipher.bytes_to_hex("AB")
assert nox_cipher.is_valid_hex(hx) is True
assert nox_cipher.hex_to_bytes(hx) == "AB"

if nox_cipher.openssl_available():
    secret = "k" * 48
    sig_hex = nox_cipher.hmac_sign_hex("HS384", secret, '{"sub":"u1"}')
    assert nox_cipher.hmac_verify_hex("HS384", secret, '{"sub":"u1"}', sig_hex) is True

    token = nox_cipher.jws_sign('{"sub":"u1"}', "HS384", secret)
    assert nox_cipher.jws_verify(token, secret, ["HS384"]) == '{"sub":"u1"}'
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
| `openssl_available` | `() -> bool` | Probe runtime OpenSSL `libcrypto` availability |
| `hmac_sign_hex` | `(alg: str, secret: str, data: str) -> str` | Sign message with `HS256`/`HS384`/`HS512` (hex digest) |
| `hmac_verify_hex` | `(alg: str, secret: str, data: str, sig_hex: str) -> bool` | Constant-time HMAC verification |
| `asym_sign_hex` | `(alg: str, private_key: str, data: str) -> str` | Sign with `EdDSA`, `RS256`, `PS256`, or `ES256` |
| `asym_verify_hex` | `(alg: str, public_key: str, data: str, sig_hex: str) -> bool` | Verify asymmetric signature (JWK/PEM/Ed25519 hex) |
| `jws_sign` | `(payload: str, alg: str, key_material: str, kid: str = "", typ: str = "JWT") -> str` | Create compact JWS via OpenSSL EVP |
| `jws_verify` | `(token: str, key_material: str, allowed_algs: list[str]) -> str` | Verify compact JWS and return payload |

## Free-Threaded CPython (`3.15t`)

`nox-cipher` declares `Py_MOD_GIL_NOT_USED` (`abi3t`) and runs all encoding, HMAC, JWS, and OpenSSL EVP routines concurrently across OS threads without re-enabling the GIL.

## Links

- **Upstream Nox Package:** https://github.com/mburakmmm/cipher
- **Distribution Monorepo:** https://github.com/mburakmmm/nox-packages-py
- **Binding Toolchain (NoxPy):** https://github.com/mburakmmm/noxPY
- **License:** MIT
