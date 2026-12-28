---
type: patch
---
### Added
- Added `gui/src/components/audit/ExpandablePromptText.tsx` providing overflow-aware `Show full prompt` / `Show less` expansion, a scrollable selectable full-text container, and a copy button without bubbling clicks/keys to parent run-header banners.

### Fixed
- Wired `ExpandablePromptText` into `/audit` Run Header Banners (`gui/src/app/audit/page.tsx`) and delegated relay/subagent goal cards (`gui/src/components/audit/AuditStoryTimeline.tsx`), and added text-selection / keyboard-target guards on the collapsible run banner.
- Added hover `title` tooltips for truncated conversation headers in `/audit` (`gui/src/app/audit/page.tsx`) and sidebar thread titles (`gui/src/components/audit/AuditRunSidebar.tsx`).
