# nox-packages-py — Centralized PyPI Distribution Monorepo

Unified Python distribution monorepo for native Nox frameworks powered by **NoxPy** (`CPython 3.15+` `abi3t`, free-threaded `3.15t` `GIL=False`).

## Packages & Rollout Waves

| Wave | PyPI Package | Python Import | Upstream Nox Repo | Version | Status |
|---|---|---|---|---|---|
| **Wave 1** | `nox-noxen` | `import nox_noxen` | `mburakmmm/noxen` | `0.12.1.post1` | Live on PyPI |
| **Wave 1** | `nox-cipher` | `import nox_cipher` | `mburakmmm/cipher` | `1.2.0.post2` | Live on PyPI (OpenSSL EVP) |
| **Wave 1** | `nox-nova` | `import nox_nova` | `mburakmmm/nova` | `0.8.0.post1` | Live on PyPI (`Headers.get(..., default=...)`) |
| **Wave 1** | `nox-pulse` | `import nox_pulse` | `mburakmmm/pulse` | `0.2.0.post1` | Live on PyPI |
| **Wave 1** | `nox-rune` | `import nox_rune` | `mburakmmm/rune` | `2.1.0.post1` | Live on PyPI |
| **Wave 2** | `nox-prism` | `import nox_prism` | `mburakmmm/prism` | `2.0.0.post2` | Live on PyPI (`libjpeg` + `libwebp`) |
| **Wave 2** | `nox-feather` | `import nox_feather` | `mburakmmm/feather` | `0.4.0.post1` | Live on PyPI |
| **Wave 2** | `nox-chronos` | `import nox_chronos` | `mburakmmm/chronos` | `1.0.0.post1` | Live on PyPI |
| **Wave 3** | `nox-atlas` | `import nox_atlas` | `mburakmmm/atlas` | `2.0.0rc1.post1` | Live on PyPI |
| **Wave 3** | `nox-vela` | `import nox_vela` | `mburakmmm/vela` | `0.20.0` | Ready (`WKWebView`/`WebKitGTK`/`WebView2`, `main-thread-only`) |
| **Wave 3** | `nox-ember` | `import nox_ember` | `mburakmmm/ember` | — | Waiting for upstream `mburakmmm/ember` push |

## Automatic Upstream Release Sync

`.github/workflows/publish-package.yml` automatically detects new GitHub Releases across **all** packages under `packages/*/`:

1. Runs every **30 minutes** (`schedule`) — and can also be triggered immediately via `workflow_dispatch` (`package: auto-sync`) or `repository_dispatch` (`upstream-release`).
2. `scripts/sync_upstream_releases.py` dynamically scans every `packages/*/` directory containing `pyproject.toml` and `nox.json`, checks its upstream GitHub repository's `/releases/latest`, resolves the release tag commit SHA, and skips packages already up-to-date or already present on PyPI.
3. For each updated package, the workflow builds and smoke-tests Linux (`manylinux_2_39_x86_64`), macOS (`arm64`), Windows (`abi3` + `abi3t`), and `sdist`, publishes directly to PyPI via OIDC (`publish-package.yml`), and commits the bumped `nox.json`/`pyproject.toml` + `nox-<name>-v<version>` tag back to `main`.

### Enrolling a New Package

1. Add `packages/nox-<name>/` (`pyproject.toml`, `nox.json`, `src/lib.nox`, `README.md`).
2. Register PyPI OIDC Trusted Publisher for `nox-<name>` pointing to `mburakmmm/nox-packages-py` and workflow `publish-package.yml`.
3. Optionally add a `repository_dispatch` step in the upstream repo's release workflow for instant 0-second triggers:
   ```yaml
   - uses: peter-evans/repository-dispatch@v3
     with:
       token: ${{ secrets.NOX_PACKAGES_PY_DISPATCH_TOKEN }}
       repository: mburakmmm/nox-packages-py
       event-type: upstream-release
   ```

## Manual Publishing Workflow

1. On PyPI / TestPyPI, register OIDC Trusted Publishers for each `nox-<name>` project pointing to `mburakmmm/nox-packages-py` and `.github/workflows/publish-package.yml`.
2. Trigger a manual run via GitHub Actions `workflow_dispatch` (leave `package: auto-sync` or pick a specific package), or tag a production PyPI release:
   ```bash
   git tag nox-noxen-v0.12.1
   git push origin nox-noxen-v0.12.1
   ```

## Local End-to-End Verification

```bash
python3.15 scripts/build_and_verify_wave1.py
```
