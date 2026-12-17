---
type: minor
---
### Added
- Built a zero-dependency Markdown block, YAML frontmatter, and inline word Myers diff engine (`gui/src/lib/markdownDiff.ts`), Rehype HAST inline word-diff plugin (`gui/src/lib/rehypeInlineDiff.ts`), and `<RenderedMarkdownDiff />` viewer (`gui/src/components/RenderedMarkdownDiff.tsx`) that renders unified diff hunks directly through `<MarkdownMessage />` and `<NoteFrontmatter />`—merging modified bullets/paragraphs into a single inline-diffed block (zero duplicated paragraphs), diffing YAML array properties (`instructions:`, `tags:`, `aliases:`) item-by-item with untouched rules hidden by default, folding distant unchanged context behind expandable dividers, and painting a live Monaco-style **Scrollbar Diff Overview Ruler** (`DiffOverviewRuler`) with emerald/rose/dual-lane ticks, click-to-jump, drag scrubbing, and a zero-re-render `requestAnimationFrame` viewport slider.
- Registered a custom `nexus-unified-dark` Monaco editor theme in `gui/src/app/hitl/page.tsx` matching the Nexus `#06080f` deep-space palette (including vibrant emerald/rose `diffEditorOverview` scrollbar ruler tokens) and added a `Rendered / Raw` mode switcher to the 3-way stale-base conflict inspector.
- Added Node.js regression suite `tests/test_markdown_diff.js` verifying Markdown block segmentation, DP block similarity pairing, HAST inline `<del>`/`<ins>` splicing, item-by-item YAML list diffing, context folding, and single-window unified diff invariants.

### Changed
- Locked the HITL review surface (`gui/src/app/hitl/page.tsx`) unconditionally to single-window unified diff mode (`renderSideBySide: false`) across all desktop and mobile viewports—eliminating side-by-side split panes—with `✨ Rendered Diff` as the default review tab alongside `📝 Raw Unified Diff` and `👁️ Preview Result` (now rendering frontmatter via `<NoteFrontmatter />`).
