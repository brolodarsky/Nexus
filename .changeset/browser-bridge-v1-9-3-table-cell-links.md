---
type: patch
---
### Fixed
- Guarded `TABLE_CHEVRON_GLYPH_RE` in `dom_extractor.js` so signed currency/numeric cells (e.g., `−$350.00`, `-$100.00`, `+$50.00`, `-42.5`) no longer false-positive as expandable table row toggles, while keeping `▸`, `+ Expand`, and `− Section` working.
- Updated native `<table>` serialization in `dom_extractor.js` to isolate nested tables/rows across Shadow DOM and render `<td>` cells via `nodeToMarkdown` (keeping `<th>` and nested-table cells plain), preserving clickable `[ref=...]` handles on light-DOM anchors, SPA `javascript:`/`#` links, buttons, icon controls, and Shadow DOM widgets while keeping safety blocks active.
- Added `withdrawal` alongside `withdraw` in `BLOCKED_CLICK_RE`, `HARD_BLOCKED_CLICK_RE`, and `HARD_BLOCKED_NON_REMOVE_RE` across `dom_extractor.js` and `tab_actions.js` so bank withdrawal links stay hard-blocked.

### Changed
- Added `<slot>` projection support (`assignedNodes({ flatten: true })`) to `extractControlLabel`, Shadow DOM piercing to `resolveTableRowToggle`, and custom-element fallback with composed anti-wrapper checks to `classifyInteractiveElement`.
- Raised the non-`http(s)` SPA anchor label cap from `80` to `120` chars, added `#`/`javascript:` and shadow-host pointer action signals, and bounded non-chrome SPA body anchor refs under `MAX_BODY_LINK_REFS` (`80`/frame).
- Bumped Nexus Browser Bridge to `v1.9.3` across `manifest.json`, `background.js`, `browser_bridge.py`, `README.md`, and test suites.
