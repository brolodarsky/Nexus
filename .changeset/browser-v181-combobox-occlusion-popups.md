---
type: patch
---
### Added
- Deferred two-phase macrotask `Enter` search triggering (`triggerDeferredSearchEnterInFrame`, 65ms settle) and expanded safe combobox eligibility (`SEARCH_SIGNAL_RE` + `hasAdjacentSearchButton`) for React 18 / Next.js controlled search inputs while preserving POST/mutating/sensitive hard blocks.
- Z-index occlusion hit-testing (`elementFromPoint` piercing open shadow roots) in `renderSetOfMarkOverlayInFrame` (`occluded_refs`) so open popovers/modals prevent background controls from painting overlapping Set-of-Mark badges.
- MAIN-world `window.open()` popup interception (`installClickPopupTrackerInMainWorld` / `drainClickPopupTrackerInMainWorld` with 1800ms failsafe restore) and child-tab detection (`openerTabId`) during `click_ref`, surfacing `opened_tab_id`/`opened_url` and `popup_blocked_url` in Markdown formatters and `browser_audit` telemetry.
- Safe ATS popup origin admission (`_KNOWN_SAFE_ATS_DOMAINS`, SSRF & query-length guarded), post-fill `## Post-Fill Live UI & Updated Refs` digests, and priority popover/search-button ordering in `browser_worker.py` `## Live Tab Snapshot`.

### Fixed
- SSR header-control hydration race in `checkSpaDomReadyInFrame` / `isLikelyLoadingShellResult` (`hiringcafe_hydrating_controls`) so unfocused HiringCafe search tabs wait for `<input>`/`[role="combobox"]` controls to mount before stamping pre-hydration refs.
- Hidden `search_trigger=BLOCKED` outcomes in `browser_worker.py` `state.draft_fills` and `state.action_log` (now surfaced explicitly alongside `search_blocked_count` in `browser_audit.py`).
- Bumped Chrome Browser Bridge version to `1.8.1` across `manifest.json`, `background.js`, and `browser_bridge.py`.
