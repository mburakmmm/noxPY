# nox-packages-py — Centralized PyPI Distribution Monorepo

Unified Python distribution monorepo for native Nox frameworks powered by **NoxPy** (`CPython 3.15+` `abi3t`, free-threaded `3.15t` `GIL=False`).

## Packages & Rollout Waves

| Wave | PyPI Package | Python Import | Upstream Nox Repo | Version | Status |
|---|---|---|---|---|---|
| **Wave 1** | `nox-noxen` | `import nox_noxen` | `mburakmmm/noxen` | `0.12.1` | Ready & Verified |
| **Wave 1** | `nox-cipher` | `import nox_cipher` | `mburakmmm/cipher` | `1.2.0` | Ready & Verified |
| **Wave 1** | `nox-nova` | `import nox_nova` | `mburakmmm/nova` | `0.8.0` | Ready & Verified (`Headers.get(..., default=...)`) |
| **Wave 1** | `nox-pulse` | `import nox_pulse` | `mburakmmm/pulse` | `0.2.0` | Ready & Verified |
| **Wave 1** | `nox-rune` | `import nox_rune` | `mburakmmm/rune` | `2.1.0` | Ready & Verified |
| **Wave 2** | `nox-prism`, `nox-feather`, `nox-chronos` | `nox_prism`, `nox_feather`, `nox_chronos` | `prism`, `feather`, `chronos` | — | Planned |
| **Wave 3** | `nox-atlas`, `nox-ember` | `nox_atlas`, `nox_ember` | `atlas` (2.0), `ember` | — | Planned |

## Publishing Workflow

1. Create a standalone GitHub repository `mburakmmm/nox-packages-py` from this directory (`ecosystem/nox-packages-py/`).
2. On PyPI / TestPyPI, register OIDC Trusted Publishers for each `nox-<name>` project pointing to `mburakmmm/nox-packages-py` and `.github/workflows/publish-package.yml`.
3. Trigger a TestPyPI test run via GitHub Actions `workflow_dispatch` (`target: testpypi`), or tag a production PyPI release:
   ```bash
   git tag nox-noxen-v0.12.1
   git push origin nox-noxen-v0.12.1
   ```

## Local End-to-End Verification

```bash
python3.15 scripts/build_and_verify_wave1.py
```
