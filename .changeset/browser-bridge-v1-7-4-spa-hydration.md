---
type: patch
---
### Fixed
- **Nexus Browser Bridge `v1.7.4` — SPA Background-Tab Hydration Recovery (`tab_actions.js`, `background.js`, `manifest.json`, `browser_bridge.py`):**
  - Expanded self-contained `checkSpaDomReadyInFrame()` to detect HiringCafe (`hiringcafe.com` / `hiring.cafe` loading shells, `"Loading your feed..."`/`…`, and sparse nav-only shells), Ashby `/application` (`jobs.ashbyhq.com/*/application` `"Fetching application form"`), active `[aria-busy="true"]` containers (skipping hidden nodes and tiny nested widgets on long hydrated pages), and generic short loading-shell placeholders.
  - Updated `handleReadTabs()` to wait for SPA hydration on `hiringcafe.com` and `jobs.ashbyhq.com/*/application` even when Chrome reports `status === "complete"`, and to perform a bounded settle retry whenever an initial read returns a short loading-shell placeholder (skipping selector misses).
  - Added per-window serialized (`withWindowFocusLock`) brief focus-and-restore hydration (`hydrateTabWithBriefFocus`) for throttled, unfocused, unpinned background SPA tabs: captures the window's prior active tab, activates the stuck tab with a bounded batch wall-clock budget (`18s`), and unconditionally restores focus in `finally` without disrupting pinned tabs, changing windows, or triggering clicks/submissions.
  - Bumped `BRIDGE_VERSION`, `EXPECTED_BRIDGE_VERSION`, and `manifest.json` version to `1.7.4`, with `hydration_outcome` diagnostics and unit tests across `tests/test_browser_extension_dom.js` (Test 31) and `tests/test_browser_bridge.py`.
