---
type: minor
---
### Added
- **Custom SPA Navigation, Sidebar, Tab, Pagination & Expand Ref Discovery (`v1.6.0`):** Extended `dom_extractor.js` (`classifyInteractiveElement`, `extractControlLabel`, `extractNavigationChromeMarkdown`, `hasPointerCursor`, `inspectNavContext`) to stamp non-destructive `data-nexus-ref` handles on ARIA interactive roles (`button`, `tab`, `menuitem`, `menuitemcheckbox`, `menuitemradio`, `treeitem`, `option`, `link`), native `<summary>` accordions, `aria-expanded` / `aria-haspopup` toggles, nav/sidebar/tab/pagination `<a>` links, and compact `cursor: pointer` / `tabindex` / `onclick` `<div>`/`<span>`/`<li>` controls (including clickable `<li>` pagination/menu items, `Expand` toggles, and collapsed rail icons), while surfacing sidebar/chrome controls outside `<main>` under `## Navigation & Sidebar Controls` when `include_refs=True`.
- **Hover-Flyout Portal Extraction (`## Active Menus & Popovers`):** Extended `extractActiveOverlaysMarkdown` to capture visible `position: absolute` / `fixed` or ARIA `[role="menu"]` / `[role="listbox"]` / `[role="tooltip"]` flyouts, popovers, submenus, and dropdown portals mounted outside `<main>`.
- **Guarded `hover_ref` Support End-to-End:** Added self-contained `hoverElementByRefInFrame` (`tab_actions.js`, dispatching `pointerenter`, `pointerover`, `mouseenter`, `mouseover`, and `mousemove` with center coordinates while blocking disabled and sensitive inputs), Phase B1 handling + 450ms flyout settle wait (`background.js`), `hover_ref` / `--hover-ref` forwarding (`browser_bridge.py`, `api/routers/browser.py`, `shared.py`), `Hover Action` Markdown formatting (`browser_formatters.py`), and multi-profile filter-fanout 400 guards.
- **Verification Suites:** Added Node DOM Test 27 (`tests/test_browser_extension_dom.js`) and `test_hover_ref_forwarding_formatting_and_multi_profile_guard` (`tests/test_browser_bridge.py`).

### Changed
- Bumped Nexus Browser Bridge extension and expected protocol version from `1.5.0` to `1.6.0` across `manifest.json`, `background.js`, and `browser_bridge.py`.

### Fixed
- Fixed `<li>` early return in `dom_extractor.js` `nodeToMarkdown` that prevented clickable pagination and menu `<li>` elements from receiving `data-nexus-ref` handles.
- Fixed nested ref corruption by using plain-text `extractControlLabel` instead of recursive `renderChildren()` inside interactive control and `<a>` label extraction.

### Security
- Expanded `BLOCKED_CLICK_RE` (in both `dom_extractor.js` and `tab_actions.js`) to hard-block `save`, `publish`, `unpublish`, `republish`, `relist`, `re-list`, `appeal`, `payment`, `payout`, and `withdraw` alongside existing `send`/`submit`/`pay`/`checkout`/`delete`/`remove`/`sign out`/`log out` verbs.
- Fixed short-circuit bypass in `tab_actions.js` `clickElementByRefInFrame` so `aria-label`, `title`, `value`, `aria-labelledby`, and shadow-host labels are all concatenated into `labelBundle` (closing bypasses like `<div role="button" aria-label="Delete listing">×</div>`), and added token-bounded `BLOCKED_ATTR_RE` checks for icon-only `delete-btn` / `save_button` classes/testids.
- Extended `form_filler.js` Guard 1 to explicitly block `<a>`, `<summary>`, and non-form ARIA navigation/button/tab/menu roles from draft-fill operations.
