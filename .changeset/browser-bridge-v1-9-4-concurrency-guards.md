---
type: patch
---
### Added
- **Browser Bridge `v1.9.4` Epoch-Pinned `[ref]` CAS:** Stamped DOM references now encode a monotonic per-document epoch and short URL hash tag (`f0_e<epoch><urlTag>_<N>`) alongside `data-nexus-ref-url` pinning across `dom_extractor.js`, `form_filler.js`, `tab_actions.js`, and `browser_worker.py` regexes. Legacy `f0_<N>` fixtures remain supported.
- **Per-Tab Execution Mutex & Co-Operative Caller Tab Leases:** Added `withTabExecutionLock` in `background.js` (strict `tabExecutionLock -> windowFocusLock` lock ordering) plus per-`(profile_id, tab_id)` `asyncio.Lock` and short co-operative `caller_id` leases (`8.0s` TTL, released immediately on `fill_form` / `close_tabs`) in `src/nexus/api/routers/browser.py` and `src/nexus/shared_tools/browser_bridge.py`.

### Fixed
- **Multi-Agent Tab Collision Handling:** Eliminated silent cross-agent target drift when two conversations operate on the same live SPA tab (e.g., Google Messages). Out-of-date or URL-mismatched refs fail closed with `status: "stale_ref"` before scrolling, blurring, clicking, hovering, filling, or uploading.
- **Audit & Formatter Alignment:** `browser_formatters.py`, `browser_audit.py`, and `browser_worker.py` now surface `stale_count` and mark `stale_ref` outcomes as `effective_ok=False` with `action_status="stale_ref"`.

### Security
- **Stale-Ref Input Redaction:** `browser_audit.py` redacts `value_preview` to `[REDACTED — BLOCKED FIELD]` on `stale_ref` fill attempts just like `blocked` attempts so drafted payloads intended for another thread are never leaked into telemetry.
