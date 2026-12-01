---
type: minor
---
### Added
- Split the monolithic boot prompt into composable `Vault/Master Instructions.md`, `Vault/Orchestrator Instructions.md`, and `Vault/Subagent Instructions.md`, with `inject_master_instructions()`, `load_orchestrator_instructions()`, `load_subagent_instructions()`, and `inject_subagent_instructions()` (plus `--role orchestrator|subagent|master` CLI flags) in `src/nexus/core/engine_constitution.py`.
- Added `capability_profile: Literal["readonly", "drafter"] = "readonly"` to `spawn_subagent` (`src/nexus/agent/subagent.py`) backed by `SUBAGENT_TOOLS_READONLY` (12 inspection tools + `spawn_conversation`) and `SUBAGENT_TOOLS_DRAFTER` (adds HITL-staged `modify_file`, `create_file`, `move_file`, `delete_file`) in `src/nexus/agent/runtime.py`.

### Changed
- Stripped all 13 external side-effect and direct-disk/upload mutator tools (`create_calendar_event`, `update_calendar_event`, `delete_calendar_event`, `modify_emails`, `trash_emails`, `create_email_draft`, `send_telegram_notification`, `open_browser_tabs`, `fill_browser_form`, `transcribe_media`, `render_resume_documents`, `ingest_phone_chat`, `export_agent_conversation`) from subagent tool bindings.
- Updated `context_telemetry.py` and `README.md` to reflect modular `Master + Orchestrator` / `Master + Subagent` context manifests and capability-attenuated subagent bindings.

### Removed
- Removed `nexus_user_name` from `EngineSettings` (`src/nexus/core/config.py`), `{user_name}` runtime substitution from `engine_constitution.py`, and the hardcoded inline `subagent_protocol` string from `src/nexus/agent/subagent.py`.
