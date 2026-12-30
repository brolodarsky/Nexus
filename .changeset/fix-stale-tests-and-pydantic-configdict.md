---
type: patch
---
### Fixed
- Isolated `tests/test_pdf_support.py` from live `Vault/` PDFs and live `hitl.db` using synthetic `tmp_path` fixtures (`tmp_path / "Vault"` for HITL commit/rollback) and removed the unused `resolve_vault_note_path` import.
- Aligned `vault_mutators` in `tests/test_unified_telemetry_and_context.py::test_modular_instructions_and_subagent_capability_profiles` with `SUBAGENT_TOOLS_DRAFTER` by including `archive_vault_asset`.
- Replaced the deprecated Pydantic V1 inner `class Config:` on `EngineSettings` (`src/nexus/core/config.py`) with `model_config = SettingsConfigDict(env_file=str(env_path), extra="ignore")`.
