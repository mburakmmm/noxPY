"""Downstream package publication orchestrator, Nox registry verification & upload adapter (Phase 7D)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .build import normalize_dist_name
from .config import load_pyproject, normalize_pep440
from .errors import DiagnosticLocation, NoxPyError
from .release_manifest import HEX40_RE, PLATFORM_REQUIRED_ABIS, verify_release_manifest, verify_version_alignment

PUBLICATION_STATES = (
    "planned",
    "built",
    "verified",
    "awaiting_approval",
    "uploading",
    "published_verified",
    "failed",
    "partial",
    "unknown",
)

PYPI_JSON_ENDPOINTS = {
    "pypi": "https://pypi.org/pypi/{dist}/{ver}/json",
    "testpypi": "https://test.pypi.org/pypi/{dist}/{ver}/json",
}
PYPI_UPLOAD_URLS = {
    "pypi": "https://upload.pypi.org/legacy/",
    "testpypi": "https://test.pypi.org/legacy/",
}

_SECRET_PATTERNS = (
    re.compile(r"pypi-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]+"),
    re.compile(r"(?i)((?:token|password|secret|api[_-]?key)\s*[=:]\s*)[^\s,;\"']+"),
    re.compile(r"(https?://)[^/@\s]+@"),
)


def sanitize_log(text: str) -> str:
    """Redact tokens, passwords, and URL userinfo from diagnostic output."""
    out = text
    out = _SECRET_PATTERNS[0].sub("pypi-[REDACTED]", out)
    out = _SECRET_PATTERNS[1].sub(r"\1[REDACTED]", out)
    out = _SECRET_PATTERNS[2].sub(r"\1[REDACTED]", out)
    out = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]@", out)
    return out


def verify_nox_registry_release(
    receipt: dict[str, Any] | None,
    *,
    expected_package: str,
    expected_repo: str,
    expected_tag: str,
    expected_commit: str,
) -> dict[str, Any]:
    """Verify Nox registry release identity; rejects bare `(name, version)` index presence."""
    if not isinstance(receipt, dict):
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            "Nox registry release verification required, but no registry receipt was provided",
        )
    mode = str(receipt.get("provenance_mode") or "")
    if mode not in ("explicit_receipt", "index_plus_git_tag"):
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            "Nox registry index entry alone does not prove immutable commit provenance; "
            "require 'explicit_receipt' or 'index_plus_git_tag'",
        )
    if receipt.get("status") != "published":
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            f"Nox registry release is not published (status={receipt.get('status')!r})",
        )
    pkg = str(receipt.get("package") or "")
    repo = str(receipt.get("repository") or "").rstrip("/").removesuffix(".git")
    exp_repo = expected_repo.rstrip("/").removesuffix(".git")
    tag = str(receipt.get("tag") or "")
    commit = str(receipt.get("commit") or "")
    if pkg != expected_package:
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            f"Nox registry package mismatch: {pkg!r} != {expected_package!r}",
        )
    if repo != exp_repo:
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            f"Nox registry repository mismatch: {repo!r} != {exp_repo!r}",
        )
    if tag != expected_tag:
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            f"Nox registry tag mismatch: {tag!r} != {expected_tag!r}",
        )
    if not HEX40_RE.match(commit) or commit != expected_commit:
        raise NoxPyError(
            "NPY-E-PUBLISH-REGISTRY",
            f"Nox registry commit mismatch: {commit!r} != {expected_commit!r}",
        )
    return dict(receipt)


def _default_http_get(url: str, timeout: float = 10.0) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), ""
    except Exception:
        return 0, ""


def query_pypi_release_digests(
    repository: str,
    distribution: str,
    version: str,
    *,
    http_getter: Callable[[str], tuple[int, str]] | None = None,
) -> tuple[str, dict[str, str]]:
    """Query PyPI/TestPyPI JSON API for existing `{filename: sha256}` digests."""
    tmpl = PYPI_JSON_ENDPOINTS.get(repository)
    if not tmpl:
        raise NoxPyError("NPY-E-CONFIG", f"Unsupported registry {repository!r}")
    url = tmpl.format(dist=normalize_dist_name(distribution), ver=normalize_pep440(version))
    getter = http_getter or (lambda u: _default_http_get(u))
    try:
        status, body = getter(url)
    except Exception:
        return "unknown", {}
    if status == 404:
        return "not_found", {}
    if status != 200:
        return "unknown", {}
    try:
        payload = json.loads(body)
        urls = payload.get("urls") or []
        digests: dict[str, str] = {}
        for item in urls:
            fn = item.get("filename")
            sha = (item.get("digests") or {}).get("sha256")
            if isinstance(fn, str) and isinstance(sha, str):
                digests[fn] = sha
        return "found", digests
    except Exception:
        return "unknown", {}


def _find_upload_tool(preferred: str = "auto") -> str:
    if preferred not in ("auto", "uv", "twine"):
        raise NoxPyError("NPY-E-CONFIG", f"Unsupported upload tool {preferred!r}; expected 'auto', 'uv', or 'twine'")
    order = ["uv", "twine"] if preferred == "auto" else [preferred]
    for cand in order:
        exe = shutil.which(cand)
        if exe:
            return cand
    raise NoxPyError(
        "NPY-E-PUBLISH-TOOL",
        f"No supported upload tool found on PATH (tried {', '.join(order)}). "
        "Install `uv` or `twine`, or use PyPI Trusted Publishing in GitHub Actions.",
    )


def _default_upload_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True)


def run_publish(
    project_dir: str | Path,
    *,
    repository: str,
    dist_dir: str | Path | None = None,
    manifest_path: str | Path | None = None,
    dry_run: bool = True,
    confirm: bool = False,
    tool: str = "auto",
    expected_commit: str | None = None,
    expected_tag: str | None = None,
    http_getter: Callable[[str], tuple[int, str]] | None = None,
    upload_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Plan, verify, or execute an authorized downstream PyPI/TestPyPI publication."""
    if dry_run and confirm:
        raise NoxPyError("NPY-E-CONFIG", "--dry-run and --confirm are mutually exclusive")
    if repository not in PYPI_JSON_ENDPOINTS:
        raise NoxPyError("NPY-E-CONFIG", f"Unsupported publish target {repository!r}; expected 'pypi' or 'testpypi'")

    proj_root = Path(project_dir).resolve()
    pyproject_path = proj_root / "pyproject.toml"
    cfg = load_pyproject(pyproject_path)
    loc = DiagnosticLocation(file=str(pyproject_path))

    if cfg.publish.repository != repository:
        raise NoxPyError(
            "NPY-E-PUBLISH-POLICY",
            f"Target registry {repository!r} does not match configured [tool.noxpy.publish].repository={cfg.publish.repository!r}",
            location=loc,
        )

    nox_manifest_ver: str | None = None
    if cfg.publish.version_source == "nox-manifest":
        nox_json_path = proj_root / (cfg.publish.nox_manifest_path or "nox.json")
        if nox_json_path.is_file():
            try:
                nox_meta = json.loads(nox_json_path.read_text(encoding="utf-8"))
                if isinstance(nox_meta, dict) and isinstance(nox_meta.get("version"), str):
                    nox_manifest_ver = nox_meta["version"]
            except json.JSONDecodeError as exc:
                raise NoxPyError("NPY-E-CONFIG", f"Invalid nox.json: {exc}", location=loc) from exc

    canon_ver = verify_version_alignment(
        cfg.version,
        nox_manifest_version=nox_manifest_ver,
        release_tag=expected_tag,
        loc=loc,
    )
    norm_dist = normalize_dist_name(cfg.distribution_name)

    resolved_dist = Path(dist_dir).resolve() if dist_dir is not None else (proj_root / "dist")
    resolved_manifest = (
        Path(manifest_path).resolve() if manifest_path is not None else (resolved_dist / "noxpy-release.json")
    )

    if dry_run:
        if not resolved_manifest.is_file():
            expected_targets = [
                f"{p}:{a}"
                for p in cfg.publish.required_platforms
                for a in PLATFORM_REQUIRED_ABIS.get(p, ("abi3.abi3t",))
            ]
            if cfg.publish.include_sdist:
                expected_targets.append("sdist")
            return {
                "schema_version": 1,
                "mode": "dry-run",
                "state": "planned",
                "target": repository,
                "distribution": norm_dist,
                "version": canon_ver,
                "source_commit": expected_commit,
                "artifacts": [],
                "missing_targets": expected_targets,
                "gates": {"opt_in_enabled": cfg.publish.enabled, "manifest_present": False},
                "diagnostics": ["dry-run plan only; no release manifest or network upload executed"],
                "registry_receipt": None,
            }

        manifest_data = verify_release_manifest(
            resolved_manifest,
            resolved_dist,
            cfg,
            target_repo=repository,
            expected_commit=expected_commit,
            expected_tag=expected_tag,
            require_complete_matrix=True,
        )
        reg_receipt = manifest_data.get("nox_registry_release")
        if cfg.publish.require_nox_registry_release:
            verify_nox_registry_release(
                reg_receipt,
                expected_package=str(manifest_data["source"].get("nox_package") or ""),
                expected_repo=str(manifest_data["source"].get("repository") or ""),
                expected_tag=str(manifest_data["source"].get("tag") or ""),
                expected_commit=str(manifest_data["source"].get("commit") or ""),
            )
        return {
            "schema_version": 1,
            "mode": "dry-run",
            "state": "verified",
            "target": repository,
            "distribution": norm_dist,
            "version": canon_ver,
            "source_commit": manifest_data["source"]["commit"],
            "artifacts": [
                {"filename": a["filename"], "sha256": a["sha256"], "size": a["size"]}
                for a in manifest_data["artifacts"]
            ],
            "missing_targets": [],
            "gates": {"opt_in_enabled": cfg.publish.enabled, "manifest_verified": True},
            "diagnostics": ["dry-run verification passed; no network upload executed"],
            "registry_receipt": reg_receipt,
        }

    # Live/mocked authorized upload (--confirm)
    if not cfg.publish.enabled:
        raise NoxPyError(
            "NPY-E-PUBLISH-DISABLED",
            "[tool.noxpy.publish].enabled is false; explicit opt-in is required before publishing",
            location=loc,
        )
    if not resolved_dist.is_dir() or not resolved_manifest.is_file():
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Both dist_dir ({resolved_dist}) and manifest ({resolved_manifest}) must exist for --confirm",
            location=loc,
        )

    manifest_data = verify_release_manifest(
        resolved_manifest,
        resolved_dist,
        cfg,
        target_repo=repository,
        expected_commit=expected_commit,
        expected_tag=expected_tag,
        require_complete_matrix=True,
    )
    reg_receipt = manifest_data.get("nox_registry_release")
    if cfg.publish.require_nox_registry_release:
        verify_nox_registry_release(
            reg_receipt,
            expected_package=str(manifest_data["source"].get("nox_package") or ""),
            expected_repo=str(manifest_data["source"].get("repository") or ""),
            expected_tag=str(manifest_data["source"].get("tag") or ""),
            expected_commit=str(manifest_data["source"].get("commit") or ""),
        )

    pre_status, existing_digests = query_pypi_release_digests(
        repository, norm_dist, canon_ver, http_getter=http_getter
    )
    if pre_status == "unknown":
        return {
            "schema_version": 1,
            "mode": "confirm",
            "state": "unknown",
            "target": repository,
            "distribution": norm_dist,
            "version": canon_ver,
            "source_commit": manifest_data["source"]["commit"],
            "artifacts": manifest_data["artifacts"],
            "missing_targets": [a["filename"] for a in manifest_data["artifacts"]],
            "gates": {"manifest_verified": True, "preflight_query": "unknown"},
            "diagnostics": ["Registry preflight query failed/timed out; publication state is unknown"],
            "registry_receipt": reg_receipt,
        }

    to_upload: list[dict[str, Any]] = []
    already_present: list[str] = []
    for art in manifest_data["artifacts"]:
        fn = art["filename"]
        sha = art["sha256"]
        if fn in existing_digests:
            if existing_digests[fn] != sha:
                raise NoxPyError(
                    "NPY-E-PUBLISH-CONFLICT",
                    f"Registry already has {fn!r} with conflicting SHA-256 ({existing_digests[fn]} != {sha})",
                    location=loc,
                )
            already_present.append(fn)
        else:
            to_upload.append(art)

    if not to_upload:
        return {
            "schema_version": 1,
            "mode": "confirm",
            "state": "published_verified",
            "target": repository,
            "distribution": norm_dist,
            "version": canon_ver,
            "source_commit": manifest_data["source"]["commit"],
            "artifacts": [
                {"filename": a["filename"], "sha256": a["sha256"], "size": a["size"]}
                for a in manifest_data["artifacts"]
            ],
            "missing_targets": [],
            "gates": {"manifest_verified": True, "already_present_verified": already_present},
            "diagnostics": ["All approved artifacts already present on registry with exact matching SHA-256"],
            "registry_receipt": reg_receipt,
        }

    tool_name = tool if (upload_runner is not None and tool != "auto") else _find_upload_tool(tool) if upload_runner is None else "uv"
    upload_files = [str(resolved_dist / a["filename"]) for a in to_upload]
    if tool_name == "uv":
        cmd = ["uv", "publish", "--publish-url", PYPI_UPLOAD_URLS[repository], *upload_files]
    else:
        cmd = ["twine", "upload", "--repository-url", PYPI_UPLOAD_URLS[repository], *upload_files]

    runner = upload_runner or _default_upload_runner
    res = runner(cmd)
    diag_out = sanitize_log(((res.stderr or "") + "\n" + (res.stdout or "")).strip())

    post_status, post_digests = query_pypi_release_digests(
        repository, norm_dist, canon_ver, http_getter=http_getter
    )
    if post_status == "unknown":
        return {
            "schema_version": 1,
            "mode": "confirm",
            "state": "unknown",
            "target": repository,
            "distribution": norm_dist,
            "version": canon_ver,
            "source_commit": manifest_data["source"]["commit"],
            "artifacts": [
                {"filename": a["filename"], "sha256": a["sha256"], "size": a["size"]}
                for a in manifest_data["artifacts"]
            ],
            "missing_targets": [],
            "gates": {"manifest_verified": True, "upload_returncode": res.returncode},
            "diagnostics": [diag_out or "Post-upload verification timed out; publication state is unknown"],
            "registry_receipt": reg_receipt,
        }

    missing_after: list[str] = []
    for art in manifest_data["artifacts"]:
        fn = art["filename"]
        if fn not in post_digests:
            missing_after.append(fn)
        elif post_digests[fn] != art["sha256"]:
            raise NoxPyError(
                "NPY-E-PUBLISH-CONFLICT",
                f"Post-upload digest mismatch for {fn!r}: {post_digests[fn]} != {art['sha256']}",
                location=loc,
            )

    if res.returncode == 0 and not missing_after:
        final_state = "published_verified"
    elif len(missing_after) < len(manifest_data["artifacts"]):
        final_state = "partial"
    else:
        final_state = "failed"

    return {
        "schema_version": 1,
        "mode": "confirm",
        "state": final_state,
        "target": repository,
        "distribution": norm_dist,
        "version": canon_ver,
        "source_commit": manifest_data["source"]["commit"],
        "artifacts": [
            {"filename": a["filename"], "sha256": a["sha256"], "size": a["size"]}
            for a in manifest_data["artifacts"]
        ],
        "missing_targets": missing_after,
        "gates": {"manifest_verified": True, "upload_returncode": res.returncode},
        "diagnostics": [diag_out] if diag_out else [],
        "registry_receipt": reg_receipt,
    }
