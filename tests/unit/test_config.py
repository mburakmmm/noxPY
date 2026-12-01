"""Unit tests for `noxpy.config` (`AGENTS.md` §5, §15.1)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.config import load_pyproject  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402


def _write_toml(tmp: Path, body: str) -> Path:
    p = tmp / "pyproject.toml"
    p.write_text(body, encoding="utf-8")
    return p


class TestConfig(unittest.TestCase):
    def test_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_toml(
                Path(td),
                """
[project]
name = "fast-math"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "fast_math._native"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true
generate-stubs = true
""",
            )
            cfg = load_pyproject(p)
            self.assertEqual(cfg.distribution_name, "fast-math")
            self.assertEqual(cfg.module_name, "fast_math._native")
            self.assertEqual(cfg.package_parts, ("fast_math", "_native"))
            self.assertEqual(cfg.leaf_name, "_native")
            self.assertEqual(cfg.abi, "abi3t")
            self.assertTrue(cfg.free_threaded)
            self.assertEqual(cfg.export_mode, "explicit")
            self.assertFalse(cfg.strict_export)

    def test_valid_public_export_and_specialize(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_toml(
                Path(td),
                """
[project]
name = "atlas-py"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "atlas_py"
source = "values.nox"
export = "public"
export-modules = ["errors", "stats"]
specialize = ["Series[float]=FloatSeries"]
strict-export = true
""",
            )
            cfg = load_pyproject(p)
            self.assertEqual(cfg.export_mode, "public")
            self.assertEqual(cfg.export_modules, ("errors", "stats"))
            self.assertEqual(cfg.specialize, ("Series[float]=FloatSeries",))
            self.assertTrue(cfg.strict_export)

            bad_spec = _write_toml(
                Path(td),
                """
[project]
name = "atlas-py"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "atlas_py"
source = "values.nox"
specialize = ["NotASpec"]
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(bad_spec)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

    def test_rejects_python_below_315(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_toml(
                Path(td),
                """
[project]
name = "bad"
version = "0.1.0"
requires-python = ">=3.14"

[tool.noxpy]
module-name = "bad"
source = "src/lib.nox"
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(p)
            self.assertEqual(ctx.exception.code, "NPY-E-ABI")

    def test_rejects_qbe_backend(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_toml(
                Path(td),
                """
[project]
name = "bad"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "bad"
source = "src/lib.nox"
backend = "qbe"
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(p)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

    def test_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_toml(
                Path(td),
                """
[project]
name = "bad"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "bad"
source = "../outside.nox"
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(p)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

    def test_rejects_unknown_tool_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_toml(
                Path(td),
                """
[project]
name = "bad"
version = "0.1.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "bad"
source = "src/lib.nox"
mystery = 123
""",
            )
            with self.assertRaises(NoxPyError) as ctx:
                load_pyproject(p)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

    def test_publish_config_valid_and_negative_cases(self) -> None:
        from noxpy.config import normalize_pep440

        self.assertEqual(normalize_pep440("v1.2.0a1"), "1.2.0a1")
        self.assertEqual(normalize_pep440("1.0.0rc2"), "1.0.0rc2")
        with self.assertRaises(NoxPyError):
            normalize_pep440("not-a-version")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "nox.json").write_text('{"name": "demo", "version": "1.3.0"}\n', encoding="utf-8")
            p = _write_toml(
                root,
                """
[project]
name = "noxpy-demo"
version = "1.3.0"
requires-python = ">=3.15"

[tool.noxpy]
module-name = "demo"
source = "src/lib.nox"

[tool.noxpy.publish]
schema-version = 1
enabled = true
repository = "testpypi"
trigger = "release-tag"
version-source = "nox-manifest"
nox-manifest-path = "nox.json"
require-nox-registry-release = true
required-platforms = ["macos-arm64", "linux-x86_64", "windows-x86_64"]
include-sdist = true
require-attestation = true
""",
            )
            cfg = load_pyproject(p)
            self.assertTrue(cfg.publish.enabled)
            self.assertEqual(cfg.publish.repository, "testpypi")
            self.assertEqual(cfg.publish.nox_manifest_path, "nox.json")

            for bad_snippet in [
                'unknown-field = 1\n',
                'repository = "custom"\n',
                'repository = "pypi-AgEIcHlwaS5vcmc"\n',
                'nox-manifest-path = "../nox.json"\n',
                'required-platforms = ["macos-arm64", "macos-arm64"]\n',
                'schema-version = 2\n',
            ]:
                bad_p = root / "bad_pub.toml"
                bad_p.write_text(
                    f'[project]\nname = "noxpy-demo"\nversion = "1.3.0"\nrequires-python = ">=3.15"\n'
                    f'[tool.noxpy]\nmodule-name = "demo"\nsource = "src/lib.nox"\n'
                    f'[tool.noxpy.publish]\n{bad_snippet}',
                    encoding="utf-8",
                )
                with self.assertRaises(NoxPyError) as ctx:
                    load_pyproject(bad_p)
                self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")


if __name__ == "__main__":
    unittest.main()
