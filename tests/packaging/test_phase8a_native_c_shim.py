"""Phase 8A E2E: `[tool.noxpy.native]` C shim compilation, symbol isolation, and Cipher OpenSSL pilot."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.build import build_project_wheel  # noqa: E402


def _find_noxc() -> str | None:
    on_path = shutil.which("noxc")
    if on_path:
        return on_path
    home_bin = Path.home() / ".nox-lang" / "bin" / "noxc"
    if home_bin.is_file():
        return str(home_bin)
    return None


def _find_315t() -> str | None:
    candidates = [
        os.environ.get("NOXPY_PYTHON_315T", ""),
        shutil.which("python3.15t") or "",
        str(Path.home() / ".local" / "bin" / "python3.15t"),
        "/Library/Frameworks/PythonT.framework/Versions/3.15/bin/python3.15t",
    ]
    uv = shutil.which("uv")
    if uv:
        probe = subprocess.run([uv, "python", "find", "3.15t"], capture_output=True, text=True)
        if probe.returncode == 0 and probe.stdout.strip():
            candidates.append(probe.stdout.strip())
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


NOXC = _find_noxc()
UV = shutil.which("uv")
PY315T = _find_315t()
CIPHER_REPO = ROOT.parent / "cipher"
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


def _run_dual_mode(wheel_path: Path, verify_script: str) -> None:
    assert UV is not None
    if sys.platform == "win32":
        is_ft = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
        targets = (("win-ft" if is_ft else "win-gil", sys.executable, "0" if is_ft else "1"),)
    else:
        assert PY315T is not None
        targets = (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0"))
    with tempfile.TemporaryDirectory(prefix="noxpy-p8a-venv-") as td:
        tmp = Path(td)
        for label, py_exe, expect_gil in targets:
            vdir = tmp / f"venv-{label}"
            subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
            vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            subprocess.run(
                [UV, "pip", "install", "--python", str(vpy), str(wheel_path)],
                check=True,
                capture_output=True,
            )
            env = os.environ.copy()
            if sys.platform != "win32":
                env["PATH"] = ""
            res = subprocess.run([str(vpy), "-c", verify_script, expect_gil], env=env, capture_output=True, text=True)
            if res.returncode != 0:
                raise AssertionError(
                    f"Dual-mode check failed on {label}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                )


@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None), "requires noxc and uv")
class TestPhase8aNativeCShim(unittest.TestCase):
    def test_custom_c_shim_dual_mode_and_symbol_isolation(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc, uv, and python3.15t")

        with tempfile.TemporaryDirectory(prefix="noxpy-p8a-custom-") as td:
            tmp = Path(td)
            proj = tmp / "nat_math"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)

            (proj / "native" / "math_shim.h").write_text(
                "#ifndef MATH_SHIM_H\n#define MATH_SHIM_H\n#include <stdint.h>\nint64_t c_triple_add(int64_t a, int64_t b, int64_t c);\n#endif\n",
                encoding="utf-8",
            )
            (proj / "native" / "math_shim.c").write_text(
                '#include "math_shim.h"\nint64_t c_triple_add(int64_t a, int64_t b, int64_t c) {\n    return (a + b + c) * SHIM_SCALE;\n}\n',
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def c_triple_add(a: i64, b: i64, c: i64) -> i64 from "native/math_shim.o"\n\n'
                "@export\n"
                "def scaled_sum(a: int, b: int, c: int) -> int:\n"
                "    return int(c_triple_add(i64(a), i64(b), i64(c)))\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps({"name": "nat_math", "version": "0.1.0", "source": "c", "entry": "src/lib.nox", "requires": []}, indent=2),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "nat-math"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "nat_math"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "math_shim"
language = "c"
linkage = "static"
thread-safety = "thread-safe"
sources = ["native/math_shim.c"]
include-dirs = ["native"]
defines = ["SHIM_SCALE=2"]
""".lstrip(),
                encoding="utf-8",
            )

            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            self.assertEqual(len(wres.audit.exports), 1)
            expected_sym = "_PyModExport_nat_math" if sys.platform == "darwin" else "PyModExport_nat_math"
            self.assertEqual(wres.audit.exports[0], expected_sym)

            verify = r"""
import concurrent.futures, sys, nat_math
exp_gil = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
assert nat_math.scaled_sum(10, 20, 30) == 120

def worker(i: int) -> int:
    for j in range(100):
        assert nat_math.scaled_sum(i, j, 1) == (i + j + 1) * 2
    return 100

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(worker, range(8))) == 800
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify)

    def test_cipher_openssl_shim_pilot_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None:
            self.skipTest("requires noxc, uv, and python3.15t")
        if not (CIPHER_REPO / ".git").is_dir() or not (CIPHER_REPO / "native" / "cipher_openssl_shim.c").is_file():
            self.skipTest(f"sibling cipher repo not present at {CIPHER_REPO}")

        cipher_sha = subprocess.check_output(
            ["git", "-C", str(CIPHER_REPO), "rev-parse", "HEAD"], text=True
        ).strip()

        with tempfile.TemporaryDirectory(prefix="noxpy-p8a-cipher-") as td:
            tmp = Path(td)
            proj = tmp / "nox_cipher_ossl"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)
            shutil.copy2(CIPHER_REPO / "native" / "cipher_openssl.h", proj / "native" / "cipher_openssl.h")
            shutil.copy2(CIPHER_REPO / "native" / "cipher_openssl_shim.c", proj / "native" / "cipher_openssl_shim.c")
            (proj / "nox.json").write_text(
                json.dumps(
                    {
                        "name": "nox_cipher_ossl_pilot",
                        "version": "0.1.0",
                        "source": "c",
                        "entry": "src/lib.nox",
                        "requires": [
                            {
                                "alias": "cipher",
                                "repo": str(CIPHER_REPO),
                                "ref": cipher_sha,
                                "require_signed_commit": False,
                            }
                        ],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                """
import cipher.encoding
import cipher.openssl_provider
import cipher.jws

@export
def openssl_available() -> bool:
    return cipher.openssl_provider.is_openssl_available()

@export
def sign_and_verify_hs384(secret: str, payload: str) -> bool:
    prov: cipher.openssl_provider.OpenSslCryptoProvider = cipher.openssl_provider.OpenSslCryptoProvider()
    sig: str = prov.sign_hmac("HS384", secret, payload)
    return prov.verify_hmac("HS384", secret, payload, sig)

@export
def jws_roundtrip_hs256_via_openssl(secret: str, payload: str) -> str:
    prov: cipher.openssl_provider.OpenSslCryptoProvider = cipher.openssl_provider.OpenSslCryptoProvider()
    tok: str = cipher.jws.sign_jws(payload, "HS256", secret, "", "JWT", prov)
    verified: cipher.jws.VerifiedJws = cipher.jws.verify_jws(tok, secret, cipher.jws.VerificationProfile(["HS256"]), prov)
    return verified.payload
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "nox-cipher-ossl-pilot"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "nox_cipher_ossl"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "cipher_openssl"
language = "c"
linkage = "static"
thread-safety = "thread-safe"
sources = ["native/cipher_openssl_shim.c"]
include-dirs = ["native"]
""".lstrip(),
                encoding="utf-8",
            )

            subprocess.run([NOXC, "fetch"], cwd=proj, check=True, capture_output=True)
            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)

            expected_sym = "_PyModExport_nox_cipher_ossl" if sys.platform == "darwin" else "PyModExport_nox_cipher_ossl"
            self.assertEqual(wres.audit.exports, (expected_sym,))

            verify = r"""
import concurrent.futures, sys, nox_cipher_ossl
exp_gil = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil

avail = nox_cipher_ossl.openssl_available()
assert isinstance(avail, bool)
if avail:
    secret_48 = "s" * 48
    secret_32 = "k" * 32
    assert nox_cipher_ossl.sign_and_verify_hs384(secret_48, '{"sub":"u1"}') is True
    assert nox_cipher_ossl.jws_roundtrip_hs256_via_openssl(secret_32, '{"sub":"u1"}') == '{"sub":"u1"}'

    def worker(i: int) -> int:
        for _ in range(25):
            assert nox_cipher_ossl.sign_and_verify_hs384(secret_48, f'{{"w":{i}}}') is True
        return 25

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(worker, range(8))) == 200

assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify)


if __name__ == "__main__":
    unittest.main()
