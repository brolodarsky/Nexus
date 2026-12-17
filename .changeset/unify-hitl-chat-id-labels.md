---
type: minor
---

### Added
- Wired `run_id` end-to-end into HITL provenance (`transactions`, `hitl_outcomes`, and `get_recent_revisions()` in `src/nexus/core/hitl_queue.py`, `set_hitl_execution_context()` in `src/nexus/agent/api.py` and `src/nexus/agent/graph.py`, `/api/hitl` schemas in `src/nexus/api/routers/hitl.py`, `gui/src/lib/api/hitl.ts`, and `gui/src/app/hitl/page.tsx`) so HITL tickets link directly to their exact turn (`Run ID: #<run_id>`).
- Stamped a shared `llm_call_id` (`llm_<8-hex>`) across each LLM round-trip (`llm_call` -> token `info` -> `llm_thinking` -> `llm_response`) in `src/nexus/agent/graph.py`, `src/nexus/agent/subagent.py`, and `src/nexus/agent/runtime.py`, and surfaced compact click-to-copy `llm:<id>` and `evt:<id>` chips in `gui/src/components/AgentTraceVisualizer.tsx` (and Subagent Swarm thinking cards in `gui/src/app/audit/page.tsx`).
- Extracted `copyTextToClipboard` to `gui/src/lib/clipboard.ts` (re-exported from `gui/src/components/chat/types.ts`) so trace and chat components share it without circular imports.
- Added Node.js regression suite `tests/test_hitl_id_labels.js` plus pytest coverage in `tests/test_hitl_commit.py` (`test_run_id_propagation_across_hitl_transactions_revisions_and_outcomes`) and `tests/test_agent_tracking_and_graph.py` (`test_log_token_usage_and_call_nexus_llm_share_llm_call_id`).

### Changed
- Unified conversation, thread, and agent provenance labels across `/hitl`, `/chat`, and `/audit`:
  - Extended shared `formatShortId` in `gui/src/components/chat/types.ts` to preserve `:<suffix>` segments and removed the duplicate local `formatShortId` from `gui/src/app/hitl/page.tsx`.
  - Added `gui/src/lib/hitlLabels.ts` (`resolveHitlProvenance`, `formatHitlAgentRole`) to suppress redundant `Thread ID` pills when `thread_id === conversation_id` or `<conversation_id>:<agent_id>`, normalize legacy `"Commander"` / `"nexus_agent"` labels to `"Head Agent"`, replace the redundant `Agent ID:` pill on `/hitl` with a role hover tooltip, and standardize clickable `Conv ID:`, `Run ID:`, and distinct-only `Thread ID:` header pills.
  - Updated Audit sidebar cards (`gui/src/app/audit/page.tsx`) to `Conv ID: <shortId>`, replaced remaining `"thread"` UI strings in `ChatSidebar.tsx`, `BranchLineageBar.tsx`, `ChatInputBar.tsx`, and `MessageBranchTrigger.tsx`, and updated backend `"Commander"` defaults in `graph.py`, `api.py`, and `hitl_queue.py` to `"Head Agent"`.
