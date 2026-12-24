---
type: minor
---
### Added
- **Multi-Relay Cheap-Model Visual Browser Worker (`src/nexus/agent/browser_worker.py`, `@tool run_browser_task`):** Delegates multi-step browsing, unfamiliar layout exploration, and assisted form drafting to short-lived `low` / `ultralow` vision-capable model legs bound strictly to 4 compact tools (`browser_step`, `browser_fill`, `record_finding`, `complete_or_handoff`), with tab/origin/IP/query-length sandboxing, single-frame ephemeral Set-of-Mark screenshot injection, hybrid append-only `cache://browser_task/<slug>` relay ledgers, and a 3-strike stuck-loop circuit breaker.
- **Set-of-Mark (`[ref]`) Viewport Screenshots & 2D Spatial Layout Landmarks (`browser_extension/` `v1.8.0`, `browser_bridge.py`, `api/routers/browser.py`, `browser_formatters.py`):** Added zero-permission `capture_screenshot` / `--screenshot` + `annotate_refs` / `--no-annotate` capturing Pillow-downscaled (`<=1440px`) JPEG screenshots overlaid with high-contrast `[ref]` badges (light + open Shadow DOM, unconditional cleanup & focus restore in `finally`), plus `layout_archetype`, landmark `regions`, and above/in/below-fold ref counts.
- **Weird-Field DOM Extraction (`dom_extractor.js` `v1.8.0`):** Added bounded (`30`/frame) unlabeled icon-only control label rescue (`data-testid`, `data-icon`, `<svg aria-label>`, `<use href>`, icon classes) with strict safety blocklist enforcement, `<dl><dt><dd>` and ARIA `term`/`definition` key-value Markdown pairing, and `form_stats.collapsed_disclosures` (`aria-expanded="false"` + closed `<details>`).

### Changed
- Bumped Chrome Extension `BRIDGE_VERSION`, `manifest.json`, and `EXPECTED_BRIDGE_VERSION` to `1.8.0`.
- Slimmed browser & `spawn_conversation` `@tool` docstrings so all `41` unified `TOOLS` (`40` `CORE_TOOLS` + `spawn_subagent`, 1:1 `FastMCP` parity) remain under `<20,000` description chars (`18,802` chars).

### Fixed
- Preserved rendered Markdown and stamped `[ref=...]` handles on compact (`<200`-char) interactive pages in `dom_extractor.js` instead of overwriting them with raw `innerText`.
