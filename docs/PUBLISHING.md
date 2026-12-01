# Downstream Publishing & Ecosystem Distribution (`Phase 7D`)

NoxPy supports opt-in, tag-driven, fail-closed publishing of downstream Python packages (`noxpy-<pkg>`) built from a single Nox source repository.

> **Default safety invariant:** Publishing is **disabled by default** (`enabled = false`). `noxpy build`, `develop`, `check`, and PEP 517 hooks never upload artifacts or acquire credentials.

---

## 1. `[tool.noxpy.publish]` Configuration

Add an explicit `[tool.noxpy.publish]` table to your downstream `pyproject.toml`:

```toml
[tool.noxpy.publish]
schema-version = 1
enabled = true
repository = "testpypi" # or "pypi"
trigger = "release-tag" # or "manual"
version-source = "nox-manifest" # or "pyproject"
# nox-manifest-path = "nox.json" # optional relative path for bridge repos
require-nox-registry-release = true
required-platforms = ["macos-arm64", "linux-x86_64", "windows-x86_64"]
include-sdist = true
require-attestation = true
```

## 2. CLI Commands

```bash
# Preview/verify release manifest without any network upload (default):
python -m noxpy publish --pypi --dry-run --json

# Verify built artifacts against dist/noxpy-release.json:
python -m noxpy publish --testpypi --dist-dir dist --manifest dist/noxpy-release.json --dry-run --json

# Explicitly authorized upload (requires enabled = true and verified manifest):
python -m noxpy publish --testpypi --dist-dir dist --manifest dist/noxpy-release.json --confirm

# Generate a SHA-pinned, least-privilege GitHub Actions release workflow:
python -m noxpy init --ci github --publish pypi --dry-run
python -m noxpy init --ci github --publish pypi
```

## 3. One-Time PyPI / TestPyPI Trusted Publishing Setup

1. On **TestPyPI** (`test.pypi.org`) or **PyPI** (`pypi.org`), configure a **Pending/Active Trusted Publisher** bound to your exact GitHub owner, repository name, workflow filename (`noxpy-release.yml`), and GitHub Environment (`testpypi` or `pypi`).
2. In GitHub Repository Settings -> **Environments**, create `testpypi` and `pypi` with required reviewers and branch/tag protection (`v*`).
3. Never store long-lived PyPI tokens in `pyproject.toml` or repository variables.

## 4. Linux `manylinux` Baseline (`UR-018`)

`noxpy.audit` automatically enforces that the compiled `.abi3t.so` does not exceed the GLIBC version implied by `NOXPY_PLATFORM_TAG`. Currently, `nox-lang v2.2.132` `linux-x64` release artifacts are built against `glibc 2.39` (`noxrt.o` references `arc4random_buf` from `glibc 2.36`), so NoxPy truthfully targets and verifies **`manylinux_2_39_x86_64`** until [`UR-018`](../UPSTREAM_REQUIREMENTS.md) (`-Dtarget=x86_64-linux-gnu.2.28`) is resolved upstream.

## 5. Nox Registry Provenance Limitation

`https://noxpkg.noxlang.com/index.json` (`PackageEntry`) currently exposes `name`, `repo`, and `version` only — not an immutable commit SHA or tarball digest. Therefore, NoxPy rejects bare `(name, version)` index presence as insufficient provenance and requires either an `explicit_receipt` or `index_plus_git_tag` proof binding `(package, repo, tag, 40-hex commit)`.

## 5. Publication States & Partial Recovery

States: `planned`, `built`, `verified`, `awaiting_approval`, `uploading`, `published_verified`, `failed`, `partial`, `unknown`.

- **Digest conflict (`NPY-E-PUBLISH-CONFLICT`):** If a filename already exists on the registry with a different SHA-256, upload aborts immediately.
- **Idempotent resume (`partial`):** Re-running `noxpy publish --confirm` skips files already present on the registry with matching SHA-256 digests and uploads only the missing approved files — never rebuilding or moving tags.
