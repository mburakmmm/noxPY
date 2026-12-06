"""Unit and security policy tests for `noxpy.ci_templates` (Phase 7D)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.ci_templates import generate_github_publish_workflow  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402

USES_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")
SHA_PIN_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")


class TestCiTemplates(unittest.TestCase):
    def _make_proj(self, root: Path) -> None:
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "src" / "lib.nox").write_text("@export\ndef add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[project]\nname = "noxpy-demo"\nversion = "1.3.0"\nrequires-python = ">=3.15"\n'
            '[tool.noxpy]\nmodule-name = "demo"\nsource = "src/lib.nox"\n'
            '[tool.noxpy.publish]\nschema-version = 1\nenabled = true\nrepository = "pypi"\n',
            encoding="utf-8",
        )

    def test_workflow_generation_security_and_overwrite_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._make_proj(root)

            dry = generate_github_publish_workflow(root, repository="pypi", dry_run=True)
            self.assertEqual(dry["status"], "dry-run")
            wf_path = Path(dry["output_path"])
            self.assertFalse(wf_path.exists())

            written = generate_github_publish_workflow(root, repository="pypi", dry_run=False)
            self.assertEqual(written["status"], "written")
            self.assertTrue(wf_path.is_file())
            text = wf_path.read_text(encoding="utf-8")

            # Security invariants
            self.assertNotIn("pull_request", text)
            self.assertNotIn("continue-on-error: true", text)
            self.assertIn("permissions:\n  contents: read", text)
            self.assertIn("default: true", text)
            self.assertIn("cancel-in-progress: false", text)
            for job in ("preflight:", "build-matrix:", "sdist:", "aggregate:", "attest:", "registry-check:", "publish:", "verify:"):
                self.assertIn(job, text)
            for line in text.splitlines():
                m = USES_RE.match(line)
                if m:
                    self.assertRegex(m.group(1), SHA_PIN_RE)

            # Existing file protection without --force
            with self.assertRaises(NoxPyError) as ctx:
                generate_github_publish_workflow(root, repository="pypi", dry_run=False, force=False)
            self.assertEqual(ctx.exception.code, "NPY-E-CONFIG")

            # Traversal rejected
            with self.assertRaises(NoxPyError):
                generate_github_publish_workflow(root, repository="pypi", output_path="../escape.yml")

    def test_cli_init_ci_github_publish_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._make_proj(root)
            env = {**os.environ, "PYTHONPATH": str(ROOT / "python")}
            res = subprocess.run(
                [sys.executable, "-m", "noxpy", "init", str(root), "--ci", "github", "--publish", "testpypi", "--dry-run", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(res.stdout)
            self.assertEqual(data["status"], "dry-run")
            self.assertIn("https://test.pypi.org/legacy/", data["content"])

    def test_native_enabled_ci_template_adds_toolchain_audit_and_315t_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir(parents=True, exist_ok=True)
            (root / "native").mkdir(parents=True, exist_ok=True)
            (root / "native" / "shim.rs").write_text("", encoding="utf-8")
            (root / "src" / "lib.nox").write_text("@export\ndef add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
            (root / "pyproject.toml").write_text(
                '[project]\nname = "noxpy-nat"\nversion = "0.2.0"\nrequires-python = ">=3.15"\n'
                '[tool.noxpy]\nmodule-name = "natdemo"\nsource = "src/lib.nox"\n'
                '[tool.noxpy.native]\nenabled = true\n'
                '[[tool.noxpy.native.components]]\nname = "rs"\nlanguage = "rust"\nbuild-system = "cargo"\n'
                'source-dir = "native"\nthread-safety = "thread-safe"\n'
                '[tool.noxpy.publish]\nschema-version = 1\nenabled = true\nrepository = "pypi"\n',
                encoding="utf-8",
            )
            res = generate_github_publish_workflow(root, repository="pypi", dry_run=True)
            text = res["content"]
            self.assertIn("Verify required native build toolchains", text)
            self.assertIn("cargo", text)
            self.assertIn("Audit built wheel archives", text)
            self.assertIn("noxpy", text)
            self.assertIn("python-version: \"3.15t\"", text)
            self.assertIn("Verify native wheel on CPython 3.15 and 3.15t", text)
            for line in text.splitlines():
                m = USES_RE.match(line)
                if m:
                    self.assertRegex(m.group(1), SHA_PIN_RE)


if __name__ == "__main__":
    unittest.main()
