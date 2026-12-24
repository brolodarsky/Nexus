---
type: minor
---
### Added
- Added governed binary Vault archival tool `archive_vault_asset` (`src/nexus/shared_tools/shared.py`, `src/nexus/core/hitl_queue.py`, `CORE_TOOLS` / `SUBAGENT_TOOLS_DRAFTER` / `FastMCP`) to stage copying durable files from allowlisted `logs/` staging dirs (`email_attachments`, `browser_media`, `pdf_outputs`, `media_audio`, `uploads`, `gdrive_staging`) into `Vault/` via `hitl.db` (`action_type="archive_asset"`) with SHA-256 verification, extension allowlists, symlink/traversal guards, 100 MiB cap, `instruction_guard` gating, atomic temp-swap commits, and safe rollback for newly created assets.
- Added `source_file` and `source_sha256` columns to `transactions` in `hitl.db` and exposed them on `TransactionResponse` (`src/nexus/api/routers/hitl.py`).
- Added `archive_asset` badge/creation rendering support in `gui/src/app/hitl/page.tsx`.
- Added unit test suite `tests/test_archive_vault_asset.py` and updated `tests/test_unified_mcp_and_tools.py` for `39` core / `40` total tool parity.
### Changed
- Updated `src/nexus/mcp/server.py`, `src/nexus/adapters/bridge.py`, `AGENTS.md`, and `README.md` to include `archive_vault_asset` as the governed Vault binary archival surface.
