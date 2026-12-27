"""
test_calendar_engine.py — Regression tests for calendar Markdown date delimiters and schedule window bounds.
"""

from datetime import datetime
from unittest.mock import patch

import pytest


def test_format_events_multiday_timed_and_all_day():
    """Multi-day timed + all-day events render distinct chronological day headings with IDs and notes."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    events = [
        {
            "id": "ev_day1_allday",
            "summary": "Conference Day 1",
            "start": "2026-12-10",
            "end": "2026-12-11",
            "description": "<p>Badge pickup at lobby</p>",
        },
        {
            "id": "ev_day1_timed",
            "summary": "Deep Work",
            "start": "2026-12-10T14:00:00-05:00",
            "end": "2026-12-10T16:00:00-05:00",
            "description": "",
        },
        {
            "id": "ev_day2_timed",
            "summary": "Morning Sync",
            "start": "2026-12-11T09:30:00-05:00",
            "end": "2026-12-11T10:00:00-05:00",
            "description": "Bring Q4 roadmap",
        },
    ]

    md = format_events_as_markdown(events, title="Schedule (Thu, Dec 10 – Fri, Dec 11)")

    assert "### Schedule (Thu, Dec 10 – Fri, Dec 11)" in md
    assert "#### Thursday, Dec 10 (2026-12-10)" in md
    assert "#### Friday, Dec 11 (2026-12-11)" in md
    assert md.index("#### Thursday, Dec 10 (2026-12-10)") < md.index("#### Friday, Dec 11 (2026-12-11)")
    assert "- **All Day**: Conference Day 1 (id: `ev_day1_allday`)\n  - *Notes:* Badge pickup at lobby" in md
    assert "- **14:00 – 16:00**: Deep Work (id: `ev_day1_timed`)" in md
    assert "- **09:30 – 10:00**: Morning Sync (id: `ev_day2_timed`)\n  - *Notes:* Bring Q4 roadmap" in md


def test_format_events_interleaved_google_ordering_no_duplicate_headers():
    """Interleaved UTC-midnight all-day events for day N+1 do not split day N or duplicate headers."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    # Simulate Google Calendar `orderBy='startTime'` interleaving:
    # 2026-12-11T00:00:00Z precedes 2026-12-10T20:00:00-05:00 (which is 2026-12-11T01:00:00Z).
    events = [
        {
            "id": "ev_thu_am",
            "summary": "Morning Standup",
            "start": "2026-12-10T09:00:00-05:00",
            "end": "2026-12-10T09:30:00-05:00",
            "description": "",
        },
        {
            "id": "ev_fri_allday",
            "summary": "No-Meeting Friday",
            "start": "2026-12-11",
            "end": "2026-12-12",
            "description": "",
        },
        {
            "id": "ev_thu_pm",
            "summary": "Evening Pizza & Prompts",
            "start": "2026-12-10T20:00:00-05:00",
            "end": "2026-12-10T21:30:00-05:00",
            "description": "",
        },
        {
            "id": "ev_fri_timed",
            "summary": "Coffee Chat",
            "start": "2026-12-11T10:00:00-05:00",
            "end": "2026-12-11T10:45:00-05:00",
            "description": "",
        },
    ]

    md = format_events_as_markdown(events, title="Schedule (Thu, Dec 10 – Fri, Dec 11)")

    assert md.count("#### Thursday, Dec 10 (2026-12-10)") == 1
    assert md.count("#### Friday, Dec 11 (2026-12-11)") == 1

    # Both Thursday events sit under Thursday's header; Friday's all-day event sorts before Friday's timed event.
    thu_pos = md.index("#### Thursday, Dec 10 (2026-12-10)")
    fri_pos = md.index("#### Friday, Dec 11 (2026-12-11)")
    assert thu_pos < md.index("Morning Standup") < md.index("Evening Pizza & Prompts") < fri_pos
    assert fri_pos < md.index("No-Meeting Friday") < md.index("Coffee Chat")


def test_get_calendar_schedule_multiday_window_with_single_day_event(monkeypatch: pytest.MonkeyPatch):
    """A single-day event inside a multi-day get_calendar_schedule window still emits its explicit date heading."""
    from nexus.shared_tools.shared import get_calendar_schedule

    fake_events = [
        {
            "id": "ev_single",
            "summary": "Dentist Appointment",
            "start": "2026-12-12T11:00:00-05:00",
            "end": "2026-12-12T12:00:00-05:00",
            "description": "",
        }
    ]
    monkeypatch.setattr("nexus.shared_tools.calendar_engine.list_events", lambda **kwargs: fake_events)

    result = get_calendar_schedule.invoke({"days_ahead": 3, "days_back": 0})
    assert "#### Saturday, Dec 12 (2026-12-12)" in result
    assert "- **11:00 – 12:00**: Dentist Appointment (id: `ev_single`)" in result


def test_format_events_single_day_vs_multiday_all_day():
    """Single-day all-day events show 'All Day'; multi-day all-day events show inclusive end date."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    events = [
        {
            "id": "ev_1d",
            "summary": "Single Holiday",
            "start": "2026-12-10",
            "end": "2026-12-11",
            "description": "",
        },
        {
            "id": "ev_3d",
            "summary": "Offsite Retreat",
            "start": "2026-12-10",
            "end": "2026-12-13",
            "description": "",
        },
    ]

    md = format_events_as_markdown(events, title="Schedule")
    assert "- **All Day**: Single Holiday (id: `ev_1d`)" in md
    assert "- **All Day (through Sat, Dec 12)**: Offsite Retreat (id: `ev_3d`)" in md


def test_format_events_cross_midnight_timed_event():
    """Timed events spanning past midnight include the end day and time."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    events = [
        {
            "id": "ev_overnight",
            "summary": "Night Deploy",
            "start": "2026-12-10T22:00:00-05:00",
            "end": "2026-12-11T01:30:00-05:00",
            "description": "",
        }
    ]

    md = format_events_as_markdown(events, title="Schedule")
    assert "#### Thursday, Dec 10 (2026-12-10)" in md
    assert "- **22:00 – Fri, Dec 11 01:30**: Night Deploy (id: `ev_overnight`)" in md


def test_format_events_empty_list():
    """Empty event list preserves the canonical empty-window message."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    md = format_events_as_markdown([], title="Today's Schedule")
    assert md == "### Today's Schedule\n*No scheduled events found for this window.*"


def test_format_events_malformed_or_empty_start_falls_back_to_unknown_date():
    """Malformed or empty start values fall back to '#### Unknown Date' without raising."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    events = [
        {
            "id": "ev_bad_timed",
            "summary": "Corrupt Timed",
            "start": "not-a-dateT09:00:00",
            "end": "not-a-dateT10:00:00",
            "description": "",
        },
        {
            "id": "ev_empty",
            "summary": "Missing Start",
            "start": "",
            "end": "",
            "description": "",
        },
    ]

    md = format_events_as_markdown(events, title="Schedule")
    assert "#### Unknown Date" in md
    assert "- **09:00 – 10:00**: Corrupt Timed (id: `ev_bad_timed`)" in md
    assert "- **All Day**: Missing Start (id: `ev_empty`)" in md


def test_get_calendar_schedule_negative_days_back_clamped(monkeypatch: pytest.MonkeyPatch):
    """Negative days_back is clamped to 0 so end_dt is not pushed into future days."""
    from nexus.shared_tools.shared import get_calendar_schedule

    captured: dict[str, str] = {}

    def _fake_list_events(*, start_iso: str, end_iso: str, **kwargs):
        captured["start_iso"] = start_iso
        captured["end_iso"] = end_iso
        return []

    monkeypatch.setattr("nexus.shared_tools.calendar_engine.list_events", _fake_list_events)

    get_calendar_schedule.invoke({"days_ahead": 1, "days_back": -5})
    start_date = datetime.fromisoformat(captured["start_iso"]).date()
    end_date = datetime.fromisoformat(captured["end_iso"]).date()
    assert start_date == end_date


class _FakeReq:
    """Minimal Google API HttpRequest stub capturing URI mutations and returning a canned payload."""

    def __init__(self, uri: str, payload: dict):
        self.uri = uri
        self._payload = payload

    def execute(self):
        return self._payload


def _build_fake_calendar_service(captured: dict):
    """Build a fake Google Calendar v3 Resource supporting calendars().get() and events().insert/patch()."""
    labels_payload = {
        "timeZone": "America/New_York",
        "labelProperties": {
            "eventLabels": [
                {"id": "uuid-work", "name": "Work", "backgroundColor": "#116b2f"},
                {"id": "uuid-priority", "name": "Priority", "backgroundColor": "#ff0000"},
                {"id": "uuid-unnamed", "backgroundColor": "#0b8043"},
            ]
        }
    }

    class _FakeCalendars:
        def get(self, calendarId: str):
            captured["cal_get_id"] = calendarId
            return _FakeReq("https://www.googleapis.com/calendar/v3/calendars/primary", labels_payload)

    class _FakeEvents:
        def insert(self, calendarId: str, body: dict):
            captured["insert_body"] = body
            payload = {
                "id": "ev_created_1",
                "summary": body.get("summary"),
                "start": body.get("start"),
                "end": body.get("end"),
                "htmlLink": "https://calendar.google.com/event?eid=1",
                "eventLabelId": body.get("eventLabelId", ""),
            }
            if "reminders" in body:
                payload["reminders"] = body["reminders"]
            if "recurrence" in body:
                payload["recurrence"] = body["recurrence"]
            req = _FakeReq(
                f"https://www.googleapis.com/calendar/v3/calendars/{calendarId}/events",
                payload,
            )
            captured["insert_req"] = req
            return req

        def patch(self, calendarId: str, eventId: str, body: dict):
            captured["patch_event_id"] = eventId
            captured["patch_body"] = body
            payload = {
                "id": eventId,
                "summary": body.get("summary", "Updated"),
                "start": body.get("start", {}),
                "end": body.get("end", {}),
                "htmlLink": "https://calendar.google.com/event?eid=2",
                "eventLabelId": body.get("eventLabelId", ""),
            }
            if "reminders" in body:
                payload["reminders"] = body["reminders"]
            if "recurrence" in body:
                payload["recurrence"] = body["recurrence"]
            req = _FakeReq(
                f"https://www.googleapis.com/calendar/v3/calendars/{calendarId}/events/{eventId}?alt=json",
                payload,
            )
            captured["patch_req"] = req
            return req

    class _FakeService:
        def calendars(self):
            return _FakeCalendars()

        def events(self):
            return _FakeEvents()

    return _FakeService()


def test_resolve_event_label_id_name_uuid_and_unknown(monkeypatch: pytest.MonkeyPatch):
    """resolve_event_label_id resolves case-insensitive names, raw UUIDs, and errors cleanly on unknown labels."""
    import nexus.shared_tools.calendar_engine as ce

    ce._EVENT_LABELS_CACHE.clear()
    captured: dict = {}
    service = _build_fake_calendar_service(captured)

    assert ce.resolve_event_label_id("work", service=service) == ("uuid-work", "Work")
    assert ce.resolve_event_label_id("uuid-priority", service=service) == ("uuid-priority", "Priority")

    with pytest.raises(ValueError, match="Available labels: Priority, Work"):
        ce.resolve_event_label_id("NonExistentLabel", service=service)


def test_create_event_with_label_sets_event_label_id_and_version(monkeypatch: pytest.MonkeyPatch):
    """create_event resolves label name, populates eventLabelId, and appends eventLabelVersion=1 to req.uri."""
    import nexus.shared_tools.calendar_engine as ce

    ce._EVENT_LABELS_CACHE.clear()
    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    res = ce.create_event(
        summary="Work",
        start_iso="2026-12-15T11:30:00-05:00",
        end_iso="2026-12-15T16:00:00-05:00",
        label="work",
    )

    assert res["status"] == "success"
    assert res["eventLabelId"] == "uuid-work"
    assert res["label"] == "Work"
    assert captured["insert_body"]["eventLabelId"] == "uuid-work"
    assert captured["insert_req"].uri.endswith("?eventLabelVersion=1")


def test_update_event_with_label_sets_event_label_id_and_version(monkeypatch: pytest.MonkeyPatch):
    """update_event resolves label name, patches eventLabelId, and appends &eventLabelVersion=1 when query exists."""
    import nexus.shared_tools.calendar_engine as ce

    ce._EVENT_LABELS_CACHE.clear()
    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    res = ce.update_event(event_id="ev_123", label="Priority")

    assert res["status"] == "success"
    assert res["eventLabelId"] == "uuid-priority"
    assert res["label"] == "Priority"
    assert captured["patch_body"] == {"eventLabelId": "uuid-priority"}
    assert "alt=json&eventLabelVersion=1" in captured["patch_req"].uri


def test_format_events_as_markdown_renders_label_prefix_when_present():
    """format_events_as_markdown prepends [Label] only when an event carries a non-empty label."""
    from nexus.shared_tools.calendar_engine import format_events_as_markdown

    events = [
        {
            "id": "ev_labeled",
            "summary": "Work",
            "label": "Work",
            "start": "2026-12-15T11:30:00-05:00",
            "end": "2026-12-15T16:00:00-05:00",
            "description": "",
        },
        {
            "id": "ev_unlabeled",
            "summary": "Dinner w Friends",
            "label": "",
            "start": "2026-12-15T19:00:00-05:00",
            "end": "2026-12-15T21:00:00-05:00",
            "description": "",
        },
    ]

    md = format_events_as_markdown(events, title="Schedule")
    assert "- **11:30 – 16:00**: [Work] Work (id: `ev_labeled`)" in md
    assert "- **19:00 – 21:00**: Dinner w Friends (id: `ev_unlabeled`)" in md


def test_shared_calendar_tools_pass_label_and_surface_errors(monkeypatch: pytest.MonkeyPatch):
    """create_calendar_event and update_calendar_event forward `label` and format confirmation/errors cleanly."""
    import nexus.shared_tools.calendar_engine as ce
    from nexus.shared_tools.shared import create_calendar_event, update_calendar_event

    ce._EVENT_LABELS_CACHE.clear()
    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    created_msg = create_calendar_event.invoke({
        "summary": "Work",
        "start_iso": "2026-12-15T11:30:00-05:00",
        "end_iso": "2026-12-15T16:00:00-05:00",
        "label": "Work",
    })
    assert "✅ Event created: [Work] 'Work'" in created_msg

    updated_msg = update_calendar_event.invoke({
        "event_id": "ev_123",
        "label": "Priority",
    })
    assert "✅ Event updated: [Priority]" in updated_msg

    err_msg = create_calendar_event.invoke({
        "summary": "Bad",
        "start_iso": "2026-12-15T11:30:00-05:00",
        "end_iso": "2026-12-15T12:30:00-05:00",
        "label": "BogusLabel",
    })
    assert "❌ Failed to create calendar event 'Bad'" in err_msg
    assert "Unknown Google Calendar event label" in err_msg


def test_normalize_event_reminders_variants_and_errors():
    """normalize_event_reminders supports flexible specs, sentinels, deduplication, and validates all bounds."""
    from nexus.shared_tools.calendar_engine import normalize_event_reminders

    assert normalize_event_reminders(None) is None
    assert normalize_event_reminders("   ") is None
    assert normalize_event_reminders([]) == {"useDefault": False, "overrides": []}
    for sentinel in ("none", "OFF", "Mute"):
        assert normalize_event_reminders([sentinel]) == {"useDefault": False, "overrides": []}
    assert normalize_event_reminders(["default"]) == {"useDefault": True, "overrides": []}
    assert normalize_event_reminders(["DEFAULT"]) == {"useDefault": True, "overrides": []}

    assert normalize_event_reminders([0, 10]) == {
        "useDefault": False,
        "overrides": [{"method": "popup", "minutes": 0}, {"method": "popup", "minutes": 10}],
    }
    assert normalize_event_reminders(["15m", "2h", "1d", "1w"]) == {
        "useDefault": False,
        "overrides": [
            {"method": "popup", "minutes": 15},
            {"method": "popup", "minutes": 120},
            {"method": "popup", "minutes": 1440},
            {"method": "popup", "minutes": 10080},
        ],
    }
    assert normalize_event_reminders(["popup:30", "email:1440", "EMAIL:2h"]) == {
        "useDefault": False,
        "overrides": [
            {"method": "popup", "minutes": 30},
            {"method": "email", "minutes": 1440},
            {"method": "email", "minutes": 120},
        ],
    }
    assert normalize_event_reminders({"useDefault": False, "overrides": [{"method": "email", "minutes": 60}]}) == {
        "useDefault": False,
        "overrides": [{"method": "email", "minutes": 60}],
    }
    # Deduplication preserves insertion order across equivalent specs
    assert normalize_event_reminders(["10", "popup:10m", "email:1d", "email:1440m"]) == {
        "useDefault": False,
        "overrides": [
            {"method": "popup", "minutes": 10},
            {"method": "email", "minutes": 1440},
        ],
    }

    # Validation failures
    invalid_inputs = [
        [True],
        [-1],
        [40321],
        ["sms:10m"],
        ["1m", "2m", "3m", "4m", "5m", "6m"],
        ["default", "10m"],
        ["none", "10m"],
        ["not-a-reminder"],
        {"useDefault": True, "overrides": [{"method": "popup", "minutes": 10}]},
        {"useDefault": "yes"},
        123,
    ]
    for bad in invalid_inputs:
        with pytest.raises(ValueError):
            normalize_event_reminders(bad)


def test_create_and_update_event_reminders_plumbing(monkeypatch: pytest.MonkeyPatch):
    """create_event and update_event serialize reminders, omit when None, and fail fast on invalid specs."""
    import nexus.shared_tools.calendar_engine as ce

    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    # 1. create_event with custom overrides
    res_custom = ce.create_event(
        summary="Flight",
        start_iso="2026-12-20T10:00:00-05:00",
        end_iso="2026-12-20T12:00:00-05:00",
        reminders=["15m", "email:1d"],
    )
    assert res_custom["status"] == "success"
    assert captured["insert_body"]["reminders"] == {
        "useDefault": False,
        "overrides": [{"method": "popup", "minutes": 15}, {"method": "email", "minutes": 1440}],
    }
    assert res_custom["reminders"] == captured["insert_body"]["reminders"]

    # 2. create_event with muted reminders ([])
    captured.clear()
    res_muted = ce.create_event(
        summary="Quiet Block",
        start_iso="2026-12-20T13:00:00-05:00",
        end_iso="2026-12-20T14:00:00-05:00",
        reminders=[],
    )
    assert res_muted["status"] == "success"
    assert captured["insert_body"]["reminders"] == {"useDefault": False, "overrides": []}

    # 3. create_event with reminders=None omits key so calendar defaults apply
    captured.clear()
    res_omitted = ce.create_event(
        summary="Default Block",
        start_iso="2026-12-20T15:00:00-05:00",
        end_iso="2026-12-20T16:00:00-05:00",
    )
    assert res_omitted["status"] == "success"
    assert "reminders" not in captured["insert_body"]

    # 4. update_event with custom overrides, restore default, mute, and omit
    captured.clear()
    res_upd = ce.update_event(event_id="ev_1", reminders=["30m", "email:2h"])
    assert res_upd["status"] == "success"
    assert captured["patch_body"] == {
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": 30}, {"method": "email", "minutes": 120}],
        }
    }

    captured.clear()
    res_def = ce.update_event(event_id="ev_1", reminders=["default"])
    assert res_def["status"] == "success"
    assert captured["patch_body"] == {"reminders": {"useDefault": True, "overrides": []}}

    captured.clear()
    res_mute_upd = ce.update_event(event_id="ev_1", reminders=[])
    assert res_mute_upd["status"] == "success"
    assert captured["patch_body"] == {"reminders": {"useDefault": False, "overrides": []}}

    captured.clear()
    res_omit_upd = ce.update_event(event_id="ev_1", summary="Renamed")
    assert res_omit_upd["status"] == "success"
    assert "reminders" not in captured["patch_body"]

    # 5. Invalid reminders fail locally before calling get_calendar_service
    monkeypatch.setattr(ce, "get_calendar_service", lambda: (_ for _ in ()).throw(AssertionError("Should not connect")))
    bad_create = ce.create_event(
        summary="Bad",
        start_iso="2026-12-20T10:00:00-05:00",
        end_iso="2026-12-20T11:00:00-05:00",
        reminders=["sms:5m"],
    )
    assert bad_create["status"] == "error"
    assert "Invalid reminder method" in bad_create["error"]


def test_list_events_and_markdown_render_reminders(monkeypatch: pytest.MonkeyPatch):
    """list_events preserves reminders and format_events_as_markdown renders only non-default reminders."""
    import nexus.shared_tools.calendar_engine as ce

    raw_items = [
        {
            "id": "ev_custom",
            "summary": "Dentist",
            "start": {"dateTime": "2026-12-20T09:00:00-05:00"},
            "end": {"dateTime": "2026-12-20T10:00:00-05:00"},
            "reminders": {
                "useDefault": False,
                "overrides": [{"method": "popup", "minutes": 15}, {"method": "email", "minutes": 1440}],
            },
        },
        {
            "id": "ev_muted",
            "summary": "Silent Hold",
            "start": {"dateTime": "2026-12-20T11:00:00-05:00"},
            "end": {"dateTime": "2026-12-20T12:00:00-05:00"},
            "reminders": {"useDefault": False, "overrides": []},
        },
        {
            "id": "ev_default",
            "summary": "Normal Sync",
            "start": {"dateTime": "2026-12-20T13:00:00-05:00"},
            "end": {"dateTime": "2026-12-20T14:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
    ]

    class _FakeListEvents:
        def list(self, **kwargs):
            return _FakeReq("https://www.googleapis.com/calendar/v3/calendars/primary/events", {"items": raw_items})

    class _FakeListService:
        def events(self):
            return _FakeListEvents()

    monkeypatch.setattr(ce, "get_calendar_service", lambda: _FakeListService())
    parsed = ce.list_events(
        start_iso="2026-12-20T00:00:00-05:00",
        end_iso="2026-12-20T23:59:59-05:00",
    )
    assert parsed[0]["reminders"]["overrides"] == [{"method": "popup", "minutes": 15}, {"method": "email", "minutes": 1440}]

    md = ce.format_events_as_markdown(parsed, title="Schedule")
    assert "- **09:00 – 10:00**: Dentist (id: `ev_custom`)\n  - *Reminders:* popup 15m, email 1d" in md
    assert "- **11:00 – 12:00**: Silent Hold (id: `ev_muted`)\n  - *Reminders:* none" in md
    assert "- **13:00 – 14:00**: Normal Sync (id: `ev_default`)" in md
    assert "Normal Sync (id: `ev_default`)\n  - *Reminders:*" not in md


def test_shared_calendar_tools_reminders_invoke(monkeypatch: pytest.MonkeyPatch):
    """create_calendar_event and update_calendar_event accept reminders, render tags, and surface errors."""
    import nexus.shared_tools.calendar_engine as ce
    from nexus.shared_tools.shared import create_calendar_event, update_calendar_event

    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    msg_create = create_calendar_event.invoke({
        "summary": "Tax Deadline",
        "start_iso": "2026-12-20T10:00:00-05:00",
        "end_iso": "2026-12-20T10:30:00-05:00",
        "reminders": ["15m", "email:1d"],
    })
    assert "✅ Event created: 'Tax Deadline'" in msg_create
    assert "[Reminders: popup 15m, email 1d]" in msg_create

    msg_mute = update_calendar_event.invoke({
        "event_id": "ev_123",
        "reminders": [],
    })
    assert "✅ Event updated:" in msg_mute
    assert "[Reminders: none]" in msg_mute

    msg_default = update_calendar_event.invoke({
        "event_id": "ev_123",
        "reminders": ["default"],
    })
    assert "✅ Event updated:" in msg_default
    assert "[Reminders: default]" in msg_default

    msg_err = create_calendar_event.invoke({
        "summary": "Bad Alert",
        "start_iso": "2026-12-20T10:00:00-05:00",
        "end_iso": "2026-12-20T10:30:00-05:00",
        "reminders": ["999999"],
    })
    assert "❌ Failed to create calendar event 'Bad Alert'" in msg_err
    assert "40320" in msg_err


def test_normalize_event_recurrence_variants_and_errors():
    """normalize_event_recurrence validates RFC 5545 rules, normalizes shorthand, deduplicates, and handles allow_clear."""
    from nexus.shared_tools.calendar_engine import normalize_event_recurrence

    assert normalize_event_recurrence(None) is None
    assert normalize_event_recurrence("   ") is None
    assert normalize_event_recurrence([], allow_clear=False) is None
    assert normalize_event_recurrence([], allow_clear=True) == []

    # Bare FREQ=... shorthand auto-prefixes RRULE: and lowercase keywords normalize to uppercase
    assert normalize_event_recurrence("FREQ=WEEKLY;BYDAY=SU") == ["RRULE:FREQ=WEEKLY;BYDAY=SU"]
    assert normalize_event_recurrence([
        "rrule:FREQ=DAILY;COUNT=5",
        "FREQ=DAILY;COUNT=5",
        "exdate:20261230T100000Z",
        "rdate;VALUE=DATE:20270103",
    ]) == [
        "RRULE:FREQ=DAILY;COUNT=5",
        "EXDATE:20261230T100000Z",
        "RDATE;VALUE=DATE:20270103",
    ]

    for bad in (
        "DTSTART:20261227T100000Z",
        "DTEND;VALUE=DATE:20261228",
        "RRULE:COUNT=3",
        "RRULE:FREQ=HOURLY",
        "RRULE;FREQ=WEEKLY",
        "WEEKLY",
        "RRULE:",
        [""],
        [123],
        123,
    ):
        with pytest.raises(ValueError):
            normalize_event_recurrence(bad)


def test_create_and_update_event_recurrence_and_timezone_plumbing(monkeypatch: pytest.MonkeyPatch):
    """create_event and update_event serialize recurrence, auto-resolve IANA timeZone for timed series, and fail fast."""
    import nexus.shared_tools.calendar_engine as ce

    ce._CALENDAR_TIMEZONE_CACHE.clear()
    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    # 1. Timed recurring event auto-resolves calendar IANA timeZone on both start and end
    res_timed = ce.create_event(
        summary="Weekly Plant Shit",
        start_iso="2026-12-27T10:00:00-05:00",
        end_iso="2026-12-27T10:15:00-05:00",
        recurrence=["FREQ=WEEKLY;BYDAY=SU"],
    )
    assert res_timed["status"] == "success"
    assert res_timed["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=SU"]
    assert captured["insert_body"]["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=SU"]
    assert captured["insert_body"]["start"]["timeZone"] == "America/New_York"
    assert captured["insert_body"]["end"]["timeZone"] == "America/New_York"

    # 2. Explicit time_zone overrides calendar metadata timeZone
    captured.clear()
    res_explicit_tz = ce.create_event(
        summary="West Coast Sync",
        start_iso="2026-12-28T09:00:00-08:00",
        end_iso="2026-12-28T09:30:00-08:00",
        recurrence="RRULE:FREQ=WEEKLY;BYDAY=MO",
        time_zone="America/Los_Angeles",
    )
    assert res_explicit_tz["status"] == "success"
    assert captured["insert_body"]["start"]["timeZone"] == "America/Los_Angeles"
    assert captured["insert_body"]["end"]["timeZone"] == "America/Los_Angeles"

    # 3. All-day recurring event keeps date-only start/end without timeZone
    captured.clear()
    res_all_day = ce.create_event(
        summary="Pay Rent",
        start_iso="2027-01-01",
        end_iso="2027-01-02",
        recurrence=["RRULE:FREQ=MONTHLY;BYMONTHDAY=1"],
    )
    assert res_all_day["status"] == "success"
    assert captured["insert_body"]["start"] == {"date": "2027-01-01"}
    assert captured["insert_body"]["end"] == {"date": "2027-01-02"}
    assert captured["insert_body"]["recurrence"] == ["RRULE:FREQ=MONTHLY;BYMONTHDAY=1"]

    # 4. Non-recurring timed event omits both recurrence and timeZone
    captured.clear()
    res_single = ce.create_event(
        summary="One-Off Coffee",
        start_iso="2026-12-28T15:00:00-05:00",
        end_iso="2026-12-28T16:00:00-05:00",
    )
    assert res_single["status"] == "success"
    assert "recurrence" not in captured["insert_body"]
    assert "timeZone" not in captured["insert_body"]["start"]

    # 5. update_event updates recurrence (attaching timeZone on timed start/end) and clears with []
    captured.clear()
    res_upd = ce.update_event(
        event_id="ev_rec_1",
        start_iso="2026-12-26T10:00:00-05:00",
        end_iso="2026-12-26T10:15:00-05:00",
        recurrence=["RRULE:FREQ=WEEKLY;BYDAY=SA"],
    )
    assert res_upd["status"] == "success"
    assert captured["patch_body"]["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=SA"]
    assert captured["patch_body"]["start"]["timeZone"] == "America/New_York"
    assert captured["patch_body"]["end"]["timeZone"] == "America/New_York"

    captured.clear()
    res_clear = ce.update_event(event_id="ev_rec_1", recurrence=[])
    assert res_clear["status"] == "success"
    assert captured["patch_body"] == {"recurrence": []}

    # 6. Invalid recurrence fails locally before connecting
    monkeypatch.setattr(ce, "get_calendar_service", lambda: (_ for _ in ()).throw(AssertionError("Should not connect")))
    bad_create = ce.create_event(
        summary="Bad Repeat",
        start_iso="2026-12-27T10:00:00-05:00",
        end_iso="2026-12-27T10:15:00-05:00",
        recurrence=["DTSTART:20261227T100000Z"],
    )
    assert bad_create["status"] == "error"
    assert "DTSTART/DTEND" in bad_create["error"]


def test_shared_calendar_tools_recurrence_invoke(monkeypatch: pytest.MonkeyPatch):
    """create_calendar_event and update_calendar_event forward recurrence/time_zone and surface tags/errors."""
    import nexus.shared_tools.calendar_engine as ce
    from nexus.shared_tools.shared import create_calendar_event, update_calendar_event

    ce._CALENDAR_TIMEZONE_CACHE.clear()
    captured: dict = {}
    fake_service = _build_fake_calendar_service(captured)
    monkeypatch.setattr(ce, "get_calendar_service", lambda: fake_service)

    msg_create = create_calendar_event.invoke({
        "summary": "Weekly Plant Shit",
        "start_iso": "2026-12-27T10:00:00-05:00",
        "end_iso": "2026-12-27T10:15:00-05:00",
        "recurrence": ["FREQ=WEEKLY;BYDAY=SU"],
    })
    assert "✅ Event created: 'Weekly Plant Shit'" in msg_create
    assert "[Recurrence: RRULE:FREQ=WEEKLY;BYDAY=SU]" in msg_create
    assert captured["insert_body"]["start"]["timeZone"] == "America/New_York"

    msg_clear = update_calendar_event.invoke({
        "event_id": "ev_rec_1",
        "recurrence": [],
    })
    assert "✅ Event updated:" in msg_clear
    assert "[Recurrence: none]" in msg_clear

    msg_err = create_calendar_event.invoke({
        "summary": "Bad Series",
        "start_iso": "2026-12-27T10:00:00-05:00",
        "end_iso": "2026-12-27T10:15:00-05:00",
        "recurrence": ["RRULE:FREQ=HOURLY"],
    })
    assert "❌ Failed to create calendar event 'Bad Series'" in msg_err
    assert "DAILY, WEEKLY, MONTHLY, or YEARLY" in msg_err
