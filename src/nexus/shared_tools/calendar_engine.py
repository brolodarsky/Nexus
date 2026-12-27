"""
calendar_engine.py — Core Google Calendar API integration for Nexus Engine.

Provides deterministic Python functions to list, create, update, and delete events
on Google Calendar using local OAuth credentials stored in .secrets/.

Standing Architectural Directives:
- Pure data access layer (No LangChain @tool decorators here; see shared.py).
- Uses token_calendar.json to isolate calendar OAuth tokens from email tokens.
- Handles both ISO datetime strings ('2026-09-29T15:00:00-04:00') and all-day dates ('2026-09-29').
"""

import os
import re
import sys
import argparse
from datetime import date, datetime, time, timedelta
from typing import Any, Optional
from googleapiclient.discovery import build, Resource
from googleapiclient.errors import HttpError

# Reconfigure stdout/stderr to UTF-8 on Windows to safely print emoji-laden calendar events
if sys.platform == "win32" and sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Nexus absolute imports
from nexus.core.constants import PROJECT_ROOT
from nexus.core.google_auth import get_google_credentials

# Full read/write calendar permissions scope
CALENDAR_SCOPES: list[str] = ["https://www.googleapis.com/auth/calendar"]
SECRETS_DIR: str = str(PROJECT_ROOT / ".secrets")
TOKEN_FILENAME: str = "token_calendar.json"

# Google Calendar v3 native notification constraints (`events.reminders`)
VALID_REMINDER_METHODS: frozenset[str] = frozenset({"popup", "email"})
MAX_REMINDER_OVERRIDES: int = 5
MAX_REMINDER_MINUTES: int = 40320  # 4 weeks = Google Calendar v3 upper limit
_REMINDER_UNIT_MINUTES: dict[str, int] = {
    "m": 1, "min": 1, "mins": 1, "minute": 1, "minutes": 1,
    "h": 60, "hr": 60, "hrs": 60, "hour": 60, "hours": 60,
    "d": 1440, "day": 1440, "days": 1440,
    "w": 10080, "wk": 10080, "wks": 10080, "week": 10080, "weeks": 10080,
}
# Matches optional `<method>:` prefix + integer amount + optional unit suffix (e.g. '15m', 'email:1d', '30')
_REMINDER_SPEC_RE = re.compile(
    r"^(?:(?P<method>[a-z]+)\s*:\s*)?(?P<amount>\d+)\s*"
    r"(?P<unit>m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)?$"
)
_MUTE_SENTINELS: frozenset[str] = frozenset({"none", "off", "mute"})

# Process-local cache mapping `{calendar_id: {label_id: {"id": ..., "name": ..., "backgroundColor": ...}}}`.
# Avoids extra `calendars().get(...)` round-trips when resolving/formatting labels repeatedly.
_EVENT_LABELS_CACHE: dict[str, dict[str, dict[str, str]]] = {}

# Process-local cache mapping `{calendar_id: "America/New_York"}` for Google Calendar's IANA time zone.
# Google Calendar API v3 requires explicit `start.timeZone` and `end.timeZone` on timed recurring events.
_CALENDAR_TIMEZONE_CACHE: dict[str, str] = {}

# RFC 5545 recurrence rule validators (Google Calendar accepts RRULE/EXDATE/RDATE and rejects DTSTART/DTEND)
_RECURRENCE_PREFIX_RE = re.compile(r"^(RRULE|EXDATE|RDATE)(:|;)", re.IGNORECASE)
_RRULE_FREQ_RE = re.compile(r"(?:^|;)FREQ=(DAILY|WEEKLY|MONTHLY|YEARLY)(?:;|$)", re.IGNORECASE)
_FORBIDDEN_RECURRENCE_RE = re.compile(r"^(DTSTART|DTEND)(:|;)", re.IGNORECASE)


def get_calendar_timezone(
    calendar_id: str = "primary",
    refresh: bool = False,
    service: Optional[Resource] = None,
) -> str:
    """Fetch and cache the calendar's IANA `timeZone` (e.g., 'America/New_York') for recurring timed events."""
    if not refresh and calendar_id in _CALENDAR_TIMEZONE_CACHE:
        return _CALENDAR_TIMEZONE_CACHE[calendar_id]

    client = service or get_calendar_service()
    tz_name = ""
    try:
        cal_meta = client.calendars().get(calendarId=calendar_id).execute()
        if isinstance(cal_meta, dict):
            tz_name = str(cal_meta.get("timeZone", "")).strip()
    except Exception:
        tz_name = ""

    # Fallback to local OS IANA zone key (when available via zoneinfo) or 'UTC' so timed recurring payloads remain valid
    if not tz_name:
        local_tz = datetime.now().astimezone().tzinfo
        tz_name = str(getattr(local_tz, "key", "") or "").strip() or "UTC"
    else:
        _CALENDAR_TIMEZONE_CACHE[calendar_id] = tz_name

    return tz_name


def get_event_labels(
    calendar_id: str = "primary",
    refresh: bool = False,
    service: Optional[Resource] = None,
) -> dict[str, dict[str, str]]:
    """Fetch and cache native Google Calendar `labelProperties.eventLabels` keyed by label ID."""
    if not refresh and calendar_id in _EVENT_LABELS_CACHE:
        return _EVENT_LABELS_CACHE[calendar_id]

    client = service or get_calendar_service()
    try:
        cal_meta = client.calendars().get(calendarId=calendar_id).execute()
    except Exception:
        return _EVENT_LABELS_CACHE.get(calendar_id, {})

    # Opportunistically cache the calendar's IANA time zone from the same metadata response
    if isinstance(cal_meta, dict):
        tz_name = str(cal_meta.get("timeZone", "")).strip()
        if tz_name:
            _CALENDAR_TIMEZONE_CACHE[calendar_id] = tz_name

    raw_labels = cal_meta.get("labelProperties", {}).get("eventLabels", []) if isinstance(cal_meta, dict) else []
    labels_by_id: dict[str, dict[str, str]] = {}
    for entry in raw_labels:
        if not isinstance(entry, dict):
            continue
        label_id = str(entry.get("id", "")).strip()
        if not label_id:
            continue
        labels_by_id[label_id] = {
            "id": label_id,
            "name": str(entry.get("name", "")).strip(),
            "backgroundColor": str(entry.get("backgroundColor", "")).strip(),
        }

    _EVENT_LABELS_CACHE[calendar_id] = labels_by_id
    return labels_by_id


def resolve_event_label_id(
    label: str,
    calendar_id: str = "primary",
    service: Optional[Resource] = None,
) -> tuple[str, str]:
    """Resolve a case-insensitive label name or UUID to `(event_label_id, display_name)`."""
    target = (label or "").strip()
    if not target:
        raise ValueError("Event label must not be empty.")

    target_lower = target.lower()
    for refresh in (False, True):
        labels_by_id = get_event_labels(calendar_id=calendar_id, refresh=refresh, service=service)
        # Prefer human-readable label names (case-insensitive) over raw UUID matching
        for label_id, meta in labels_by_id.items():
            name = meta.get("name", "")
            if name and name.lower() == target_lower:
                return (label_id, name)
        if target in labels_by_id:
            meta = labels_by_id[target]
            return (target, meta.get("name", "") or target)

    available = sorted({m["name"] for m in _EVENT_LABELS_CACHE.get(calendar_id, {}).values() if m.get("name")})
    avail_str = ", ".join(available) if available else "(none configured)"
    raise ValueError(f"Unknown Google Calendar event label '{label}'. Available labels: {avail_str}")


def _append_event_label_version(req: Any) -> Any:
    """Append `eventLabelVersion=1` to a Calendar v3 HttpRequest URI so `eventLabelId` is honored."""
    # `google-api-python-client`'s bundled discovery doc does not list `eventLabelVersion` as a kwarg;
    # mutating `req.uri` on the built HttpRequest avoids discovery TypeError while sending the query param.
    sep = "&" if "?" in req.uri else "?"
    req.uri = f"{req.uri}{sep}eventLabelVersion=1"
    return req


# Signature breakdown:
# - `reminders`: Caller-supplied reminder spec (`None`, `"15m"`, `["10m", "email:1d"]`, `[]`, `["none"]`, `["default"]`, or a raw Calendar v3 dict).
# - Returns `Optional[dict[str, Any]]`: `None` omits `reminders` from the API payload (keeping calendar/event defaults),
#   while a dict normalizes into Google Calendar's `{"useDefault": bool, "overrides": [...]}` structure.
def normalize_event_reminders(reminders: Any) -> Optional[dict[str, Any]]:
    """Validate and normalize flexible reminder specs into a Google Calendar v3 `reminders` object."""
    if reminders is None:
        return None

    # Treat a single non-empty string as a 1-element spec list; blank string means "omit / keep defaults".
    if isinstance(reminders, str):
        cleaned = reminders.strip()
        if not cleaned:
            return None
        reminders = [cleaned]

    def _validate_override(method: str, minutes: Any) -> dict[str, Any]:
        # Guard against `bool` because in Python `isinstance(True, int)` is `True` (`bool` subclasses `int`).
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ValueError(f"Reminder minutes must be an integer, got {minutes!r}.")
        if method not in VALID_REMINDER_METHODS:
            raise ValueError(f"Invalid reminder method '{method}'. Expected 'popup' or 'email'.")
        if minutes < 0 or minutes > MAX_REMINDER_MINUTES:
            raise ValueError(
                f"Reminder minutes must be between 0 and {MAX_REMINDER_MINUTES} (4 weeks), got {minutes}."
            )
        return {"method": method, "minutes": minutes}

    def _dedupe_and_cap(raw_pairs: list[tuple[str, Any]]) -> list[dict[str, Any]]:
        overrides: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for method, minutes in raw_pairs:
            validated = _validate_override(method, minutes)
            key = (validated["method"], validated["minutes"])
            if key in seen:
                continue
            seen.add(key)
            overrides.append(validated)
        if len(overrides) > MAX_REMINDER_OVERRIDES:
            raise ValueError(
                f"Google Calendar allows at most {MAX_REMINDER_OVERRIDES} reminder overrides per event (got {len(overrides)})."
            )
        return overrides

    # Support pre-structured Google Calendar v3 dicts (`{"useDefault": ..., "overrides": [...]}`).
    if isinstance(reminders, dict):
        use_default = reminders.get("useDefault")
        if not isinstance(use_default, bool):
            raise ValueError("Reminder dict must include boolean 'useDefault'.")
        raw_overrides = reminders.get("overrides", [])
        if raw_overrides is None:
            raw_overrides = []
        if not isinstance(raw_overrides, list):
            raise ValueError("Reminder dict 'overrides' must be a list.")
        if use_default and raw_overrides:
            raise ValueError("Reminder overrides cannot be non-empty when 'useDefault' is True.")
        if use_default:
            # Include explicit empty `overrides` because `events.patch` uses JSON Merge Patch:
            # omitting `overrides` retains prior custom alerts and triggers HTTP 400.
            return {"useDefault": True, "overrides": []}
        pairs: list[tuple[str, Any]] = []
        for entry in raw_overrides:
            if not isinstance(entry, dict):
                raise ValueError(f"Each reminder override dict must be a mapping, got {entry!r}.")
            method = str(entry.get("method", "popup")).strip().lower()
            pairs.append((method, entry.get("minutes")))
        return {"useDefault": False, "overrides": _dedupe_and_cap(pairs)}

    if not isinstance(reminders, (list, tuple)):
        raise ValueError(f"Reminders must be a list, string, dict, or None; got {type(reminders).__name__}.")

    # Explicit empty list means "silence all notifications for this event".
    if len(reminders) == 0:
        return {"useDefault": False, "overrides": []}

    # Detect sentinel keywords ('default', 'none', 'off', 'mute') and forbid mixing them with concrete overrides.
    normalized_tokens = [item.strip().lower() for item in reminders if isinstance(item, str)]
    has_default = "default" in normalized_tokens
    has_mute = any(tok in _MUTE_SENTINELS for tok in normalized_tokens)
    if has_default or has_mute:
        if len(reminders) > 1:
            raise ValueError("Reminder sentinel ('default', 'none', 'off', 'mute') cannot be combined with other reminders.")
        if has_default:
            # Include explicit empty `overrides` so `events.patch` clears prior custom overrides cleanly.
            return {"useDefault": True, "overrides": []}
        return {"useDefault": False, "overrides": []}

    parsed_pairs: list[tuple[str, Any]] = []
    for item in reminders:
        if isinstance(item, bool):
            raise ValueError(f"Reminder entry cannot be a boolean ({item!r}).")
        if isinstance(item, int):
            parsed_pairs.append(("popup", item))
            continue
        if isinstance(item, dict):
            method = str(item.get("method", "popup")).strip().lower()
            parsed_pairs.append((method, item.get("minutes")))
            continue
        if isinstance(item, str):
            spec = item.strip().lower()
            match = _REMINDER_SPEC_RE.match(spec)
            if not match:
                raise ValueError(
                    f"Invalid reminder spec '{item}'. Use e.g. '10m', '2h', 'email:1d', 'popup:30', 'none', or 'default'."
                )
            method = match.group("method") or "popup"
            amount = int(match.group("amount"))
            unit = match.group("unit")
            multiplier = _REMINDER_UNIT_MINUTES.get(unit, 1) if unit else 1
            parsed_pairs.append((method, amount * multiplier))
            continue
        raise ValueError(f"Unsupported reminder entry type: {type(item).__name__}.")

    return {"useDefault": False, "overrides": _dedupe_and_cap(parsed_pairs)}


def _format_reminder_minutes(minutes: int) -> str:
    """Render an integer minute offset into a compact human-readable label (e.g., 1440 -> '1d')."""
    if minutes == 0:
        return "0m"
    if minutes % 10080 == 0:
        return f"{minutes // 10080}w"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def format_reminders_summary(
    reminders: Optional[dict[str, Any]],
    include_default: bool = False,
) -> str:
    """Format a Google Calendar v3 `reminders` dict into a concise display string."""
    if not isinstance(reminders, dict) or not reminders:
        return ""
    if reminders.get("useDefault"):
        return "default" if include_default else ""
    overrides = reminders.get("overrides") or []
    if not overrides:
        return "none"
    parts: list[str] = []
    for ov in overrides:
        if not isinstance(ov, dict):
            continue
        method = str(ov.get("method", "popup")).strip().lower()
        minutes = ov.get("minutes")
        if isinstance(minutes, int) and not isinstance(minutes, bool):
            parts.append(f"{method} {_format_reminder_minutes(minutes)}")
    return ", ".join(parts) if parts else "none"


# Signature breakdown:
# - `recurrence`: Caller-supplied RFC 5545 recurrence spec (`None`, `"RRULE:FREQ=WEEKLY;BYDAY=SU"`, `"FREQ=WEEKLY"`, or a list/tuple of strings).
# - `allow_clear`: When `True` (used by `update_event`), an explicit empty list `[]` passes through as `[]` so callers can remove recurrence from a master event.
# - Returns `Optional[list[str]]`: `None` omits `recurrence` from the API payload; otherwise a deduplicated list of validated RFC 5545 rule strings.
def normalize_event_recurrence(
    recurrence: Any,
    *,
    allow_clear: bool = False,
) -> Optional[list[str]]:
    """Validate and normalize RFC 5545 recurrence rules (`RRULE`/`EXDATE`/`RDATE`) for Google Calendar v3."""
    if recurrence is None:
        return None

    # Accept a single string shorthand; blank strings behave as omitted (no recurrence).
    if isinstance(recurrence, str):
        cleaned = recurrence.strip()
        if not cleaned:
            return None
        raw_items: list[Any] = [cleaned]
    elif isinstance(recurrence, (list, tuple)):
        if len(recurrence) == 0:
            return [] if allow_clear else None
        raw_items = list(recurrence)
    else:
        raise ValueError(
            f"Recurrence must be a list of RFC 5545 rule strings, a single string, or None; got {type(recurrence).__name__}."
        )

    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str):
            raise ValueError(f"Each recurrence entry must be a string, got {type(item).__name__} ({item!r}).")
        rule = item.strip()
        if not rule:
            raise ValueError("Recurrence entries must not be empty strings.")

        # Google Calendar API rejects DTSTART/DTEND inside `recurrence` because start/end are top-level fields.
        if _FORBIDDEN_RECURRENCE_RE.match(rule):
            raise ValueError(
                f"Invalid recurrence rule '{rule}': omit DTSTART/DTEND; Google Calendar reads start/end from top-level fields."
            )

        # Auto-prefix bare `FREQ=...` shorthand with `RRULE:` for ergonomic agent and CLI calls.
        if rule.upper().startswith("FREQ="):
            rule = f"RRULE:{rule}"

        match = _RECURRENCE_PREFIX_RE.match(rule)
        if not match:
            raise ValueError(
                f"Invalid recurrence rule '{rule}'. Expected an RFC 5545 rule starting with 'RRULE:', 'EXDATE', or 'RDATE' "
                f"(e.g., 'RRULE:FREQ=WEEKLY;BYDAY=SU')."
            )

        # Normalize the directive keyword prefix (`RRULE:` / `EXDATE` / `RDATE`) to uppercase.
        prefix_kw = match.group(1).upper()
        sep = match.group(2)
        remainder = rule[len(prefix_kw) + 1:].strip()
        if not remainder:
            raise ValueError(f"Recurrence rule '{rule}' is missing rule parameters after '{prefix_kw}{sep}'.")

        if prefix_kw == "RRULE":
            if sep != ":":
                raise ValueError(f"Invalid RRULE syntax '{rule}'. Expected 'RRULE:FREQ=...'")
            if not _RRULE_FREQ_RE.search(remainder):
                raise ValueError(
                    f"Invalid RRULE '{rule}': must include a valid FREQ (DAILY, WEEKLY, MONTHLY, or YEARLY)."
                )

        canonical = f"{prefix_kw}{sep}{remainder}"
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)

    return normalized


def format_recurrence_summary(recurrence: Optional[list[str]]) -> str:
    """Format a Google Calendar v3 `recurrence` list into a concise confirmation string."""
    if recurrence is None:
        return ""
    cleaned = [str(r).strip() for r in recurrence if str(r).strip()]
    return ", ".join(cleaned) if cleaned else "none"


def get_calendar_service(allow_interactive: bool = False) -> Resource:
    """
    Authenticate and build the Google Calendar Resource client.
    
    Returns:
        googleapiclient.discovery.Resource: Authorized Google Calendar API v3 service instance.
    """
    # 1. Retrieve or refresh credentials via isolated token file
    creds = get_google_credentials(
        scopes=CALENDAR_SCOPES,
        secrets_dir=SECRETS_DIR,
        token_filename=TOKEN_FILENAME,
        allow_interactive=allow_interactive,
        auth_hint="Run `.venv\\Scripts\\python.exe -m nexus.shared_tools.calendar_engine --auth` in a terminal.",
    )
    # 2. Build the discovery service client for Calendar v3
    return build("calendar", "v3", credentials=creds)


def list_events(
    start_iso: Optional[str] = None,
    end_iso: Optional[str] = None,
    max_results: int = 50,
    calendar_id: str = "primary",
) -> list[dict[str, Any]]:
    """
    Query events from Google Calendar within a specific time boundary.

    Args:
        start_iso: RFC3339 timestamp (e.g. '2026-09-29T00:00:00-04:00'). Defaults to start of today.
        end_iso: RFC3339 timestamp (e.g. '2026-09-29T23:59:59-04:00'). Defaults to end of today.
        max_results: Maximum events to return (clamped between 1 and 250).
        calendar_id: Calendar ID target ('primary' represents the authenticated personal calendar).

    Returns:
        list[dict]: Clean list of event dictionaries containing id, summary, start, end, description.
    """
    service = get_calendar_service()
    now_local = datetime.now().astimezone()

    # Default to beginning of local day if start_iso not provided
    if not start_iso:
        today_start = datetime.combine(now_local.date(), time.min).astimezone()
        start_iso = today_start.isoformat()

    # Default to end of local day if end_iso not provided
    if not end_iso:
        today_end = datetime.combine(now_local.date(), time.max).astimezone()
        end_iso = today_end.isoformat()

    # Query Google Calendar API v3 events collection
    events_result = (
        service.events()
        .list(
            calendarId=calendar_id,
            timeMin=start_iso,
            timeMax=end_iso,
            maxResults=max_results,
            singleEvents=True,  # Expands recurring rules into individual event instances
            orderBy="startTime",
        )
        .execute()
    )

    raw_items = events_result.get("items", [])
    has_label_ids = any(item.get("eventLabelId") for item in raw_items)
    labels_by_id = get_event_labels(calendar_id=calendar_id, service=service) if has_label_ids else {}
    parsed_events: list[dict[str, Any]] = []

    for item in raw_items:
        # Google returns 'dateTime' for timed events, or 'date' (YYYY-MM-DD) for all-day events
        start_raw = item.get("start", {})
        end_raw = item.get("end", {})
        start_val = start_raw.get("dateTime", start_raw.get("date", ""))
        end_val = end_raw.get("dateTime", end_raw.get("date", ""))
        event_label_id = item.get("eventLabelId", "")
        label_name = labels_by_id.get(event_label_id, {}).get("name", "") if event_label_id else ""

        parsed_events.append({
            "id": item.get("id"),
            "summary": item.get("summary", "(Untitled Event)"),
            "start": start_val,
            "end": end_val,
            "description": item.get("description", ""),
            "location": item.get("location", ""),
            "status": item.get("status", "confirmed"),
            "htmlLink": item.get("htmlLink", ""),
            "eventLabelId": event_label_id,
            "label": label_name,
            "reminders": item.get("reminders", {}),
        })

    return parsed_events


def create_event(
    summary: str,
    start_iso: str,
    end_iso: str,
    description: str = "",
    location: str = "",
    calendar_id: str = "primary",
    label: str = "",
    reminders: Optional[Any] = None,
    recurrence: Optional[Any] = None,
    time_zone: Optional[str] = None,
) -> dict[str, Any]:
    """
    Create a new event in Google Calendar.

    Args:
        summary: Event title (e.g. 'Career Offense', 'Gym: Push Day').
        start_iso: RFC3339 datetime or YYYY-MM-DD string.
        end_iso: RFC3339 datetime or YYYY-MM-DD string.
        description: Detailed notes, links, or exercise sets.
        location: Physical location or Zoom/Meet URL.
        calendar_id: Target calendar ('primary').
        label: Optional native event label name (e.g. 'Work', 'Priority') or UUID.
        reminders: Optional alert override list/string/dict (e.g. ['10m', 'email:1d'], [] or ['none'] to mute).
        recurrence: Optional RFC 5545 recurrence rule(s) (e.g. ['RRULE:FREQ=WEEKLY;BYDAY=SU'] or 'FREQ=WEEKLY;BYDAY=SU').
        time_zone: Optional IANA time zone (e.g. 'America/New_York'). Auto-resolved from the target calendar for timed recurring events.

    Returns:
        dict: The created Google Calendar event resource.
    """
    # Validate reminder and recurrence specs locally before opening an authenticated Calendar client
    try:
        reminders_body = normalize_event_reminders(reminders)
        recurrence_list = normalize_event_recurrence(recurrence, allow_clear=False)
    except ValueError as err:
        return {
            "id": "",
            "summary": summary,
            "status": "error",
            "error": str(err),
        }

    service = get_calendar_service()

    # Determine whether input is all-day ('YYYY-MM-DD') or timestamp
    is_date_only = len(start_iso) == 10 and "T" not in start_iso
    start_body: dict[str, str] = {"date": start_iso} if is_date_only else {"dateTime": start_iso}
    end_body: dict[str, str] = {"date": end_iso} if is_date_only else {"dateTime": end_iso}

    # Google Calendar API v3 requires explicit IANA `timeZone` on both `start` and `end` for timed recurring events
    # so DST transitions expand accurately; also honor any explicitly supplied `time_zone` on timed events.
    explicit_tz = (time_zone or "").strip()
    if not is_date_only and (recurrence_list or explicit_tz):
        resolved_tz = explicit_tz or get_calendar_timezone(calendar_id=calendar_id, service=service)
        start_body["timeZone"] = resolved_tz
        end_body["timeZone"] = resolved_tz

    event_body: dict[str, Any] = {
        "summary": summary,
        "description": description,
        "location": location,
        "start": start_body,
        "end": end_body,
    }
    if reminders_body is not None:
        event_body["reminders"] = reminders_body
    if recurrence_list:
        event_body["recurrence"] = recurrence_list

    event_label_id = ""
    resolved_name = ""
    if (label or "").strip():
        try:
            event_label_id, resolved_name = resolve_event_label_id(
                label=label,
                calendar_id=calendar_id,
                service=service,
            )
            event_body["eventLabelId"] = event_label_id
        except ValueError as err:
            return {
                "id": "",
                "summary": summary,
                "status": "error",
                "error": str(err),
            }

    # Execute calendar event insertion with defensive HttpError interception
    try:
        req = service.events().insert(calendarId=calendar_id, body=event_body)
        if event_label_id:
            _append_event_label_version(req)
        created = req.execute()
        return {
            "id": created.get("id"),
            "summary": created.get("summary"),
            "start": created.get("start"),
            "end": created.get("end"),
            "htmlLink": created.get("htmlLink"),
            "eventLabelId": created.get("eventLabelId", ""),
            "label": resolved_name,
            "reminders": created.get("reminders", reminders_body or {}),
            "recurrence": created.get("recurrence", recurrence_list or []),
            "status": "success",
        }
    except HttpError as err:
        return {
            "id": "",
            "summary": summary,
            "status": "error",
            "error_code": err.resp.status,
            "error": f"Google Calendar API HttpError {err.resp.status}: {err._get_reason()}",
        }


def update_event(
    event_id: str,
    summary: Optional[str] = None,
    start_iso: Optional[str] = None,
    end_iso: Optional[str] = None,
    description: Optional[str] = None,
    location: Optional[str] = None,
    calendar_id: str = "primary",
    label: Optional[str] = None,
    reminders: Optional[Any] = None,
    recurrence: Optional[Any] = None,
    time_zone: Optional[str] = None,
) -> dict[str, Any]:
    """
    Update an existing event's fields (partial update via patch).

    Args:
        event_id: The unique Google Calendar event ID.
        summary: New title, or None to keep existing.
        start_iso: New start time, or None to keep existing.
        end_iso: New end time, or None to keep existing.
        description: New description text, or None to keep existing.
        location: New location string, or None to keep existing.
        calendar_id: Target calendar ('primary').
        label: Optional native event label name (e.g. 'Work', 'Priority') or UUID, or None to keep existing.
        reminders: Optional alert override list/string/dict (e.g. ['15m', 'email:1d'], ['none'], ['default']), or None to keep existing.
        recurrence: Optional RFC 5545 recurrence rules (e.g. ['RRULE:FREQ=WEEKLY;BYDAY=SU']), [] to clear recurrence, or None to keep existing.
        time_zone: Optional IANA time zone (e.g. 'America/New_York') attached to timed start/end updates.

    Returns:
        dict: The updated event resource or error dictionary if not found.
    """
    # Validate reminder and recurrence specs locally before opening an authenticated Calendar client
    try:
        reminders_body = normalize_event_reminders(reminders)
        recurrence_list = normalize_event_recurrence(recurrence, allow_clear=True)
    except ValueError as err:
        return {
            "id": event_id,
            "summary": summary or "",
            "status": "error",
            "error": str(err),
        }

    service = get_calendar_service()
    patch_body: dict[str, Any] = {}

    if summary is not None:
        patch_body["summary"] = summary
    if description is not None:
        patch_body["description"] = description
    if location is not None:
        patch_body["location"] = location

    explicit_tz = (time_zone or "").strip()
    needs_tz = bool(recurrence_list) or bool(explicit_tz)
    resolved_tz = ""
    if needs_tz and (
        (start_iso is not None and not (len(start_iso) == 10 and "T" not in start_iso))
        or (end_iso is not None and not (len(end_iso) == 10 and "T" not in end_iso))
    ):
        resolved_tz = explicit_tz or get_calendar_timezone(calendar_id=calendar_id, service=service)

    if start_iso is not None:
        is_date_only = len(start_iso) == 10 and "T" not in start_iso
        start_obj: dict[str, str] = {"date": start_iso} if is_date_only else {"dateTime": start_iso}
        if not is_date_only and resolved_tz:
            start_obj["timeZone"] = resolved_tz
        patch_body["start"] = start_obj

    if end_iso is not None:
        is_date_only = len(end_iso) == 10 and "T" not in end_iso
        end_obj: dict[str, str] = {"date": end_iso} if is_date_only else {"dateTime": end_iso}
        if not is_date_only and resolved_tz:
            end_obj["timeZone"] = resolved_tz
        patch_body["end"] = end_obj

    if reminders_body is not None:
        patch_body["reminders"] = reminders_body
    if recurrence_list is not None:
        patch_body["recurrence"] = recurrence_list

    event_label_id = ""
    resolved_name = ""
    if label is not None and label.strip():
        try:
            event_label_id, resolved_name = resolve_event_label_id(
                label=label,
                calendar_id=calendar_id,
                service=service,
            )
            patch_body["eventLabelId"] = event_label_id
        except ValueError as err:
            return {
                "id": event_id,
                "summary": summary or "",
                "status": "error",
                "error": str(err),
            }

    # Execute patch request; intercept 404 (event not found) or permission errors gracefully
    try:
        req = service.events().patch(calendarId=calendar_id, eventId=event_id, body=patch_body)
        if event_label_id:
            _append_event_label_version(req)
        updated = req.execute()
        return {
            "id": updated.get("id"),
            "summary": updated.get("summary"),
            "start": updated.get("start"),
            "end": updated.get("end"),
            "htmlLink": updated.get("htmlLink"),
            "eventLabelId": updated.get("eventLabelId", ""),
            "label": resolved_name,
            "reminders": updated.get("reminders", reminders_body or {}),
            "recurrence": updated.get("recurrence", recurrence_list if recurrence_list is not None else []),
            "status": "success",
        }
    except HttpError as err:
        return {
            "id": event_id,
            "summary": summary or "",
            "status": "error",
            "error_code": err.resp.status,
            "error": f"Google Calendar API HttpError {err.resp.status}: {err._get_reason()}",
        }


def delete_event(event_id: str, calendar_id: str = "primary") -> bool:
    """
    Delete an event from Google Calendar.

    Args:
        event_id: Unique event ID.
        calendar_id: Target calendar ('primary').

    Returns:
        bool: True if deletion succeeded, False if event was not found or deletion failed.
    """
    service = get_calendar_service()
    try:
        service.events().delete(calendarId=calendar_id, eventId=event_id).execute()
        return True
    except HttpError:
        return False


def clean_html_description(raw_desc: str) -> str:
    """Strip raw Google Calendar HTML markup into clean human-readable Markdown text."""
    if not raw_desc:
        return ""
    import html
    import re
    # Convert paragraph closures, breaks, and list items into newlines
    text = re.sub(r"<br\s*/?>", "\n", raw_desc, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</li>", "\n", text, flags=re.IGNORECASE)
    # Convert <a href="URL">TEXT</a> into Markdown link format [TEXT](URL)
    text = re.sub(r'<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', r"[\2](\1)", text, flags=re.IGNORECASE)
    # Strip remaining HTML tags (like <strong>, <em>, <ol>, etc.)
    text = re.sub(r"<[^>]+>", "", text)
    # Decode HTML entities (&amp;, &nbsp;, &#39;, etc.)
    text = html.unescape(text)
    # Clean up blank lines while preserving indentation
    lines = [line.strip() for line in text.splitlines()]
    return "\n  ".join([l for l in lines if l])


# Signature breakdown:
# - start_str / end_str: Raw Google Calendar `dateTime` (e.g. '2026-12-10T14:00:00-05:00') or `date` ('2026-12-10') strings.
# - Returns `(event_date, is_all_day, time_display)`: `event_date` (`date | None`) is the local calendar day bucket,
#   `is_all_day` sorts all-day entries above timed entries within a day, and `time_display` is the bullet's bold time label.
def _parse_event_temporal(start_str: str, end_str: str) -> tuple[Optional[date], bool, str]:
    """Parse raw event start/end strings into a date bucket, all-day flag, and readable time span."""
    start_clean = (start_str or "").strip()
    end_clean = (end_str or "").strip()

    if "T" in start_clean:
        # Timed event: preserve the event's own UTC offset (no `.astimezone()`) so formatting is deterministic
        # across host timezones and matches Google Calendar's primary-calendar local offset.
        try:
            start_dt = datetime.fromisoformat(start_clean.replace("Z", "+00:00"))
        except ValueError:
            time_part_start = start_clean.split("T", 1)[1][:5]
            time_part_end = end_clean.split("T", 1)[1][:5] if "T" in end_clean else ""
            fallback_display = f"{time_part_start} – {time_part_end}" if time_part_end else time_part_start
            return (None, False, fallback_display)

        event_date = start_dt.date()
        time_part_start = start_dt.strftime("%H:%M")

        if "T" in end_clean:
            try:
                end_dt = datetime.fromisoformat(end_clean.replace("Z", "+00:00"))
                if end_dt.date() != start_dt.date():
                    # Cross-midnight timed event: include the end date so overnight spans stay unambiguous.
                    time_display = f"{time_part_start} – {end_dt.strftime('%a, %b %d')} {end_dt.strftime('%H:%M')}"
                else:
                    time_display = f"{time_part_start} – {end_dt.strftime('%H:%M')}"
            except ValueError:
                time_part_end = end_clean.split("T", 1)[1][:5]
                time_display = f"{time_part_start} – {time_part_end}" if time_part_end else time_part_start
        else:
            time_display = time_part_start

        return (event_date, False, time_display)

    # All-day event: `start` is 'YYYY-MM-DD' and Google's `end` date is exclusive (next midnight).
    try:
        start_date: Optional[date] = date.fromisoformat(start_clean[:10]) if len(start_clean) >= 10 else None
    except ValueError:
        start_date = None

    time_display = "All Day"
    if start_date is not None and len(end_clean) >= 10:
        try:
            end_date = date.fromisoformat(end_clean[:10])
            # Only spans > 1 day are multi-day because Google Calendar sets exclusive end = start + 1 day for single-day events.
            if (end_date - start_date).days > 1:
                inclusive_end = end_date - timedelta(days=1)
                time_display = f"All Day (through {inclusive_end.strftime('%a, %b %d')})"
        except ValueError:
            pass

    return (start_date, True, time_display)


def format_events_as_markdown(events: list[dict[str, Any]], title: str = "Today's Schedule") -> str:
    """Format a list of events grouped under explicit per-day date headings for prompts and notes."""
    if not events:
        return f"### {title}\n*No scheduled events found for this window.*"

    # Group bullets into `{date_key: (all_day_lines, timed_lines)}` instead of emitting headers linearly.
    # Google's `orderBy="startTime"` compares UTC instants, so day N+1 all-day events (UTC midnight) can
    # interleave ahead of late-evening local events on day N; bucketing prevents duplicate day headings.
    buckets: dict[Optional[date], tuple[list[str], list[str]]] = {}
    for ev in events:
        start_str = ev.get("start", "")
        end_str = ev.get("end", "")
        event_date, is_all_day, time_display = _parse_event_temporal(start_str, end_str)

        summary = ev.get("summary", "(Untitled Event)")
        label_name = (ev.get("label") or "").strip()
        label_prefix = f"[{label_name}] " if label_name else ""
        event_id = ev.get("id")
        id_suffix = f" (id: `{event_id}`)" if event_id else ""
        # Render custom/muted reminders only; omit default/absent reminders to keep schedules concise
        reminder_summary = format_reminders_summary(ev.get("reminders"))
        reminder_block = f"\n  - *Reminders:* {reminder_summary}" if reminder_summary else ""
        cleaned_desc = clean_html_description(ev.get("description", ""))
        desc_block = f"\n  - *Notes:* {cleaned_desc}" if cleaned_desc else ""
        bullet = f"- **{time_display}**: {label_prefix}{summary}{id_suffix}{reminder_block}{desc_block}"

        if event_date not in buckets:
            buckets[event_date] = ([], [])
        all_day_lines, timed_lines = buckets[event_date]
        if is_all_day:
            all_day_lines.append(bullet)
        else:
            timed_lines.append(bullet)

    # Sort known calendar dates chronologically and append any unparseable-date fallback bucket last.
    sorted_dates: list[Optional[date]] = sorted(d for d in buckets if d is not None)
    if None in buckets:
        sorted_dates.append(None)

    lines = [f"### {title}"]
    for day_key in sorted_dates:
        # Always emit an explicit date delimiter even on single-day results so multi-day windows remain unambiguous.
        heading = (
            f"#### {day_key.strftime('%A, %b %d')} ({day_key.isoformat()})"
            if day_key is not None
            else "#### Unknown Date"
        )
        lines.append("")
        lines.append(heading)
        all_day_lines, timed_lines = buckets[day_key]
        lines.extend(all_day_lines)
        lines.extend(timed_lines)

    return "\n".join(lines)


# ── Interactive CLI Entrypoint ───────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Google Calendar CLI for Nexus Engine.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python src/nexus/shared_tools/calendar_engine.py --auth\n"
            "  python src/nexus/shared_tools/calendar_engine.py --today\n"
            "  python src/nexus/shared_tools/calendar_engine.py --today --json\n"
            "  python src/nexus/shared_tools/calendar_engine.py --create 'Deep Work' '2026-09-29T16:00:00-04:00' '2026-09-29T17:30:00-04:00' --reminder 10m --reminder email:1d\n"
            "  python src/nexus/shared_tools/calendar_engine.py --create 'Weekly Plant Care' '2026-12-27T10:00:00-05:00' '2026-12-27T10:15:00-05:00' --recurrence 'RRULE:FREQ=WEEKLY;BYDAY=SU'\n"
        ),
    )
    parser.add_argument("--auth", action="store_true", help="Perform initial OAuth browser authorization")
    parser.add_argument("--today", action="store_true", help="List all events for today")
    parser.add_argument("--days", type=int, default=1, help="Number of days ahead to list (default: 1)")
    parser.add_argument("--json", action="store_true", help="Output raw JSON array of events")
    parser.add_argument("--create", nargs=3, metavar=("TITLE", "START_ISO", "END_ISO"), help="Create a new event")
    parser.add_argument("--label", default="", help="Optional event label name or UUID for --create")
    parser.add_argument(
        "--reminder",
        action="append",
        default=None,
        metavar="SPEC",
        help="Optional notification override for --create (e.g. '10m', 'email:1d', 'none'; repeatable up to 5)",
    )
    parser.add_argument(
        "--recurrence",
        action="append",
        default=None,
        metavar="RRULE",
        help="Optional RFC 5545 recurrence rule for --create (e.g. 'RRULE:FREQ=WEEKLY;BYDAY=SU'; repeatable)",
    )
    parser.add_argument(
        "--timezone",
        default="",
        metavar="IANA_TZ",
        help="Optional IANA time zone for --create (e.g. 'America/New_York'; auto-resolved for timed recurring events)",
    )
    parser.add_argument("--delete", metavar="EVENT_ID", help="Delete an event by ID")

    args = parser.parse_args()

    if args.auth:
        print("[Nexus] Authenticating Google Calendar...")
        service = get_calendar_service(allow_interactive=True)
        print("[Nexus] Calendar authentication successful! Token stored at .secrets/token_calendar.json")
        return

    if args.create:
        title, start, end = args.create
        res = create_event(
            summary=title,
            start_iso=start,
            end_iso=end,
            label=args.label,
            reminders=args.reminder,
            recurrence=args.recurrence,
            time_zone=args.timezone or None,
        )
        if res.get("status") == "error":
            print(f"[Nexus] Event creation failed: {res.get('error')}")
            return
        print(f"[Nexus] Event created successfully: {res.get('summary')} ({res.get('id')})")
        return

    if args.delete:
        delete_event(event_id=args.delete)
        print(f"[Nexus] Event {args.delete} deleted successfully.")
        return

    # Default action or --today
    now_local = datetime.now().astimezone()
    days_window = max(1, args.days)
    start_dt = datetime.combine(now_local.date(), time.min).astimezone()
    end_dt = datetime.combine(now_local.date() + timedelta(days=days_window - 1), time.max).astimezone()

    events = list_events(start_iso=start_dt.isoformat(), end_iso=end_dt.isoformat())

    if args.json:
        import json
        print(json.dumps(events, indent=2))
        return

    if start_dt.date() == end_dt.date():
        title = f"Schedule ({start_dt.strftime('%A, %b %d')})"
    else:
        title = f"Schedule ({start_dt.strftime('%a, %b %d')} – {end_dt.strftime('%a, %b %d')})"

    md = format_events_as_markdown(events, title=title)
    print(md)


if __name__ == "__main__":
    main()
