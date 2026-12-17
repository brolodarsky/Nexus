---
type: minor
---
### Added
- **Chrome Browser Bridge `v1.4.2` (`browser_extension/`, `browser_bridge.py`, `browser_formatters.py`, `api/routers/browser.py`, `shared.py`):**
  - Exempted idempotent read-only `<form method="get">` search/filter submit controls (e.g. Drupal Views `Apply` buttons) from blanket `type="submit"` blocking in `isBlockedClickElement`, `<input>` Markdown ref serialization, and `clickElementByRefInFrame`, while keeping `POST`, un-methoded forms, `formmethod="post"`, `reset`, password/file/payment/SSN forms, `BLOCKED_CLICK_RE` verbs, and `fill_browser_form` strictly blocked.
  - Added optional CSS `selector` scoping and pre-truncation heading/text `text_filter` slicing to `read_browser_tabs`, `POST /api/browser/read`, `browser_bridge.read_tabs()`, and `--selector` / `--text-filter` CLI flags, storing sliced captures under isolated `cache://tab/<slug>-<hash6>` keys without overwriting full-page URL captures.
  - Deduplicated the stale MV3 Chrome extension reload banner (`version_drift_callout`) to once per conversation across all five Browser Bridge Markdown formatters, with clean reset on version match and `chats_db.delete_conversation()`.
### Changed
- **Modularization & Agent Routing (`browser_extension/`, `browser_formatters.py`, `shared.py`, `AGENTS.md`):**
  - Split `background.js` into modular extension scripts (`dom_extractor.js`, `tab_actions.js`, `form_filler.js`) loaded via `importScripts`, and extracted Python Markdown formatters and drift tracking into `src/nexus/shared_tools/browser_formatters.py`.
  - Documented parallel `Promise.all` multi-tab fan-out (`open_browser_tabs` + batch `read_browser_tabs` + `close_browser_tabs`) in `@tool` and Python docstrings.
  - Clarified in `AGENTS.md` to prefer `nexus` MCP Browser Bridge tools first over Antigravity's built-in `browser` subagent (which requires `DevToolsActivePort` remote debugging).
