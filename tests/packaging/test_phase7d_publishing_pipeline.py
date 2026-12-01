"""Phase 7D end-to-end packaging & publishing pipeline test with real native wheels + mocked PyPI."""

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

from noxpy.build import build_project_sdist, build_project_wheel, compute_platform_tag  # noqa: E402
from noxpy.config import load_pyproject  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402
from noxpy.publish import run_publish  # noqa: E402
from noxpy.release_manifest import build_release_manifest, inspect_distribution_artifact  # noqa: E402

NOXC = shutil.which("noxc") or str(Path.home() / ".nox-lang" / "bin" / "noxc")
UV = shutil.which("uv")
PY315T = os.environ.get("NOXPY_PYTHON_315T") or shutil.which("python3.15t")


class TestPhase7DPublishingPipeline(unittest.TestCase):
    def test_real_native_wheel_and_sdist_publish_pipeline(self) -> None:
        if not Path(NOXC).is_file() or UV is None or PY315T is None:
            if os.environ.get("NOXPY_REQUIRE_NATIVE") == "1":
                self.fail("NOXPY_REQUIRE_NATIVE=1 but noxc/uv/python3.15t not found")
            self.skipTest("requires noxc, uv, and python3.15t")

        with tempfile.TemporaryDirectory(prefix="noxpy-p7d-") as td:
            tmp = Path(td)
            proj = tmp / "pubpkg"
            (proj / "src").mkdir(parents=True)
            (proj / "nox.json").write_text('{"name": "pubpkg", "version": "0.1.0"}\n', encoding="utf-8")
            (proj / "pyproject.toml").write_text(
                '[build-system]\nrequires = ["noxpy>=0.6.5a1"]\nbuild-backend = "noxpy.build"\n\n'
                '[project]\nname = "noxpy-pubpkg"\nversion = "0.1.0"\nrequires-python = ">=3.15"\n'
                'description = "Phase 7D real native publishing pilot"\n\n'
                '[tool.noxpy]\nmodule-name = "pubpkg"\nsource = "src/lib.nox"\n'
                'export = "public"\nspecialize = ["id_gen[int]=id_i64"]\nstrict-export = true\n\n'
                '[tool.noxpy.publish]\nschema-version = 1\nenabled = true\nrepository = "testpypi"\n'
                'version-source = "nox-manifest"\nrequire-nox-registry-release = true\n'
                f'required-platforms = ["{"macos-arm64" if sys.platform == "darwin" else ("windows-x86_64" if sys.platform == "win32" else "linux-x86_64")}"]\n'
                'include-sdist = true\nrequire-attestation = true\n',
                encoding="utf-8",
            )
            (proj / "src" / "lib.nox").write_text(
                'def id_gen[T](x: T) -> T:\n'
                '    return x\n\n'
                'class PilotError(ValueError):\n'
                '    pass\n\n'
                'class Accum:\n'
                '    total: int\n'
                '    def __init__(self, start: int) -> None:\n'
                '        self.total = start\n'
                '    def add(self, n: int) -> int:\n'
                '        self.total += n\n'
                '        return self.total\n',
                encoding="utf-8",
            )

            dist_dir = tmp / "dist"
            bres = build_project_wheel(proj, dist_dir, release=True, use_cache=False)
            sdist_p = build_project_sdist(proj, dist_dir)
            cfg = load_pyproject(proj / "pyproject.toml")

            # Verify real dual-mode execution on 3.15 and 3.15t
            probe = (
                "import sys, pubpkg\n"
                "assert pubpkg.id_i64(42) == 42\n"
                "acc = pubpkg.Accum(10)\n"
                "assert acc.add(5) == 15\n"
                "assert issubclass(pubpkg.PilotError, ValueError)\n"
                "assert sys._is_gil_enabled() is (sys.argv[1] == '1')\n"
            )
            for label, py_exe, exp_gil in (("3.15", sys.executable, "1"), ("3.15t", PY315T, "0")):
                vdir = tmp / f"venv-{label}"
                subprocess.run([UV, "venv", "--quiet", "--python", py_exe, str(vdir)], check=True)
                vpy = vdir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
                subprocess.run([UV, "pip", "install", "--quiet", "--python", str(vpy), str(bres.wheel_path)], check=True)
                subprocess.run([str(vpy), "-c", probe, exp_gil], check=True)

            plat_key = "macos-arm64" if sys.platform == "darwin" else ("windows-x86_64" if sys.platform == "win32" else "linux-x86_64")
            whl_info = inspect_distribution_artifact(bres.wheel_path)
            sdist_info = inspect_distribution_artifact(sdist_p)
            commit_sha = "c" * 40
            manifest = build_release_manifest(
                distribution="noxpy-pubpkg",
                version="0.1.0",
                source={
                    "nox_package": "pubpkg",
                    "repository": "https://github.com/mburakmmm/pubpkg",
                    "commit": commit_sha,
                    "tag": "v0.1.0",
                    "manifest_sha256": "0" * 64,
                    "lock_sha256": "1" * 64,
                },
                toolchain={"noxpy_version": "0.6.5a1", "noxc_version": bres.noxc_version, "host_abi": 3},
                policy={
                    "target": "testpypi",
                    "required_platforms": [plat_key],
                    "include_sdist": True,
                },
                artifacts=[
                    {
                        **whl_info,
                        "platform": plat_key,
                        "python_build_abi": "abi3.abi3t" if sys.platform != "win32" else ("abi3t" if "abi3t" in bres.wheel_path.name else "abi3"),
                        "audit_status": "passed",
                        "install_test_status": "passed",
                        "attestation": f"att://{bres.wheel_path.name}",
                        "source_commit": commit_sha,
                    },
                    {
                        **sdist_info,
                        "audit_status": "passed",
                        "install_test_status": "passed",
                        "attestation": f"att://{sdist_p.name}",
                        "source_commit": commit_sha,
                    },
                ],
                nox_registry_release={
                    "provenance_mode": "explicit_receipt",
                    "status": "published",
                    "package": "pubpkg",
                    "repository": "https://github.com/mburakmmm/pubpkg",
                    "tag": "v0.1.0",
                    "commit": commit_sha,
                },
            )
            mpath = dist_dir / "noxpy-release.json"
            mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            dry_res = run_publish(proj, repository="testpypi", dist_dir=dist_dir, manifest_path=mpath, dry_run=True)
            self.assertEqual(dry_res["state"], "verified")

            posted: dict[str, str] = {}

            def _mock_http(_u: str) -> tuple[int, str]:
                if not posted:
                    return 404, ""
                return 200, json.dumps({"urls": [{"filename": k, "digests": {"sha256": v}} for k, v in posted.items()]})

            def _mock_upload(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                posted[bres.wheel_path.name] = whl_info["sha256"]
                posted[sdist_p.name] = sdist_info["sha256"]
                return subprocess.CompletedProcess(cmd, 0, stdout="mock uploaded", stderr="")

            pub_res = run_publish(
                proj,
                repository="testpypi",
                dist_dir=dist_dir,
                manifest_path=mpath,
                dry_run=False,
                confirm=True,
                http_getter=_mock_http,
                upload_runner=_mock_upload,
            )
            self.assertEqual(pub_res["state"], "published_verified")


if __name__ == "__main__":
    unittest.main()
