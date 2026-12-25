---
type: patch
---
### Added
- Standalone primary-body card/action `<a href>` `[ref]` stamping in `dom_extractor.js` (`MAX_BODY_LINK_REFS = 80`), giving links such as `Job Posting` clickable Set-of-Mark badges while keeping inline mid-sentence prose `<p>`/`<blockquote>` links and `opacity: 0` hover-hidden links unstamped.
- Zero-step-cost bookkeeping in `browser_worker.py` (`_BOOKKEEPING_TOOLS`: `record_finding`, `complete_or_handoff`), and 1-step in-tab auto-follow for admitted `popup_blocked_url` targets (`same-domain` or `_KNOWN_SAFE_ATS_DOMAINS`).

### Changed
- Raised `run_browser_task` / `execute_browser_task` relay budgets from `3 × 6` (`28,000` input tokens) to `4 × 15` (clamps `1-8` relays, `2-30` steps/relay, `65,000` input tokens) so standard browser workflows complete within Leg 1 without mid-flow context wipes.
- Bumped Chrome Browser Bridge version to `1.8.2` across `manifest.json`, `background.js`, and `browser_bridge.py`.

### Fixed
- Tightened `checkSpaDomReadyInFrame()` HiringCafe SSR header-control check from `input:not([type="hidden"])` to text/search/combobox inputs so saved-search `<input type="checkbox">` switches cannot falsely signal header hydration.
- Guarded `state.tab_snapshots` in `browser_worker.py` so `selector` / `text_filter` sliced reads do not overwrite full-page tab control snapshots.
