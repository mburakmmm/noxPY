# nox-cipher

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [cipher](https://github.com/mburakmmm/cipher).

```python
import nox_cipher

enc = nox_cipher.encode_base64url("hello")
assert nox_cipher.decode_base64url(enc) == "hello"
```
