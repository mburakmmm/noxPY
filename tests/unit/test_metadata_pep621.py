from __future__ import annotations

import email
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from noxpy.build import build_project_sdist, format_metadata_text, write_deterministic_wheel  # noqa: E402
from noxpy.config import load_pyproject  # noqa: E402


class TestMetadataPEP621(unittest.TestCase):
    def test_wheel_and_sdist_emit_full_pep621_metadata_and_readme(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "demo_pkg"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "lib.nox").write_text("@export\ndef add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
            readme_md = "# demo-pkg\n\nFull markdown description for **PyPI**.\n\n```python\nimport demo_pkg\n```\n"
            (proj / "README.md").write_text(readme_md, encoding="utf-8")
            (proj / "pyproject.toml").write_text(
                """
[build-system]
requires = ["noxpy>=0.7.0a3"]
build-backend = "noxpy.build"

[project]
name = "demo-pkg"
version = "1.2.3.post1"
description = "Demo native package"
readme = "README.md"
license = { text = "MIT" }
requires-python = ">=3.15"
authors = [{ name = "Test Author", email = "test@example.com" }]
keywords = ["nox", "free-threaded"]
classifiers = [
  "Programming Language :: Python :: 3.15",
  "License :: OSI Approved :: MIT License",
]

[project.urls]
Homepage = "https://github.com/example/demo-pkg"
Repository = "https://github.com/example/demo-pkg"

[tool.noxpy]
module-name = "demo_pkg"
source = "src/lib.nox"
""".lstrip(),
                encoding="utf-8",
            )

            cfg = load_pyproject(proj / "pyproject.toml")
            import tomllib

            py_meta = tomllib.loads((proj / "pyproject.toml").read_text(encoding="utf-8"))["project"]
            rendered = format_metadata_text(cfg, project_meta=py_meta, project_dir=proj)
            msg = email.message_from_string(rendered)
            self.assertEqual(msg["Name"], "demo-pkg")
            self.assertEqual(msg["Version"], "1.2.3.post1")
            self.assertEqual(msg["Summary"], "Demo native package")
            self.assertEqual(msg["Author-email"], "Test Author <test@example.com>")
            self.assertEqual(msg["License"], "MIT")
            self.assertEqual(msg["Keywords"], "nox,free-threaded")
            self.assertEqual(msg["Description-Content-Type"], "text/markdown")
            self.assertEqual(
                msg.get_all("Project-URL"),
                ["Homepage, https://github.com/example/demo-pkg", "Repository, https://github.com/example/demo-pkg"],
            )
            self.assertEqual(
                msg.get_all("Classifier"),
                ["Programming Language :: Python :: 3.15", "License :: OSI Approved :: MIT License"],
            )
            self.assertIn("Full markdown description for **PyPI**.", msg.get_payload())

            out_dir = Path(td) / "dist"
            whl = write_deterministic_wheel(
                out_dir,
                cfg,
                {"demo_pkg.pyi": (b"def add(a: int, b: int) -> int: ...\n", 0o644)},
                plat_tag="macosx_14_0_arm64",
                project_meta=py_meta,
                project_dir=proj,
            )
            with zipfile.ZipFile(whl) as zf:
                whl_meta = zf.read("demo_pkg-1.2.3.post1.dist-info/METADATA").decode("utf-8")
            self.assertIn("Description-Content-Type: text/markdown", whl_meta)
            self.assertIn("Full markdown description for **PyPI**.", whl_meta)

            sdist = build_project_sdist(proj, out_dir)
            with tarfile.open(sdist, "r:gz") as tf:
                pkg_info = tf.extractfile("demo_pkg-1.2.3.post1/PKG-INFO").read().decode("utf-8")
            self.assertIn("Project-URL: Homepage, https://github.com/example/demo-pkg", pkg_info)
            self.assertIn("Full markdown description for **PyPI**.", pkg_info)


if __name__ == "__main__":
    unittest.main()
