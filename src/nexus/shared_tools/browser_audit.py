"""
browser_audit.py — Structured Browser Action & Visual Replay Telemetry Builders.

Constructs compact, privacy-safe `browser_audit` JSON payloads (attached to `tool_result` /
`info` trace events in SQLite `trace_events`) so the Nexus `/audit` cockpit and Thinking Panel
can render high-signal visual browser replays—Set-of-Mark screenshots, action sequences,
DOM state deltas, 2D spatial layout minimaps, form-fill field diffs, findings, and relay batons—
without fragile Markdown regex scraping.

Security & Privacy Invariants:
  1. Blocked-Field Redaction: Any `fill_browser_form` / `browser_fill` entry with
     `status == "blocked"` (e.g., password, payment, SSN, or hidden CSRF control) replaces
     its input value with `"[REDACTED — BLOCKED FIELD]"` before telemetry emission.
  2. Strict Path Conversion: `browser_media_path_to_url()` emits relative API URLs strictly
     for allowlisted image extensions stored under `logs/browser_media/<folder>/<filename>`.
  3. Bounded Thread-Safe Correlation: Direct LangGraph `ToolNode` calls return plain Markdown
     strings to the model. A bounded LRU-like `OrderedDict` keyed by `(tool_name, output_text)`
     SHA-256 lets `traced_tool_node` and `spawn_subagent` pop matching structured `browser_audit`
     metadata without polluting LLM prompt tokens or colliding across concurrent worker threads.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
from pathlib import PurePosixPath
import re
import threading
from typing import Any, Dict, List, Optional

# Canonical schema version consumed by `gui/src/lib/browserAudit.ts`
BROWSER_AUDIT_SCHEMA_VERSION: int = 1

# Relative API prefix mounted in `src/nexus/api/routers/agents.py` (supports `?token=` auth for `<img>`)
BROWSER_MEDIA_API_PREFIX: str = "/api/agents/browser-media"

_ALLOWED_MEDIA_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_BROWSER_MEDIA_MARKER_RE = re.compile(r"(?:^|/)logs/browser_media/([^/]+)/([^/]+)$", re.IGNORECASE)

# Hard redaction string persisted when a safety guard blocks a form field draft
REDACTED_BLOCKED_VALUE: str = "[REDACTED — BLOCKED FIELD]"

# Cap value/content previews so audit telemetry stays compact and never duplicates massive DOM dumps
_MAX_FILL_PREVIEW_CHARS: int = 120
_MAX_TEXT_PREVIEW_CHARS: int = 500
_MAX_DOM_PREVIEW_CHARS: int = 1200

# Bounded FIFO/LRU cache correlating plain-text tool outputs with structured `browser_audit` dicts
_MAX_PENDING_AUDITS: int = 64
_pending_audits_lock = threading.Lock()
_pending_audits: "OrderedDict[str, dict[str, Any]]" = OrderedDict()


# ── Path & Text Normalization Helpers ────────────────────────────────────────

def browser_media_path_to_url(raw_path: Optional[str]) -> Optional[str]:
    """Convert a local `logs/browser_media/<folder>/<file>` path to a safe API URL, or `None`."""
    if not raw_path or not isinstance(raw_path, str):
        return None
    normalized = raw_path.strip().replace("\\", "/")
    if not normalized:
        return None

    # Allow already-normalized API URLs through after strict segment & extension validation
    if normalized.startswith(f"{BROWSER_MEDIA_API_PREFIX}/"):
        tail = normalized[len(BROWSER_MEDIA_API_PREFIX) + 1 :]
        parts = tail.split("/")
        if len(parts) != 2:
            return None
        folder, filename = parts
    else:
        match = _BROWSER_MEDIA_MARKER_RE.search(normalized)
        if not match:
            return None
        folder, filename = match.group(1), match.group(2)

    if (
        not _SAFE_SEGMENT_RE.match(folder)
        or not _SAFE_SEGMENT_RE.match(filename)
        or folder.startswith(".")
        or filename.startswith(".")
        or ".." in folder
        or ".." in filename
    ):
        return None

    if PurePosixPath(filename).suffix.lower() not in _ALLOWED_MEDIA_EXTS:
        return None

    return f"{BROWSER_MEDIA_API_PREFIX}/{folder}/{filename}"


def _truncate(text: Any, max_len: int) -> str:
    """Safely stringify and cap text length for compact audit previews."""
    s = str(text if text is not None else "").strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


def _extract_screenshot_payload(tab: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Build a compact screenshot descriptor with API URL if `tab['screenshot']` is present."""
    if not isinstance(tab, dict):
        return None
    shot = tab.get("screenshot")
    if not isinstance(shot, dict):
        return None
    raw_path = shot.get("path")
    api_url = browser_media_path_to_url(raw_path)
    if not api_url:
        return None
    return {
        "url": api_url,
        "path": str(raw_path).replace("\\", "/"),
        "width": int(shot.get("width") or 0),
        "height": int(shot.get("height") or 0),
        "bytes": int(shot.get("bytes") or 0),
        "annotated_count": int(shot.get("annotated_count") or 0),
    }


def _extract_layout_payload(tab: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Normalize 2D layout archetype, viewport fold partition, and bounding regions from `layout_info`."""
    if not isinstance(tab, dict):
        return None
    li = tab.get("layout_info")
    if not isinstance(li, dict):
        return None

    regions_out: List[Dict[str, Any]] = []
    for reg in (li.get("regions") or [])[:8]:
        if not isinstance(reg, dict):
            continue
        regions_out.append(
            {
                "kind": str(reg.get("kind") or "region"),
                "x": int(reg.get("x") or 0),
                "y": int(reg.get("y") or 0),
                "w": int(reg.get("w") or 0),
                "h": int(reg.get("h") or 0),
            }
        )

    return {
        "archetype": str(li.get("layout_archetype") or "unknown"),
        "annotated_count": int(li.get("annotated_count") or 0),
        "total_refs": int(li.get("total_refs") or 0),
        "in_viewport_refs": int(li.get("in_viewport_refs") or 0),
        "above_fold_refs": int(li.get("above_fold_refs") or 0),
        "below_fold_refs": int(li.get("below_fold_refs") or 0),
        "viewport_width": int(li.get("viewport_width") or 0),
        "viewport_height": int(li.get("viewport_height") or 0),
        "scroll_height": int(li.get("scroll_height") or 0),
        "pages_tall": float(li.get("pages_tall") or 1.0),
        "regions": regions_out,
    }


def _extract_saved_media_urls(tab: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collect image API URLs for any thread/page attachments persisted via `save_media=True`."""
    if not isinstance(tab, dict):
        return []
    out: List[Dict[str, Any]] = []
    for item in (tab.get("saved_media") or [])[:8]:
        if not isinstance(item, dict):
            continue
        api_url = browser_media_path_to_url(item.get("path"))
        if not api_url:
            continue
        out.append(
            {
                "url": api_url,
                "kind": str(item.get("kind") or "image"),
                "mime_type": str(item.get("mime_type") or "image/jpeg"),
                "alt": _truncate(item.get("alt") or "", 100),
            }
        )
    return out


# ── Thread-Safe Output-to-Audit Correlation Registry ─────────────────────────

def _make_correlation_key(tool_name: str, output_text: str) -> str:
    """Compute a deterministic SHA-256 lookup key binding `(tool_name, formatted_output)`."""
    digest = hashlib.sha256(f"{tool_name}\0{output_text}".encode("utf-8", errors="ignore")).hexdigest()
    return digest


def record_browser_audit_for_output(
    tool_name: str,
    output_text: str,
    audit: Optional[Dict[str, Any]],
) -> None:
    """Stash structured `browser_audit` metadata keyed by the exact tool output string returned to LangGraph."""
    if not tool_name or not isinstance(output_text, str) or not isinstance(audit, dict):
        return
    key = _make_correlation_key(tool_name, output_text)
    with _pending_audits_lock:
        _pending_audits[key] = audit
        _pending_audits.move_to_end(key)
        while len(_pending_audits) > _MAX_PENDING_AUDITS:
            _pending_audits.popitem(last=False)


def pop_browser_audit_for_output(
    tool_name: str,
    output_text: str,
) -> Optional[Dict[str, Any]]:
    """Consume and return any stashed `browser_audit` dict matching `(tool_name, output_text)`."""
    if not tool_name or not isinstance(output_text, str):
        return None
    key = _make_correlation_key(tool_name, output_text)
    with _pending_audits_lock:
        return _pending_audits.pop(key, None)


# ── Structured Telemetry Builders ────────────────────────────────────────────

def build_read_tabs_audit(
    res: Dict[str, Any],
    *,
    source: str,
    request_args: Optional[Dict[str, Any]] = None,
    duration_ms: Optional[int] = None,
    task_id: Optional[str] = None,
    cache_key: Optional[str] = None,
    leg: Optional[int] = None,
    max_relays: Optional[int] = None,
    step_in_leg: Optional[int] = None,
    stuck_strike: int = 0,
) -> Dict[str, Any]:
    """Build structured `browser_audit` telemetry for `read_browser_tabs` / `browser_step`."""
    args = request_args or {}
    ok = bool(res.get("ok"))
    tabs = (res.get("data") or {}).get("tabs") or []
    first_tab = tabs[0] if tabs and isinstance(tabs[0], dict) else {}

    click_out = first_tab.get("click_outcome") if isinstance(first_tab.get("click_outcome"), dict) else None
    hover_out = first_tab.get("hover_outcome") if isinstance(first_tab.get("hover_outcome"), dict) else None
    scroll_out = first_tab.get("scroll_outcome") if isinstance(first_tab.get("scroll_outcome"), dict) else None
    viewport = first_tab.get("viewport") if isinstance(first_tab.get("viewport"), dict) else None
    form_stats = first_tab.get("form_stats") if isinstance(first_tab.get("form_stats"), dict) else None

    # Resolve primary action verb so the UI timeline highlights interactions distinctly from plain reads
    if click_out or args.get("click_ref"):
        action_kind = "click"
        target_ref = str((click_out or {}).get("ref") or args.get("click_ref") or "") or None
        target_label = str((click_out or {}).get("label") or "") or None
        action_status = str((click_out or {}).get("status") or ("ok" if ok else "error"))
    elif hover_out or args.get("hover_ref"):
        action_kind = "hover"
        target_ref = str((hover_out or {}).get("ref") or args.get("hover_ref") or "") or None
        target_label = str((hover_out or {}).get("label") or "") or None
        action_status = str((hover_out or {}).get("status") or ("ok" if ok else "error"))
    elif args.get("navigate_url"):
        action_kind = "navigate"
        target_ref = None
        target_label = _truncate(args.get("navigate_url"), 100)
        action_status = "ok" if ok else "error"
    elif args.get("scroll_direction") or int(args.get("scroll_passes") or 0) > 0:
        action_kind = "scroll"
        target_ref = None
        scroll_dir = str(args.get("scroll_direction") or "down")
        passes = int(args.get("scroll_passes") or 1)
        target_label = f"{scroll_dir} ×{passes}"
        action_status = "ok" if ok else "error"
    elif args.get("selector") or args.get("text_filter"):
        action_kind = "slice"
        target_ref = None
        target_label = _truncate(args.get("selector") or args.get("text_filter"), 80)
        action_status = "ok" if ok else "error"
    else:
        action_kind = "read"
        target_ref = None
        target_label = None
        action_status = "ok" if ok else "error"

    reason = (
        (click_out or {}).get("reason")
        or (hover_out or {}).get("reason")
        or first_tab.get("error")
        or (None if ok else res.get("error"))
    )

    scroll_pct: Optional[int] = None
    if viewport and isinstance(viewport.get("scroll_percent"), (int, float)):
        scroll_pct = int(round(viewport["scroll_percent"]))
    elif scroll_out and isinstance(scroll_out.get("scroll_percent"), (int, float)):
        scroll_pct = int(round(scroll_out["scroll_percent"]))

    # Summarize secondary tabs when a direct `read_browser_tabs` call reads multiple tabs in parallel
    extra_tabs: List[Dict[str, Any]] = []
    if len(tabs) > 1:
        for t in tabs[1:6]:
            if not isinstance(t, dict):
                continue
            extra_tabs.append(
                {
                    "tab_id": t.get("tab_id"),
                    "title": _truncate(t.get("title") or "", 80),
                    "url": str(t.get("url") or ""),
                    "cache_delta": str(t.get("cache_delta") or ""),
                    "screenshot": _extract_screenshot_payload(t),
                }
            )

    payload: Dict[str, Any] = {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": source,
        "action_kind": action_kind,
        "action_status": action_status,
        "ok": ok,
        "tab_id": first_tab.get("tab_id"),
        "tab_count": len(tabs),
        "profile_label": first_tab.get("profile_label") or (res.get("data") or {}).get("profile_label"),
        "url": str(first_tab.get("url") or args.get("navigate_url") or ""),
        "title": _truncate(first_tab.get("title") or "", 120),
        "target_ref": target_ref,
        "target_label": target_label,
        "reason": _truncate(reason, 220) if reason else None,
        "allow_save": bool(args.get("allow_save")),
        "save_gated_click": bool(click_out and click_out.get("save_gated")),
        "cache_delta": str(first_tab.get("cache_delta") or "") or None,
        "cache_key": cache_key or first_tab.get("cache_key") or None,
        "char_count": int(first_tab.get("char_count") or 0),
        "collapsed_disclosures": int(form_stats.get("collapsed_disclosures") or 0) if form_stats else 0,
        "scroll_percent": scroll_pct,
        "screenshot": _extract_screenshot_payload(first_tab),
        "screenshot_error": first_tab.get("screenshot_error") or None,
        "saved_media": _extract_saved_media_urls(first_tab),
        "layout": _extract_layout_payload(first_tab),
        "dom_preview": _truncate(first_tab.get("markdown") or "", _MAX_DOM_PREVIEW_CHARS) if ok else None,
        "extra_tabs": extra_tabs,
        "duration_ms": duration_ms,
        "task_id": task_id,
        "leg": leg,
        "max_relays": max_relays,
        "step_in_leg": step_in_leg,
        "stuck_strike": int(stuck_strike or 0),
    }
    if click_out:
        if click_out.get("opened_tab_id") is not None:
            payload["opened_tab_id"] = click_out.get("opened_tab_id")
            payload["opened_url"] = str(click_out.get("opened_url") or "")
        if click_out.get("popup_blocked_url"):
            payload["popup_blocked_url"] = str(click_out.get("popup_blocked_url"))
    return payload


def build_fill_form_audit(
    res: Dict[str, Any],
    *,
    source: str,
    requested_fields: Optional[Dict[str, Any]] = None,
    requested_files: Optional[Dict[str, str]] = None,
    submit_search: bool = False,
    verify_tab: Optional[Dict[str, Any]] = None,
    duration_ms: Optional[int] = None,
    task_id: Optional[str] = None,
    cache_key: Optional[str] = None,
    leg: Optional[int] = None,
    max_relays: Optional[int] = None,
    step_in_leg: Optional[int] = None,
) -> Dict[str, Any]:
    """Build structured `browser_audit` telemetry for `fill_browser_form` / `browser_fill` with strict redaction."""
    ok = bool(res.get("ok"))
    data = res.get("data") or {}
    raw_results = data.get("results") or []
    req_map = dict(requested_fields) if isinstance(requested_fields, dict) else {}
    # Record only basenames for uploaded files so raw base64/full host paths never enter audit telemetry
    if isinstance(requested_files, dict):
        for f_ref, f_path in requested_files.items():
            req_map[str(f_ref)] = f"<file:{PurePosixPath(str(f_path).replace(chr(92), '/')).name}>"

    fill_outcomes: List[Dict[str, Any]] = []
    for entry in raw_results[:50]:
        if not isinstance(entry, dict):
            continue
        ref = str(entry.get("ref") or "")
        status = str(entry.get("status") or "unknown")
        # CRITICAL PRIVACY INVARIANT: never persist values attempted on blocked/sensitive or stale-tab controls
        if status in ("blocked", "stale_ref"):
            value_preview = REDACTED_BLOCKED_VALUE
        else:
            raw_val = entry.get("new_value")
            if raw_val is None:
                raw_val = req_map.get(ref)
            value_preview = _truncate(raw_val, _MAX_FILL_PREVIEW_CHARS) if raw_val is not None else ""

        fill_outcomes.append(
            {
                "ref": ref,
                "label": _truncate(entry.get("label") or entry.get("name") or "", 80),
                "status": status,
                "value_preview": value_preview,
                "fill_method": str(entry.get("fill_method") or "") or None,
                "reason": _truncate(entry.get("reason") or "", 160) if entry.get("reason") else None,
                "search_triggered": bool(entry.get("search_triggered")) if "search_triggered" in entry else None,
                "trigger_status": str(entry.get("trigger_status") or "") or None,
                "trigger_reason": _truncate(entry.get("trigger_reason") or "", 160) if entry.get("trigger_reason") else None,
            }
        )

    blocked_count = int(data.get("blocked_count") or 0)
    stale_count = int(data.get("stale_count") or 0)
    filled_count = int(data.get("filled_count") or 0)
    skipped_count = int(data.get("skipped_count") or 0)
    not_found_count = int(data.get("not_found_count") or 0)
    effective_ok = bool(ok) and not (
        filled_count == 0 and (blocked_count > 0 or stale_count > 0 or not_found_count > 0 or skipped_count > 0)
    )
    action_status = (
        "blocked"
        if (filled_count == 0 and blocked_count > 0)
        else (
            "stale_ref"
            if (filled_count == 0 and stale_count > 0)
            else ("ok" if effective_ok else "error")
        )
    )

    reason_text: Optional[str] = None if ok else _truncate(res.get("error") or "", 200)
    if not reason_text and not effective_ok:
        first_fail = next(
            (o for o in fill_outcomes if o.get("status") in ("blocked", "stale_ref", "not_found", "skipped")),
            None,
        )
        if first_fail:
            lbl = f" ({first_fail['label']})" if first_fail.get("label") else ""
            why = first_fail.get("reason") or first_fail.get("status")
            reason_text = _truncate(f"{first_fail['ref']}{lbl}: {why}", 220)

    payload: Dict[str, Any] = {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": source,
        "action_kind": "fill_form",
        "action_status": action_status,
        "ok": effective_ok,
        "tab_id": data.get("tab_id") or (verify_tab or {}).get("tab_id"),
        "profile_label": data.get("profile_label"),
        "url": str(data.get("url") or (verify_tab or {}).get("url") or ""),
        "title": _truncate(data.get("title") or (verify_tab or {}).get("title") or "", 120),
        "target_label": f"{filled_count} filled, {blocked_count} blocked"
        + (f", {stale_count} stale" if stale_count else "")
        + (" (+search)" if submit_search else ""),
        "reason": reason_text,
        "filled_count": filled_count,
        "blocked_count": blocked_count,
        "skipped_count": skipped_count,
        "not_found_count": not_found_count,
        "submit_search": bool(submit_search),
        "search_triggered_count": int(data.get("search_triggered_count") or 0),
        "search_blocked_count": int(data.get("search_blocked_count") or 0),
        "fill_outcomes": fill_outcomes,
        "screenshot": _extract_screenshot_payload(verify_tab),
        "layout": _extract_layout_payload(verify_tab),
        "cache_key": cache_key,
        "duration_ms": duration_ms,
        "task_id": task_id,
        "leg": leg,
        "max_relays": max_relays,
        "step_in_leg": step_in_leg,
    }
    if stale_count > 0:
        payload["stale_count"] = stale_count
    return payload


def build_open_tabs_audit(
    res: Dict[str, Any],
    *,
    source: str,
    urls: List[str],
    group_name: Optional[str] = None,
    duration_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Build structured `browser_audit` telemetry for `open_browser_tabs`."""
    ok = bool(res.get("ok"))
    data = res.get("data") or {}
    opened = data.get("tabs") or []
    first = opened[0] if opened and isinstance(opened[0], dict) else {}
    return {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": source,
        "action_kind": "open_tabs",
        "action_status": "ok" if ok else "error",
        "ok": ok,
        "tab_id": first.get("tab_id"),
        "tab_count": len(opened) or len(urls),
        "profile_label": data.get("profile_label"),
        "url": str(first.get("url") or (urls[0] if urls else "")),
        "title": _truncate(group_name or f"Opened {len(urls)} tab(s)", 100),
        "target_label": ", ".join(str(t.get("tab_id")) for t in opened[:5] if isinstance(t, dict)) or None,
        "reason": None if ok else _truncate(res.get("error") or "", 200),
        "urls": [_truncate(u, 180) for u in urls[:10]],
        "duration_ms": duration_ms,
    }


def build_close_tabs_audit(
    res: Dict[str, Any],
    *,
    source: str,
    tab_ids: List[int],
    duration_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Build structured `browser_audit` telemetry for `close_browser_tabs`."""
    ok = bool(res.get("ok"))
    data = res.get("data") or {}
    return {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": source,
        "action_kind": "close_tabs",
        "action_status": "ok" if ok else "error",
        "ok": ok,
        "tab_id": tab_ids[0] if tab_ids else None,
        "tab_count": len(tab_ids),
        "profile_label": data.get("profile_label"),
        "url": "",
        "title": f"Closed {int(data.get('closed_count') or 0)}/{len(tab_ids)} tab(s)",
        "target_label": ", ".join(str(t) for t in tab_ids[:8]),
        "reason": None if ok else _truncate(res.get("error") or "", 200),
        "duration_ms": duration_ms,
    }


def build_finding_audit(
    *,
    index: int,
    title: str,
    content: str,
    source_url: Optional[str],
    task_id: str,
    cache_key: str,
    leg: Optional[int],
    max_relays: Optional[int],
    step_in_leg: Optional[int],
) -> Dict[str, Any]:
    """Build structured `browser_audit` telemetry when the visual browser worker logs a finding."""
    return {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": "browser_worker",
        "action_kind": "record_finding",
        "action_status": "ok",
        "ok": True,
        "url": str(source_url or ""),
        "title": _truncate(title, 120),
        "target_label": f"Finding #{index}",
        "finding": {
            "index": int(index),
            "title": _truncate(title, 140),
            "content": _truncate(content, _MAX_TEXT_PREVIEW_CHARS),
            "source_url": str(source_url or "") or None,
        },
        "task_id": task_id,
        "cache_key": cache_key,
        "leg": leg,
        "max_relays": max_relays,
        "step_in_leg": step_in_leg,
    }


def build_baton_audit(
    *,
    status: str,
    summary: str,
    remaining_steps: str = "",
    reason: Optional[str] = None,
    task_id: str,
    cache_key: str,
    leg: Optional[int],
    max_relays: Optional[int],
    step_in_leg: Optional[int] = None,
    stuck_strike: int = 0,
) -> Dict[str, Any]:
    """Build structured `browser_audit` telemetry for relay handoff batons, completions, and stuck aborts."""
    is_stuck = bool(stuck_strike >= 3 or (reason and "stuck" in reason.lower()))
    action_kind = "stuck_abort" if is_stuck else "relay_handoff"
    return {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": "browser_worker",
        "action_kind": action_kind,
        "action_status": "blocked" if status == "blocked" else "ok",
        "ok": status != "blocked",
        "title": f"Leg {leg}/{max_relays} — {status.upper()}" if leg and max_relays else status.upper(),
        "target_label": reason or status,
        "baton": {
            "status": status,
            "summary": _truncate(summary, _MAX_TEXT_PREVIEW_CHARS),
            "remaining_steps": _truncate(remaining_steps, _MAX_TEXT_PREVIEW_CHARS),
            "reason": _truncate(reason, 160) if reason else None,
        },
        "task_id": task_id,
        "cache_key": cache_key,
        "leg": leg,
        "max_relays": max_relays,
        "step_in_leg": step_in_leg,
        "stuck_strike": int(stuck_strike or 0),
    }


def build_task_receipt_audit(
    *,
    task_id: str,
    cache_key: str,
    final_status: str,
    model_tier: str,
    model_name: str,
    legs_run: int,
    max_relays: int,
    total_steps: int,
    elapsed_s: float,
    allowed_tab_ids: List[int],
    findings_count: int,
    draft_fills_count: int,
    latest_screenshot_path: Optional[str],
    latest_layout_summary: str,
) -> Dict[str, Any]:
    """Build structured `browser_audit` receipt attached to the parent `run_browser_task` `tool_result`."""
    api_url = browser_media_path_to_url(latest_screenshot_path)
    return {
        "schema_version": BROWSER_AUDIT_SCHEMA_VERSION,
        "source": "run_browser_task",
        "action_kind": "task_receipt",
        "action_status": "blocked" if final_status == "blocked" else "ok",
        "ok": final_status != "blocked",
        "tab_id": allowed_tab_ids[0] if allowed_tab_ids else None,
        "tab_count": len(allowed_tab_ids),
        "title": f"Browser Task {final_status.upper()} ({legs_run}/{max_relays} legs, {total_steps} steps)",
        "target_label": f"{model_tier} ({model_name})",
        "task_id": task_id,
        "cache_key": cache_key,
        "leg": legs_run,
        "max_relays": max_relays,
        "total_steps": int(total_steps),
        "findings_count": int(findings_count),
        "draft_fills_count": int(draft_fills_count),
        "duration_ms": int(round(elapsed_s * 1000)),
        "layout_summary": latest_layout_summary or None,
        "screenshot": (
            {"url": api_url, "path": str(latest_screenshot_path).replace("\\", "/")}
            if api_url
            else None
        ),
    }


# ── Run-Level Browser Summary Aggregator ─────────────────────────────────────

_BROWSER_TOOL_NAMES = frozenset(
    {
        "read_browser_tabs",
        "fill_browser_form",
        "open_browser_tabs",
        "close_browser_tabs",
        "run_browser_task",
        "browser_step",
        "browser_fill",
    }
)


def summarize_browser_events(events_list: List[Dict[str, Any]]) -> Optional[Dict[str, int]]:
    """Aggregate compact `browser_summary` KPIs across `trace_events` for `/audit` sidebar badges."""
    steps = 0
    screenshots = 0
    relays = 0
    findings = 0
    fills = 0
    blocked = 0

    for evt in events_list:
        if not isinstance(evt, dict):
            continue
        evt_type = evt.get("type")
        evt_data = evt.get("data") if isinstance(evt.get("data"), dict) else {}
        audit = evt_data.get("browser_audit") if isinstance(evt_data.get("browser_audit"), dict) else None
        tool_name = str(evt_data.get("tool") or "")

        if audit is not None:
            kind = str(audit.get("action_kind") or "")
            # Exclude parent `task_receipt` wrapper from raw step count when inner worker steps exist
            if kind != "task_receipt":
                steps += 1
            if isinstance(audit.get("screenshot"), dict) and audit["screenshot"].get("url"):
                screenshots += 1
            if kind == "relay_handoff":
                relays += 1
            elif kind == "record_finding":
                findings += 1
            elif kind == "fill_form":
                fills += int(audit.get("filled_count") or 0)
                blocked += int(audit.get("blocked_count") or 0)
            if audit.get("action_status") == "blocked" and kind != "fill_form":
                blocked += 1
        elif evt_type == "tool_result" and tool_name in _BROWSER_TOOL_NAMES:
            steps += 1

    if steps == 0 and screenshots == 0 and relays == 0 and findings == 0 and fills == 0 and blocked == 0:
        return None
    return {
        "steps": steps,
        "screenshots": screenshots,
        "relays": relays,
        "findings": findings,
        "fills": fills,
        "blocked": blocked,
    }
