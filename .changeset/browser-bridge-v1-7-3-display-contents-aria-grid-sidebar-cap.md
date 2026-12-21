---
type: patch
---
### Fixed
- **Browser Bridge `v1.7.3` (`dom_extractor.js`):** Stopped `checkVisibility()` from pruning `display: contents` wrapper subtrees (such as Google Contacts `<c-wiz>` rows, CSS Grid/Subgrid wrappers, and SPA fragments) while keeping `hidden`, `aria-hidden="true"`, `display: none`, `visibility: hidden`, and `opacity: 0` elements filtered out.

### Changed
- **ARIA Grid / Table & Row GFM Serialization (`dom_extractor.js`):** Serialized non-native ARIA `role="table"|"grid"|"treegrid"` containers (and standalone `role="row"` elements outside grids) into aligned GFM Markdown tables so `text_filter` table slicing preserves headers.
- **Google Messages Sidebar Cap (`dom_extractor.js`, `manifest.json`, `background.js`, `browser_bridge.py`):** Raised `extractConversationSidebarMarkdown` cap from `50` to `200` conversations and reported total visible count when capped (`(200 of N visible; capped at 200)`), bumping extension/bridge version to `1.7.3`.
