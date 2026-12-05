#!/usr/bin/env python3
"""Discover upstream GitHub releases for NoxPy ecosystem packages and apply version/ref bumps.

Stdlib-only Python 3.15+ helper invoked by `.github/workflows/publish-package.yml`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

GITHUB_REPO_RE = re.compile(
    r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$"
)
PEP440_TAG_RE = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:[-.]?(?P<pre_kind>alpha|beta|rc|a|b|dev)[-.]?(?P<pre_num>\d*))?"
    r"(?:[-.]?post(?P<post_num>\d+))?$"
)
PRE_MAP = {
    "alpha": ("a", 1),
    "a": ("a", 1),
    "beta": ("b", 2),
    "b": ("b", 2),
    "rc": ("rc", 3),
    "dev": (".dev", 0),
}


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def normalize_pep440(raw: str) -> str:
    """Normalize tags like `v0.12.1`, `v2.0.0-rc.1`, or `0.12.1.post1` into PEP 440 strings."""
    cleaned = raw.strip()
    m = PEP440_TAG_RE.match(cleaned)
    if not m:
        raise ValueError(f"Unsupported release version/tag format: {raw!r}")
    out = f"{int(m.group('major'))}.{int(m.group('minor'))}.{int(m.group('patch'))}"
    kind = m.group("pre_kind")
    if kind:
        suffix, _ = PRE_MAP[kind]
        num = m.group("pre_num") or "0"
        out = f"{out}{suffix}{int(num)}"
    post = m.group("post_num")
    if post is not None:
        out = f"{out}.post{int(post)}"
    return out


def version_key(ver: str) -> tuple[int, int, int, int, int, int]:
    """Return comparable tuple `(major, minor, patch, stage_rank, pre_num, post_num)`."""
    norm = normalize_pep440(ver)
    m = PEP440_TAG_RE.match(norm)
    if not m:
        raise ValueError(f"Cannot parse normalized version: {norm!r}")
    kind = m.group("pre_kind")
    if not kind:
        stage_rank = 4
        pre_num = 0
    else:
        _, stage_rank = PRE_MAP[kind]
        pre_num = int(m.group("pre_num") or "0")
    post_num = int(m.group("post_num")) if m.group("post_num") is not None else -1
    return (
        int(m.group("major")),
        int(m.group("minor")),
        int(m.group("patch")),
        stage_rank,
        pre_num,
        post_num,
    )


def parse_github_owner_repo(repo_url: str) -> tuple[str, str]:
    m = GITHUB_REPO_RE.match(repo_url.strip())
    if not m:
        raise ValueError(f"Unsupported upstream repository URL: {repo_url!r}")
    return m.group(1), m.group(2)


def http_get_json(url: str, github_token: str | None = None) -> tuple[int, dict | None]:
    headers = {
        "User-Agent": "nox-packages-py-auto-sync/1.0",
        "Accept": "application/vnd.github+json",
    }
    if github_token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {github_token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return 404, None
        raise


def resolve_tag_commit(repo_url: str, tag_name: str) -> str:
    """Resolve an upstream git tag (lightweight or annotated) to its 40-char commit SHA."""
    proc = subprocess.run(
        [
            "git",
            "ls-remote",
            "--tags",
            repo_url,
            f"refs/tags/{tag_name}",
            f"refs/tags/{tag_name}^{{}}",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    direct_sha = ""
    peeled_sha = ""
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        sha, ref = line.split("\t", 1)
        if ref == f"refs/tags/{tag_name}^{{}}":
            peeled_sha = sha.strip()
        elif ref == f"refs/tags/{tag_name}":
            direct_sha = sha.strip()
    sha = peeled_sha or direct_sha
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError(
            f"Could not resolve commit SHA for tag {tag_name!r} in {repo_url!r}: got {proc.stdout!r}"
        )
    return sha


def load_package_meta(pkg_path: Path) -> tuple[str, str, str, str]:
    """Return `(pkg_name, current_version, upstream_repo_url, current_ref)`."""
    pyproject_path = pkg_path / "pyproject.toml"
    nox_json_path = pkg_path / "nox.json"
    if not pyproject_path.is_file() or not nox_json_path.is_file():
        raise FileNotFoundError(
            f"{pkg_path} must contain both pyproject.toml and nox.json"
        )
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    nox_meta = json.loads(nox_json_path.read_text(encoding="utf-8"))
    project = pyproject["project"]
    requires = nox_meta.get("requires") or []
    if not requires:
        raise ValueError(f"{nox_json_path} has no `requires` entries")
    return (
        str(project["name"]),
        str(project["version"]),
        str(requires[0]["repo"]),
        str(requires[0]["ref"]),
    )


def discover(args: argparse.Namespace) -> list[dict[str, object]]:
    packages_root = Path(args.packages_root)
    github_token = os.environ.get("GITHUB_TOKEN") or None

    if args.package != "auto-sync":
        if not packages_root.is_dir():
            raise FileNotFoundError(f"Packages root not found: {packages_root}")
        if args.package == "all":
            pkg_dirs = [
                p.name
                for p in sorted(packages_root.iterdir())
                if p.is_dir() and (p / "pyproject.toml").is_file() and (p / "nox.json").is_file()
            ]
        else:
            pkg_dirs = [part.strip() for part in args.package.split(",") if part.strip()]
        entries: list[dict[str, object]] = []
        for pkg_dir_name in pkg_dirs:
            pkg_path = packages_root / pkg_dir_name
            pkg_name, current_ver, _, current_ref = load_package_meta(pkg_path)
            _log(f"[manual] {pkg_name}: version={current_ver}, ref={current_ref[:12]}")
            entries.append(
                {
                    "pkg_name": pkg_name,
                    "pkg_dir": f"{packages_root.as_posix().rstrip('/')}/{pkg_dir_name}",
                    "version": current_ver,
                    "ref": current_ref,
                    "tag": f"v{current_ver}",
                    "sync_commit": False,
                }
            )
        return entries

    entries: list[dict[str, object]] = []
    if not packages_root.is_dir():
        raise FileNotFoundError(f"Packages root not found: {packages_root}")

    for pkg_path in sorted(packages_root.iterdir()):
        if not pkg_path.is_dir():
            continue
        if not ((pkg_path / "pyproject.toml").is_file() and (pkg_path / "nox.json").is_file()):
            continue

        pkg_name, current_ver, repo_url, _ = load_package_meta(pkg_path)
        owner, repo = parse_github_owner_repo(repo_url)
        release_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        status, release = http_get_json(release_url, github_token=github_token)
        if status == 404 or release is None:
            _log(f"[skip] {pkg_name} ({owner}/{repo}): no GitHub release yet (404)")
            continue
        if release.get("draft") or release.get("prerelease"):
            _log(f"[skip] {pkg_name} ({owner}/{repo}): latest release is draft/prerelease")
            continue

        tag_name = str(release.get("tag_name") or "").strip()
        if not tag_name:
            _log(f"[skip] {pkg_name} ({owner}/{repo}): empty tag_name")
            continue

        new_ver = normalize_pep440(tag_name)
        if version_key(new_ver) <= version_key(current_ver):
            _log(f"[up-to-date] {pkg_name}: current={current_ver}, upstream={tag_name} ({new_ver})")
            continue

        if args.target == "pypi":
            pypi_url = f"https://pypi.org/pypi/{pkg_name}/{new_ver}/json"
            pypi_status, _ = http_get_json(pypi_url)
            if pypi_status == 200:
                _log(f"[skip] {pkg_name}: {new_ver} is already published on PyPI")
                continue

        commit_sha = resolve_tag_commit(repo_url, tag_name)
        _log(
            f"[update] {pkg_name}: {current_ver} -> {new_ver} "
            f"(tag={tag_name}, commit={commit_sha[:12]})"
        )
        entries.append(
            {
                "pkg_name": pkg_name,
                "pkg_dir": f"{packages_root.as_posix().rstrip('/')}/{pkg_path.name}",
                "version": new_ver,
                "ref": commit_sha,
                "tag": tag_name,
                "sync_commit": True,
            }
        )

    return entries


def apply_update(args: argparse.Namespace) -> None:
    pkg_path = Path(args.pkg_dir)
    nox_json_path = pkg_path / "nox.json"
    pyproject_path = pkg_path / "pyproject.toml"

    nox_meta = json.loads(nox_json_path.read_text(encoding="utf-8"))
    nox_meta["version"] = args.version
    if not nox_meta.get("requires"):
        raise ValueError(f"{nox_json_path} has no `requires` entries")
    nox_meta["requires"][0]["ref"] = args.ref
    nox_json_path.write_text(json.dumps(nox_meta, indent=2) + "\n", encoding="utf-8")

    lines = pyproject_path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_project = False
    replaced = False
    out_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
        elif in_project and not replaced and re.match(r'^version\s*=\s*"[^"]*"', stripped):
            newline = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            line = f'version = "{args.version}"{newline}'
            replaced = True
        out_lines.append(line)

    if not replaced:
        raise ValueError(f"Could not locate `version = ...` inside [project] in {pyproject_path}")
    pyproject_path.write_text("".join(out_lines), encoding="utf-8")
    _log(f"[applied] {pkg_path}: version={args.version}, ref={args.ref[:12]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_disc = sub.add_parser("discover", help="Discover package(s) to build and publish")
    p_disc.add_argument("--package", default="auto-sync")
    p_disc.add_argument("--packages-root", default="packages")
    p_disc.add_argument("--target", default="pypi", choices=["dry-run", "testpypi", "pypi"])

    p_app = sub.add_parser("apply", help="Update nox.json and pyproject.toml in-place")
    p_app.add_argument("--pkg-dir", required=True)
    p_app.add_argument("--version", required=True)
    p_app.add_argument("--ref", required=True)

    args = parser.parse_args()
    if args.cmd == "discover":
        print(json.dumps(discover(args), separators=(",", ":")))
    else:
        apply_update(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
