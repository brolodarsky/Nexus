---
type: minor
---
### Added
- Added native Google Calendar event notification overrides (`reminders`) in `src/nexus/shared_tools/calendar_engine.py` (`normalize_event_reminders`, `format_reminders_summary`, `create_event`, `update_event`, `list_events`, `format_events_as_markdown`, and `--reminder` CLI flag) supporting up to 5 `popup`/`email` alerts (`10m`, `2h`, `email:1d`, etc.), muting (`[]` / `none`), and restoring calendar defaults (`default`, including explicit empty `overrides` for `events.patch` JSON Merge Patch).
- Exposed `reminders: Optional[List[str]]` on `create_calendar_event` and `update_calendar_event` in `src/nexus/shared_tools/shared.py` with automatic 1:1 `FastMCP` parity.
- Added unit tests for reminder normalization, API serialization, Markdown rendering, and `@tool` invocation in `tests/test_calendar_engine.py`.
