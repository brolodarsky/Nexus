---
type: minor
---
### Added
- Added `close_browser_tabs` (`browser_bridge.close_tabs()`, `POST /api/browser/close`, `--close --tab-id <id...> [--allow-pinned]` CLI, and `"close_tabs"` Chrome Extension WebSocket handler) to close 1–20 explicit Chrome tabs by integer `tab_id` while protecting pinned tabs by default (`allow_pinned=False`), bound strictly to `CORE_TOOLS` / `FastMCP` (Orchestrator-only; excluded from subagents).
### Changed
- Bumped Nexus Browser Bridge extension (`manifest.json`, `background.js`, `popup.html`) and `EXPECTED_BRIDGE_VERSION` (`browser_bridge.py`) from `1.2.0` to `1.3.0`.
