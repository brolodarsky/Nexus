---
type: patch
---
### Fixed
- Fixed cross-row and cross-cell token bleed in `RenderedMarkdownDiff` when deleting or editing rows inside multi-row GFM Markdown tables (e.g., ticket `#2223` on `Outbound Log.md`), where flat whole-table `rehypeInlineDiff` matched shared prefix cells across adjacent rows and injected deleted row text into neighboring rows.
- Stripped trailing `\` from table-escaped Obsidian wiki-links (`[[Target\|Alias]]`) in `convertObsidianNoteLinks` (`gui/src/components/MarkdownMessage.tsx`) so `#wikilink:` URLs never inherit a stray `%5C`.

### Changed
- Added structural row-by-row and cell-by-cell GFM table diffing (`splitGfmTableRow`, `parseGfmTable`, `computeTableRowSimilarity`, `diffGfmTables`, `foldUnchangedTableRows`, and `hasFoldableDiffContext`) to `gui/src/lib/markdownDiff.ts`.
- Added `InlineModifiedTableBlock` and `TableCellMarkdown` to `gui/src/components/RenderedMarkdownDiff.tsx`, rendering removed/added rows as isolated rose/emerald table rows, confining inline word diffing strictly within individual modified cells, tagging changed `<tr>` elements for accurate `DiffOverviewRuler` ticks, and folding long runs of unchanged table rows (integrated with the unified sticky toolbar's `Full context` toggle in `gui/src/app/hitl/page.tsx`).
- Extended `tests/test_markdown_diff.js` with regression coverage for GFM table row/cell parsing, `#2223` Citi row deletion and Justin Rebollo row edit isolation, same-date replacement non-collision, 2-column key/value pairing, large-table row folding, header/column changes, and component wiring invariants.
