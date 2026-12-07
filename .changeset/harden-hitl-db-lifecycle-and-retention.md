---
type: minor
---
### Added
- `nexus_hitl_retention_days: int = 90` in `src/nexus/core/config.py` and `prune_hitl_history()` + CLI entrypoint (`python -m nexus.core.hitl_queue --prune [--days N] [--dry-run]`) in `src/nexus/core/hitl_queue.py` to prune expired resolved `hitl_outcomes`, `revisions`, and `transactions` while preserving all `'pending'` cards.
- `cleanup_hitl_for_conversation()` in `src/nexus/core/hitl_queue.py`, wired into `chats_db.delete_conversation()`, to cancel pending cards (including `:subagent-*` child threads) and delete undelivered `hitl_outcomes` when a conversation is deleted.
- Automatic non-fatal `prune_hitl_history()` run on FastAPI startup in `src/nexus/api/main.py`.

### Changed
- Converted `get_db_connection()` in `src/nexus/core/hitl_queue.py` to a `@contextmanager` (`with get_db_connection() as conn:`) and refactored all callers (`hitl_queue.py`, `telegram_bridge.py`, `tests/test_stop_and_revert.py`) to close SQLite handles deterministically on exceptions.
- Fixed double-quoted SQL literal `WHERE status = "pending"` in `get_pending_transactions()`.
