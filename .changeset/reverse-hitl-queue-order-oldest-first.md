---
type: patch
---
### Changed
- Reversed the HITL review queue order to oldest-first (FIFO) in `get_pending_transactions()` (`ORDER BY created_at ASC, id ASC`), `/api/hitl/pending`, and the HITL GUI Review Queue so reviewers process pending edits chronologically with deterministic same-second tie-breaking.
