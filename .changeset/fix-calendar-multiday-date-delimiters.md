---
type: patch
---
### Fixed
- **Calendar Multi-Day Date Delimiters (`src/nexus/shared_tools/calendar_engine.py`, `src/nexus/shared_tools/shared.py`):** Updated `format_events_as_markdown()` to group events by calendar date under explicit `#### Weekday, Mon DD (YYYY-MM-DD)` headings, sort all-day events above timed events per day without duplicate headers when Google API ordering interleaves them, annotate multi-day all-day spans (`All Day (through ...)`), annotate cross-midnight timed events, emit range titles in the `calendar_engine.py` CLI for `--days > 1`, and clamp negative `days_back` consistently in `get_calendar_schedule()`.
