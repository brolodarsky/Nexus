---
type: patch
---
### Added
- **Chrome Browser Bridge `v1.4.3` Open Shadow DOM Support (`browser_extension/`, `browser_bridge.py`):**
  - Added shadow-host label resolution (`el.getRootNode().host` via `label`, `aria-label`, `aria-labelledby`, slotted light-DOM text, and outer `<label>` fallback, scoped to single-control shadow hosts) in `dom_extractor.js`, `form_filler.js`, and `tab_actions.js` so custom web component controls such as Amazon Katana `<kat-checkbox>`, Shopify Polaris, and Lit components render inline labels instead of blank `[ ] [ref=...]`.
  - Added self-contained `querySelectorAllDeep` recursive open-Shadow-DOM traversal across `dom_extractor.js` (stale `[data-nexus-ref]` / `[data-nexus-media-id]` cleanup, `getVisibleFormControls`, CSS `selector` scoping, active modal/form detection, and safe GET form inspection), `form_filler.js`, and `tab_actions.js` (`clickElementByRefInFrame` and `extractStampedMediaBlobsInFrame`).
  - Updated `form_filler.js` and `tab_actions.js` to dispatch `bubbles: true, composed: true` `input`/`change` events across shadow boundaries and synchronize single-control shadow host `.checked` / `checked` / `aria-checked` state alongside safety guards (disabled/readonly, sensitive payment/SSN heuristics, and `BLOCKED_CLICK_RE`).
  - Added Node.js DOM unit tests (Test 25 in `tests/test_browser_extension_dom.js`) covering `<kat-checkbox>` / `<kat-input>` / `<kat-radio>` / `<kat-button>` / `[role="switch"]` extraction, nested shadow roots, stale-ref cleanup, `fillFormFieldsInFrame` toggling, composed event propagation, `clickElementByRefInFrame`, and isolated `.toString()` `executeScript` serialization; bumped extension version to `1.4.3`.
