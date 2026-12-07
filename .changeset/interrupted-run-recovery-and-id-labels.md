---
type: minor
---

### Added
- Automatic startup reconciliation (`reconcile_interrupted_runs` in `src/nexus/core/run_logger.py`, invoked during FastAPI `lifespan` in `src/nexus/api/main.py`) that finalizes orphaned `status='running'` runs as `interrupted` with computed token/cost/latency metrics and recovers stranded chat turns (including completed subagent/LLM partial outputs and full `ThinkingPanel` trace) into `messages`.
- `run_id` and `run_status` propagation in `get_chat_history()`, SSE `done` frames, and frontend chat message models (`gui/src/lib/api/agents.ts`, `gui/src/components/chat/types.ts`, `gui/src/app/chat/page.tsx`), plus amber `⚠ Interrupted` status pills in both Chat and Audit GUIs.
- Click-to-copy `Run ID: #<run_id>` in the per-message `⋮` menu (`ChatMessageItem.tsx`) and clickable `Run ID` / `Conv ID` header badges in `gui/src/app/audit/page.tsx`.
- Regression tests in `tests/test_chats_db_telemetry.py` covering stranded-turn recovery, non-stranded run status finalization, idempotency, and `revert_last_turn()` cleanup.

### Changed
- Standardized ID labels across Chat and Audit UIs: relabeled `Thread ID: #<msg_id>` to `Message ID: #<msg_id>` in `ChatMessageItem.tsx`, unified branched sidebar items under `Conv ID:` / `Parent Conv ID:` in `ChatSidebar.tsx`, and replaced `Thread ID:` with `Conv ID:` (plus `conversation_id` search support) in `gui/src/app/audit/page.tsx`.
