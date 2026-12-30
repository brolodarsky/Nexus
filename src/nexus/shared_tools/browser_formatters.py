"""
browser_formatters.py — Markdown Report Formatters & Per-Conversation Drift Ledger for Chrome Browser Bridge.

Renders compact, token-efficient Markdown summaries for `list_tabs`, `read_tabs`, `open_tabs`,
`close_tabs`, and `fill_form` (including multi-profile `[Profile: <label>]` attribution), and
deduplicates the stale Chrome Extension reload banner to once per `(conversation_id, loaded_version,
expected_version)` tuple.
"""
import threading
from typing import Any, Dict, List, Optional, Tuple

# Thread-safe in-memory ledger tracking which `(loaded_key, expected_version)` drift banner
# has already been emitted for each `conversation_id`, preventing repeated warnings across turns.
_VERSION_DRIFT_LOCK = threading.Lock()
_SEEN_VERSION_DRIFT: Dict[str, Tuple[str, str]] = {}


# Resolves the active conversation scope for version-drift deduplication (`conv_id` -> env/external cursor -> fallback).
def _resolve_drift_conversation_id(conversation_id: Optional[str] = None) -> str:
    """Resolves the active `conversation_id` used to scope one-time extension version-drift warnings."""
    explicit = (conversation_id or "").strip()
    if explicit:
        return explicit
    try:
        from nexus.core.conversation_cache import get_active_conversation_id

        resolved = (get_active_conversation_id() or "").strip()
        if resolved:
            return resolved
    except Exception:
        pass
    return "nexus_primary"


# Clears recorded stale-extension warning state globally (`None`) or for a deleted conversation prefix.
def reset_version_drift_warnings(conversation_id: Optional[str] = None) -> None:
    """Resets recorded extension version-drift notices globally (`None`) or for a specific `conversation_id`."""
    with _VERSION_DRIFT_LOCK:
        if conversation_id is None:
            _SEEN_VERSION_DRIFT.clear()
            return
        prefix = conversation_id.strip()
        if not prefix:
            return
        child_prefix = f"{prefix}:"
        matching = [k for k in _SEEN_VERSION_DRIFT if k == prefix or k.startswith(child_prefix)]
        for k in matching:
            del _SEEN_VERSION_DRIFT[k]
    try:
        from nexus.shared_tools.browser_bridge import reset_tab_full_baselines

        reset_tab_full_baselines(conversation_id)
    except Exception:
        pass


def _format_profile_summary_line(profiles: Any) -> Optional[str]:
    """Formats a compact 1-line summary of connected Chrome profiles when `profiles` metadata is present."""
    if not isinstance(profiles, list) or not profiles:
        return None
    parts: List[str] = []
    for p in profiles:
        if not isinstance(p, dict):
            continue
        label = str(p.get("profile_label") or p.get("profile_id") or "Unknown")
        pid = str(p.get("profile_id") or "")
        short_id = pid[:8] if pid else "?"
        ver = p.get("bridge_version")
        ver_str = f", v{ver}" if isinstance(ver, str) and ver else ""
        if p.get("ok") is False:
            parts.append(f"**{label}** (`{short_id}` — ❌ {p.get('error', 'error')})")
            continue
        detail_bits: List[str] = [f"`{short_id}`"]
        if isinstance(p.get("matched_tabs"), int) and isinstance(p.get("total_open_tabs"), int):
            detail_bits.append(f"{p['matched_tabs']}/{p['total_open_tabs']} tabs")
        elif isinstance(p.get("tab_count"), int):
            detail_bits.append(f"{p['tab_count']} tabs")
        if isinstance(p.get("group_count"), int):
            detail_bits.append(f"{p['group_count']} groups")
        parts.append(f"**{label}** ({', '.join(detail_bits)}{ver_str})")
    if not parts:
        return None
    return f"- **Chrome Profiles:** {' | '.join(parts)}"


def _profile_badge(entry: Dict[str, Any]) -> str:
    """Returns a compact inline `` `[Profile: <label>]` `` badge when profile metadata is attached."""
    label = entry.get("profile_label")
    if isinstance(label, str) and label.strip():
        return f" `[Profile: {label.strip()}]`"
    return ""


# Emits a top reload notice once per conversation when any running Chrome profile reports a mismatched `BRIDGE_VERSION`.
# - `data` / `result`: Extension response payload dicts inspected for `bridge_version` and `profiles` / `sessions`.
# - `expected_version`: Target `EXPECTED_BRIDGE_VERSION` string configured by `browser_bridge.py`.
# - `conversation_id`: Optional explicit conversation scope override (defaults to active conversation).
def version_drift_callout(
    data: Dict[str, Any],
    result: Dict[str, Any],
    *,
    expected_version: str,
    conversation_id: Optional[str] = None,
) -> Optional[str]:
    """Returns a one-time-per-conversation Markdown warning block when extension version != `expected_version`."""
    stale_profiles: List[str] = []
    for seq_key in ("profiles", "sessions"):
        entries = data.get(seq_key)
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                ver = entry.get("bridge_version")
                if isinstance(ver, str) and ver and ver != expected_version:
                    lbl = str(entry.get("profile_label") or entry.get("profile_id") or "Profile")
                    stale_profiles.append(f"{lbl} (`v{ver}`)")

    loaded_version = data.get("bridge_version") or result.get("bridge_version")
    if not stale_profiles and (not isinstance(loaded_version, str) or not loaded_version):
        return None

    scope_id = _resolve_drift_conversation_id(conversation_id)
    drift_key = ", ".join(sorted(stale_profiles)) if stale_profiles else str(loaded_version)
    is_current = not stale_profiles and loaded_version == expected_version

    with _VERSION_DRIFT_LOCK:
        if is_current:
            # Extension reloaded cleanly to the expected version; clear any prior stale marker for this conversation.
            _SEEN_VERSION_DRIFT.pop(scope_id, None)
            return None
        mismatch = (drift_key, expected_version)
        if _SEEN_VERSION_DRIFT.get(scope_id) == mismatch:
            return None
        _SEEN_VERSION_DRIFT[scope_id] = mismatch

    if stale_profiles:
        detail = f"Profile(s) {', '.join(stale_profiles)} are running an outdated Nexus Browser Bridge"
    else:
        detail = f"Chrome is running Nexus Browser Bridge `v{loaded_version}`"

    return (
        f"\n> ⚠️ **Stale Chrome Extension Detected:** {detail} (expected `v{expected_version}`). "
        f"Open `chrome://extensions` and click **Reload** on *Nexus Browser Bridge* to activate the latest "
        f"multi-profile/DOM/modal/form/tab-automation capabilities."
    )


def format_tabs_as_markdown(
    result: Dict[str, Any],
    *,
    expected_version: str,
    conversation_id: Optional[str] = None,
) -> str:
    """Formats the output of `list_tabs()` into a clean, token-efficient Markdown report."""
    if not result.get("ok"):
        return f"❌ **Nexus Browser Bridge Error:**\n{result.get('error', 'Unknown error')}"

    data = result.get("data") or {}
    groups: List[Dict[str, Any]] = data.get("groups") or []
    tabs: List[Dict[str, Any]] = data.get("tabs") or []
    total_open = data.get("total_open_tabs", len(tabs))
    matched = data.get("matched_tabs", len(tabs))

    lines: List[str] = [
        f"# Chrome Browser Tabs ({matched} matched / {total_open} total open)",
    ]
    profiles_line = _format_profile_summary_line(data.get("profiles"))
    if profiles_line:
        lines.append(profiles_line)

    drift = version_drift_callout(
        data,
        result,
        expected_version=expected_version,
        conversation_id=conversation_id,
    )
    if drift:
        lines.append(drift)

    # 1. Render Chrome Tab Groups overview if any exist
    if groups:
        lines.append("\n## Chrome Tab Groups")
        for g in groups:
            g_title = g.get("title") or "(Untitled Group)"
            g_color = g.get("color") or "grey"
            g_count = g.get("tab_count", 0)
            collapsed = " [collapsed]" if g.get("collapsed") else ""
            prof_badge = _profile_badge(g)
            lines.append(
                f"- **{g_title}**{prof_badge} (`color: {g_color}`, `group_id: {g.get('group_id')}`) — {g_count} tab(s){collapsed}"
            )
    else:
        lines.append("\n*No Chrome Tab Groups currently open.*")

    # 2. Render matched tabs
    if not tabs:
        lines.append("\n*No open tabs matched the filter criteria.*")
        return "\n".join(lines)

    lines.append("\n## Open Tabs")
    for t in tabs:
        tid = t.get("tab_id")
        title = (t.get("title") or "(Untitled)").strip()
        url = t.get("url") or ""
        g_title = t.get("group_title")
        g_color = t.get("group_color")
        prof_badge = _profile_badge(t)
        active_badge = " **[ACTIVE]**" if t.get("active") else ""
        group_badge = f" `[Group: {g_title} ({g_color})]`" if g_title else " `[Ungrouped]`"
        lines.append(f"- **`[tab_id: {tid}]`**{prof_badge}{group_badge}{active_badge} **{title}**\n  - URL: {url}")

    return "\n".join(lines)


def format_tab_reads_as_markdown(
    result: Dict[str, Any],
    *,
    expected_version: str,
    conversation_id: Optional[str] = None,
) -> str:
    """Formats the output of `read_tabs()` into structured Markdown blocks per tab."""
    if not result.get("ok"):
        return f"❌ **Nexus Browser Bridge Error:**\n{result.get('error', 'Unknown error')}"

    data = result.get("data") or {}
    tabs: List[Dict[str, Any]] = data.get("tabs") or []
    req_count = data.get("requested_count", len(tabs))
    ok_count = data.get("succeeded_count", 0)

    if not tabs:
        return "No matching Chrome tabs found to read."

    header_lines: List[str] = [
        f"# Extracted Chrome Tab Content ({ok_count}/{req_count} tabs read successfully)"
    ]
    profiles_line = _format_profile_summary_line(data.get("profiles"))
    if profiles_line:
        header_lines.append(profiles_line)
    drift = version_drift_callout(
        data,
        result,
        expected_version=expected_version,
        conversation_id=conversation_id,
    )
    if drift:
        header_lines.append(drift)
    blocks: List[str] = ["\n".join(header_lines)]

    for idx, t in enumerate(tabs, start=1):
        tid = t.get("tab_id")
        title = (t.get("title") or "(Untitled)").strip()
        url = t.get("url") or ""
        g_title = t.get("group_title")
        group_line = f"- **Chrome Tab Group:** {g_title} ({t.get('group_color')})\n" if g_title else ""
        prof_label = t.get("profile_label")
        prof_pid = str(t.get("profile_id") or "")
        if isinstance(prof_label, str) and prof_label.strip():
            short_pid = prof_pid[:8] if prof_pid else "?"
            profile_line = f"- **Chrome Profile:** {prof_label.strip()} (`{short_pid}`)\n"
            heading_profile = f" — `[Profile: {prof_label.strip()}]`"
        else:
            profile_line = ""
            heading_profile = ""

        cache_key = t.get("cache_key")
        if isinstance(cache_key, str) and cache_key:
            short_key = cache_key[len("cache://") :] if cache_key.startswith("cache://") else cache_key
            cache_line = f"- **Cache Key:** `{cache_key}` *(embed verbatim via `{{{{cache:{short_key}}}}}`)*\n"
        else:
            cache_line = ""

        header = (
            f"## {idx}. [tab_id: {tid}] {title}{heading_profile}\n"
            f"- **URL:** {url}\n"
            f"{profile_line}"
            f"{cache_line}"
            f"{group_line}"
        )

        if not t.get("ok"):
            blocks.append(f"{header}- **Status:** ❌ Error — {t.get('error')}\n")
            continue

        # Render compact state-delta, slice-filter, 404, form-fill, viewport position, click, and media lines when present
        meta_lines: List[str] = []
        delta = t.get("cache_delta")
        page_status = t.get("page_status")
        form_stats = t.get("form_stats")
        if delta or page_status or isinstance(form_stats, dict):
            state_parts: List[str] = []
            if delta == "initial":
                state_parts.append("Initial capture")
            elif delta == "unchanged":
                state_parts.append("Unchanged since last read")
            elif delta == "changed":
                state_parts.append("Changed since last read")
            elif delta == "sliced":
                state_parts.append("Sliced view")
            if page_status == "404_or_error":
                state_parts.append("Page: ⚠️ 404/Error")
            elif page_status == "ok":
                state_parts.append("Page: OK")
            if isinstance(form_stats, dict) and (form_stats.get("total", 0) > 0 or form_stats.get("collapsed_disclosures", 0) > 0):
                if form_stats.get("total", 0) > 0:
                    state_parts.append(
                        f"Forms: {form_stats.get('filled', 0)} filled, {form_stats.get('empty_required', 0)} empty required"
                    )
                if form_stats.get("collapsed_disclosures", 0) > 0:
                    state_parts.append(f"Collapsed sections: {form_stats['collapsed_disclosures']}")
            if state_parts:
                meta_lines.append(f"- **State:** {' | '.join(state_parts)}\n")

        slice_filter = t.get("slice_filter")
        if isinstance(slice_filter, dict):
            slice_parts: List[str] = []
            if slice_filter.get("selector"):
                slice_parts.append(f"`selector=\"{slice_filter['selector']}\"`")
            if slice_filter.get("text_filter"):
                slice_parts.append(f"`text_filter=\"{slice_filter['text_filter']}\"`")
            if slice_parts:
                meta_lines.append(f"- **Slice Filter:** {' | '.join(slice_parts)}\n")

        viewport = t.get("viewport")
        if isinstance(viewport, dict):
            pct = viewport.get("scroll_percent", 100)
            at_top = bool(viewport.get("at_top"))
            at_bottom = bool(viewport.get("at_bottom"))
            if at_top and at_bottom:
                pos_label = "full view (fits viewport)"
            elif at_top:
                pos_label = "at top"
            elif at_bottom:
                pos_label = "at bottom — newest"
            else:
                pos_label = "mid-scroll"
            container_name = viewport.get("container") or "document"
            meta_lines.append(f"- **Viewport:** {pct}% ({pos_label}) on `{container_name}`\n")

        hover_out = t.get("hover_outcome")
        if isinstance(hover_out, dict):
            h_status = hover_out.get("status")
            h_ref = hover_out.get("ref", "?")
            h_lbl = hover_out.get("label") or hover_out.get("tag") or ""
            h_lbl_part = f" ({h_lbl})" if h_lbl else ""
            if h_status == "hovered":
                meta_lines.append(f"- **Hover Action:** ✅ Hovered `{h_ref}`{h_lbl_part}\n")
            elif h_status == "blocked":
                meta_lines.append(f"- **Hover Action:** ⛔ BLOCKED `{h_ref}`{h_lbl_part} — {hover_out.get('reason')}\n")
            elif h_status == "stale_ref":
                meta_lines.append(f"- **Hover Action:** 🔄 **STALE REF** `{h_ref}`{h_lbl_part} — {hover_out.get('reason')}\n")
            else:
                meta_lines.append(f"- **Hover Action:** ❌ `{h_ref}` ({h_status}) — {hover_out.get('reason', 'Not found')}\n")

        click_out = t.get("click_outcome")
        if isinstance(click_out, dict):
            c_status = click_out.get("status")
            c_ref = click_out.get("ref", "?")
            c_lbl = click_out.get("label") or click_out.get("tag") or ""
            lbl_part = f" ({c_lbl})" if c_lbl else ""
            if c_status == "clicked":
                extra_bits: List[str] = []
                if click_out.get("opened_tab_id"):
                    o_url = click_out.get("opened_url") or ""
                    o_url_part = f" ({o_url})" if o_url else ""
                    extra_bits.append(f"→ 🆕 Opened tab `[tab_id: {click_out['opened_tab_id']}]`{o_url_part}")
                elif click_out.get("popup_blocked_url"):
                    extra_bits.append(
                        f"— ⚠️ Popup blocked by Chrome; captured target URL: {click_out['popup_blocked_url']}"
                    )
                extra_suffix = f" {' '.join(extra_bits)}" if extra_bits else ""
                meta_lines.append(f"- **Click Action:** ✅ Clicked `{c_ref}`{lbl_part}{extra_suffix}\n")
            elif c_status == "blocked":
                meta_lines.append(f"- **Click Action:** ⛔ BLOCKED `{c_ref}`{lbl_part} — {click_out.get('reason')}\n")
            elif c_status == "stale_ref":
                meta_lines.append(f"- **Click Action:** 🔄 **STALE REF** `{c_ref}`{lbl_part} — {click_out.get('reason')}\n")
            else:
                meta_lines.append(f"- **Click Action:** ❌ `{c_ref}` ({c_status}) — {click_out.get('reason', 'Not found')}\n")

        saved_media = t.get("saved_media")
        if isinstance(saved_media, list) and saved_media:
            meta_lines.append(
                f"- **Saved Media:** {len(saved_media)} attachment(s) staged locally (inspect images/PDFs via `read_file`)\n"
            )

        media_errors = t.get("media_errors")
        if isinstance(media_errors, list) and media_errors:
            err_notes = "; ".join(
                f"`{e.get('media_id', '?')}`: {e.get('reason', 'capture failed')}"
                for e in media_errors[:5]
                if isinstance(e, dict)
            )
            if err_notes:
                meta_lines.append(f"- **Media Capture Notes:** {err_notes}\n")

        embedded_docs = t.get("embedded_documents")
        if isinstance(embedded_docs, list) and embedded_docs:
            meta_lines.append(
                f"- **Embedded Documents:** {len(embedded_docs)} viewer/document URL(s) surfaced\n"
            )

        # Render 2D spatial layout landmark summary, fold ref counts, and Set-of-Mark screenshot path
        layout_info = t.get("layout_info")
        if isinstance(layout_info, dict):
            raw_regions = layout_info.get("regions") if isinstance(layout_info.get("regions"), list) else []
            region_kinds = []
            for reg in raw_regions:
                if isinstance(reg, dict) and reg.get("kind") and reg["kind"] not in region_kinds:
                    region_kinds.append(str(reg["kind"]))
            regions_part = f" | regions: {', '.join(region_kinds)}" if region_kinds else ""
            meta_lines.append(
                f"- **Layout:** {layout_info.get('layout_archetype', 'unknown')} "
                f"({layout_info.get('viewport_width', '?')}×{layout_info.get('viewport_height', '?')}px, "
                f"~{layout_info.get('pages_tall', 1)}× viewport tall{regions_part})\n"
            )
            if layout_info.get("total_refs", 0) > 0:
                meta_lines.append(
                    f"- **Ref Map:** {layout_info.get('annotated_count', 0)} badged in viewport | "
                    f"{layout_info.get('below_fold_refs', 0)} below fold | "
                    f"{layout_info.get('above_fold_refs', 0)} above fold\n"
                )

        shot = t.get("screenshot")
        if isinstance(shot, dict) and shot.get("path"):
            meta_lines.append(
                f"- **Annotated Screenshot:** `{shot.get('path')}` "
                f"({shot.get('width', '?')}×{shot.get('height', '?')}, {shot.get('bytes', 0):,} bytes)\n"
            )
        elif t.get("screenshot_error"):
            meta_lines.append(f"- **Screenshot Note:** ⚠️ {t.get('screenshot_error')}\n")

        char_count = t.get("char_count", 0)
        unfiltered = t.get("unfiltered_char_count")
        filter_note = (
            f" (filtered from {unfiltered:,} chars)"
            if isinstance(unfiltered, int) and unfiltered > 0 and unfiltered != char_count
            else ""
        )
        trunc_note = " (truncated)" if t.get("truncated") else ""
        md_body = (t.get("markdown") or "").strip()
        blocks.append(
            f"{header}{''.join(meta_lines)}- **Extracted Length:** {char_count:,} chars{filter_note}{trunc_note}\n\n"
            f"{md_body}\n"
        )

    return "\n---\n\n".join(blocks)


def format_open_tabs_as_markdown(
    result: Dict[str, Any],
    *,
    expected_version: str,
    conversation_id: Optional[str] = None,
) -> str:
    """Formats the output of `open_tabs()` into a structured Markdown summary with `tab_id` handles."""
    if not result.get("ok"):
        return f"❌ **Nexus Browser Bridge Error:**\n{result.get('error', 'Unknown error')}"

    data = result.get("data") or {}
    tabs: List[Dict[str, Any]] = data.get("tabs") or []
    opened_count = data.get("opened_count", len(tabs))
    group_title = data.get("group_title")
    group_color = data.get("group_color")
    group_id = data.get("group_id")

    lines: List[str] = [f"# Opened Chrome Tabs ({opened_count} tab(s))"]
    drift = version_drift_callout(
        data,
        result,
        expected_version=expected_version,
        conversation_id=conversation_id,
    )
    if drift:
        lines.append(drift)

    prof_label = data.get("profile_label")
    if isinstance(prof_label, str) and prof_label.strip():
        pid = str(data.get("profile_id") or "")
        short_pid = f" (`{pid[:8]}`)" if pid else ""
        default_note = " *(defaulted from multiple profiles — pass `profile=...` to target another)*" if data.get("defaulted_profile") else ""
        lines.append(f"- **Chrome Profile:** {prof_label.strip()}{short_pid}{default_note}")

    if group_title:
        lines.append(
            f"- **Chrome Tab Group:** {group_title} (`color: {group_color or 'blue'}`, `group_id: {group_id}`)"
        )

    for t in tabs:
        tid = t.get("tab_id")
        url = t.get("url") or ""
        prof_badge = _profile_badge(t)
        active_badge = " **[ACTIVE]**" if t.get("active") else ""
        lines.append(f"- **`[tab_id: {tid}]`**{prof_badge}{active_badge} {url}")

    return "\n".join(lines)


# Formats the output of `close_tabs()` into a structured Markdown audit summary with per-tab status badges.
def format_close_tabs_as_markdown(
    result: Dict[str, Any],
    *,
    expected_version: str,
    conversation_id: Optional[str] = None,
) -> str:
    """Formats the output of `close_tabs()` into a structured Markdown report per `tab_id`."""
    if not result.get("ok"):
        return f"❌ **Nexus Browser Bridge Error:**\n{result.get('error', 'Unknown error')}"

    data = result.get("data") or {}
    entries: List[Dict[str, Any]] = data.get("tabs") or []
    req_count = data.get("requested_count", len(entries))
    closed_count = data.get("closed_count", 0)
    skipped_count = data.get("skipped_count", 0)
    not_found_count = data.get("not_found_count", 0)
    error_count = data.get("error_count", 0)

    lines: List[str] = [
        f"# Closed Chrome Tabs ({closed_count}/{req_count} closed)",
        (
            f"- **Summary:** {closed_count} closed | {skipped_count} skipped | "
            f"{not_found_count} not found | {error_count} errors"
        ),
    ]
    prof_label = data.get("profile_label")
    if isinstance(prof_label, str) and prof_label.strip():
        pid = str(data.get("profile_id") or "")
        short_pid = f" (`{pid[:8]}`)" if pid else ""
        lines.append(f"- **Chrome Profile:** {prof_label.strip()}{short_pid}")
    else:
        profiles_line = _format_profile_summary_line(data.get("profiles"))
        if profiles_line:
            lines.append(profiles_line)

    drift = version_drift_callout(
        data,
        result,
        expected_version=expected_version,
        conversation_id=conversation_id,
    )
    if drift:
        lines.append(drift)

    for item in entries:
        tid = item.get("tab_id")
        status = item.get("status", "unknown")
        title = (item.get("title") or "").strip()
        url = item.get("url") or ""
        prof_badge = _profile_badge(item)
        label = f" **{title}**" if title else ""
        url_suffix = f" ({url})" if url else ""
        if status == "closed":
            pinned_badge = " `[PINNED]`" if item.get("pinned") else ""
            lines.append(f"- ✅ **`[tab_id: {tid}]`**{prof_badge}{pinned_badge}{label}{url_suffix}")
        elif status == "skipped":
            reason = item.get("reason") or "Skipped"
            lines.append(f"- ⚠️ **`[tab_id: {tid}]`**{prof_badge} **SKIPPED** — {reason}:{label}{url_suffix}")
        elif status == "not_found":
            err_msg = item.get("error") or "Tab not found or already closed."
            lines.append(f"- ❌ **`[tab_id: {tid}]`**{prof_badge} **NOT FOUND** — {err_msg}")
        else:
            err_msg = item.get("error") or "Failed to close tab."
            lines.append(f"- ❌ **`[tab_id: {tid}]`**{prof_badge} **ERROR** — {err_msg}{label}{url_suffix}")

    return "\n".join(lines)


def format_fill_form_as_markdown(
    result: Dict[str, Any],
    *,
    expected_version: str,
    conversation_id: Optional[str] = None,
) -> str:
    """Formats the output of `fill_form()` into a clear audit report for human review."""
    if not result.get("ok"):
        return f"❌ **Nexus Browser Bridge Error:**\n{result.get('error', 'Unknown error')}"

    data = result.get("data") or {}
    tab_id = data.get("tab_id")
    title = (data.get("title") or "(Untitled)").strip()
    url = data.get("url") or ""
    filled_count = data.get("filled_count", 0)
    blocked_count = data.get("blocked_count", 0)
    stale_count = data.get("stale_count", 0)
    skipped_count = data.get("skipped_count", 0)
    not_found_count = data.get("not_found_count", 0)
    entries: List[Dict[str, Any]] = data.get("results") or []

    prof_label = data.get("profile_label")
    pid = str(data.get("profile_id") or "")
    profile_line = (
        f"- **Chrome Profile:** {prof_label.strip()} (`{pid[:8] if pid else '?'}`)"
        if isinstance(prof_label, str) and prof_label.strip()
        else None
    )

    lines: List[str] = [
        f"# Draft Form Fill Report — `[tab_id: {tab_id}]` {title}",
        f"- **URL:** {url}",
    ]
    if profile_line:
        lines.append(profile_line)
    stale_summary = f" | {stale_count} stale" if stale_count else ""
    lines.append(
        f"- **Summary:** {filled_count} filled | {blocked_count} blocked{stale_summary} | "
        f"{skipped_count} skipped | {not_found_count} not found"
    )
    drift = version_drift_callout(
        data,
        result,
        expected_version=expected_version,
        conversation_id=conversation_id,
    )
    if drift:
        lines.append(drift)

    if entries:
        lines.append("\n## Field Outcomes")
        for item in entries:
            ref = item.get("ref", "?")
            status = item.get("status", "unknown")
            label = item.get("label") or item.get("tag") or ""
            label_part = f" ({label})" if label else ""
            if status == "filled":
                fill_method = item.get("fill_method")
                method_note = f" *(via `{fill_method}`)*" if isinstance(fill_method, str) and fill_method.strip() else ""
                note_part = f" — ⚠️ {item.get('note')}" if item.get("note") else ""
                trigger_note = ""
                if item.get("search_triggered") is True:
                    trigger_note = " — 🔎 **Search Triggered** (`Enter` dispatched)"
                elif item.get("trigger_status") == "blocked":
                    trigger_note = f" — ⛔ **Search Trigger BLOCKED:** {item.get('trigger_reason', 'Unsafe form context')}"
                lines.append(f"- ✅ `{ref}`{label_part}: set to `{item.get('new_value', '')}`{method_note}{note_part}{trigger_note}")
            elif status == "blocked":
                lines.append(f"- ⛔ `{ref}`{label_part}: **BLOCKED** — {item.get('reason', 'Restricted field')}")
            elif status == "stale_ref":
                lines.append(f"- 🔄 `{ref}`{label_part}: **STALE REF** — {item.get('reason', 'Tab changed since ref was stamped')}")
            elif status == "skipped":
                lines.append(f"- ⚠️ `{ref}`{label_part}: **SKIPPED** — {item.get('reason', 'Could not apply value')}")
            else:
                lines.append(f"- ❌ `{ref}`: **NOT FOUND** — {item.get('reason', 'Missing in DOM')}")

    lines.append(
        "\n> **Review Required:** Inspect the blue-outlined draft fields in Chrome and submit manually "
        "(Nexus never auto-submits POST/mutating forms)."
    )
    return "\n".join(lines)
