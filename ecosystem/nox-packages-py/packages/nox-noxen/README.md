# nox-noxen

Native Python (`CPython 3.15+` `abi3t`, free-threaded `3.15t`) bindings for [noxen](https://github.com/mburakmmm/noxen).

```python
import nox_noxen

assert nox_noxen.is_valid_email("alice@example.org") is True
assert nox_noxen.is_valid_ipv4("192.168.1.1") is True
fe = nox_noxen.FieldError("email", "bad", "invalid email", "email", "str")
print(fe.to_json())
```
