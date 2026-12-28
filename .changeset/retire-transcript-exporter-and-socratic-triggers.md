---
type: patch
---
### Removed
- Deleted `src/nexus/shared_tools/export_conversation.py`, `@tool export_agent_conversation` (`CORE_TOOLS` `40 -> 39`, `TOOLS` `41 -> 40` across `NexusAgent` and `FastMCP`), `tests/test_export_conversation.py`, and `--reload-exclude export_conversation.py` from `start.ps1`.
- Updated `tests/test_unified_mcp_and_tools.py` and `tests/test_unified_telemetry_and_context.py` to assert the retired tool/module are absent and verify exact 1:1 parity across `40` unified tools.

### Changed
- Removed standing Socratic walkthrough and session transcript archival triggers from `AGENTS.md` and `README.md` (passive educational code commenting in `.agents/rules/code_commenting_standards.md` remains active).
