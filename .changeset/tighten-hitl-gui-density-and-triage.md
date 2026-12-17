---
type: minor
---
### Added
- Added universal drag-resizable side columns with `localStorage` browser cache persistence (`gui/src/components/ColumnResizeHandle.tsx`: `useResizableColumn` + `<ColumnResizeHandle />` with pointer capture, double-click default reset, keyboard `ArrowLeft`/`ArrowRight`/`Home`/`End`/`Enter` support, and responsive `--panel-width` CSS variables) across all 7 Control Panel side panels: Global `Sidebar.tsx` (`nexus_sidebar_width`), HITL Review Queue (`nexus_hitl_queue_width`), Chat Conversations (`nexus_chat_sidebar_width`), Brain Explorer (`nexus_vault_sidebar_width`), Audit Log Run List (`nexus_audit_sidebar_width`), Tools Portfolio Explorer (`nexus_tools_sidebar_width`), and Home `PinnedNotesReader.tsx` (`nexus_home_reader_width`).
- Added a unified sticky sub-toolbar and imperative hunk jumper (`↑ 1/N ↓`, `RenderedMarkdownDiffHandle`) in `gui/src/app/hitl/page.tsx` and `gui/src/components/RenderedMarkdownDiff.tsx`, alongside input-guarded keyboard triage shortcuts (`J`/`K` or `↓`/`↑` tickets, `N`/`P` hunks, `A` approve, `R` reject, `V` view cycle, `E` reasoning toggle, `[` queue rail toggle).
- Added safe non-delete batch approval (`Approve All (N)`) in `gui/src/app/hitl/page.tsx` that commits eligible pending edits sequentially in ascending ticket ID order, excludes destructive `delete` tickets for explicit review, and pauses automatically into the 3-way conflict view on HTTP 409 disk drift.
- Added compound copy + deep-link provenance pills in `gui/src/app/hitl/page.tsx` with URL query-param hydration in `gui/src/app/vault/page.tsx` (`?note=` with `Vault/` prefix normalization and parent folder sync), `gui/src/app/chat/page.tsx` (`?conv=`), and `gui/src/app/audit/page.tsx` (`?run=`).
- Added a live pending HITL count badge across expanded desktop, collapsed rail, and mobile bottom navigation in `gui/src/components/Sidebar.tsx`, synchronized in 0ms via `HITL_QUEUE_UPDATED_EVENT` (`gui/src/lib/api/hitl.ts`).

### Changed
- Overhauled vertical and horizontal layout density in `gui/src/app/hitl/page.tsx` and `gui/src/components/RenderedMarkdownDiff.tsx`: compacted the detail header, converted Agent Reasoning into a single-row inline summary banner (`line-clamp-1` expanding on click), hid unchanged YAML frontmatter in `Rendered Diff` by default behind an on-demand `🏷️ FM` toggle, tightened default folded context to `1` block around edits, compacted Review Queue cards to 3 lines (`defaultWidth: 288px`) with `localStorage` collapse persistence, and tightened viewport/article padding.
- Consolidated `ChatSidebar.tsx`'s bespoke 79-line inline pointer-resize implementation onto the shared `ColumnResizeHandle` component while preserving existing `CHAT_SIDEBAR_WIDTH_KEY` (`nexus_chat_sidebar_width`) storage values.

### Fixed
- Fixed the 64px dead bottom strip on desktop in `gui/src/app/hitl/page.tsx` by switching from `md:h-[calc(100vh-4rem)]` to `md:h-screen md:overflow-hidden`.
- Removed all 23 undefined `background-light` and `background-dark` Tailwind v4 classes in `gui/src/app/hitl/page.tsx` that caused harsh white `currentColor` fallback borders and transparent card surfaces, replacing them with canonical `border-border-subtle`, `bg-bg-secondary`, and `bg-bg-surface` tokens.
