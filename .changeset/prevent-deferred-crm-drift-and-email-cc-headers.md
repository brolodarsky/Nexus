---
type: patch
---
### Added
- Deterministic `[New captures cached in this conversation: ...]` receipt footer on `spawn_subagent` (`src/nexus/agent/subagent.py`) for both normal and budget-cap synthesis returns whenever new or updated `cache://` captures are created during a subagent run.
- Unit tests covering `spawn_subagent` capture-footer emission and `fetch_emails` `To`/`Cc` header propagation across scan, hydration, and `cache://email/<id>` captures (`tests/test_workflow_cost_optimizations.py`, `tests/test_gmail_engine.py`).

### Changed
- Tightened `spawn_conversation` docstring (`src/nexus/shared_tools/shared.py`), `Vault/Orchestrator Instructions.md`, and `Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md` to sync already-known Vault state before seed-and-wait spawning, serialize dependent dashboard writes after subagent completion, and preserve introduced/CC'd contact details.

### Fixed
- Preserved `To` and `Cc` headers in `gmail_engine._summarize()`, `gmail_engine.list_messages()` (`metadataHeaders`), `_hydrate_email_message_entry()` (`cache://email/<id>` + JSON), and `fetch_emails()` (`src/nexus/shared_tools/gmail_engine.py`, `src/nexus/shared_tools/shared.py`).
