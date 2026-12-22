---
type: minor
---
### Changed
- **Gemini Medium Tier Upgrade (`gemini-4-hydrogen` → `gemini-helium`):** Switched `gemini_model_medium`, `TIER_FALLBACK_PRICING["medium"]`, the active Next.js Chat UI catalog (`FALLBACK_MODELS`, `ModelOption`, `ChatPage`, `ChatInputBar`), and `get_available_models()` to Google's `gemini-helium` (`$1.50` input / `$0.075` cached [95% implicit discount] / `$7.50` output per 1M tokens, flat across the 1M unified context window, >40% fewer output tokens per task).
- **Backward Compatibility & Legacy Audit Integrity:** Added `gemini-helium` / `gemini-4-helium` / `helium` routing and pricing resolution across `constants.py`, `cost.py`, `sanitization.py`, `scripts/audit_run_costs.py`, and `gui/src/components/chat/types.ts` (including flat >128k step-up exemption) while retaining `gemini-4-hydrogen` pricing, audit inference, explicit override routing, and `LEGACY_MODEL_LABELS` formatting for historical records.
- **Test & Docs Sync:** Updated `tests/test_model_config_and_resilience.py`, `tests/test_cost_tracking.py`, `tests/test_chat_model_memory.js`, `README.md`, and engine/GUI comments (`graph.py`, `runtime.py`, `subagent.py`, `api/routers/agents.py`, `telegram_bridge.py`).
