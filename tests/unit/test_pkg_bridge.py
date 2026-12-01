"""Unit tests for universal Nox package bindings (`noxpy.pkg_bridge`, `UR-016`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.config import load_pyproject  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402
from noxpy.pkg_bridge import generate_package_wrapper, inspect_nox_package  # noqa: E402


class TestPkgBridge(unittest.TestCase):
    def _make_sample_pkg(self, root: Path, *, include_unsafe_net: bool = False) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "nox.json").write_text(
            json.dumps({"name": "samplepkg", "version": "0.3.1", "source": "nox", "entry": "main.nox"}),
            encoding="utf-8",
        )
        (root / "main.nox").write_text("import core\nprint(core.add_nums(1, 2))\n", encoding="utf-8")
        net_line = "import nox.http\n" if include_unsafe_net else ""
        (root / "core.nox").write_text(
            net_line
            + """
__all__: list[str] = ["add_nums", "greet_opt", "scale_list", "gen_id", "var_bad", "Widget", "Box", "_private_fn"]

def _private_fn(x: int) -> int:
    return x

def add_nums(a: int, /, b: int = 5, *, scale: int = 1) -> int:
    return (a + b) * scale

def greet_opt(name: str | None) -> str:
    return name if name is not None else "anon"

def scale_list(xs: list[float], factor: float = 2.0) -> list[float]:
    out: list[float] = []
    for x in xs:
        out.append(x * factor)
    return out

def gen_id[T](x: T) -> T:
    return x

def var_bad(*args: int) -> int:
    return 0

class Widget:
    x: int
    def __init__(self, x: int) -> None:
        self.x = x
    def bump(self, d: int = 1) -> int:
        return self.x + d

class Box[T]:
    v: T
    def __init__(self, v: T) -> None:
        self.v = v
""",
            encoding="utf-8",
        )
        return root

    def test_inspect_compatibility_classifications_and_subinterpreter_warnings(self) -> None:
        with tempfile.TemporaryDirectory(prefix="noxpy-bridge-unit-") as td:
            pkg = self._make_sample_pkg(Path(td) / "samplepkg", include_unsafe_net=True)
            rep = inspect_nox_package(pkg, modules=["core"])
            self.assertEqual(rep["package"], "samplepkg")
            self.assertEqual(rep["version"], "0.3.1")
            self.assertIn("core", rep["modules_scanned"])
            self.assertFalse(rep["subinterpreter_safe"])
            all_unsafe = [m for vals in rep["subinterpreter_warnings"].values() for m in vals]
            self.assertIn("nox.http", all_unsafe)

            exp_names = [f["name"] for f in rep["exportable"]]
            self.assertEqual(exp_names, ["add_nums", "greet_opt", "scale_list"])
            self.assertNotIn("_private_fn", exp_names)
            add_params = rep["exportable"][0]["params"]
            self.assertEqual([p["kind"] for p in add_params], ["positional_only", "positional_or_keyword", "keyword_only"])

            exp_cls_names = [f"{c['module']}.{c['name']}" for c in rep["exportable_classes"]]
            self.assertIn("core.Widget", exp_cls_names)

            spec_symbols = [x.get("name") or x.get("symbol") for x in rep["needs_specialization"]]
            self.assertIn("gen_id", spec_symbols)
            self.assertTrue(any(s in ("core.Box", "core.Box[T]") for s in spec_symbols), spec_symbols)

            unsup_symbols = [x.get("name") or x.get("symbol") for x in rep["unsupported"]]
            self.assertIn("var_bad", unsup_symbols)

            # With --specialize, generic function becomes exportable under compiler discovery
            if rep.get("discovery_backend") == "noxc":
                rep_sp = inspect_nox_package(pkg, modules=["core"], specialize=["gen_id[int]=gen_id_i64"])
                self.assertIn("gen_id_i64", [f["name"] for f in rep_sp["exportable"]])

    def test_generate_wrapper_and_config_export_key(self) -> None:
        with tempfile.TemporaryDirectory(prefix="noxpy-bridge-gen-") as td:
            tmp = Path(td)
            pkg = self._make_sample_pkg(tmp / "samplepkg")
            out = tmp / "wrapped"
            res = generate_package_wrapper(pkg, out, module_name="sample_bridge", select=["add_nums", "scale_list"])
            self.assertEqual(res["module_name"], "sample_bridge")
            self.assertEqual(res["exported_functions"], ["add_nums", "scale_list"])

            cfg = load_pyproject(out / "pyproject.toml")
            self.assertEqual(cfg.module_name, "sample_bridge")

            lib_src = (out / "src" / "lib.nox").read_text(encoding="utf-8")
            self.assertIn("import samplepkg.core", lib_src)
            self.assertIn("@export\ndef add_nums(a: int, b: int = 5, scale: int = 1) -> int:", lib_src)
            self.assertIn("return samplepkg.core.add_nums(a, b, scale)", lib_src)
            self.assertIn("return samplepkg.core.scale_list(xs, factor)", lib_src)

            # Portable remote + multi-module + class wrapper generation
            mm_out = tmp / "wrapped_mm"
            mm_res = generate_package_wrapper(
                pkg,
                mm_out,
                module_name="sample_mm",
                repo_url="https://github.com/example/samplepkg.git",
                git_ref="deadbeef",
                multi_module=True,
                include_classes=True,
            )
            self.assertTrue(mm_res["dependency_portable"])
            self.assertEqual(mm_res["module_name"], "sample_mm._native")
            self.assertIn("Widget", mm_res["exported_classes"])
            self.assertTrue((mm_out / "python" / "sample_mm" / "__init__.py").is_file())
            self.assertTrue((mm_out / "python" / "sample_mm" / "core.py").is_file())
            mm_nox_json = json.loads((mm_out / "nox.json").read_text(encoding="utf-8"))
            self.assertEqual(mm_nox_json["requires"][0]["repo"], "https://github.com/example/samplepkg.git")
            self.assertEqual(mm_nox_json["requires"][0]["ref"], "deadbeef")

            nox_json = json.loads((out / "nox.json").read_text(encoding="utf-8"))
            self.assertEqual(nox_json["requires"][0]["alias"], "samplepkg")

            # Invalid [tool.noxpy].export MUST fail cleanly
            bad_toml = out / "bad.toml"
            bad_toml.write_text(
                (out / "pyproject.toml").read_text(encoding="utf-8").replace('export = "public"', 'export = "magic"'),
                encoding="utf-8",
            )
            with self.assertRaises(NoxPyError):
                load_pyproject(bad_toml)

    def test_cli_check_compatibility_and_init_from_package(self) -> None:
        with tempfile.TemporaryDirectory(prefix="noxpy-bridge-cli-") as td:
            tmp = Path(td)
            pkg = self._make_sample_pkg(tmp / "samplepkg")
            env = {
                **os.environ,
                "PYTHONPATH": str(ROOT / "python"),
                "PATH": "",
                "HOME": str(tmp),
                "USERPROFILE": str(tmp),
            }
            chk = subprocess.run(
                [sys.executable, "-m", "noxpy", "check", "--compatibility", str(pkg), "--modules", "core", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(chk.stdout)
            self.assertEqual(data["summary"]["exportable_count"], 3)

            out = tmp / "cli_out"
            init = subprocess.run(
                [sys.executable, "-m", "noxpy", "init", "--from-nox-package", str(pkg), "--out", str(out), "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            init_data = json.loads(init.stdout)
            self.assertEqual(init_data["distribution_name"], "noxpy-samplepkg")
            self.assertTrue((out / "src" / "lib.nox").is_file())

    def test_noxc_failure_fails_fast_instead_of_silent_regex_fallback(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="noxpy-bridge-err-") as td:
            pkg = Path(td) / "brokenpkg"
            (pkg / "src").mkdir(parents=True)
            (pkg / "nox.json").write_text('{"name": "brokenpkg", "version": "0.1.0"}\n', encoding="utf-8")
            (pkg / "src" / "broken.nox").write_text("def ok(x: int) -> int:\n    return x\n", encoding="utf-8")

            fail_res = subprocess.CompletedProcess(["noxc"], 1, stdout="", stderr="error: syntax error")
            with (
                patch("noxpy.pkg_bridge._find_noxc_optional", return_value="noxc"),
                patch("noxpy.pkg_bridge.subprocess.run", return_value=fail_res),
            ):
                with self.assertRaises(NoxPyError) as ctx:
                    inspect_nox_package(pkg, modules=["broken"])
                self.assertEqual(ctx.exception.code, "NPY-E-CODEGEN")

            bad_json_res = subprocess.CompletedProcess(["noxc"], 0, stdout="{not-json", stderr="")
            with (
                patch("noxpy.pkg_bridge._find_noxc_optional", return_value="noxc"),
                patch("noxpy.pkg_bridge.subprocess.run", return_value=bad_json_res),
            ):
                with self.assertRaises(NoxPyError) as ctx2:
                    inspect_nox_package(pkg, modules=["broken"])
                self.assertEqual(ctx2.exception.code, "NPY-E-CODEGEN")

            legacy_res = subprocess.CompletedProcess(
                ["noxc"], 1, stdout="", stderr="error: unknown flag: --public-api"
            )
            with (
                patch("noxpy.pkg_bridge._find_noxc_optional", return_value="noxc"),
                patch("noxpy.pkg_bridge.subprocess.run", return_value=legacy_res),
            ):
                rep = inspect_nox_package(pkg, modules=["broken"])
                self.assertEqual(rep["discovery_backend"], "regex_fallback")

    def test_wrapper_rewrites_qualified_class_params_returns_and_static_factories(self) -> None:
        from unittest.mock import patch
        mock_report = {
            "package": "demo",
            "version": "0.1.0",
            "package_root": "/tmp/demo",
            "git_remote": None,
            "git_rev": "abc123",
            "discovery_backend": "noxc",
            "modules_scanned": ["policy", "syntax", "core.limits"],
            "subinterpreter_safe": True,
            "subinterpreter_warnings": [],
            "intra_package_imports": [],
            "summary": {"exportable_count": 2, "exportable_class_count": 3},
            "exportable": [
                {
                    "module": "policy",
                    "name": "forbid_overlap",
                    "is_async": False,
                    "params": [],
                    "return_type": "policy.OverlapPolicy",
                },
                {
                    "module": "syntax",
                    "name": "highlight_line",
                    "is_async": False,
                    "params": [
                        {"name": "line", "type": "str", "kind": "positional_or_keyword", "default": None},
                        {"name": "theme", "type": "syntax.SyntaxTheme", "kind": "positional_or_keyword", "default": None},
                    ],
                    "return_type": "str",
                },
            ],
            "exportable_classes": [
                {
                    "module": "policy",
                    "name": "OverlapPolicy",
                    "constructor": {"params": [{"name": "kind", "type": "str", "kind": "positional_or_keyword", "default": None}]},
                    "methods": [],
                },
                {
                    "module": "syntax",
                    "name": "SyntaxTheme",
                    "constructor": {"params": []},
                    "methods": [],
                },
                {
                    "module": "core.limits",
                    "name": "ResourceLimits",
                    "constructor": None,
                    "methods": [
                        {
                            "name": "strict_server",
                            "method_kind": "staticmethod",
                            "is_async": False,
                            "params": [],
                            "return_type": "ResourceLimits",
                        }
                    ],
                },
            ],
            "exportable_exceptions": [],
            "needs_specialization": [],
            "unsupported": [],
        }
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "demo"
            src.mkdir()
            (src / "nox.json").write_text('{"name":"demo","version":"0.1.0"}\n', encoding="utf-8")
            out = tmp / "wrap"
            with patch("noxpy.pkg_bridge.inspect_nox_package", return_value=mock_report):
                generate_package_wrapper(src, out, module_name="demo_exp", include_classes=True, fetch=False)
            lib_txt = (out / "src" / "lib.nox").read_text(encoding="utf-8")
            self.assertIn("def forbid_overlap() -> OverlapPolicy:", lib_txt)
            self.assertIn("return _Raw_OverlapPolicy(demo.policy.forbid_overlap())", lib_txt)
            self.assertIn("def highlight_line(line: str, theme: SyntaxTheme) -> str:", lib_txt)
            self.assertIn("return demo.syntax.highlight_line(line, theme._inner)", lib_txt)
            self.assertIn("def strict_server() -> ResourceLimits:", lib_txt)
            self.assertIn("return _Raw_ResourceLimits(demo.core.limits.ResourceLimits.strict_server())", lib_txt)

    def test_pep440_version_normalization(self) -> None:
        from noxpy.pkg_bridge import _normalize_pep440_version

        self.assertEqual(_normalize_pep440_version("0.6.0-dev"), "0.6.0.dev0")
        self.assertEqual(_normalize_pep440_version("0.1.0-alpha2"), "0.1.0a2")
        self.assertEqual(_normalize_pep440_version("1.2.0"), "1.2.0")


if __name__ == "__main__":
    unittest.main()
