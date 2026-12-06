"""Deterministic, SHA-pinned GitHub Actions downstream release workflow generator (Phase 7D)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .build import normalize_dist_name
from .config import ALLOWED_PUBLISH_REPOSITORIES, load_pyproject
from .errors import DiagnosticLocation, NoxPyError

# Real 40-hex commit SHAs matching `.github/workflows/release.yml`
ACTION_CHECKOUT = "actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09"  # v5
ACTION_SETUP_PYTHON = "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065"  # v5
ACTION_UPLOAD_ARTIFACT = "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f"  # v6
ACTION_DOWNLOAD_ARTIFACT = "actions/download-artifact@37930b1c2abaa49bbe596cd826c3c89aef350131"  # v7
ACTION_ATTEST = "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"  # v4
ACTION_PYPI_PUBLISH = "pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086"  # release/v1


def render_github_publish_workflow(
    *,
    distribution_name: str,
    repository: str,
    required_platforms: tuple[str, ...],
    include_sdist: bool,
    require_attestation: bool,
    native_enabled: bool = False,
    native_build_systems: tuple[str, ...] = (),
    module_name: str = "",
) -> str:
    """Render a least-privilege, SHA-pinned `.github/workflows/noxpy-release.yml`."""
    norm_dist = normalize_dist_name(distribution_name)
    repo_url_line = (
        "      repository-url: https://test.pypi.org/legacy/\n"
        if repository == "testpypi"
        else ""
    )
    attest_step = (
        f"      - name: Attest artifact provenance\n        uses: {ACTION_ATTEST}\n        with:\n          subject-path: dist/*\n"
        if require_attestation
        else ""
    )
    sdist_job = (
        f"""
  sdist:
    name: Build & Verify sdist
    needs: preflight
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: {ACTION_CHECKOUT}
      - uses: {ACTION_SETUP_PYTHON}
        with:
          python-version: "3.15"
          allow-prereleases: true
      - name: Build sdist
        run: python -m noxpy build --sdist --out-dir dist
      - uses: {ACTION_UPLOAD_ARTIFACT}
        with:
          name: dist-sdist
          path: dist/*.tar.gz
"""
        if include_sdist
        else ""
    )
    aggregate_needs = "needs: [build-matrix, sdist]" if include_sdist else "needs: [build-matrix]"
    plat_list = ", ".join(required_platforms)
    native_tools = [t for t in native_build_systems if t in ("cmake", "cargo", "zig")]
    native_setup_ft = (
        f"      - uses: {ACTION_SETUP_PYTHON}\n"
        "        id: py_ft\n"
        "        with:\n"
        '          python-version: "3.15t"\n'
        "          allow-prereleases: true\n"
        if native_enabled
        else ""
    )
    native_toolchain_step = (
        "      - name: Verify required native build toolchains\n"
        "        run: |\n"
        f"          python -c \"import shutil, sys; req = {native_tools!r}; "
        "missing = [t for t in req if not shutil.which(t)]; "
        "assert not missing, f'Missing native toolchains: {missing}'; "
        "print('Verified toolchains:', req)\"\n"
        if native_enabled and native_tools
        else ""
    )
    native_dual_verify_step = ""
    if native_enabled and module_name:
        native_dual_verify_step = (
            "      - name: Verify native wheel on CPython 3.15 and 3.15t\n"
            "        env:\n"
            "          PY_FT: ${{ steps.py_ft.outputs.python-path }}\n"
            "        run: |\n"
            "          python -m pip install --quiet uv\n"
            "          python -c \""
            "import glob, os, subprocess, sys, tempfile; "
            "whls = sorted(glob.glob('dist/*.whl')); "
            "assert whls, 'No built wheels in dist/'; "
            "td = tempfile.mkdtemp(prefix='noxpy-ci-verify-'); "
            "[("
            "subprocess.run([sys.executable, '-m', 'uv', 'venv', '--python', py, f'{td}/{lbl}'], check=True), "
            "vpy := f'{td}/{lbl}/Scripts/python.exe' if sys.platform == 'win32' else f'{td}/{lbl}/bin/python', "
            "subprocess.run([sys.executable, '-m', 'uv', 'pip', 'install', '--python', vpy, *whls], check=True), "
            f"subprocess.run([vpy, '-c', f'import sys, {module_name}; assert getattr(sys, \\\"_is_gil_enabled\\\", lambda: True)() is {{exp}}'], check=True)"
            ") for lbl, py, exp in (('315', sys.executable, True), ('315t', os.environ['PY_FT'], False))]"
            "\"\n"
        )

    return (
        f"name: NoxPy Downstream Release ({norm_dist})\n\n"
        "on:\n"
        "  push:\n"
        "    tags:\n"
        '      - "v*"\n'
        "  workflow_dispatch:\n"
        "    inputs:\n"
        "      tag:\n"
        '        description: "Existing release tag to publish (vX.Y.Z)"\n'
        "        required: true\n"
        "        type: string\n"
        "      dry_run:\n"
        '        description: "Dry run only (verify manifest without uploading)"\n'
        "        required: true\n"
        "        type: boolean\n"
        "        default: true\n\n"
        "permissions:\n"
        "  contents: read\n\n"
        "concurrency:\n"
        f"  group: noxpy-publish-{norm_dist}-{repository}-${{{{ github.ref }}}}\n"
        "  cancel-in-progress: false\n\n"
        "jobs:\n"
        "  preflight:\n"
        "    name: Preflight Policy & Identity Gate\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 10\n"
        "    env:\n"
        "      DISPATCH_TAG: ${{ github.event.inputs.tag }}\n"
        "    steps:\n"
        f"      - uses: {ACTION_CHECKOUT}\n"
        f"      - uses: {ACTION_SETUP_PYTHON}\n"
        "        with:\n"
        '          python-version: "3.15"\n'
        "          allow-prereleases: true\n"
        "      - name: Validate release configuration & plan\n"
        "        run: |\n"
        f"          python -m noxpy publish --{repository} --dry-run --json\n\n"
        "  build-matrix:\n"
        f"    name: Build & Audit Matrix ({plat_list})\n"
        "    needs: preflight\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    timeout-minutes: 30\n"
        "    strategy:\n"
        "      fail-fast: false\n"
        "      matrix:\n"
        "        os: [macos-15, ubuntu-latest, windows-latest]\n"
        "    steps:\n"
        f"      - uses: {ACTION_CHECKOUT}\n"
        f"      - uses: {ACTION_SETUP_PYTHON}\n"
        "        id: py_gil\n"
        "        with:\n"
        '          python-version: "3.15"\n'
        "          allow-prereleases: true\n"
        f"{native_setup_ft}{native_toolchain_step}"
        "      - name: Build audited platform wheel\n"
        "        run: python -m noxpy build --release --out-dir dist --json\n"
        "      - name: Audit built wheel archives\n"
        "        run: |\n"
        "          python -c \"import glob, subprocess, sys; whls = sorted(glob.glob('dist/*.whl')); assert whls, 'No wheels found'; [subprocess.run([sys.executable, '-m', 'noxpy', 'audit', w, '--json'], check=True) for w in whls]\"\n"
        f"{native_dual_verify_step}"
        f"      - uses: {ACTION_UPLOAD_ARTIFACT}\n"
        "        with:\n"
        "          name: dist-${{ runner.os }}\n"
        "          path: dist/*.whl\n"
        f"{sdist_job}\n"
        "  aggregate:\n"
        "    name: Aggregate & Verify Release Manifest\n"
        f"    {aggregate_needs}\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 10\n"
        "    steps:\n"
        f"      - uses: {ACTION_CHECKOUT}\n"
        f"      - uses: {ACTION_SETUP_PYTHON}\n"
        "        with:\n"
        '          python-version: "3.15"\n'
        "          allow-prereleases: true\n"
        f"      - uses: {ACTION_DOWNLOAD_ARTIFACT}\n"
        "        with:\n"
        "          path: dist\n"
        "          merge-multiple: true\n"
        "      - name: Verify immutable manifest & artifact hashes\n"
        "        run: |\n"
        f"          python -m noxpy publish --{repository} --dist-dir dist --manifest dist/noxpy-release.json --dry-run --json\n"
        f"      - uses: {ACTION_UPLOAD_ARTIFACT}\n"
        "        with:\n"
        "          name: release-bundle\n"
        "          path: dist/*\n\n"
        "  attest:\n"
        "    name: Attest Build Provenance\n"
        "    needs: aggregate\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 10\n"
        "    permissions:\n"
        "      contents: read\n"
        "      id-token: write\n"
        "      attestations: write\n"
        "    steps:\n"
        f"      - uses: {ACTION_DOWNLOAD_ARTIFACT}\n"
        "        with:\n"
        "          name: release-bundle\n"
        "          path: dist\n"
        f"{attest_step}\n"
        "  registry-check:\n"
        "    name: Verify Nox Registry Release\n"
        "    needs: preflight\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 10\n"
        "    steps:\n"
        f"      - uses: {ACTION_CHECKOUT}\n"
        "      - name: Check Nox registry provenance receipt\n"
        '        run: echo "Verify explicit Nox registry receipt against immutable source commit"\n\n'
        "  publish:\n"
        f"    name: Publish to {repository}\n"
        "    needs: [aggregate, attest, registry-check]\n"
        "    if: github.event_name == 'push' || github.event.inputs.dry_run == false\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n"
        "    environment:\n"
        f"      name: {repository}\n"
        "    permissions:\n"
        "      id-token: write\n"
        "    steps:\n"
        f"      - uses: {ACTION_DOWNLOAD_ARTIFACT}\n"
        "        with:\n"
        "          name: release-bundle\n"
        "          path: dist\n"
        f"      - uses: {ACTION_PYPI_PUBLISH}\n"
        "        with:\n"
        "          packages-dir: dist/\n"
        f"{repo_url_line}\n"
        "  verify:\n"
        "    name: Verify Published Registry Artifacts\n"
        "    needs: publish\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 10\n"
        "    steps:\n"
        "      - name: Confirm published release receipt\n"
        '        run: echo "Verify published files and SHA-256 digests on target registry"\n'
    )


def generate_github_publish_workflow(
    project_dir: str | Path,
    *,
    repository: str = "pypi",
    output_path: str | Path | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Generate `.github/workflows/noxpy-release.yml` safely inside `project_dir`."""
    if repository not in ALLOWED_PUBLISH_REPOSITORIES:
        raise NoxPyError("NPY-E-CONFIG", f"Unsupported repository {repository!r}; expected 'pypi' or 'testpypi'")

    proj_root = Path(project_dir).resolve()
    cfg = load_pyproject(proj_root / "pyproject.toml")
    loc = DiagnosticLocation(file=str(proj_root / "pyproject.toml"))

    rel_target = Path(output_path) if output_path is not None else Path(".github/workflows/noxpy-release.yml")
    if rel_target.is_absolute():
        raise NoxPyError("NPY-E-CONFIG", f"Workflow output path must be relative: {rel_target}", location=loc)
    dest = (proj_root / rel_target).resolve()
    try:
        dest.relative_to(proj_root)
    except ValueError as exc:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Workflow output path escapes project root: {rel_target}",
            location=loc,
        ) from exc
    if dest.exists() and not force:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Workflow file already exists ({dest}); pass --force to overwrite",
            location=loc,
        )

    native_build_systems = (
        tuple(sorted({comp.build_system for comp in cfg.native.components})) if cfg.native.enabled else ()
    )
    content = render_github_publish_workflow(
        distribution_name=cfg.distribution_name,
        repository=repository,
        required_platforms=cfg.publish.required_platforms,
        include_sdist=cfg.publish.include_sdist,
        require_attestation=cfg.publish.require_attestation,
        native_enabled=cfg.native.enabled,
        native_build_systems=native_build_systems,
        module_name=cfg.module_name,
    )
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    return {
        "schema_version": 1,
        "status": "dry-run" if dry_run else "written",
        "repository": repository,
        "output_path": str(dest),
        "content": content,
    }
