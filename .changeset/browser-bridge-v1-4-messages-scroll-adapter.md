---
type: minor
---
### Added
- **Chrome Browser Bridge `v1.4.1` (`browser_extension/`, `browser_bridge.py`, `api/routers/browser.py`, `shared.py`):**
  - Added Google Messages for Web (`messages.google.com/web`) inbox sidebar extraction (`<nav>` `mws-conversations-list` with unread badges, normalized weekday timestamps, sidebar pagination placement, and resolved thread URLs), structured speaker/timestamp thread extraction (3-tier `aria-label` / outgoing attribute / bounding-box attribution, deduplicated nested link-preview content, and media attachment markers `data-nexus-media-id`).
  - Added single-tab `navigate_url` (with same-origin enforcement on pinned tabs) and SPA hydration polling (`waitForTabAndSpaReady`), ancestor-first custom-element & `column-reverse` thread container `scroll_direction` (`up`/`down`/`top`/`bottom`) + `scroll_passes` (`0-10`), form-scoped untyped `<button>` ref stamping + guarded `click_ref` (hard-blocking `Send`, `Submit`, checkout, form-owned submits, and delete controls), `save_media` attachment staging into `logs/browser_media/`, `checkVisibility()` hidden-modal input filtering, hover-hidden external `<a href>` preservation, and `[State | Viewport]` orientation headers (`cache_delta`, `page_status`, `form_stats`, `scroll_percent`).
  - Added matching `--navigate`, `--scroll`, `--scroll-passes`, `--click-ref`, and `--save-media` CLI flags on `python -m nexus.shared_tools.browser_bridge` while preserving `31` `CORE_TOOLS` / `32` `TOOLS` `FastMCP` parity.
### Changed
- **External Agent Adapter Parity (`src/nexus/core/trace.py`, `src/nexus/agent/subagent.py`, `src/nexus/core/conversation_cache.py`):**
  - Routed `AgentTracer._print()` directly to `sys.stderr` when `NEXUS_STDIO_MCP=1` so concurrent MCP tool/subagent calls never write trace output onto `stdio` JSON-RPC `stdout`.
  - Propagated `"External Agent"` / `"external:<harness>:<subagent-id>"` provenance into `spawn_subagent` contexts invoked under an External Agent MCP session.
  - Updated `conversation_cache.get_active_conversation_id()` to check `resolve_active_external_session()` before falling back to `"nexus_primary"`, unifying standalone CLI `browser_bridge` captures with the active External Agent `cache://tab/...` scope.
