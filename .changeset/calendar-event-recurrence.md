---
type: minor
---
### Added
- Added RFC 5545 recurring event support (`recurrence`) and IANA `time_zone` resolution in `src/nexus/shared_tools/calendar_engine.py` (`normalize_event_recurrence`, `format_recurrence_summary`, `get_calendar_timezone`, `create_event`, `update_event`, and `--recurrence` / `--timezone` CLI flags) supporting `RRULE`/`EXDATE`/`RDATE` rules (with bare `FREQ=...` auto-prefixing), automatic calendar `timeZone` attachment on timed recurring events, and clearing recurrence via `[]` on updates.
- Exposed `recurrence: Optional[List[str]]` and `time_zone: str` on `create_calendar_event` and `update_calendar_event` in `src/nexus/shared_tools/shared.py` with automatic 1:1 `FastMCP` parity.
- Added unit tests for recurrence validation, timezone plumbing, and `@tool` invocation in `tests/test_calendar_engine.py`.
