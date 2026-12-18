---
type: minor
---
### Added
- Added `src/nexus/shared_tools/contacts_engine.py` — Google Contacts (People API v1) integration supporting search (with local phone-digit/substring fallback and optional auto-saved Other Contacts), list, get, create, and fetch-then-merge `etag` update (read + create + update only, no delete), with isolated `.secrets/token_contacts.json` OAuth token, 30s `AuthorizedHttp` timeouts, and CLI entrypoint.
- Registered 3 unified `@tool` wrappers (`search_contacts`, `create_contact`, `update_contact`) in `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` (`src/nexus/agent/runtime.py`), exposed 1:1 over `FastMCP` (`src/nexus/mcp/server.py`); added `search_contacts` (read-only) to `SUBAGENT_TOOLS_READONLY` while keeping contact mutators Orchestrator-only.
- Added unit and registry integration suite in `tests/test_contacts_engine.py`.

### Changed
- Updated `tests/test_unified_mcp_and_tools.py` (`35` core / `36` total tools), `tests/test_unified_telemetry_and_context.py`, `src/nexus/mcp/server.py` instructions, `README.md`, and `AGENTS.md` to reflect Google Contacts support.
