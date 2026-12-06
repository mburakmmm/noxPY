"""Phase 8G E2E: Full native ecosystem pilots for Cipher (OpenSSL EVP suite) and Prism (JPEG/WebP static codecs)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.audit import audit_wheel_archive  # noqa: E402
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
OPENSSL_CLI = shutil.which("openssl")
PKG_CONFIG = shutil.which("pkg-config")
CIPHER_REPO = ROOT.parent / "cipher"
PRISM_NATIVE = ROOT.parent / "prism" / "native"
REQUIRE_NATIVE = os.environ.get("NOXPY_REQUIRE_NATIVE") == "1"


def _run_dual_mode(wheel_path: Path, verify_script: str, *args: str) -> None:
    assert UV is not None and PY315T is not None
    with tempfile.TemporaryDirectory(prefix="noxpy-p8g-venv-") as td:
        tmp = Path(td)
        for label, py_exe, expect_gil in (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0")):
            vdir = tmp / f"venv-{label}"
            subprocess.run([UV, "venv", "--python", py_exe, str(vdir)], check=True, capture_output=True)
            vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            subprocess.run(
                [UV, "pip", "install", "--python", str(vpy), str(wheel_path)],
                check=True,
                capture_output=True,
            )
            env = os.environ.copy()
            env["PATH"] = ""
            res = subprocess.run(
                [str(vpy), "-c", verify_script, expect_gil, *args],
                env=env,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise AssertionError(
                    f"Phase 8G dual-mode check failed on {label}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                )


def _find_pkg_archive(pkg_name: str, lib_name: str) -> Path | None:
    if not PKG_CONFIG:
        return None
    probe = subprocess.run([PKG_CONFIG, "--variable=libdir", pkg_name], capture_output=True, text=True)
    if probe.returncode != 0 or not probe.stdout.strip():
        return None
    cand = Path(probe.stdout.strip()) / f"lib{lib_name}.a"
    return cand if cand.is_file() else None


def _pkg_incdir(pkg_name: str) -> Path | None:
    if not PKG_CONFIG:
        return None
    probe = subprocess.run([PKG_CONFIG, "--variable=includedir", pkg_name], capture_output=True, text=True)
    if probe.returncode != 0 or not probe.stdout.strip():
        return None
    cand = Path(probe.stdout.strip())
    return cand if cand.is_dir() else None


@unittest.skipUnless(REQUIRE_NATIVE or (NOXC is not None and UV is not None), "requires noxc and uv")
class TestPhase8gEcosystemPilots(unittest.TestCase):
    def test_cipher_full_openssl_suite_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None or OPENSSL_CLI is None:
            self.skipTest("requires noxc, uv, python3.15t, and openssl CLI")
        if not (CIPHER_REPO / ".git").is_dir() or not (CIPHER_REPO / "native" / "cipher_openssl_shim.c").is_file():
            self.skipTest(f"sibling cipher repo not present at {CIPHER_REPO}")

        cipher_sha = subprocess.check_output(
            ["git", "-C", str(CIPHER_REPO), "rev-parse", "HEAD"], text=True
        ).strip()

        with tempfile.TemporaryDirectory(prefix="noxpy-p8g-cipher-") as td:
            tmp = Path(td)
            # Generate ephemeral RSA-2048 & EC P-256 PEM keys using OpenSSL CLI
            rsa_priv = tmp / "rsa_priv.pem"
            rsa_pub = tmp / "rsa_pub.pem"
            subprocess.run(
                [OPENSSL_CLI, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa_priv)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [OPENSSL_CLI, "pkey", "-in", str(rsa_priv), "-pubout", "-out", str(rsa_pub)],
                check=True,
                capture_output=True,
            )
            ec_priv = tmp / "ec_priv.pem"
            ec_pub = tmp / "ec_pub.pem"
            subprocess.run(
                [OPENSSL_CLI, "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(ec_priv)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [OPENSSL_CLI, "pkey", "-in", str(ec_priv), "-pubout", "-out", str(ec_pub)],
                check=True,
                capture_output=True,
            )

            proj = tmp / "cipher_ossl_full"
            (proj / "src").mkdir(parents=True)
            (proj / "native").mkdir(parents=True)
            shutil.copy2(CIPHER_REPO / "native" / "cipher_openssl.h", proj / "native" / "cipher_openssl.h")
            shutil.copy2(CIPHER_REPO / "native" / "cipher_openssl_shim.c", proj / "native" / "cipher_openssl_shim.c")
            (proj / "nox.json").write_text(
                json.dumps(
                    {
                        "name": "cipher_ossl_full_pilot",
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
import cipher.openssl_provider
import cipher.jws

@export
def openssl_available() -> bool:
    return cipher.openssl_provider.is_openssl_available()

@export
def hmac_roundtrip(alg: str, secret: str, payload: str) -> bool:
    prov: cipher.openssl_provider.OpenSslCryptoProvider = cipher.openssl_provider.OpenSslCryptoProvider()
    sig: str = prov.sign_hmac(alg, secret, payload)
    return prov.verify_hmac(alg, secret, payload, sig)

@export
def asym_roundtrip(alg: str, priv: str, pub: str, payload: str) -> bool:
    prov: cipher.openssl_provider.OpenSslCryptoProvider = cipher.openssl_provider.OpenSslCryptoProvider()
    sig: str = prov.sign_asymmetric(alg, priv, payload)
    return prov.verify_asymmetric(alg, pub, payload, sig)

@export
def jws_roundtrip(alg: str, priv: str, pub: str, payload: str) -> str:
    prov: cipher.openssl_provider.OpenSslCryptoProvider = cipher.openssl_provider.OpenSslCryptoProvider()
    tok: str = cipher.jws.sign_jws(payload, alg, priv, "", "JWT", prov)
    verified: cipher.jws.VerifiedJws = cipher.jws.verify_jws(tok, pub, cipher.jws.VerificationProfile([alg]), prov)
    return verified.payload

@export
def jws_rejects_tamper(alg: str, priv: str, pub: str, payload: str) -> bool:
    prov: cipher.openssl_provider.OpenSslCryptoProvider = cipher.openssl_provider.OpenSslCryptoProvider()
    tok: str = cipher.jws.sign_jws(payload, alg, priv, "", "JWT", prov)
    bad_tok: str = tok + "x"
    try:
        cipher.jws.verify_jws(bad_tok, pub, cipher.jws.VerificationProfile([alg]), prov)
        return False
    except Exception:
        return True
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "cipher-ossl-full"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "cipher_ossl_full"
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

            expected_sym = "_PyModExport_cipher_ossl_full" if sys.platform == "darwin" else "PyModExport_cipher_ossl_full"
            self.assertEqual(wres.audit.exports, (expected_sym,))
            waud = audit_wheel_archive(wres.wheel_path)
            self.assertEqual(len(waud.extensions), 1)

            rsa_priv_txt = rsa_priv.read_text(encoding="utf-8")
            rsa_pub_txt = rsa_pub.read_text(encoding="utf-8")
            ec_priv_txt = ec_priv.read_text(encoding="utf-8")
            ec_pub_txt = ec_pub.read_text(encoding="utf-8")
            ed_seed_hex = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
            ed_pub_hex = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"

            keys_json = json.dumps(
                {
                    "rsa_priv": rsa_priv_txt,
                    "rsa_pub": rsa_pub_txt,
                    "ec_priv": ec_priv_txt,
                    "ec_pub": ec_pub_txt,
                    "ed_seed": ed_seed_hex,
                    "ed_pub": ed_pub_hex,
                }
            )

            verify = r"""
import concurrent.futures, json, os, sys, cipher_ossl_full as c
exp_gil = sys.argv[1] == "1"
keys = json.loads(sys.argv[2])
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil

if os.path.exists("/opt/homebrew/opt/openssl@4/lib/libcrypto.dylib") or os.path.exists("/opt/homebrew/opt/openssl@3/lib/libcrypto.dylib"):
    assert c.openssl_available() is True, "expected OpenSSL libcrypto to load via dlopen"

if c.openssl_available():
    secret = "k" * 64
    for alg in ("HS256", "HS384", "HS512"):
        assert c.hmac_roundtrip(alg, secret, '{"scope":"hmac"}') is True
        assert c.jws_roundtrip(alg, secret, secret, '{"jws":"ok"}') == '{"jws":"ok"}'
        assert c.jws_rejects_tamper(alg, secret, secret, '{"tamper":"check"}') is True

    pairs = [
        ("EdDSA", keys["ed_seed"], keys["ed_pub"]),
        ("RS256", keys["rsa_priv"], keys["rsa_pub"]),
        ("PS256", keys["rsa_priv"], keys["rsa_pub"]),
        ("ES256", keys["ec_priv"], keys["ec_pub"]),
    ]
    for alg, priv, pub in pairs:
        assert c.asym_roundtrip(alg, priv, pub, f"msg-{alg}") is True
        assert c.jws_roundtrip(alg, priv, pub, f'{{"alg":"{alg}"}}') == f'{{"alg":"{alg}"}}'
        assert c.jws_rejects_tamper(alg, priv, pub, f'{{"tamper":"{alg}"}}') is True

    def worker(i: int) -> int:
        assert c.hmac_roundtrip("HS384", secret, f'{{"w":{i}}}') is True
        assert c.asym_roundtrip("EdDSA", keys["ed_seed"], keys["ed_pub"], f"w-{i}") is True
        assert c.asym_roundtrip("ES256", keys["ec_priv"], keys["ec_pub"], f"w-{i}") is True
        return 1

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(worker, range(16))) == 16

assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify, keys_json)

    def test_prism_native_jpeg_and_webp_codecs_dual_mode(self) -> None:
        if NOXC is None or UV is None or PY315T is None or PKG_CONFIG is None:
            self.skipTest("requires noxc, uv, python3.15t, and pkg-config")
        if not (PRISM_NATIVE / "bindings" / "prism_native_shim.c").is_file():
            self.skipTest(f"sibling prism/native repo not present at {PRISM_NATIVE}")

        jpeg_a = _find_pkg_archive("libjpeg", "jpeg")
        webp_a = _find_pkg_archive("libwebp", "webp")
        sharpyuv_a = _find_pkg_archive("libwebp", "sharpyuv")
        jpeg_inc = _pkg_incdir("libjpeg")
        webp_inc = _pkg_incdir("libwebp")
        if not (jpeg_a and webp_a and jpeg_inc and webp_inc):
            self.skipTest("requires static libjpeg.a, libwebp.a, and headers via pkg-config")

        with tempfile.TemporaryDirectory(prefix="noxpy-p8g-prism-") as td:
            tmp = Path(td)
            proj = tmp / "prism_codecs"
            (proj / "src").mkdir(parents=True)
            (proj / "native" / "include").mkdir(parents=True)
            (proj / "native" / "bindings").mkdir(parents=True)
            (proj / "native" / "libs").mkdir(parents=True)
            (proj / "native" / "third_party_inc").mkdir(parents=True)

            shutil.copy2(PRISM_NATIVE / "include" / "prism_native_abi.h", proj / "native" / "include" / "prism_native_abi.h")
            shutil.copy2(PRISM_NATIVE / "bindings" / "prism_native_shim.c", proj / "native" / "bindings" / "prism_native_shim.c")
            shutil.copy2(jpeg_a, proj / "native" / "libs" / "libjpeg.a")
            shutil.copy2(webp_a, proj / "native" / "libs" / "libwebp.a")
            static_libs_cfg = ["native/libs/libjpeg.a", "native/libs/libwebp.a"]
            if sharpyuv_a is not None:
                shutil.copy2(sharpyuv_a, proj / "native" / "libs" / "libsharpyuv.a")
                static_libs_cfg.append("native/libs/libsharpyuv.a")

            for hdr in ("jpeglib.h", "jconfig.h", "jmorecfg.h", "jerror.h"):
                hp = jpeg_inc / hdr
                if hp.is_file():
                    shutil.copy2(hp, proj / "native" / "third_party_inc" / hdr)
            webp_hdr_dir = webp_inc / "webp"
            if webp_hdr_dir.is_dir():
                shutil.copytree(webp_hdr_dir, proj / "native" / "third_party_inc" / "webp")

            (proj / "native" / "prism_pilot_bridge.c").write_text(
                """
#include "include/prism_native_abi.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

int64_t prism_pilot_abi_version(void) {
    return (int64_t)prism_native_abi_version();
}

int64_t prism_pilot_jpeg_roundtrip(int64_t width, int64_t height, int64_t quality) {
    if (width <= 0 || height <= 0 || width > 2048 || height > 2048) {
        return -10;
    }
    uint32_t w = (uint32_t)width;
    uint32_t h = (uint32_t)height;
    size_t len = (size_t)w * (size_t)h * 3u;
    uint8_t *pixels = (uint8_t *)malloc(len);
    if (!pixels) {
        return -11;
    }
    for (uint32_t y = 0; y < h; y++) {
        for (uint32_t x = 0; x < w; x++) {
            size_t idx = ((size_t)y * (size_t)w + (size_t)x) * 3u;
            pixels[idx + 0] = (uint8_t)((x * 7u + y) & 0xFFu);
            pixels[idx + 1] = (uint8_t)((y * 11u + 13u) & 0xFFu);
            pixels[idx + 2] = (uint8_t)(((x ^ y) * 5u) & 0xFFu);
        }
    }

    PrismNativeBuffer enc = {0};
    PrismNativeBuffer dec = {0};
    PrismNativeError err = {0};
    PrismNativeLimits lim = {4096, 4096, 4096ull * 4096ull, 64ull * 1024ull * 1024ull, 32ull * 1024ull * 1024ull, 0, 0};

    if (prism_native_jpeg_encode(pixels, len, w, h, w * 3u, 3u, (uint8_t)quality, 0u, &lim, &enc, &err) != PRISM_NATIVE_OK) {
        free(pixels);
        return -12;
    }
    if (!enc.data || enc.len < 4u || enc.data[0] != 0xFFu || enc.data[1] != 0xD8u) {
        prism_native_free_buffer(&enc);
        free(pixels);
        return -13;
    }
    int64_t enc_len = (int64_t)enc.len;
    if (prism_native_jpeg_decode(enc.data, enc.len, &lim, 1u, &dec, &err) != PRISM_NATIVE_OK) {
        prism_native_free_buffer(&enc);
        free(pixels);
        return -14;
    }
    int ok = (dec.width == w && dec.height == h && dec.channels == 3u && dec.len == len);
    prism_native_free_buffer(&dec);
    prism_native_free_buffer(&enc);
    free(pixels);
    return ok ? enc_len : -15;
}

int64_t prism_pilot_webp_roundtrip(int64_t width, int64_t height, int64_t lossless) {
    if (width <= 0 || height <= 0 || width > 2048 || height > 2048) {
        return -20;
    }
    uint32_t w = (uint32_t)width;
    uint32_t h = (uint32_t)height;
    size_t len = (size_t)w * (size_t)h * 4u;
    uint8_t *pixels = (uint8_t *)malloc(len);
    if (!pixels) {
        return -21;
    }
    for (uint32_t y = 0; y < h; y++) {
        for (uint32_t x = 0; x < w; x++) {
            size_t idx = ((size_t)y * (size_t)w + (size_t)x) * 4u;
            pixels[idx + 0] = (uint8_t)((x * 13u + 3u) & 0xFFu);
            pixels[idx + 1] = (uint8_t)((y * 17u + 9u) & 0xFFu);
            pixels[idx + 2] = (uint8_t)(((x + y) * 7u) & 0xFFu);
            pixels[idx + 3] = 255u;
        }
    }

    PrismNativeBuffer enc = {0};
    PrismNativeBuffer dec = {0};
    PrismNativeError err = {0};
    PrismNativeLimits lim = {4096, 4096, 4096ull * 4096ull, 64ull * 1024ull * 1024ull, 32ull * 1024ull * 1024ull, 0, 0};

    if (prism_native_webp_encode(pixels, len, w, h, w * 4u, 4u, 90u, lossless ? 1u : 0u, &lim, &enc, &err) != PRISM_NATIVE_OK) {
        free(pixels);
        return -22;
    }
    if (!enc.data || enc.len < 12u || memcmp(enc.data, "RIFF", 4) != 0) {
        prism_native_free_buffer(&enc);
        free(pixels);
        return -23;
    }
    int64_t enc_len = (int64_t)enc.len;
    if (prism_native_webp_decode(enc.data, enc.len, &lim, &dec, &err) != PRISM_NATIVE_OK) {
        prism_native_free_buffer(&enc);
        free(pixels);
        return -24;
    }
    int ok = (dec.width == w && dec.height == h && dec.channels == 4u && dec.len == len);
    if (ok && lossless) {
        ok = (memcmp(dec.data, pixels, len) == 0);
    }
    prism_native_free_buffer(&dec);
    prism_native_free_buffer(&enc);
    free(pixels);
    return ok ? enc_len : -25;
}
""".lstrip(),
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'extern def prism_pilot_abi_version() -> i64 from "native/prism_pilot_bridge.o"\n'
                'extern def prism_pilot_jpeg_roundtrip(width: i64, height: i64, quality: i64) -> i64 from "native/prism_pilot_bridge.o"\n'
                'extern def prism_pilot_webp_roundtrip(width: i64, height: i64, lossless: i64) -> i64 from "native/prism_pilot_bridge.o"\n\n'
                "@export\n"
                "def abi_version() -> int:\n"
                "    return int(prism_pilot_abi_version())\n\n"
                "@export\n"
                "def jpeg_roundtrip_bytes(width: int, height: int, quality: int) -> int:\n"
                "    return int(prism_pilot_jpeg_roundtrip(i64(width), i64(height), i64(quality)))\n\n"
                "@export\n"
                "def webp_roundtrip_bytes(width: int, height: int, lossless: bool) -> int:\n"
                "    flag: int = 1 if lossless else 0\n"
                "    return int(prism_pilot_webp_roundtrip(i64(width), i64(height), i64(flag)))\n",
                encoding="utf-8",
            )
            (proj / "nox.json").write_text(
                json.dumps(
                    {"name": "prism_codecs", "version": "0.1.0", "source": "c", "entry": "src/lib.nox", "requires": []},
                    indent=2,
                ),
                encoding="utf-8",
            )
            static_libs_toml = json.dumps(static_libs_cfg)
            (proj / "pyproject.toml").write_text(
                f"""
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "prism-codecs"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "prism_codecs"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true

[tool.noxpy.native]
enabled = true

[[tool.noxpy.native.components]]
name = "prism_codecs_native"
language = "c"
linkage = "static"
thread-safety = "thread-safe"
sources = ["native/bindings/prism_native_shim.c", "native/prism_pilot_bridge.c"]
include-dirs = ["native", "native/include", "native/third_party_inc"]
defines = ["PRISM_HAVE_JPEG=1", "PRISM_HAVE_WEBP=1", "PRISM_HAVE_TIFF=0"]
static-libs = {static_libs_toml}
""".lstrip(),
                encoding="utf-8",
            )

            wres = build_project_wheel(proj, tmp / "dist", release=True, use_cache=False)
            expected_sym = "_PyModExport_prism_codecs" if sys.platform == "darwin" else "PyModExport_prism_codecs"
            self.assertEqual(wres.audit.exports, (expected_sym,))
            for dep in wres.audit.dependencies:
                self.assertNotIn("/opt/homebrew", dep)
            waud = audit_wheel_archive(wres.wheel_path)
            self.assertEqual(len(waud.extensions), 1)
            self.assertEqual(waud.bundled_libs, ())

            verify = r"""
import concurrent.futures, sys, prism_codecs as p
exp_gil = sys.argv[1] == "1"
assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil

assert p.abi_version() == 1
jpg_n = p.jpeg_roundtrip_bytes(64, 48, 85)
assert jpg_n > 100, f"unexpected jpeg len: {jpg_n}"
webp_lossy_n = p.webp_roundtrip_bytes(64, 48, False)
assert webp_lossy_n > 30, f"unexpected lossy webp len: {webp_lossy_n}"
webp_lossless_n = p.webp_roundtrip_bytes(32, 32, True)
assert webp_lossless_n > 30, f"unexpected lossless webp len: {webp_lossless_n}"

def worker(i: int) -> int:
    assert p.jpeg_roundtrip_bytes(48, 48, 80) > 100
    assert p.webp_roundtrip_bytes(32, 32, True) > 30
    return 1

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    assert sum(pool.map(worker, range(16))) == 16

assert getattr(sys, "_is_gil_enabled", lambda: True)() is exp_gil
"""
            _run_dual_mode(wres.wheel_path, verify)


if __name__ == "__main__":
    unittest.main()
