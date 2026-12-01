"""Downstream package release manifest (`noxpy-release.json`) builder & fail-closed verifier (Phase 7D)."""

from __future__ import annotations

import hashlib
import json
import re
import tarfile
import zipfile
from pathlib import Path
from typing import Any

from .build import normalize_dist_name
from .config import NoxPyProjectConfig, normalize_pep440
from .errors import DiagnosticLocation, NoxPyError

RELEASE_MANIFEST_SCHEMA_VERSION = 1
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

PLATFORM_REQUIRED_ABIS: dict[str, tuple[str, ...]] = {
    "macos-arm64": ("abi3.abi3t",),
    "macos-x86_64": ("abi3.abi3t",),
    "linux-x86_64": ("abi3.abi3t",),
    "linux-aarch64": ("abi3.abi3t",),
    "windows-x86_64": ("abi3", "abi3t"),
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_version_alignment(
    pyproject_version: str,
    *,
    nox_manifest_version: str | None = None,
    release_tag: str | None = None,
    loc: DiagnosticLocation | None = None,
) -> str:
    """Verify PEP 440 canonical equality across `pyproject.toml`, `nox.json`, and git tag."""
    canon_py = normalize_pep440(pyproject_version, loc)
    if nox_manifest_version is not None:
        canon_nox = normalize_pep440(nox_manifest_version, loc)
        if canon_nox != canon_py:
            raise NoxPyError(
                "NPY-E-PUBLISH-VERSION",
                f"Version mismatch: pyproject.toml={canon_py!r} != nox.json={canon_nox!r}",
                location=loc,
            )
    if release_tag is not None:
        tag_str = release_tag.strip()
        if not tag_str.startswith("v"):
            raise NoxPyError(
                "NPY-E-PUBLISH-VERSION",
                f"Release tag {release_tag!r} must start with 'v'",
                location=loc,
            )
        canon_tag = normalize_pep440(tag_str[1:], loc)
        if canon_tag != canon_py:
            raise NoxPyError(
                "NPY-E-PUBLISH-VERSION",
                f"Version mismatch: pyproject.toml={canon_py!r} != release tag={release_tag!r} ({canon_tag!r})",
                location=loc,
            )
    return canon_py


def inspect_distribution_artifact(path: Path) -> dict[str, Any]:
    """Inspect a built `.whl` or `.tar.gz` sdist and extract canonical packaging metadata."""
    if not path.is_file():
        raise NoxPyError("NPY-E-PUBLISH-ARTIFACT", f"Artifact not found: {path}")
    name = path.name
    size = path.stat().st_size
    sha256 = _sha256_file(path)

    if name.endswith(".whl"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = zf.namelist()
                meta_members = [n for n in names if n.endswith(".dist-info/METADATA")]
                wheel_members = [n for n in names if n.endswith(".dist-info/WHEEL")]
                if len(meta_members) != 1 or len(wheel_members) != 1:
                    raise NoxPyError(
                        "NPY-E-PUBLISH-ARTIFACT",
                        f"Malformed wheel {name}: expected single METADATA and WHEEL entries",
                    )
                meta_txt = zf.read(meta_members[0]).decode("utf-8")
                wheel_txt = zf.read(wheel_members[0]).decode("utf-8")
        except zipfile.BadZipFile as exc:
            raise NoxPyError("NPY-E-PUBLISH-ARTIFACT", f"Corrupt wheel archive {name}: {exc}") from exc

        dist_name = ""
        ver = ""
        req_py = ""
        for line in meta_txt.splitlines():
            if line.startswith("Name: "):
                dist_name = line.split(": ", 1)[1].strip()
            elif line.startswith("Version: "):
                ver = line.split(": ", 1)[1].strip()
            elif line.startswith("Requires-Python: "):
                req_py = line.split(": ", 1)[1].strip()
        tags = [line.split(": ", 1)[1].strip() for line in wheel_txt.splitlines() if line.startswith("Tag: ")]
        if "3.15" not in req_py:
            raise NoxPyError(
                "NPY-E-ABI",
                f"Wheel {name} Requires-Python must target >=3.15, got {req_py!r}",
            )
        return {
            "kind": "wheel",
            "filename": name,
            "size": size,
            "sha256": sha256,
            "distribution": normalize_dist_name(dist_name),
            "version": normalize_pep440(ver),
            "tags": tags,
        }

    if name.endswith(".tar.gz"):
        try:
            with tarfile.open(path, "r:gz") as tf:
                pkg_info_members = [m for m in tf.getmembers() if m.name.endswith("/PKG-INFO")]
                if len(pkg_info_members) != 1:
                    raise NoxPyError(
                        "NPY-E-PUBLISH-ARTIFACT",
                        f"Malformed sdist {name}: expected single PKG-INFO entry",
                    )
                fobj = tf.extractfile(pkg_info_members[0])
                pkg_txt = fobj.read().decode("utf-8") if fobj is not None else ""
        except tarfile.TarError as exc:
            raise NoxPyError("NPY-E-PUBLISH-ARTIFACT", f"Corrupt sdist archive {name}: {exc}") from exc

        dist_name = ""
        ver = ""
        for line in pkg_txt.splitlines():
            if line.startswith("Name: "):
                dist_name = line.split(": ", 1)[1].strip()
            elif line.startswith("Version: "):
                ver = line.split(": ", 1)[1].strip()
        return {
            "kind": "sdist",
            "filename": name,
            "size": size,
            "sha256": sha256,
            "distribution": normalize_dist_name(dist_name),
            "version": normalize_pep440(ver),
            "tags": [],
        }

    raise NoxPyError("NPY-E-PUBLISH-ARTIFACT", f"Unsupported distribution artifact extension: {name}")


def _resolve_safe_dist_file(dist_dir: Path, rel_name: str, loc: DiagnosticLocation) -> Path:
    if not isinstance(rel_name, str) or not rel_name or "/" in rel_name or "\\" in rel_name or rel_name in (".", ".."):
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Artifact filename must be a single relative segment inside dist_dir, got {rel_name!r}",
            location=loc,
        )
    cand = dist_dir / rel_name
    if cand.is_symlink():
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Symlink escape rejected for artifact {rel_name!r}",
            location=loc,
        )
    dist_resolved = dist_dir.resolve()
    cand_resolved = cand.resolve()
    if cand_resolved.parent != dist_resolved:
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Artifact path escapes dist_dir: {rel_name!r}",
            location=loc,
        )
    return cand


def build_release_manifest(
    *,
    distribution: str,
    version: str,
    source: dict[str, Any],
    toolchain: dict[str, Any],
    policy: dict[str, Any],
    artifacts: list[dict[str, Any]],
    evidence: list[dict[str, Any]] | None = None,
    nox_registry_release: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a deterministic schema-v1 downstream `noxpy-release.json` payload."""
    return {
        "schema_version": RELEASE_MANIFEST_SCHEMA_VERSION,
        "distribution": normalize_dist_name(distribution),
        "version": normalize_pep440(version),
        "source": dict(source),
        "toolchain": dict(toolchain),
        "policy": dict(policy),
        "artifacts": list(artifacts),
        "evidence": list(evidence or []),
        "nox_registry_release": dict(nox_registry_release) if nox_registry_release is not None else None,
    }


def verify_release_manifest(
    manifest_path: Path,
    dist_dir: Path,
    cfg: NoxPyProjectConfig,
    *,
    target_repo: str,
    expected_commit: str | None = None,
    expected_tag: str | None = None,
    require_complete_matrix: bool = True,
) -> dict[str, Any]:
    """Fail-closed verification of `noxpy-release.json` against `dist_dir` and `pyproject.toml`."""
    loc = DiagnosticLocation(file=str(manifest_path))
    if not manifest_path.is_file():
        raise NoxPyError("NPY-E-PUBLISH-MANIFEST", f"Release manifest not found: {manifest_path}", location=loc)
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise NoxPyError("NPY-E-PUBLISH-MANIFEST", f"Invalid release manifest JSON: {exc}", location=loc) from exc

    if not isinstance(data, dict) or data.get("schema_version") != RELEASE_MANIFEST_SCHEMA_VERSION:
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Unsupported release manifest schema_version (expected {RELEASE_MANIFEST_SCHEMA_VERSION})",
            location=loc,
        )

    expected_dist = normalize_dist_name(cfg.distribution_name)
    manifest_dist = normalize_dist_name(str(data.get("distribution") or ""))
    if manifest_dist != expected_dist:
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Distribution mismatch: manifest={manifest_dist!r} != pyproject={expected_dist!r}",
            location=loc,
        )

    manifest_ver = verify_version_alignment(
        cfg.version,
        nox_manifest_version=str(data.get("version") or ""),
        release_tag=expected_tag,
        loc=loc,
    )

    policy = data.get("policy")
    if not isinstance(policy, dict) or policy.get("target") != target_repo:
        raise NoxPyError(
            "NPY-E-PUBLISH-POLICY",
            f"Staging/production isolation mismatch: manifest target={policy.get('target') if isinstance(policy, dict) else None!r} != {target_repo!r}",
            location=loc,
        )

    src = data.get("source")
    if not isinstance(src, dict):
        raise NoxPyError("NPY-E-PUBLISH-MANIFEST", "Release manifest missing 'source' object", location=loc)
    commit = str(src.get("commit") or "")
    if not HEX40_RE.match(commit):
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Source commit must be a 40-hex immutable SHA, got {commit!r}",
            location=loc,
        )
    if expected_commit is not None and commit != expected_commit:
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Source commit mismatch: manifest={commit!r} != expected={expected_commit!r}",
            location=loc,
        )
    tag = str(src.get("tag") or "")
    if expected_tag is not None and tag != expected_tag:
        raise NoxPyError(
            "NPY-E-PUBLISH-MANIFEST",
            f"Source tag mismatch: manifest={tag!r} != expected={expected_tag!r}",
            location=loc,
        )
    if tag:
        verify_version_alignment(cfg.version, release_tag=tag, loc=loc)

    artifacts = data.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise NoxPyError("NPY-E-PUBLISH-MANIFEST", "Release manifest must contain a non-empty artifacts list", location=loc)

    seen_filenames: set[str] = set()
    seen_wheel_tags: set[str] = set()
    seen_platform_abis: dict[str, set[str]] = {}
    has_sdist = False

    for art in artifacts:
        if not isinstance(art, dict):
            raise NoxPyError("NPY-E-PUBLISH-MANIFEST", "Artifact entry must be a JSON object", location=loc)
        fname = str(art.get("filename") or "")
        if fname in seen_filenames:
            raise NoxPyError("NPY-E-PUBLISH-MANIFEST", f"Duplicate artifact filename: {fname!r}", location=loc)
        seen_filenames.add(fname)

        art_commit = art.get("source_commit")
        if art_commit is not None and art_commit != commit:
            raise NoxPyError(
                "NPY-E-PUBLISH-MANIFEST",
                f"Mixed source commit in artifact {fname!r}: {art_commit!r} != {commit!r}",
                location=loc,
            )

        if art.get("audit_status") != "passed":
            raise NoxPyError(
                "NPY-E-PUBLISH-GATE",
                f"Artifact {fname!r} audit_status must be 'passed', got {art.get('audit_status')!r}",
                location=loc,
            )
        if art.get("install_test_status") != "passed":
            raise NoxPyError(
                "NPY-E-PUBLISH-GATE",
                f"Artifact {fname!r} install_test_status must be 'passed', got {art.get('install_test_status')!r}",
                location=loc,
            )
        if cfg.publish.require_attestation and not art.get("attestation"):
            raise NoxPyError(
                "NPY-E-PUBLISH-GATE",
                f"Artifact {fname!r} missing required attestation reference",
                location=loc,
            )

        fpath = _resolve_safe_dist_file(dist_dir, fname, loc)
        inspected = inspect_distribution_artifact(fpath)
        if inspected["distribution"] != expected_dist or inspected["version"] != manifest_ver:
            raise NoxPyError(
                "NPY-E-PUBLISH-ARTIFACT",
                f"Artifact {fname!r} metadata ({inspected['distribution']}=={inspected['version']}) "
                f"does not match {expected_dist}=={manifest_ver}",
                location=loc,
            )
        if art.get("size") != inspected["size"]:
            raise NoxPyError(
                "NPY-E-PUBLISH-ARTIFACT",
                f"Artifact {fname!r} byte size mismatch: manifest={art.get('size')} != actual={inspected['size']}",
                location=loc,
            )
        if art.get("sha256") != inspected["sha256"]:
            raise NoxPyError(
                "NPY-E-PUBLISH-ARTIFACT",
                f"Artifact {fname!r} SHA-256 mismatch: manifest={art.get('sha256')} != actual={inspected['sha256']}",
                location=loc,
            )

        kind = str(art.get("kind") or inspected["kind"])
        if kind == "sdist":
            has_sdist = True
        elif kind == "wheel":
            tags = list(art.get("tags") or [])
            if not tags or set(tags) != set(inspected["tags"]):
                raise NoxPyError(
                    "NPY-E-PUBLISH-ARTIFACT",
                    f"Wheel {fname!r} tag mismatch: manifest={tags} != actual={inspected['tags']}",
                    location=loc,
                )
            for t in tags:
                if t in seen_wheel_tags:
                    raise NoxPyError("NPY-E-PUBLISH-MANIFEST", f"Duplicate wheel tag across artifacts: {t!r}", location=loc)
                seen_wheel_tags.add(t)
            plat = str(art.get("platform") or "")
            py_abi = str(art.get("python_build_abi") or "")
            if plat:
                seen_platform_abis.setdefault(plat, set()).add(py_abi)

    # Reject any unmanifested distribution artifacts in dist_dir.
    if dist_dir.is_dir():
        for disk_file in sorted(dist_dir.iterdir()):
            if disk_file.is_file() and (disk_file.name.endswith(".whl") or disk_file.name.endswith(".tar.gz")):
                if disk_file.name not in seen_filenames:
                    raise NoxPyError(
                        "NPY-E-PUBLISH-MANIFEST",
                        f"Unmanifested distribution file in dist_dir: {disk_file.name!r}",
                        location=loc,
                    )

    if require_complete_matrix:
        missing: list[str] = []
        for req_plat in cfg.publish.required_platforms:
            req_abis = PLATFORM_REQUIRED_ABIS.get(req_plat, ("abi3.abi3t",))
            got_abis = seen_platform_abis.get(req_plat, set())
            for req_abi in req_abis:
                if req_abi not in got_abis:
                    missing.append(f"{req_plat}:{req_abi}")
        if cfg.publish.include_sdist and not has_sdist:
            missing.append("sdist")
        if missing:
            raise NoxPyError(
                "NPY-E-PUBLISH-MATRIX",
                f"Incomplete release artifact matrix; missing: {', '.join(missing)}",
                location=loc,
            )

    return data
