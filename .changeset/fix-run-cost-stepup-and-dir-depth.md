---
type: patch
---
### Fixed
- Fixed `build_subagent_summaries_from_events()` in `src/nexus/core/run_logger.py` aggregating multi-turn token counts before calling `calculate_token_cost()` / `calculate_cache_savings()`, which falsely triggered per-call context-window step-up multipliers (such as Claude Haiku 5.5's `>100k` 5x step-up across multi-turn subagents) and could misprice mid-run fallback models. Costs and cache savings now accumulate per LLM API call (using wire-time `cost_usd` when present or pricing each call's token counts individually).

### Changed
- Defaulted non-root subfolder scans in `@tool get_directory_structure` (`src/nexus/shared_tools/shared.py`) to `max_depth=2` (with an optional `max_depth` parameter so callers can still request `max_depth=3+` when needed), collapsing deep `Archive/` subtrees inline to reduce directory-listing context bloat.
- Strengthened `Vault/Orchestrator Instructions.md` and `spawn_subagent` (`src/nexus/agent/subagent.py`) guidance to pass sliced `context_files` (`:1-90` or `:1-60,tail:40`) for large living trackers and chronological logs.
