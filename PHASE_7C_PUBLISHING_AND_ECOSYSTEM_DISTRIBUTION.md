# NoxPy — Phase 7C: Automated Publishing & Ecosystem Distribution

**Status:** Proposed / implementation-ready; all tasks unchecked until evidenced  
**Date:** 2026-12-01  
**Target:** After Phase 7B, before NoxPy 1.0 stable (candidate: `0.7.0a1` or a subsequent prerelease; maintainer selects the actual version)  
**Primary repository:** https://github.com/mburakmmm/noxPY  
**Upstream:** https://github.com/mburakmmm/nox-lang  
**Baseline:** Phase 7B, `noxc 2.2.116`, Host ABI v3, CPython 3.15+  
**Authority:** Supplement to `AGENTS.md`, especially §§2–3, 5, 15–17, 19–22; existing security and release rules remain binding.

> **Mission:** Write once in Nox. Distribute natively to Nox and Python users from one versioned source package. A maintainer may opt into a pipeline that builds, audits, tests and publishes Python distributions to PyPI from an authorized Nox package release, without a second implementation of the library.

## 0. Agent instructions and scope

Read `AGENTS.md`, `TODO.md`, `UPSTREAM_REQUIREMENTS.md`, `docs/RELEASE.md`, `docs/evidence/phase7b-2026-11-30.md`, `python/noxpy/__main__.py`, `python/noxpy/config.py`, `python/noxpy/build.py`, `python/noxpy/pkg_bridge.py`, `python/noxpy/audit.py`, `src/builder/config.nox`, `.github/workflows/ci.yml`, `.github/workflows/release.yml` and release-gate tests. Inspect the live repository and its latest release/commit before implementation; the baseline below is not a claim that later changes do not exist. Record the exact commit and toolchain hashes. Use the repository's existing agent/RTK/Graphify workflow where applicable; do not bypass its hooks or tests.

- Implement tasks in dependency order; keep existing CLI, build backend and bindings backward compatible.
- All new interfaces in this document are **proposed**, not claims of existing functionality. Validate real upstream interfaces before wiring them.
- Keep Nox-first architecture and existing Nox/Python parity rules. Use a thin Python adapter for packaging ecosystem tooling where required; do not introduce a second compiler, a Rust dependency, or a new runtime.
- Preserve the language freeze and self-hosting roadmap: no new Nox syntax, keywords, type semantics, ownership model, AST changes, scheduler redesign or Host ABI v4. Changes are distribution/tooling work only. Any upstream blocker is a separate, minimal reproducer and proposal requiring maintainer approval.
- Do not push commits, tags, GitHub releases, registry packages, configure external accounts, or publish any package to a public registry unless explicitly authorized. Implement and test using dry runs, local fixtures and mocked upload endpoints; this document is not publication authorization.
- Do not mark a phase complete based on a green workflow that skips mandatory checks. Preserve existing evidence, test coverage and release gates; do not replace them with weaker gates.

## 1. Current state and motivation

Phase 7B provides compiler-owned public API discovery, selective exports, explicit generic specialization and real wheel integration for selected Atlas/Noxen/Nova APIs. Linux/macOS dual-mode wheels and separate Windows `abi3` / `abi3t` wheels are implemented. The existing `noxpy build --release`, `noxpy init --from-nox-package`, `--portable`, `--repo-url`, `--git-ref`, `--multi-module`, `--fetch` and compatibility inspection are the starting points.

The NoxPy project itself already has a GitHub release workflow for its Python tooling wheel and sdist, with protected-environment OIDC PyPI publishing. Its current CLI has no generated-package `publish` subcommand. The root `pyproject.toml` names the Python tooling distribution `noxpy`; the separate `nox.json` describes a Nox-side component. Do not infer PyPI project ownership or live publication from a workflow file or a package manifest. Verify both with the maintainer and registry before enabling real publication.

A tooling release must not implicitly publish all packages it can generate. Generated package publishing needs an independent opt-in, distribution identity, artifact matrix, authorization and release record.

## 2. Distribution ownership and product boundaries

| Component | Canonical distribution channel | Consumer |
|---|---|---|
| Nox compiler/runtime toolchain (`noxc`) | Existing Nox toolchain release/install channels | Nox and extension builders |
| NoxPy build tooling (`noxpy`) | PyPI and GitHub Releases; optional separately maintained Nox package for Nox components | Extension builders |
| Original Nox library (e.g. Atlas) | Nox Package Registry | Nox applications |
| Python binding distribution (e.g. `noxpy-atlas`) | PyPI, optional GitHub release artifacts | CPython applications |

The NoxPy tooling release and each library release are separate lifecycles. Preserve the existing tooling release pipeline; do not reuse its project name, PyPI environment, credentials, or version gates blindly for downstream packages. Nox registry publication must continue to function independently of PyPI. A library consumer installing a supported binary wheel should not require `noxc`, a C compiler, Zig, or NoxPy itself, except declared Python adapter dependencies when used. Source installs may require a documented toolchain and build backend.

### 2.1 Explicit opt-in; no central automatic mirroring

- Default: build/test only; no upload. Existing Nox packages and existing NoxPy projects retain their previous behavior without a publishing configuration.
- Opt in separately per library and per registry. A tagged release in the owning library repository can trigger Python publishing once its maintainer explicitly enables it and configures a protected publish environment.
- Do not mirror arbitrary third-party Nox registry packages into PyPI or claim names on their behalf. Do not scan a registry and publish everything.
- No Nox registry credential is needed by the Python publication job. A publisher must control or be authorized for both the source package and the target Python distribution.
- No public network operation from `build`, `develop`, `check`, metadata generation, import, or PEP 517 hooks may upload artifacts. Dependency fetching remains subject to existing build policy.

## 3. Proposed architecture

```mermaid
flowchart TD
    S[Authorized immutable source tag] --> V[Verify source, release config and version]
    V --> N[Existing Nox registry release pipeline]
    V --> B[Generate or load Python binding project]
    B --> M[Build required platform wheel matrix]
    M --> A[ABI and portability audit]
    A --> T[Clean install and dual-mode tests]
    T --> G[Aggregate immutable artifacts and attestations]
    N --> R[Verify exact Nox registry release identity if configured]
    R --> P[Protected PyPI publish gate]
    G --> P
    P --> Y[PyPI or TestPyPI]
    Y --> E[Verify registry result and record evidence]
```

Builds can run in parallel with existing Nox release jobs. PyPI publication is gated by all required artifact checks and, when configured, a successful, identity-verified Nox registry release. The default integration is library-owned, tag-driven CI, not a change to `noxc publish`. A registry webhook/central dispatcher is out of scope for this phase. If later needed, it must authenticate events, verify registry identity and map only explicitly enrolled packages to authorized repositories.

## 4. Configuration contract (proposed)

Add a versioned, strictly validated `[tool.noxpy.publish]` table. Prefer a small closed schema; unknown keys, malformed names, empty mandatory fields, duplicate targets and conflicting settings must fail with structured diagnostics. Extend `src/builder/config.nox` and `python/noxpy/config.py` consistently where they own the same fields; add differential/golden tests. Publishing configuration must never be interpreted as credentials.

Example for a library that elects to maintain its Python binding project in the same repository (illustrative names/paths, not a claim of current Atlas support):

```toml
[build-system]
requires = ["noxpy==<verified-release>"] # replace placeholder with an actual pinned version
build-backend = "noxpy.build"

[project]
name = "noxpy-atlas"
version = "1.3.0"
requires-python = ">=3.15"
# Declare actual runtime dependencies, license, description and project URLs.

[tool.noxpy]
module-name = "atlas"
source = "src/lib.nox"
backend = "llvm"
abi = "abi3t"
free-threaded = true
generate-stubs = true
export = "public"
# Select and specialize API only as validated by compatibility inspection.
# export-modules = ["values", "stats"]
# export-select = ["values.checked_add_int64"]
# specialize = ["SomeGeneric[float]=FloatGeneric"]
strict-export = true

[tool.noxpy.publish]
schema-version = 1
enabled = true
repository = "pypi"
trigger = "release-tag"
version-source = "nox-manifest"
require-nox-registry-release = true
required-platforms = ["macos-arm64", "linux-x86_64", "windows-x86_64"]
include-sdist = true
require-attestation = true
# Optional generated bridge projects may reference their owning Nox manifest
# via an explicit validated config-root-relative path rather than their own
# synthetic bridge nox.json; define the final field in the implementation ADR.
```

The example contains proposed settings and placeholders: agents must resolve them into a valid runnable fixture rather than shipping placeholders as real config. `enabled` defaults to `false`. `repository` accepts `pypi` or `testpypi` only in v1; production and staging must never silently substitute one another. Custom endpoints are not part of the public v1 contract (local test injection is allowed). Reject URL userinfo, embedded credentials, plaintext tokens and unrecognized policy values. Normalize distribution names with standard Python packaging rules; validate module names independently. Treat config and manifests as untrusted input when generating shell/YAML/TOML. Do not interpolate raw config or tag strings into executable shell code.

### 4.1 Binding mode and portable dependencies

Support both existing hand-authored `pyproject.toml` binding projects and generated projects from `noxpy init --from-nox-package`. The latter must be reproducible from the exact immutable source commit. Use remote URL and resolved commit (not a moving branch), lock dependency closure and validate source/package identity. Local absolute dependencies are prohibited for distributable sdists. Generated wrapper projects should use a verified NoxPy build-backend floor, not an obsolete minimum that cannot parse current config. If vendoring is chosen, preserve licenses and include a manifest of all vendored bytes. Do not embed credentials or developer home paths.

A source tree already containing `pyproject.toml` or a release workflow must never be overwritten implicitly. Generated binding project paths must remain inside the chosen project root (reject traversal and unsafe symlinks). Report all excluded, unsupported and generic-needing-specialization API symbols. Require explicit versioned selection or acknowledgment of excluded public APIs for publication; do not silently advertise full library parity. `strict-export` should reject skipped selected APIs and semantic compiler failures. Never treat a regex fallback report as release-quality compiler evidence.

## 5. Identity, names, versioning and release tags

Use the original Nox library version as the authoritative source for the binding release by default. Compare the authoritative `nox.json` (or verified source package manifest for generated bridges), Python `[project].version`, release tag, wheel/sdist metadata and provenance. Fail on divergence. Use PEP 440 parsing/normalization, not a home-grown regular expression; if the source version cannot be represented unambiguously, require an explicit maintainer-approved mapping. Never silently coerce a stable version into a prerelease or vice versa. Do not force the NoxPy tooling version to match the downstream library version. Track compiler, Host ABI, binding schema and NoxPy versions independently.

| Nox package | Proposed PyPI name | Proposed import name |
|---|---|---|
| atlas | `noxpy-atlas` | `atlas` |
| noxen | `noxpy-noxen` | `noxen` |
| nova | `noxpy-nova` | `nova` |
| feather | `noxpy-feather` | `feather` |
| vault | `noxpy-vault` | `vault` |
| chronos | `noxpy-chronos` | `chronos` |
| pulse | `noxpy-pulse` | `pulse` |
| quartz | `noxpy-quartz` | `quartz` |
| rune | `noxpy-rune` | `rune` |

All names are suggestions, not reservations or ownership claims. Confirm normalized PyPI project name availability/ownership and import conflicts before first release. Distribution name and import name are different namespaces. Where generic top-level imports conflict with existing libraries, prefer an explicit namespace such as `noxpy_atlas` or a coordinated name; decide per library before the first public API freeze. Do not overwrite another Python distribution's files. Maintain a reviewed ecosystem mapping in docs and validate it in CI. An absent index entry alone does not prove a name is claimable.

Release tags follow the owning repo's validated convention (initial template `v<version>`). Require tag-to-commit equality, exact checkout, clean tree for manual releases, and approved repository/branch policy; protect release tags against unauthorized creation or movement. Never force-move a published tag or overwrite published artifacts. An already released Nox source may gain Python bindings later only through a separately authorized immutable publication plan for that same commit; do not republish a conflicting Python version.

## 6. CLI contract (proposed)

Add a `publish` subcommand to the installed NoxPy CLI. Reuse the existing diagnostic and exit-code conventions; define new stable diagnostic identifiers in the existing error system as needed. Commands below are proposed UX:

```bash
# Default invocation is non-mutating and prints a plan; no network upload.
noxpy publish --pypi --dry-run

# Verify already built, immutable artifacts against a release manifest.
noxpy publish --pypi --dist-dir dist --manifest dist/noxpy-release.json --dry-run --json

# Explicit authorized upload to staging; separate staging credentials.
noxpy publish --testpypi --dist-dir dist --manifest dist/noxpy-release.json --confirm

# Explicit authorized local production upload, only after all gates pass.
noxpy publish --pypi --dist-dir dist --manifest dist/noxpy-release.json --confirm

# Generate CI template; never push or configure credentials automatically.
noxpy init --ci github --publish pypi --dry-run
noxpy init --ci github --publish pypi
```

### 6.1 `noxpy publish`

- Mutually exclusive registry flags, explicit target, dry-run by default; `--confirm` authorizes an upload attempt only when publishing is enabled and all mandatory checks pass. Reject `--confirm` with `--dry-run`. Noninteractive CI must use an explicit approved invocation or native trusted-publisher action, not a hidden prompt or implicit yes.
- Optional positional project directory consistent with `build`/`check`; `--dist-dir`, `--manifest`, `--json`, `--dry-run`, `--confirm` documented. Define a read-only plan when artifacts are absent, but require a complete validated artifact set for upload. `--dry-run` must never invoke an upload client or acquire publication credentials.
- Build and publish are separate: `publish` must never rebuild, retag, repair or mutate the artifacts it audits. Use an explicit file list derived from validated manifest entries; do not upload arbitrary `dist/*`.
- Support standard user-provided authenticated upload tooling via a documented optional `uv` or `twine` adapter, discovered and validated at runtime. Do not require either for normal NoxPy builds. Use argv without shell interpolation, secure credential injection by the external tool, bounded network operations and sanitized logging. Do not implement a custom PyPI upload protocol or store tokens in NoxPy config. Do not pass secrets on the command line.
- For GitHub trusted publishing, prefer the official SHA-pinned PyPI publishing action in the isolated publish job. Reuse the same manifest validator; no reason to reimplement OIDC in `noxpy publish`. A local token is not required in that mode.
- JSON output: schema version, mode, target, distribution, canonical version, source commit, artifact paths/hashes, required/missing targets, gates, plan/result status, diagnostics, no secrets. Exit nonzero on configuration error, gate failure, upload failure, incomplete/unknown publication state; never claim success before verification.

### 6.2 `noxpy init --ci github --publish pypi`

Generate a deterministic, reviewable `.github/workflows/noxpy-release.yml` (or agreed unique filename), binding configuration example and maintainer setup instructions. Keep existing `init` semantics; additive options must not break generated bridge behavior. `--dry-run` prints planned changes. Generation does not enable real publication without explicit config, environment and registry setup. Refuse existing file replacement unless separately requested; no changes to unrelated workflows. Pin every action to a reviewed real SHA; no fake hashes, floating tags or `latest` toolchain. A shared reusable workflow is optional; verify the trusted publisher identity and permissions for the actual caller/workflow path before recommending it. Local generated workflow is the canonical initial implementation.

## 7. Build matrix and platform gates

P0 requirements for automatic production releases follow AGENTS §15.5:

| Target | Required artifacts | Required install/run checks |
|---|---|---|
| macOS arm64 | One audited dual-tag `cp315-abi3.abi3t` wheel, verified deployment target | Same bytes on ordinary 3.15 and unforced 3.15t |
| Linux x86_64 | One audited dual-tag wheel, verified manylinux baseline | Same bytes on ordinary 3.15 and unforced 3.15t, compatible baseline container |
| Windows x86_64 | Separate `cp315-abi3-win_amd64` and `cp315-abi3t-win_amd64` wheels | Matching interpreter build ABIs, actual Nox runtime linked |

P1 Linux aarch64 and macOS x86_64; P2 musllinux; P3 Windows arm64 remain optional and may be advertised only after evidence. No silent P0 omission. If a library has an explicitly narrower supported platform set, a separately reviewed profile must document the limitation; it must not be called full P0 support. No source-only fallback in the production profile. A wheel install must not need a compiler, a Nox installation, hidden PATH dependencies, or unsafe library search paths. Use fresh venvs and real import/functional tests, including declared runtime dependencies. Check `sys._is_gil_enabled()` before and after extension import and representative work on unforced free-threaded Python.

### 7.1 Required fixes carried forward from Phase 7B

These are release blockers unless a later commit already fixes them and regression evidence proves it:

1. **Windows ABI identity:** use interpreter build ABI (`sysconfig.get_config_var("Py_GIL_DISABLED")` or verified equivalent), not current GIL state, for import library choice and tags. Test free-threaded build with GIL enabled at runtime. Include ABI, Python headers/import-library digests, architecture, linker identity and platform policy in cache identity. Never reuse classic binaries for free-threaded tags. Keep separate Windows wheels.
2. **Linux portability:** remove the incompatible `manylinux_2_28` label / `NOXPY_MAX_GLIBC=2.39` policy. Build against the claimed glibc baseline with compatible compiler/runtime artifacts, audit the final binary and all dependencies, use verified `auditwheel` or equivalent, and install/run on that baseline. If 2.28 cannot be met, publish a truthful verified higher baseline only with maintainer approval and update the support matrix. A rename or environment override is not compatibility evidence.
3. **Discovery fail-closed:** when `noxc` exists but public API discovery fails or returns invalid schema, do not silently fall back to regex for a release. Require compatible upstream compiler and semantic IR; preserve a clearly labeled advisory fallback for non-release inspection if desired.
4. **Correct test oracles:** repair the ecosystem overflow check that catches its own `AssertionError`; require the expected exception and fail otherwise. Pin actual library revisions and disallow skipped required ecosystem tests.
5. **Existing 1.0 safety gates:** verify Host ABI stable policy (UR-014), hosted OOM containment status (UR-015), bounded/controlled async shutdown, safe attach/cleanup and required full-runtime stress/sanitizer evidence against the chosen toolchain. Do not assume an upstream main commit is a published or integrated fix. These are inherited stability gates, not permission to redesign the language/runtime as part of Phase 7C. If a blocker needs upstream work, report it and keep stable release blocked.

### 7.2 Build and audit requirements

Pin NoxPy tool version, compiler/runtime/headers and dependency artifacts with hashes. Use reproducible `SOURCE_DATE_EPOCH` and deterministic archive contents; record what is reproducible rather than claiming reproducibility without comparing output. Audit extension entrypoints, stable ABI imports, native dependencies, platform and CPU baselines, architecture, license notices and absence of unintended exports. Validate wheel tags and `WHEEL`, `METADATA`, `RECORD` consistency; verify package contents, `.pyi`/`py.typed` where applicable and no leaked source paths or secrets. Check sdist-to-wheel in a fresh build environment if shipping sdist; validate portable lock/dependency closure. Do not rebuild after approval. If a repair tool alters an artifact, it must run before final hashes, final audit and install tests.

## 8. Artifact manifest, provenance and gate design

Add a distinct downstream release manifest, e.g. `noxpy-release.json`, schema version 1; do not confuse it with the existing NoxPy tool's `release-manifest.json`. Reuse verified utilities where appropriate. Mandatory fields:

```json
{
  "schema_version": 1,
  "distribution": "noxpy-atlas",
  "version": "1.3.0",
  "source": {
    "nox_package": "atlas",
    "repository": "https://github.com/mburakmmm/atlas",
    "commit": "<full immutable commit>",
    "tag": "v1.3.0",
    "manifest_sha256": "<sha256>",
    "lock_sha256": "<sha256>"
  },
  "toolchain": {
    "noxpy_version": "<verified version>",
    "noxc_version": "<verified version>",
    "host_abi": 3
  },
  "policy": {
    "target": "pypi",
    "required_platforms": ["macos-arm64", "linux-x86_64", "windows-x86_64"],
    "include_sdist": true
  },
  "artifacts": [],
  "evidence": [],
  "nox_registry_release": null
}
```

This is an incomplete illustrative skeleton, intentionally not a valid publish manifest. Each artifact must record filename, byte size, SHA-256, exact tags, platform, Python build ABI, toolchain/runtime/headers/build dependency digests, source identity, audit result and clean-install evidence references. Record binding config hash and selected/unsupported export summary, source-date epoch, SBOM/license references, workflow run/commit and attestation references. An sdist has its own content/portable-build evidence, not wheel tags. Required checks must have explicit outcomes, including skipped/fail, and point to independently generated evidence, not mutable self-asserted booleans. Reject duplicate filenames/tags, unknown artifacts, missing target coverage, conflicting source identities and mismatched digests. Validate relative paths, no traversal/symlink escapes; do not upload sidecar evidence as distributions.

Aggregate artifacts from immutable CI uploads; bind audit/test results and attestations to the exact SHA-256 values. A protected publisher downloads and verifies them again without building or executing library code. Release gates must fail closed if schema/config/evidence is missing, stale, malformed or contradictory. Do not trust a manifest from an untrusted PR or arbitrary local file as sufficient authorization; verify provenance against the approved source/workflow/run. For local mode require a documented trusted evidence path and explicit authorization. Use existing release-gate utilities and add downstream-specific tests; keep core tool release gates separate.

## 9. GitHub Actions workflow and authorization

Generate jobs with the following contracts; use existing release workflow as a reference, not a verbatim replacement:

| Job | Responsibilities | Permissions |
|---|---|---|
| preflight | Validate tag/source/config/identity; compiler-owned API report; required matrix; release policy | `contents: read` |
| build matrix | Build pinned toolchains and native wheels; per-artifact audit, tests and metadata | Read-only, no upload credentials |
| sdist | Build once, verify content and clean source-to-wheel path | Read-only |
| aggregate | Validate matrix completeness, exact hashes, metadata and evidence | Read-only |
| attest | Generate verifiable artifact provenance for final approved build outputs | Minimal attestation and OIDC permissions only as necessary; separate from registry credentials |
| registry check | Verify existing Nox registry success and matching immutable source if policy requires | Read-only, no PyPI credentials |
| publish | Download exact artifacts, verify gate and hashes, protected environment, upload wheel/sdist only | `id-token: write` for official trusted publisher; no source execution |
| verify | Confirm registry filenames/hashes/version and record receipt | Read-only |

- CI validation runs on PRs/main without publish permission. Release workflow triggers on protected version tags and optional manual `workflow_dispatch` with dry-run true by default. Manual production release must resolve a validated tag, not the arbitrary branch selected by the dispatcher. Reject forks, untrusted events and unauthorized tags. Never use `pull_request_target` to execute untrusted source with privileged permissions.
- Use environment-specific publisher binding for each distribution; maintainers configure actual repository owner/name, workflow filename and environment name on PyPI or TestPyPI. Use protected environment and approved release rules; no credentials or OIDC token requests in build/test jobs. Attestation permissions in a separate job must not grant PyPI publishing access. Check actual hosted plan/environment capabilities and document a safe maintainer approval fallback if protection options differ.
- Pin all actions to real reviewed commit hashes. Pin source and dependency fetches, verify checksums; do not install tools from unverified scripts. Preserve existing dependency policy. Separate staging and production workflow environments and trusted publisher identities as required. No broad write permissions, long-lived shared ecosystem token or secrets in workflow generation.
- Set concurrency by canonical distribution/version/target within the owning repository; no cancellation of an active upload. This is not a cross-repository global lock: prohibit multiple owners of the same distribution and use registry preflight/conflict handling. Set bounded job timeouts. Fail on skipped required jobs and incomplete matrices. Build/test jobs must not be able to replace approved artifacts after validation.

## 10. Nox Registry coordination and publication state

Integrate at the owning library CI layer. Reuse its existing Nox registry release mechanism; do not invent or modify `noxc publish` flags. Determine the actual registry publication receipt/API and its source identity before implementing an automatic verification adapter. If the registry cannot prove a release matches the source commit/digest, report a blocker and require an explicit verified receipt (or a maintainer-approved independent publishing profile). Do not treat existence of a name/version alone as sufficient provenance. Do not send PyPI credentials to Nox registry or vice versa.

States: `planned`, `built`, `verified`, `awaiting_approval`, `uploading`, `published_verified`, `failed`, `partial`, `unknown`. Registries are not one transaction. A Nox release may succeed while PyPI fails; record that honestly, leave the existing Nox release intact, and retry only the Python step using the exact authorized immutable artifacts. Do not automatically roll back/delete/yank Nox or PyPI releases. If requested, yanking is a separate maintainer-controlled recovery operation.

Before upload, compare target registry project/version and existing file digests where available. Exact matching already-uploaded files may be reported as present after verification; conflicting digest or filename must block. Never blindly use `--skip-existing`. A timeout may mean upload succeeded: query the registry before retrying. Publish only missing approved files when safe and explicitly authorized; a version with missing required artifacts is `partial`, not successful. If receipt verification is unavailable, mark `unknown` and require reconciliation. Record final version, file digests, registry URL, timestamp and source/workflow identity; report per-registry status separately.

## 11. Pilot rollout and user experience

Phase 7C starts with an isolated fixture, then opt-in real package pilots. No public upload is required for development tests. TestPyPI uploads also require maintainer authorization and name ownership. Real package production releases are separately authorized after pilot evidence.

| Pilot | Minimum acceptance scope |
|---|---|
| Synthetic package | Functions, class, custom exception, generic specialization, module layout, lock/version parity, all P0 native targets |
| Noxen | Selected real validators and `FieldError`; immutable upstream source; clean classic/free-threaded import and behavior |
| Atlas | Selected real numeric functions, correct overflow oracle, documented buffer/NumPy interop when used; no unsupported DataFrame claims |
| Nova | Selected codec function plus separately scoped HTTP/async tests against a deterministic local server if supported; no external service dependency |

Pin real source commits in CI, not optional sibling directories. Test the chosen public API surface, `.pyi`, exceptions and concurrency as relevant. A later ecosystem rollout may add Feather, VAULT, Chronos, Pulse, Quartz, Rune and others; none is automatically opted in. Full Atlas DataFrame/Series, Noxen nested model and Nova Client/Response compatibility are independent API coverage milestones; document actual supported scope before distribution.

Illustrative eventual consumer workflow (only after an authorized distribution and import-name selection):

```bash
python -m pip install noxpy-atlas
```

```python
import atlas
# Supported original APIs are documented by the owning package.
```

The user does not install NoxPy merely to consume a self-contained native wheel. Package maintainers use `noxpy build` and release tooling. A new source-library version can drive both registries from one tag once the independent gates and trusted publisher are configured.

## 12. Implementation work breakdown and acceptance checklist

### 7C.0 — Baseline and design decision record

- [ ] Revalidate live repo baseline, actual existing CLI and release gates; record hashes and open limitations.
- [ ] Add ADR for downstream publishing, opt-in, source identity, version mapping, staging, ABI/platform policy, authorization and failure states.
- [ ] Preserve current language freeze, AGENTS rules and tooling release workflow; add Phase 7C to `TODO.md` without weakening 1.0 gates.

### 7C.1 — Configuration, versioning and compatibility

- [ ] Implement validated publish schema and explicit disabled default; preserve Python/Nox config parity.
- [ ] Validate tag/source version/PEP 440 metadata consistency, distribution/import name mapping and version-source policy.
- [ ] Validate generated portable bridge, lockfile, source commit, strict semantic discovery and API selection; no implicit writes or publish.
- [ ] Add positive/negative unit tests and migration examples.

### 7C.2 — Manifest, audit and local CLI

- [ ] Implement deterministic downstream artifact manifest and verification API.
- [ ] Implement `noxpy publish` dry-run/read-only plan and explicit authorized upload adapter; no upload in build hooks.
- [ ] Add sanitized machine-readable diagnostics; test mock upload success, failure, conflict, partial, timeout and resume.
- [ ] Validate all artifact metadata/digests, matrix completeness and evidence; verify staging vs production separation.

### 7C.3 — Platform and security hardening

- [ ] Resolve or independently verify all §7.1 blockers; record inherited stable-release gates still open.
- [ ] Verify real manylinux baseline and Windows build-ABI/cache separation, macOS deployment target, clean installs and unforced free-threaded behavior.
- [ ] Ensure final artifact bytes are identical across audit, tests and upload stages; provenance, SBOM and license evidence complete.
- [ ] Add negative tests proving invalid ABI labels, wrong cache, tampered wheel, missing evidence, unsupported exports and skipped P0 checks block publication.

### 7C.4 — GitHub workflow generator

- [ ] Implement `noxpy init --ci github --publish pypi` with safe generation/dry-run, pinned actions and golden tests.
- [ ] Generate build/test/matrix/manifest/attestation/protected publish/receipt jobs with least privilege.
- [ ] Document one-time TestPyPI/PyPI Trusted Publishing and GitHub environment setup; no automatic account changes.
- [ ] Test workflow event restrictions, explicit opt-in, manual dry-run, tag validation, artifact integrity and secret isolation.

### 7C.5 — Nox registry coordination and real ecosystem pilots

- [ ] Verify registry contract or record blocker; implement release identity check without changing Nox language or compiler CLI.
- [ ] Run synthetic and pinned Noxen/Atlas/Nova pilots; enforce their declared supported API scopes.
- [ ] Demonstrate full production-shaped artifact pipeline without upload; stage an authorized TestPyPI pilot only with maintainer approval.
- [ ] Verify registry receipt and retry/partial recovery without rebuilding, moving tags or deleting releases.

### 7C.6 — Documentation and phase exit

- [ ] Update README, CLI help, `docs/RELEASE.md` (or separate downstream runbook), security policy, configuration reference, troubleshooting, migration notes and support matrix.
- [ ] Extend stable release gates to require Phase 7C evidence when it is a 1.0 milestone; preserve Phase 0 and other existing mandatory conditions. Do not require Phase 7C for unrelated earlier alpha tags unless maintainer explicitly decides so.
- [ ] Archive `docs/evidence/phase7c-YYYY-MM-DD.md` and manifest/test reports. Update changelog under Unreleased; version/tag selection remains maintainer-controlled.
- [ ] Obtain maintainer review of design and actual publication plan. No automatic release from completion of the checklist.

## 13. Mandatory test plan

| Layer | Required cases |
|---|---|
| Config | disabled default, schema, unknown fields, malformed names/versions, ambiguous mappings, unsafe paths, conflicting target flags, no secrets |
| CLI | dry-run without network upload, confirm required, no upload on failure, JSON outputs, deterministic generation, existing file protection |
| Identity | mismatched tag/commit/manifest, wrong repo, moving ref, dirty tree, missing lock, invalid PEP 440, mismatched wheel/sdist metadata |
| Manifest | missing/tampered bytes, wrong digest/tags, duplicate files, mixed source commits, extra artifacts, missing target, stale/skipped evidence, symlink escape |
| ABI/cache | Windows classic vs free-threaded builds with runtime GIL toggled, shared cache separation, audited Windows binaries, Linux baseline and macOS target checks |
| Security | PR/fork/manual branch cannot publish; untrusted artifact cannot be substituted; publish job has no source execution; no credentials in logs/artifacts; action SHA pinning |
| Runtime | fresh environment no compiler on PATH, actual native API behavior, unforced GIL-off mode, representative concurrent calls and existing stress tests |
| Upload mock | success, auth failure, timeout, partial response, conflicting existing files, exact-match resume, staging/production isolation, unknown receipt |
| Integration | immutable tag-driven synthetic release, pinned real package tests, separate Nox/Python registry statuses, approved staging pilot if authorized |

Run existing Nox tests, Python unit/codegen/fuzz/packaging suites, native ABI audits and stress suite, plus new publication tests. Include full mandatory platform matrix in CI. Required tests must fail on missing prerequisites, not skip. All negative tests must verify exact failure conditions, not catch their own assertions. Use local/fake upload services for routine testing. No integration test may send real credentials or upload to a public registry by default.

## 14. Proposed repository changes

Use actual project structure after inspection; names below are recommendations:

```text
python/noxpy/config.py                  # publish schema and policy
python/noxpy/__main__.py                # publish and CI generation CLI
python/noxpy/build.py                   # ABI-aware cache and platform validation
python/noxpy/pkg_bridge.py              # portable source identity / strict discovery
python/noxpy/publish.py                 # orchestration and upload adapter
python/noxpy/release_manifest.py        # schema, hashing and verification
python/noxpy/ci_templates.py            # deterministic workflow generator
src/builder/config.nox                 # corresponding config contract
scripts/release/                       # reuse and extend gates without weakening them
tests/unit/test_publish*.py             # policy / manifests / mocked uploads
tests/unit/test_ci_templates.py         # workflow golden/security tests
tests/packaging/test_phase7c_*.py         # actual wheels and release-shaped pipeline
docs/adr/                               # publishing design and decisions
docs/PUBLISHING.md                     # downstream library maintainer guide
docs/evidence/phase7c-YYYY-MM-DD.md      # final evidence
TODO.md / CHANGELOG.md / README.md     # roadmap, status and CLI usage
```

Do not hardcode personal paths, account identities, registry tokens or user-specific repository settings in generic implementation. A generated template may contain the owning repo identity supplied through safe, validated parameters.

## 15. Definition of done and evidence template

Phase 7C is complete only when the proposed interfaces are implemented, documented, backed by tests, and a production-shaped release pipeline passes for the required supported platforms. A real public upload is **not** automatically required to mark the tooling implementation complete; production publishing readiness must be reported separately until actual ownership, trusted publisher setup, authorized staging and release gates are verified. NoxPy 1.0 stable remains subject to all existing security/ABI/portability gates and maintainer approval. If staging or registry verification is unavailable, record the exact blocker and do not mark end-to-end publication as verified.

Final evidence document must include:

- exact source commit/tag, NoxPy/compiler/runtime/headers digests, CPython builds and platform matrix;
- configuration schema version, chosen library/import/distribution identity and API compatibility report;
- build logs, final wheel/sdist filenames, hashes, ABI/portability audit results, clean install and free-threaded probes;
- CI run/job links, required/skipped/failed checks, evidence and attestation identities, SBOM/licenses;
- version and registry identity checks, dry-run output, mocked failure/recovery results, authorized staging/production receipts (if any);
- explicit distinction among implemented, tested locally, verified in CI, staged, published and unverified features;
- remaining blockers, decisions made, supported limitations and maintainer sign-off status.

### Final hard gates

- [ ] No new language/runtime feature or Host ABI break introduced.
- [ ] No publication without per-package opt-in, explicit authorization, verified source and trusted artifact evidence.
- [ ] No false platform or free-threaded tags; complete mandatory matrix and exact artifact hashes.
- [ ] No unverified registry ownership claims or credential leakage.
- [ ] Nox registry and PyPI outcomes are independently observable and recoverable.
- [ ] Existing NoxPy tooling release pipeline remains functional and isolated.
- [ ] Stable release is not silently authorized by this phase document.

## 16. Reference material and non-goals

Repository references (inspect exact implementation before changes):

- [NoxPy AGENTS.md](https://github.com/mburakmmm/noxPY/blob/main/AGENTS.md), [TODO.md](https://github.com/mburakmmm/noxPY/blob/main/TODO.md), [release runbook](https://github.com/mburakmmm/noxPY/blob/main/docs/RELEASE.md), [release workflow](https://github.com/mburakmmm/noxPY/blob/main/.github/workflows/release.yml)
- [Phase 7B evidence](https://github.com/mburakmmm/noxPY/blob/main/docs/evidence/phase7b-2026-11-30.md), [UR-016 specification](https://github.com/mburakmmm/noxPY/blob/main/docs/upstream/ur016-universal-package-bindings.md)
- [Nox upstream](https://github.com/mburakmmm/nox-lang), [Nox registry](https://noxlang.com)
- Implementation standards to consult: [Python packaging specifications](https://packaging.python.org/en/latest/specifications/), [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/), [PEP 600](https://peps.python.org/pep-0600/), [GitHub Actions security guidance](https://docs.github.com/en/actions/security-guides/security-hardening-for-github-actions).

Non-goals: automatic public mirroring of all registry packages, a central package publisher with shared credentials, replacing Nox registry, new Nox syntax, universal support for every Nox API, new native runtime or ABI, dynamic compilation on consumer import, or changes to Nox self-hosting phase priorities. Future registry-event integration, custom package indexes, expanded architectures and whole-ecosystem parity may be separately scoped after the initial release workflow is proven.

**Expected outcome:** One source repository, one authoritative library version, two independently authorized distribution channels. A normal, authorized library release may automatically produce and publish its Python wheels after all configured checks pass; Python users install the finished package without managing Nox tooling. No registry publication occurs merely because a package was built.
