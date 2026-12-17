---
type: minor
---
### Added
- Added native Google Calendar `eventLabelId` resolution (`get_event_labels`, `resolve_event_label_id`, and `eventLabelVersion=1` request URI injection) plus `label` parameters on `create_event`, `update_event`, and `--create --label` in `src/nexus/shared_tools/calendar_engine.py`, alongside `[Label]` prefix display in `format_events_as_markdown`.
- Exposed optional `label` parameters on `@tool create_calendar_event` and `@tool update_calendar_event` in `src/nexus/shared_tools/shared.py` (`FastMCP`-mirrored) supporting named labels (`Priority`, `Work`, `Life-Ops`, `Fitness`, `Routine`) and UUIDs.
- Added unit tests in `tests/test_calendar_engine.py` covering label resolution, `eventLabelVersion=1` URI injection, Markdown label rendering, and LangChain tool wrapper forwarding/errors.
