---
type: minor
---
### Added
- **Two-Layer Automated Private Vault Sync (`src/nexus/core/vault_sync.py`):** Added cross-process `FileLock`-guarded `Vault/.git` sync engine (`git -C` with zero `os.chdir()`, headless `GIT_TERMINAL_PROMPT=0` / `GCM_INTERACTIVE=never`, auto-untracking of newly gitignored index files, human-readable commit summaries, zero-LLM-cost `hitl.db` commit-body provenance trailers via `last_synced_outcome_id` cursor including `+ manual` drift and `[manual]` / `[untracked-ignored]` tags, zero-network idle fast path, and safe `pull --rebase --autostash` with immediate `rebase --abort` on conflict).
- **FastAPI Background Worker & Debounced HITL Hook:** Wired `start_vault_sync_worker()` / `stop_vault_sync_worker()` into FastAPI `lifespan` (`15s` startup check, `30m` periodic sweep, shutdown flush), hooked `60s` debounced `schedule_vault_sync()` onto HITL approve/rollback endpoints, added authenticated `GET /api/vault/sync/status` & `POST /api/vault/sync`, and surfaced privacy-redacted `vault_sync` status in `/api/health` and `start.ps1`.
- **OS-Level Fallback (`scripts/sync_vault.py`):** Rewrote CLI wrapper with `--dry-run`, `--no-push`, `--quiet`, `--status`, `--install-schedule`, and `--uninstall-schedule` managing the windowless hourly + `AtLogOn` Windows Scheduled Task `Nexus-VaultAutoSync`.

### Changed
- **Root Git Hygiene & Governance:** Removed stray root `=` file, re-ignored `Vault/.obsidian/`, `Vault/.trash/`, and `Vault/**/Staging_Exports/` in root `.gitignore` so nested `!.gitignore` rules cannot leak into root Git, updated `AGENTS.md` / `conventional_commits` / `maintain_project_docs` / `README.md`, and suppressed boilerplate untouched-working-tree disclaimers when files do not conflict.

### Security
- **Untracked Live `Vault/Table of Contents.md` from Public Root Git:** Removed `Vault/Table of Contents.md` from the root Git index and whitelists (`.gitignore`, `.gitattributes`) so private clinical, family, and career note titles stay strictly inside private `Vault/.git` while remaining intact on disk.
- **Public `/api/health` Redaction (`S6`):** `get_vault_sync_public_status()` excludes filenames, commit messages, raw stderr, and local paths.
