---
type: minor
---
### Changed
- Upgraded Nexus's Gemini `strong` tier (`EngineSettings.gemini_model_strong`, `1× Boost` escalation, Telegram `/strong` / `/neon` routing, and Chat UI `FALLBACK_MODELS`) from `gemini-4-argon` to `gemini-4-neon` (`$3.00` input / `$0.15` cached / `$15.00` output per 1M tokens, flat across its 1M unified context window).
- Added `gemini-4-neon` pricing, fuzzy family resolution, and `>128k` step-up exemption in `src/nexus/core/cost.py`, narrowed the `2026-12-01` Argon promotional pricing cutover strictly to `gemini-4-argon` so generic `tier="strong"` lookups resolve to Neon, and added `gemini-4-neon` provider/model resolution across `src/nexus/core/constants.py`, `src/nexus/agent/sanitization.py`, and `scripts/audit_run_costs.py`.
- Updated `gui/src/components/chat/types.ts` to replace the Strong fallback option with `Gemini 4 Neon`, migrate retired `"gemini-4-argon"` selections to `"strong"`, preserve `"GEMINI 4 ARGON"` badge formatting via `LEGACY_MODEL_LABELS`, and restrict legacy Argon rate fallback calculations to explicit `argon` traces.
- Preserved `gemini-4-argon` pricing tables, date-aware `as_of` cutover tests, and legacy badge labels for retrospective cost audits and historical chat threads.
