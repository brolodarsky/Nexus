---
type: minor
---
### Added
- Asynchronous `hitl_outcomes` ledger in `src/nexus/core/hitl_queue.py` recording `approved`, `rejected`, `rolled_back`, `rebased`, `stale_base`, and `rebase_conflict` lifecycle transitions (plus `transactions.rejection_reason` and `transactions.resolved_at`), routing subagent tickets back to their parent conversation.
- KV-cache-safe turn-start `[HITL Outcomes Since Last Turn]` injection in `src/nexus/agent/api.py` (`prepend_hitl_outcomes_to_prompt`) that marks notices delivered only after `chats.db` persistence and reopens them on `revert_last_turn()`.
- Unified `@tool get_hitl_outcomes` in `src/nexus/shared_tools/shared.py` (`CORE_TOOLS` + `FastMCP` 1:1 parity) and `GET /api/hitl/outcomes` in `src/nexus/api/routers/hitl.py`.
- Optional inline rejection-reason input in `gui/src/app/hitl/page.tsx` wired to `POST /api/hitl/{tx_id}/reject` and `gui/src/lib/api/hitl.ts`.
- HITL outcome directive in `Vault/Master Instructions.md` §3.1 and regression suite `tests/test_hitl_outcomes.py`.
