---
type: patch
---
### Changed
- Clarified IDE vs. `nexus` FastMCP tool-routing boundaries in `AGENTS.md` and `FastMCP("nexus", instructions=...)` (`src/nexus/mcp/server.py`) across both Resident and Builder IDE sessions: native IDE file tools handle local `Vault/` and codebase read/edit/write operations (avoiding MCP ~4 KB inline truncation spills, `hitl.db`-vs-disk split-brain, and duplicate `instruction_guard` retries), while `nexus` MCP handles `search_vault`, `get_recent_modifications`, `cache://` handles, and external Nexus integrations.
- Added `NEXUS_CONVERSATION_ID` session scoping fallback (defaulting to `"mcp_session"`) in `src/nexus/mcp/server.py`.
