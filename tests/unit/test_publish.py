"""Unit tests for Phase 7D downstream release manifest, Nox registry provenance, and mocked publishing."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from noxpy.build import write_deterministic_wheel  # noqa: E402
from noxpy.config import load_pyproject  # noqa: E402
from noxpy.errors import NoxPyError  # noqa: E402
from noxpy.publish import (  # noqa: E402
    run_publish,
    sanitize_log,
    verify_nox_registry_release,
)
from noxpy.release_manifest import (  # noqa: E402
    build_release_manifest,
    inspect_distribution_artifact,
    verify_release_manifest,
    verify_version_alignment,
)

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def _make_dummy_wheel(dist_dir: Path, cfg, plat_tag: str, abi_override: str | None = None) -> dict:
    from unittest.mock import patch

    files = {
        f"{cfg.leaf_name}.abi3t.so": (b"\x7fELFdummy", 0o755),
        f"{cfg.leaf_name}.pyi": (b"def add(a: int, b: int) -> int: ...\n", 0o644),
    }
    if abi_override in ("abi3", "abi3t"):
        with patch("noxpy.build._wheel_abi_tags", return_value=(abi_override, (f"cp315-{abi_override}-{plat_tag}",))):
            whl = write_deterministic_wheel(dist_dir, cfg, files, plat_tag=plat_tag, summary="Demo")
    else:
        with patch(
            "noxpy.build._wheel_abi_tags",
            return_value=("abi3.abi3t", (f"cp315-abi3-{plat_tag}", f"cp315-abi3t-{plat_tag}")),
        ):
            whl = write_deterministic_wheel(dist_dir, cfg, files, plat_tag=plat_tag, summary="Demo")
    info = inspect_distribution_artifact(whl)
    return {
        **info,
        "platform": "macos-arm64" if "macosx" in plat_tag else ("linux-x86_64" if "linux" in plat_tag else "windows-x86_64"),
        "python_build_abi": abi_override or "abi3.abi3t",
        "audit_status": "passed",
        "install_test_status": "passed",
        "attestation": f"att://{whl.name}",
        "source_commit": COMMIT_A,
    }


def _make_dummy_sdist(dist_dir: Path, cfg) -> dict:
    import io
    import tarfile

    dist_dir.mkdir(parents=True, exist_ok=True)
    name = f"{cfg.distribution_name.replace('-', '_')}-{cfg.version}.tar.gz"
    p = dist_dir / name
    pkg_info = f"Metadata-Version: 2.1\nName: {cfg.distribution_name}\nVersion: {cfg.version}\nRequires-Python: >=3.15\n".encode(
        "utf-8"
    )
    with tarfile.open(p, "w:gz") as tf:
        ti = tarfile.TarInfo(f"{cfg.distribution_name}-{cfg.version}/PKG-INFO")
        ti.size = len(pkg_info)
        tf.addfile(ti, io.BytesIO(pkg_info))
    info = inspect_distribution_artifact(p)
    return {
        **info,
        "audit_status": "passed",
        "install_test_status": "passed",
        "attestation": f"att://{p.name}",
        "source_commit": COMMIT_A,
    }


def _setup_publish_project(root: Path, *, enabled: bool = True, repository: str = "pypi") -> tuple[Path, object, list[dict]]:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "lib.nox").write_text("@export\ndef add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (root / "nox.json").write_text('{"name": "demo", "version": "1.3.0"}\n', encoding="utf-8")
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "noxpy-demo"\nversion = "1.3.0"\nrequires-python = ">=3.15"\n'
        f'[tool.noxpy]\nmodule-name = "demo"\nsource = "src/lib.nox"\n'
        f'[tool.noxpy.publish]\nschema-version = 1\nenabled = {"true" if enabled else "false"}\n'
        f'repository = "{repository}"\nversion-source = "nox-manifest"\n',
        encoding="utf-8",
    )
    cfg = load_pyproject(root / "pyproject.toml")
    dist = root / "dist"
    arts = [
        _make_dummy_wheel(dist, cfg, "macosx_14_0_arm64"),
        _make_dummy_wheel(dist, cfg, "manylinux_2_28_x86_64"),
        _make_dummy_wheel(dist, cfg, "win_amd64", abi_override="abi3"),
        _make_dummy_wheel(dist, cfg, "win_amd64", abi_override="abi3t"),
        _make_dummy_sdist(dist, cfg),
    ]
    manifest = build_release_manifest(
        distribution="noxpy-demo",
        version="1.3.0",
        source={
            "nox_package": "demo",
            "repository": "https://github.com/mburakmmm/demo",
            "commit": COMMIT_A,
            "tag": "v1.3.0",
            "manifest_sha256": "0" * 64,
            "lock_sha256": "1" * 64,
        },
        toolchain={"noxpy_version": "0.6.5a1", "noxc_version": "2.2.132", "host_abi": 3},
        policy={
            "target": repository,
            "required_platforms": ["macos-arm64", "linux-x86_64", "windows-x86_64"],
            "include_sdist": True,
        },
        artifacts=arts,
        evidence=[{"kind": "ci", "run_id": "12345"}],
        nox_registry_release={
            "provenance_mode": "explicit_receipt",
            "status": "published",
            "package": "demo",
            "repository": "https://github.com/mburakmmm/demo",
            "tag": "v1.3.0",
            "commit": COMMIT_A,
        },
    )
    (dist / "noxpy-release.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dist, cfg, arts


class TestPublishAndManifest(unittest.TestCase):
    def test_version_alignment_and_registry_provenance(self) -> None:
        self.assertEqual(verify_version_alignment("1.3.0", nox_manifest_version="1.3.0", release_tag="v1.3.0"), "1.3.0")
        with self.assertRaises(NoxPyError):
            verify_version_alignment("1.3.0", nox_manifest_version="1.3.1")
        with self.assertRaises(NoxPyError):
            verify_version_alignment("1.3.0", release_tag="v1.3.0a1")

        # Bare (name, version) index entry must be rejected
        with self.assertRaises(NoxPyError) as ctx:
            verify_nox_registry_release(
                {"provenance_mode": "index_only", "status": "published", "package": "demo"},
                expected_package="demo",
                expected_repo="https://github.com/mburakmmm/demo",
                expected_tag="v1.3.0",
                expected_commit=COMMIT_A,
            )
        self.assertEqual(ctx.exception.code, "NPY-E-PUBLISH-REGISTRY")

    def test_manifest_fail_closed_security_and_matrix_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dist, cfg, arts = _setup_publish_project(root)
            mpath = dist / "noxpy-release.json"
            verify_release_manifest(mpath, dist, cfg, target_repo="pypi", expected_commit=COMMIT_A, expected_tag="v1.3.0")

            # Tampered wheel bytes must fail SHA-256 check
            whl_path = dist / arts[0]["filename"]
            orig_bytes = whl_path.read_bytes()
            whl_path.write_bytes(orig_bytes + b"tamper")
            with self.assertRaises(NoxPyError) as ctx:
                verify_release_manifest(mpath, dist, cfg, target_repo="pypi")
            self.assertEqual(ctx.exception.code, "NPY-E-PUBLISH-ARTIFACT")
            whl_path.write_bytes(orig_bytes)

            # Extra unmanifested file in dist_dir must fail
            extra = dist / "rogue-1.3.0-py3-none-any.whl"
            extra.write_bytes(b"rogue")
            with self.assertRaises(NoxPyError) as ctx2:
                verify_release_manifest(mpath, dist, cfg, target_repo="pypi")
            self.assertEqual(ctx2.exception.code, "NPY-E-PUBLISH-MANIFEST")
            extra.unlink()

            # Skipped install test, missing Windows abi3t, and staging/prod mismatch must fail
            raw = json.loads(mpath.read_text(encoding="utf-8"))
            raw["policy"]["target"] = "testpypi"
            mpath.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(NoxPyError):
                verify_release_manifest(mpath, dist, cfg, target_repo="pypi")
            raw["policy"]["target"] = "pypi"

            raw["artifacts"][0]["install_test_status"] = "skipped"
            mpath.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(NoxPyError):
                verify_release_manifest(mpath, dist, cfg, target_repo="pypi")
            raw["artifacts"][0]["install_test_status"] = "passed"

            raw["artifacts"][0]["source_commit"] = COMMIT_B
            mpath.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(NoxPyError):
                verify_release_manifest(mpath, dist, cfg, target_repo="pypi")
            raw["artifacts"][0]["source_commit"] = COMMIT_A

            # Drop Windows abi3t wheel -> incomplete matrix
            win_t = [a for a in raw["artifacts"] if a.get("python_build_abi") == "abi3t"][0]
            (dist / win_t["filename"]).unlink()
            raw["artifacts"] = [a for a in raw["artifacts"] if a is not win_t]
            mpath.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(NoxPyError) as ctx3:
                verify_release_manifest(mpath, dist, cfg, target_repo="pypi")
            self.assertEqual(ctx3.exception.code, "NPY-E-PUBLISH-MATRIX")

    def test_mocked_publish_dry_run_success_conflict_partial_timeout_and_redaction(self) -> None:
        self.assertNotIn("secret123", sanitize_log("Bearer secret123 pypi-AbCdEfGhIjKl https://user:pass@example.com"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dist, _cfg, arts = _setup_publish_project(root, enabled=False)

            # Dry-run succeeds even when enabled=false and never calls upload_runner
            called = []
            res_dry = run_publish(
                root,
                repository="pypi",
                dist_dir=dist,
                dry_run=True,
                upload_runner=lambda cmd: called.append(cmd) or subprocess.CompletedProcess(cmd, 0),
            )
            self.assertEqual(res_dry["state"], "verified")
            self.assertEqual(called, [])

            # Confirm blocked when enabled=false
            with self.assertRaises(NoxPyError) as ctx:
                run_publish(root, repository="pypi", dist_dir=dist, dry_run=False, confirm=True)
            self.assertEqual(ctx.exception.code, "NPY-E-PUBLISH-DISABLED")

        with tempfile.TemporaryDirectory() as td2:
            root2 = Path(td2)
            dist2, _cfg2, arts2 = _setup_publish_project(root2, enabled=True, repository="testpypi")
            uploaded_map = {a["filename"]: a["sha256"] for a in arts2}

            # 1) Full mocked upload -> published_verified
            state_urls: list[dict] = []

            def _http_get(url: str) -> tuple[int, str]:
                if not state_urls:
                    return 404, ""
                return 200, json.dumps({"urls": [{"filename": k, "digests": {"sha256": v}} for k, v in state_urls[0].items()]})

            def _upload_ok(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                state_urls.append(uploaded_map)
                return subprocess.CompletedProcess(cmd, 0, stdout="ok pypi-SecretToken12345", stderr="")

            res_ok = run_publish(
                root2,
                repository="testpypi",
                dist_dir=dist2,
                dry_run=False,
                confirm=True,
                http_getter=_http_get,
                upload_runner=_upload_ok,
            )
            self.assertEqual(res_ok["state"], "published_verified")
            self.assertNotIn("SecretToken12345", json.dumps(res_ok))

            # 2) Partial upload + idempotent resume of only missing files
            partial_map = {arts2[0]["filename"]: arts2[0]["sha256"]}
            res_partial = run_publish(
                root2,
                repository="testpypi",
                dist_dir=dist2,
                dry_run=False,
                confirm=True,
                http_getter=lambda _u: (
                    200,
                    json.dumps({"urls": [{"filename": k, "digests": {"sha256": v}} for k, v in partial_map.items()]}),
                ),
                upload_runner=lambda cmd: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="401 Unauthorized"),
            )
            self.assertEqual(res_partial["state"], "partial")
            self.assertEqual(len(res_partial["missing_targets"]), 4)

            # 3) Timeout -> unknown
            res_timeout = run_publish(
                root2,
                repository="testpypi",
                dist_dir=dist2,
                dry_run=False,
                confirm=True,
                http_getter=lambda _u: (0, ""),
            )
            self.assertEqual(res_timeout["state"], "unknown")

            # 4) Digest conflict -> NPY-E-PUBLISH-CONFLICT
            with self.assertRaises(NoxPyError) as ctx_conf:
                run_publish(
                    root2,
                    repository="testpypi",
                    dist_dir=dist2,
                    dry_run=False,
                    confirm=True,
                    http_getter=lambda _u: (
                        200,
                        json.dumps({"urls": [{"filename": arts2[0]["filename"], "digests": {"sha256": "f" * 64}}]}),
                    ),
                )
            self.assertEqual(ctx_conf.exception.code, "NPY-E-PUBLISH-CONFLICT")


if __name__ == "__main__":
    unittest.main()
