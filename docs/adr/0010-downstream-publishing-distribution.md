# ADR-0010: Downstream Publishing & Ecosystem Distribution (Phase 7D)

- **Status:** Accepted
- **Date:** 2026-12-01
- **Context:** Phase 7B/7C (`noxc 2.2.132`, Host ABI v3, `UR-015`/`UR-016`/`UR-017`) enables unmodified Nox libraries (`atlas`, `noxen`, `nova`) to compile into audited CPython `3.15+` wheels across macOS, Linux, and Windows. Before NoxPy 1.0 stable, maintainers need an opt-in, tag-driven, fail-closed pipeline to build, audit, attest, and publish downstream Python distributions (`noxpy-<pkg>`) from a single Nox source repository without weakening NoxPy's own tooling release gates.

## Decisions

1. **Explicit Opt-In & Lifecycle Isolation:**
   - Downstream publishing is disabled by default (`[tool.noxpy.publish].enabled = false`).
   - Normal `noxpy build`, `develop`, `check`, and PEP 517 hooks never upload or acquire publishing credentials.
   - NoxPy's own tooling release workflow (`.github/workflows/release.yml`) and downstream library workflows remain completely isolated.

2. **Closed `[tool.noxpy.publish]` Schema v1 (Python + Nox Parity):**
   - Supported keys: `schema-version` (`1`), `enabled` (`bool`), `repository` (`"pypi" | "testpypi"`), `trigger` (`"release-tag" | "manual"`), `version-source` (`"nox-manifest" | "pyproject"`), `nox-manifest-path` (optional relative path inside project root for generated bridge projects), `require-nox-registry-release` (`bool`), `required-platforms` (default `["macos-arm64", "linux-x86_64", "windows-x86_64"]`), `include-sdist` (`bool`), and `require-attestation` (`bool`).
   - Unknown keys, embedded credentials/tokens/userinfo, path traversal, and conflicting settings fail closed with `NPY-E-CONFIG`.

3. **Canonical PEP 440 Versioning & Immutable Source Identity:**
   - `[project].version`, authoritative `nox.json` version (when `version-source = "nox-manifest"`), release tag (`v<version>`), and built artifact metadata must resolve to the exact same canonical PEP 440 version without coercing stable <-> prerelease.

4. **Downstream `noxpy-release.json` Manifest (Schema v1) & P0 Matrix:**
   - Distinct from NoxPy's own `release-manifest.json`.
   - Required P0 matrix: `macos-arm64` (`cp315-abi3.abi3t`), `linux-x86_64` (`cp315-abi3.abi3t`), and `windows-x86_64` (**both** `cp315-abi3-win_amd64` and `cp315-abi3t-win_amd64`).
   - Every artifact records size, SHA-256, ABI/platform tags, toolchain digests, `audit_status == "passed"`, `install_test_status == "passed"`, and `attestation`. Skipped or failed checks block publication.

5. **Nox Registry Provenance Limitation & Verification:**
   - `https://noxpkg.noxlang.com/index.json` (`compiler/pkg/index.zig` `PackageEntry`) currently exposes `name`, `repo`, `description`, `tags`, `source`, and `version` only — not an immutable commit SHA or tarball digest.
   - Therefore, bare `(name, version)` presence in the index is **rejected** as insufficient provenance. `verify_nox_registry_release` requires either an explicit `explicit_receipt` or `index_plus_git_tag` proof binding `(package, repo, tag, 40-hex commit)`.

6. **Publication State Machine & Idempotent Recovery:**
   - States: `planned`, `built`, `verified`, `awaiting_approval`, `uploading`, `published_verified`, `failed`, `partial`, `unknown`.
   - Before upload, `noxpy publish --confirm` queries target registry file digests: identical digests are skipped as already present; conflicting digests for an existing filename fail closed (`NPY-E-PUBLISH-CONFLICT`); network timeouts surface as `unknown`.
   - Never uses blind `--skip-existing`, never rebuilds/retags after approval, and never stores or logs credentials.
