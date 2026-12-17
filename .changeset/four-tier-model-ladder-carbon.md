---
type: minor
---
### Added
- Symmetric 4-tier cross-provider model ladder (`ultra`, `strong`, `medium`, `low`, preserving `ultralow` as an internal subagent alias) across `src/nexus/core/config.py`, `src/nexus/core/constants.py`, `src/nexus/core/cost.py`, and `gui/src/components/chat/types.ts`:
  - **Ultra:** `gemini-4-carbon` (`$4.00 / $0.20 / $20.00` flat 1M), `claude-fable-5-2` (`$8.00 / $0.20 / $40.00` flat 1M), and `gpt-6-astra` (`$10.00 / $1.00 / $50.00` ≤272K; `$20.00 / $2.00 / $75.00` >272K).
  - **Low:** `gemini-3.5-flash-lite` (`$0.30 / $0.03 / $2.50` flat 1M) and `gpt-6-luna` (`$0.10 / $0.01 / $0.50`).
- `/ultra`, `/carbon`, `/fable`, `/astra`, and `/sol` tier override commands in `src/nexus/shared_tools/telegram_bridge.py`.
- `ultra`-tier `1× Boost` auto-revert, `Sticky Ultra` toggle, and rose badge styling across `gui/src/app/chat/page.tsx`, `gui/src/components/chat/ChatInputBar.tsx`, and `gui/src/components/chat/ChatMessageItem.tsx`.

### Changed
- Extended `180s` / `1`-retry reasoning timeout budgets (`constants.py`), `C3` subagent tier clamping (`subagent.py`), and cross-provider message provider inference (`sanitization.py`) to cover `"ultra"` models (`gemini-4-carbon`, `claude-fable-5-2`, `gpt-6-astra`, `gpt-6-luna`).
- Switched `transcribe_media.py` default fallback model to `gemini-3.5-flash-lite` and updated `scripts/audit_run_costs.py` model inference for the 4-tier catalog.

### Removed
- Retired `gemini-3.8-flash` (and `gpt-5.4-mini`) from active tier defaults, `_MODEL_CATALOG_META`, and `FALLBACK_MODELS` ahead of the Jan 1, 2027 Gemini 3.8 Flash price hike, while retaining date-aware historical rate and label lookups (`cost.py`, `RETIRED_MODEL_REPLACEMENTS`, `LEGACY_MODEL_LABELS`) for SQLite audit accuracy.
