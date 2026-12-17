---
type: patch
---
### Added
- Added pure HITL queue reconciliation helpers (`gui/src/lib/hitlQueueSync.ts`) and a manual **Refresh Review Queue** button in the `/hitl` queue header (`gui/src/app/hitl/page.tsx`), backed by regression coverage in `tests/test_hitl_queue_sync.js`.

### Fixed
- Automatically keep the `/hitl` Review Queue, queue count badge, selected ticket state, and Recently Applied undo ledger in sync via 5-second visible-tab polling plus `visibilitychange`, `focus`, and `online` recovery without loading flicker or resetting the reviewer's active ticket.
- Coordinated `gui/src/components/Sidebar.tsx` to skip redundant background polling while `/hitl` is active and rely on 0ms `nexus:hitl-updated` broadcasts from `/hitl` (adding `visibilitychange` and `online` recovery off `/hitl`).
