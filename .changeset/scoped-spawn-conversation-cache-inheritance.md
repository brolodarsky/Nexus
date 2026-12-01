---
type: minor
---
### Added
- `extract_cache_keys_from_text()` and `format_attached_captures_summary()` in `src/nexus/core/conversation_cache.py`, plus optional `cache_keys` parameter on `@tool spawn_conversation` (`src/nexus/shared_tools/shared.py`) and `spawn_seeded_conversation()` (`src/nexus/core/chat_branching.py`).

### Changed
- Scoped `inherit_captures()` (`src/nexus/core/conversation_cache.py`) with optional `cache_keys` filtering so `spawn_conversation` inherits zero captures by default unless explicitly passed in `cache_keys` or referenced via `cache://...` / `{{cache:...}}` in `context_brief` (while `fork_conversation` retains full silent capture inheritance).
- Replaced the verbose `format_captures_manifest()` tutorial dump on `spawn_seeded_conversation()` briefs with a lean `### 📦 Attached Captures (N)` summary emitted only when captures are attached, and warned only on missing explicit `cache_keys`.
- Synced `Vault/Master Instructions.md`, `Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md`, `README.md`, engineering governance logs, and `tests/test_conversation_cache.py`.
