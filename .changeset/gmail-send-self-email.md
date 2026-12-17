---
type: minor
---
### Added
- Added `render_markdown_email_html` and self-only `send_self_email` (plus `--send-self` / `--no-html` CLI flags) in `src/nexus/shared_tools/gmail_engine.py`, locked strictly to the primary `"default"` mailbox so third-party and secondary accounts remain draft-only.
- Exposed `@tool send_self_email` in `src/nexus/shared_tools/shared.py` and registered it in `CORE_TOOLS` (`src/nexus/agent/runtime.py`) and `FastMCP` (`src/nexus/mcp/server.py`), keeping it excluded from all `SUBAGENT_TOOLS_*` profiles.
- Added unit tests in `tests/test_gmail_engine.py`, `tests/test_unified_mcp_and_tools.py`, and `tests/test_unified_telemetry_and_context.py` covering GFM table/XSS HTML rendering, multipart MIME self-only delivery, primary-account locking, and tool registry parity.
