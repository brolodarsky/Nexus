---
type: minor
---
### Added
- **Universal External Agent Adapter (`src/nexus/adapters/`):** Added pure-stdlib `bridge.py` and `hook_cli.py` (`nexus-adapter-hook`) providing a `Vault/` write guard, HITL pending read overlays, `external_adapter_sessions` provenance cursor, `external_seen_rules` hydration sync, and one-shot `hitl_outcomes` delivery for external IDE and CLI harnesses.
- **Containerized Nexus Plugin Hooks (`.agents/plugins/nexus/hooks.json`, `README.md`):** Wired `PreToolUse`, `PostToolUse`, and `PreInvocation` lifecycle hooks into the workspace `nexus` plugin for Antigravity and documented universal multi-harness integration (`--harness <name>`).
- **HITL GUI `"External Agent"` Badge (`gui/src/lib/hitlLabels.ts`, `gui/src/app/hitl/page.tsx`):** Added `isExternalHitlAgent()` detection and cyan `"External Agent"` badges across the HITL queue sidebar and detail header while suppressing internal `/chat?conv=` deep links on external session IDs.
- **Test Coverage (`tests/test_external_agent_adapter.py`, `tests/test_hitl_id_labels.js`):** Added end-to-end adapter, `instruction_guard` sync, MCP provenance, outcome debouncing, Windows `cmd /c` subprocess, and GUI badge unit/source tests.

### Changed
- **Cross-Process Instruction & MCP Provenance Sync (`src/nexus/core/instruction_guard.py`, `src/nexus/mcp/server.py`, `AGENTS.md`, `tests/conftest.py`):** Synced external `Vault/` reads into `instruction_guard`, updated `FastMCP` session resolution to honor active external session cursors with `"External Agent"` default role, isolated `hitl.db` in pytest fixtures, and updated `AGENTS.md` for native reads + MCP-staged `Vault/` writes.
