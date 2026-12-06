"""Unit tests for portable wheel archive auditing (`noxpy.audit.audit_wheel_archive`) and Linux ELF audit hardening."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.audit import _audit_linux, audit_wheel_archive  # noqa: E402
from noxpy.errors import DiagnosticLocation, NoxPyError  # noqa: E402


def _b64_sha256(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def _write_synthetic_wheel(
    path: Path,
    *,
    tag: str = "cp315-abi3-manylinux_2_39_x86_64",
    requires_python: str = ">=3.15",
    extra_files: dict[str, bytes] | None = None,
    tamper_record: bool = False,
) -> Path:
    di = "demo-0.1.0.dist-info"
    files: dict[str, bytes] = {
        "demo/demo.abi3t.so": b"\x7fELFdemoext",
        f"{di}/WHEEL": f"Wheel-Version: 1.0\nGenerator: noxpy\nRoot-Is-Purelib: false\nTag: {tag}\n".encode("utf-8"),
        f"{di}/METADATA": f"Metadata-Version: 2.1\nName: demo\nVersion: 0.1.0\nRequires-Python: {requires_python}\n".encode("utf-8"),
    }
    if extra_files:
        files.update(extra_files)
    rec_lines: list[str] = []
    for name in sorted(files):
        payload = files[name]
        digest = "sha256=deadbeef" if (tamper_record and name == "demo/demo.abi3t.so") else _b64_sha256(payload)
        rec_lines.append(f"{name},{digest},{len(payload)}")
    rec_lines.append(f"{di}/RECORD,,")
    files[f"{di}/RECORD"] = ("\n".join(rec_lines) + "\n").encode("utf-8")

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, payload in files.items():
            zf.writestr(name, payload)
    return path


class TestAuditWheelAndLinuxElf(unittest.TestCase):
    def test_valid_wheel_with_bundled_lib_and_cli_audit_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            whl = _write_synthetic_wheel(
                Path(td) / "demo-0.1.0-cp315-abi3.abi3t-manylinux_2_39_x86_64.whl",
                tag="cp315-abi3-manylinux_2_39_x86_64\nTag: cp315-abi3t-manylinux_2_39_x86_64",
                extra_files={"demo.libs/libprism.so": b"\x7fELFbundled"},
            )
            res = audit_wheel_archive(whl)
            self.assertEqual(res.extensions, ("demo/demo.abi3t.so",))
            self.assertEqual(res.bundled_libs, ("demo.libs/libprism.so",))
            self.assertEqual(res.requires_python, ">=3.15")

            env = {**os.environ, "PYTHONPATH": str(ROOT / "python")}
            cli = subprocess.run(
                [sys.executable, "-m", "noxpy", "audit", str(whl), "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(cli.stdout)
            self.assertEqual(payload["extensions"], ["demo/demo.abi3t.so"])
            self.assertEqual(payload["bundled_libs"], ["demo.libs/libprism.so"])

    def test_rejects_tampered_record_forbidden_noxrt_bad_tag_and_old_python(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tampered = _write_synthetic_wheel(root / "tampered.whl", tamper_record=True)
            with self.assertRaises(NoxPyError) as ctx1:
                audit_wheel_archive(tampered)
            self.assertEqual(ctx1.exception.code, "NPY-E-ABI")

            bad_rt = _write_synthetic_wheel(root / "badrt.whl", extra_files={"demo.libs/libnoxrt.so": b"bad"})
            with self.assertRaises(NoxPyError) as ctx2:
                audit_wheel_archive(bad_rt)
            self.assertEqual(ctx2.exception.code, "NPY-E-ABI")

            bad_tag = _write_synthetic_wheel(root / "badtag.whl", tag="cp314-cp314-linux_x86_64")
            with self.assertRaises(NoxPyError) as ctx3:
                audit_wheel_archive(bad_tag)
            self.assertEqual(ctx3.exception.code, "NPY-E-ABI")

            old_py = _write_synthetic_wheel(root / "oldpy.whl", requires_python=">=3.14")
            with self.assertRaises(NoxPyError) as ctx4:
                audit_wheel_archive(old_py)
            self.assertEqual(ctx4.exception.code, "NPY-E-ABI")

    def test_linux_audit_checks_not_found_and_origin_rpath(self) -> None:
        loc = DiagnosticLocation(file="/tmp/demo.abi3t.so")

        def fake_not_found(cmd: list[str], _loc: DiagnosticLocation) -> str:
            if cmd[:2] == ["nm", "-D"] and "--defined-only" in cmd:
                return "0000000000001000 T PyModExport_demo\n"
            if cmd[:2] == ["nm", "-D"]:
                return "U PyABIInfo_Check\n"
            if cmd[0] == "ldd":
                return "\tlibmissing.so.1 => not found\n"
            return ""

        with mock.patch("noxpy.audit._run_tool", side_effect=fake_not_found):
            with self.assertRaises(NoxPyError) as ctx:
                _audit_linux(Path("/tmp/demo.abi3t.so"), "PyModExport_demo", loc)
            self.assertIn("not found", str(ctx.exception))

        def fake_missing_origin(cmd: list[str], _loc: DiagnosticLocation) -> str:
            if cmd[:2] == ["nm", "-D"] and "--defined-only" in cmd:
                return "0000000000001000 T PyModExport_demo\n"
            if cmd[:2] == ["nm", "-D"]:
                return "U PyABIInfo_Check\n"
            if cmd[0] == "ldd":
                return "\tlibfoo.so => /tmp/libfoo.so (0x100)\n"
            if cmd[:2] == ["readelf", "-d"]:
                return " 0x000000000000001d (RUNPATH) Library runpath: [/tmp/bad]\n"
            return ""

        with mock.patch("noxpy.audit._run_tool", side_effect=fake_missing_origin):
            with self.assertRaises(NoxPyError) as ctx2:
                _audit_linux(
                    Path("/tmp/demo.abi3t.so"),
                    "PyModExport_demo",
                    loc,
                    allowed_bundled_libs=frozenset({"libfoo.so"}),
                )
            self.assertIn("$ORIGIN/", str(ctx2.exception))

    def test_wheel_audit_rejects_non_portable_bundled_macho_dep(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("darwin bundled Mach-O dependency audit check")
        with tempfile.TemporaryDirectory() as td:
            whl = _write_synthetic_wheel(
                Path(td) / "demo-0.1.0-cp315-abi3.abi3t-macosx_14_0_arm64.whl",
                tag="cp315-abi3-macosx_14_0_arm64\nTag: cp315-abi3t-macosx_14_0_arm64",
                extra_files={"demo.libs/libprism_native.dylib": b"\xcf\xfa\xed\xfe" + b"\x00" * 64},
            )
            fake_otool = "libprism_native.dylib:\n\t@loader_path/libprism_native.dylib\n\t/opt/homebrew/opt/jpeg-turbo/lib/libjpeg.8.dylib\n"
            with mock.patch("noxpy.audit._run_tool", return_value=fake_otool):
                with self.assertRaises(NoxPyError) as ctx:
                    audit_wheel_archive(whl)
            self.assertEqual(ctx.exception.code, "NPY-E-ABI")
            self.assertIn("non-portable", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
