---
type: patch
---
### Added
- Exempted read-only report/export submit controls (e.g., `Generate report`, `Download`, `Export`) in Nexus Browser Bridge (`dom_extractor.js`, `tab_actions.js`, `v1.9.7`) so they expose clickable `[ref]` handles and work even with `allow_save=False`, provided no hard-blocked outbound/financial/destructive cue matches and any owning `<form>` contains no password or payment/SSN inputs.

### Changed
- Expanded two-tier `allow_save=True` gating in `dom_extractor.js` and `tab_actions.js` to allow `Upload file` / `upload` controls as `(save-gated)` refs while keeping them blocked when `allow_save=False`.
- Bumped Nexus Browser Bridge version to `1.9.7` across `manifest.json`, `background.js`, `browser_bridge.py`, `README.md`, and test suites.
