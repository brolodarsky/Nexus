"""
run_logger.py — SQLite-Backed Run Snapshot Logger & Live Telemetry Subscriber.

Persists complete agent execution telemetry (`runs`, `trace_events`, `run_blob_refs`) into
`logs/chats.db` without writing duplicate loose `.json` files on every turn.
Also provides CLI maintenance commands for reference-counted GC and on-demand JSON snapshot export.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Optional
import uuid

from nexus.core.chats_db import (
    append_trace_event_record,
    finalize_run_record,
    gc_unreferenced_telemetry,
    get_audit_conversation_runs,
    get_latest_run_record,
    get_run_record,
    get_running_run_records,
    get_trace_blobs_batch,
    list_audit_conversations,
    list_run_records,
    log_message,
    should_recover_interrupted_chat_message,
)
from nexus.core.cost import calculate_cache_savings, calculate_token_cost
from nexus.core.trace import trace_bus
from nexus.shared_tools.browser_audit import summarize_browser_events


# ── Live Incremental SQLite Subscriber ───────────────────────────────────────

def _live_trace_subscriber(event: dict[str, Any]) -> None:
    """Persist any emitted trace event carrying `run_id` directly into `trace_events` in real time."""
    run_id = event.get("run_id") if isinstance(event, dict) else None
    if not run_id or not isinstance(run_id, str):
        return
    try:
        append_trace_event_record(run_id, event)
    except Exception:
        # Never allow a telemetry write issue to interrupt live agent execution or SSE streaming
        pass


# Register once at module import so every active run streams steps to SQLite immediately
_live_unsub = trace_bus.subscribe(_live_trace_subscriber)


# ── Subagent Fleet Aggregation Helper ────────────────────────────────────────

def build_subagent_summaries_from_events(
    events_list: list[dict[str, Any]],
    parent_metadata: Optional[dict[str, Any]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aggregate isolated subagent breakdowns and token/cost totals from an ordered `trace_events` list."""
    subagents_map: dict[str, dict[str, Any]] = {}
    meta = dict(parent_metadata or {})
    total_in_tokens = 0
    total_out_tokens = 0
    total_cached_tokens = 0
    total_reasoning_tokens = 0
    # Accumulate costs and cache savings per LLM API call rather than summing multi-turn tokens first.
    # Summing tokens across turns before pricing falsely trips per-call context-window step-ups
    # (e.g., Claude Haiku 5.5's >100k 5x step-up) and misprices mid-run fallback models.
    root_cost = 0.0
    root_cache_savings = 0.0
    sub_cache_savings = 0.0

    for evt in events_list:
        evt_type = evt.get("type")
        evt_agent_id = evt.get("agent_id") or evt.get("agent", "")
        evt_data = evt.get("data") or {}

        in_tok = 0
        out_tok = 0
        cached_tok = 0
        reasoning_tok = 0
        has_tokens = False
        if evt_type == "info" and isinstance(evt_data, dict) and ("input_tokens" in evt_data or "output_tokens" in evt_data):
            in_tok = int(evt_data.get("input_tokens", 0) or 0)
            out_tok = int(evt_data.get("output_tokens", 0) or 0)
            cached_tok = int(evt_data.get("cached_tokens", 0) or 0)
            reasoning_tok = int(evt_data.get("reasoning_tokens", 0) or 0)
            total_in_tokens += in_tok
            total_out_tokens += out_tok
            total_cached_tokens += cached_tok
            total_reasoning_tokens += reasoning_tok
            has_tokens = bool(in_tok or out_tok)

        is_sub = str(evt_agent_id).startswith("subagent") or str(evt.get("agent", "")).lower().startswith("subagent")
        if is_sub:
            sub_key = str(evt_agent_id) if str(evt_agent_id).startswith("subagent-") else str(evt.get("agent", "subagent"))
            if sub_key not in subagents_map:
                subagents_map[sub_key] = {
                    "agent_id": sub_key,
                    "agent_name": evt.get("agent", sub_key),
                    "parent_id": evt.get("parent_id", "nexus"),
                    "color": evt.get("color", "magenta"),
                    "model_tier": evt_data.get("model_tier", "low") if isinstance(evt_data, dict) else "low",
                    "model_name": evt_data.get("model_name") if isinstance(evt_data, dict) else None,
                    "task_prompt": evt_data.get("task_prompt") or evt_data.get("context") or evt.get("message", ""),
                    "started_at": evt.get("timestamp"),
                    "ended_at": None,
                    "final_response": None,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cached_tokens": 0,
                    "cost_usd": 0.0,
                    "tool_calls": [],
                    "steps": [],
                }
            sub_entry = subagents_map[sub_key]
            sub_entry["steps"].append(evt)
            if evt_type == "agent_start" and isinstance(evt_data, dict):
                if evt_data.get("task_prompt"):
                    sub_entry["task_prompt"] = evt_data["task_prompt"]
                if evt_data.get("model_tier"):
                    sub_entry["model_tier"] = evt_data["model_tier"]
                if evt_data.get("model_name"):
                    sub_entry["model_name"] = evt_data["model_name"]
            elif evt_type == "tool_call" and isinstance(evt_data, dict):
                sub_entry["tool_calls"].append({
                    "call_id": evt_data.get("call_id"),
                    "tool": evt_data.get("tool"),
                    "args": evt_data.get("args", {}),
                    "timestamp": evt.get("timestamp"),
                })
            elif evt_type == "tool_result" and isinstance(evt_data, dict):
                c_id = evt_data.get("call_id")
                t_name = evt_data.get("tool")
                matched = False
                for tc_item in reversed(sub_entry["tool_calls"]):
                    if (c_id and tc_item.get("call_id") == c_id) or (not c_id and tc_item.get("tool") == t_name and "result" not in tc_item):
                        tc_item["result"] = evt_data.get("result")
                        matched = True
                        break
                if not matched:
                    sub_entry["tool_calls"].append({
                        "call_id": c_id,
                        "tool": t_name,
                        "result": evt_data.get("result"),
                        "timestamp": evt.get("timestamp"),
                    })
            elif evt_type == "llm_response":
                resp_str = evt_data.get("response") if isinstance(evt_data, dict) else None
                sub_entry["final_response"] = resp_str or evt.get("message")
            elif evt_type == "agent_end":
                sub_entry["ended_at"] = evt.get("timestamp")

            if has_tokens:
                sub_entry["input_tokens"] += in_tok
                sub_entry["output_tokens"] += out_tok
                sub_entry["cached_tokens"] += cached_tok
                if not sub_entry.get("model_name") and evt_data.get("model_name"):
                    sub_entry["model_name"] = evt_data.get("model_name")
                if evt_data.get("model_tier"):
                    sub_entry["model_tier"] = evt_data.get("model_tier")

                call_model_name = evt_data.get("model_name") or sub_entry.get("model_name")
                call_model_tier = evt_data.get("model_tier") or sub_entry.get("model_tier", "low")
                raw_cost = evt_data.get("cost_usd")
                if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
                    call_cost = float(raw_cost)
                else:
                    call_cost = calculate_token_cost(
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        cached_tokens=cached_tok,
                        model_name=call_model_name,
                        tier=call_model_tier,
                    )
                sub_entry["cost_usd"] += call_cost
                sub_cache_savings += calculate_cache_savings(
                    input_tokens=in_tok,
                    cached_tokens=cached_tok,
                    model_name=call_model_name,
                    tier=call_model_tier,
                )
        elif has_tokens:
            call_model_name = evt_data.get("model_name") or meta.get("model_name")
            call_model_tier = evt_data.get("model_tier") or meta.get("model_tier")
            raw_cost = evt_data.get("cost_usd")
            if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
                call_cost = float(raw_cost)
            else:
                call_cost = calculate_token_cost(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cached_tokens=cached_tok,
                    model_name=call_model_name,
                    tier=call_model_tier,
                )
            root_cost += call_cost
            root_cache_savings += calculate_cache_savings(
                input_tokens=in_tok,
                cached_tokens=cached_tok,
                model_name=call_model_name,
                tier=call_model_tier,
            )

    for sub in subagents_map.values():
        sub["cost_usd"] = round(float(sub.get("cost_usd", 0.0)), 6)

    total_run_cost = round(root_cost + sum(s.get("cost_usd", 0.0) for s in subagents_map.values()), 6)
    total_cache_savings = round(root_cache_savings + sub_cache_savings, 6)

    stats = {
        "input_tokens": total_in_tokens,
        "output_tokens": total_out_tokens,
        "cached_tokens": total_cached_tokens,
        "reasoning_tokens": total_reasoning_tokens,
        "cost_usd": total_run_cost,
        "cache_savings_usd": total_cache_savings,
    }
    return list(subagents_map.values()), stats


# ── Public Run Logger API (SQLite-Backed) ────────────────────────────────────

def log_run(
    agent_name: str,
    query: str,
    response: str,
    thread_id: Optional[str] = None,
    domain: Optional[str] = None,
    confidence: Optional[float] = None,
    reasoning: Optional[str] = None,
    tool_calls: Optional[list[dict[str, Any]]] = None,
    trace_events: Optional[list[dict[str, Any]]] = None,
    latency_seconds: Optional[float] = None,
    metadata: Optional[dict[str, Any]] = None,
    run_id: Optional[str] = None,
    source: Optional[str] = None,
) -> str:
    """
    Finalize and persist an agent execution run snapshot directly into SQLite `chats.db` (`runs` + `trace_events`).

    Returns:
      The unique `run_id` string stored in `runs`.
    """
    effective_run_id = run_id or str(uuid.uuid4())[:8]
    now_iso = datetime.now(timezone.utc).isoformat()
    events_list = trace_events or []
    merged_metadata = dict(metadata or {})

    subagents_list, stats = build_subagent_summaries_from_events(events_list, merged_metadata)
    total_in_tokens = stats["input_tokens"]
    total_out_tokens = stats["output_tokens"]
    total_cached_tokens = stats["cached_tokens"]
    total_reasoning_tokens = stats["reasoning_tokens"]
    total_run_cost = stats["cost_usd"]
    total_cache_savings = stats["cache_savings_usd"]

    if total_in_tokens or total_out_tokens:
        token_usage_summary: dict[str, Any] = {
            "input_tokens": total_in_tokens,
            "output_tokens": total_out_tokens,
            "cached_tokens": total_cached_tokens,
            "total_tokens": total_in_tokens + total_out_tokens,
            "cost_usd": total_run_cost,
            "cache_savings_usd": total_cache_savings,
        }
        if total_reasoning_tokens > 0:
            token_usage_summary["reasoning_tokens"] = total_reasoning_tokens
        merged_metadata["token_usage"] = token_usage_summary

    browser_summary = summarize_browser_events(events_list)
    if browser_summary is not None:
        merged_metadata["browser_summary"] = browser_summary

    effective_source = source or str(
        merged_metadata.get("source")
        or ("telegram" if str(agent_name).lower() == "telegram" else "chat")
    )
    status = "error" if merged_metadata.get("error") else "done"

    finalize_run_record(
        run_id=effective_run_id,
        timestamp=now_iso,
        ended_at=now_iso,
        status=status,
        source=effective_source,
        thread_id=thread_id or "unspecified",
        agent_name=agent_name,
        domain=domain,
        confidence=confidence,
        reasoning=reasoning,
        input_query=query,
        output_response=response,
        model_tier=merged_metadata.get("model_tier"),
        model_name=merged_metadata.get("model_name"),
        input_tokens=total_in_tokens,
        output_tokens=total_out_tokens,
        cached_tokens=total_cached_tokens,
        reasoning_tokens=total_reasoning_tokens,
        cost_usd=total_run_cost,
        cache_savings_usd=total_cache_savings,
        latency_seconds=latency_seconds,
        tool_calls=tool_calls or [],
        subagents_count=len(subagents_list),
        trace_events=events_list,
        metadata=merged_metadata,
    )
    return effective_run_id


# `_parse_iso_utc(raw)`: parses ISO-8601 strings (including trailing `Z`) to aware UTC `datetime` or `None`.
def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string into a timezone-aware `datetime`, returning None if invalid."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        normalized = raw.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.fromisoformat(normalized)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# `exclude_run_ids: set[str] | None`: optional run IDs to leave untouched (e.g., genuinely in-flight runs).
def reconcile_interrupted_runs(exclude_run_ids: Optional[set[str]] = None) -> list[dict[str, Any]]:
    """
    Finalize orphaned `status='running'` runs (e.g., killed mid-turn by a server reload) as `'interrupted'`,
    backfill their token/cost/latency metrics, and recover an `assistant` message for stranded chat turns.
    """
    skip_ids = exclude_run_ids or set()
    orphaned_runs = get_running_run_records()
    reconciled: list[dict[str, Any]] = []

    for rec in orphaned_runs:
        run_id = rec["run_id"]
        if run_id in skip_ids:
            continue

        events_list: list[dict[str, Any]] = rec.get("trace_events") or []
        merged_metadata: dict[str, Any] = dict(rec.get("metadata") or {})

        # Resolve model metadata from the `runs` row first, falling back to root trace events if missing
        model_tier = rec.get("model_tier") or merged_metadata.get("model_tier")
        model_name = rec.get("model_name") or merged_metadata.get("model_name")
        for evt in events_list:
            if model_tier and model_name:
                break
            is_root = not evt.get("parent_id") and evt.get("agent_id") in (None, "nexus")
            if is_root and evt.get("type") in ("agent_start", "llm_call") and isinstance(evt.get("data"), dict):
                model_tier = model_tier or evt["data"].get("model_tier")
                model_name = model_name or evt["data"].get("model_name")

        if model_tier and "model_tier" not in merged_metadata:
            merged_metadata["model_tier"] = model_tier
        if model_name and "model_name" not in merged_metadata:
            merged_metadata["model_name"] = model_name

        # Aggregate subagent breakdowns, token totals, and per-call USD costs from saved `trace_events`
        subagents_list, stats = build_subagent_summaries_from_events(events_list, merged_metadata)
        total_in = stats["input_tokens"]
        total_out = stats["output_tokens"]
        total_cached = stats["cached_tokens"]
        total_reasoning = stats["reasoning_tokens"]
        total_cost = stats["cost_usd"]
        total_savings = stats["cache_savings_usd"]

        if total_in or total_out:
            tok_summary: dict[str, Any] = {
                "input_tokens": total_in,
                "output_tokens": total_out,
                "cached_tokens": total_cached,
                "total_tokens": total_in + total_out,
                "cost_usd": total_cost,
                "cache_savings_usd": total_savings,
            }
            if total_reasoning > 0:
                tok_summary["reasoning_tokens"] = total_reasoning
            merged_metadata["token_usage"] = tok_summary

        # Determine end timestamp from the final captured trace event (or UTC now if no events were recorded)
        last_evt_ts: Optional[str] = None
        for evt in reversed(events_list):
            ts_val = evt.get("timestamp")
            if isinstance(ts_val, str) and ts_val.strip():
                last_evt_ts = ts_val.strip()
                break
        ended_at = last_evt_ts or datetime.now(timezone.utc).isoformat()

        start_dt = _parse_iso_utc(rec.get("timestamp"))
        end_dt = _parse_iso_utc(ended_at)
        latency_seconds = rec.get("latency_seconds")
        if start_dt and end_dt:
            delta = (end_dt - start_dt).total_seconds()
            if delta >= 0:
                latency_seconds = round(delta, 3)

        # Extract any completed subagent outputs or root Head Agent partial LLM responses from trace_events
        completed_subagents: list[tuple[str, str]] = []
        for sub in subagents_list:
            resp = sub.get("final_response")
            if isinstance(resp, str) and resp.strip():
                label = str(sub.get("agent_name") or sub.get("agent_id") or "Subagent")
                completed_subagents.append((label, resp.strip()))

        root_partial_response: Optional[str] = None
        for evt in reversed(events_list):
            if evt.get("type") == "llm_response" and not evt.get("parent_id"):
                agent_id = evt.get("agent_id")
                agent_label = evt.get("agent")
                if agent_id in (None, "nexus") or agent_label in ("Head Agent", "NexusAgent", "nexus"):
                    evt_data = evt.get("data") if isinstance(evt.get("data"), dict) else {}
                    candidate = evt_data.get("response") or evt.get("message")
                    if isinstance(candidate, str) and candidate.strip():
                        root_partial_response = candidate.strip()
                        break

        raw_thread_id = rec.get("thread_id")
        conv_id = rec.get("conversation_id") or (
            raw_thread_id if raw_thread_id and raw_thread_id != "unspecified" else None
        )
        should_recover_msg = should_recover_interrupted_chat_message(conv_id, run_id)

        # Format a clear callout + any completed subagent/root partial work so the user can inspect or continue
        cost_part = ""
        if total_cost and total_cost > 0:
            cost_part = f" · ~${total_cost:.4f}" if total_cost < 0.01 else f" · ~${total_cost:.3f}"

        if completed_subagents:
            recovered_scope = "execution trace and completed subagent work were"
        elif root_partial_response:
            recovered_scope = "execution trace and partial output were"
        else:
            recovered_scope = "execution trace was"

        recovered_sections: list[str] = [
            (
                f"> ⚠️ **Run interrupted by server restart** (`#{run_id}` · {len(events_list)} trace steps{cost_part}). "
                f"The agent did not finish its final response, but the {recovered_scope} recovered below. "
                "You can reply to continue from here or click **Revert turn** to retry cleanly."
            )
        ]
        if root_partial_response:
            recovered_sections.append(f"### Recovered Partial Output (Head Agent)\n\n{root_partial_response}")
        for sub_label, sub_text in completed_subagents:
            recovered_sections.append(f"### Recovered Output ({sub_label})\n\n{sub_text}")
        recovered_md = "\n\n---\n\n".join(recovered_sections)

        recovered_msg_id: Optional[int] = None
        merged_metadata["interrupted"] = True
        merged_metadata["interrupted_reason"] = "server_restart"
        merged_metadata["recovered_message"] = bool(should_recover_msg)

        existing_output = (rec.get("output_response") or "").strip()
        final_output_response = recovered_md if (should_recover_msg or not existing_output) else existing_output

        finalize_run_record(
            run_id=run_id,
            # Preserve the original turn start timestamp so Audit ledger chronological sorting stays accurate
            timestamp=rec["timestamp"],
            ended_at=ended_at,
            status="interrupted",
            source=rec.get("source") or "chat",
            thread_id=raw_thread_id or "unspecified",
            agent_name=rec.get("agent_name") or "nexus",
            domain=rec.get("domain"),
            confidence=rec.get("confidence"),
            reasoning=rec.get("reasoning"),
            input_query=rec.get("input_query") or "",
            output_response=final_output_response,
            model_tier=model_tier,
            model_name=model_name,
            input_tokens=total_in,
            output_tokens=total_out,
            cached_tokens=total_cached,
            reasoning_tokens=total_reasoning,
            cost_usd=total_cost,
            cache_savings_usd=total_savings,
            latency_seconds=latency_seconds,
            tool_calls=rec.get("tool_calls") or [],
            subagents_count=len(subagents_list),
            trace_events=events_list,
            metadata=merged_metadata,
        )

        if should_recover_msg and conv_id:
            recovered_msg_id = log_message(
                role="assistant",
                content=recovered_md,
                agent=rec.get("agent_name") or "nexus",
                domain=rec.get("domain"),
                confidence=rec.get("confidence"),
                conversation_id=conv_id,
                model_tier=model_tier,
                model_name=model_name,
                cost_usd=round(total_cost, 4) if total_cost else None,
                run_id=run_id,
                persist_conversation_model=False,
            )

        reconciled.append({
            "run_id": run_id,
            "conversation_id": conv_id,
            "recovered_message_id": recovered_msg_id,
            "trace_events_count": len(events_list),
            "subagents_count": len(subagents_list),
            "cost_usd": total_cost,
        })

    return reconciled


def list_runs(
    limit: int = 50,
    agent: Optional[str] = None,
    conversation_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Lists recent run summaries ordered from newest to oldest from SQLite `runs`."""
    return list_run_records(limit=limit, agent=agent, conversation_id=conversation_id)


def list_audit_threads(
    limit: int = 40,
    offset: int = 0,
    query: Optional[str] = None,
    hide_empty: bool = True,
) -> dict[str, Any]:
    """Return a paginated slice of conversation/thread summaries for `/audit` lazy loading."""
    return list_audit_conversations(limit=limit, offset=offset, query=query, hide_empty=hide_empty)


def get_audit_thread_runs(thread_key: str) -> list[dict[str, Any]]:
    """Return all chronological runs for `thread_key`, enriched with reconstructed `subagents` and cost fallbacks."""
    raw_runs = get_audit_conversation_runs(thread_key)
    return [_enrich_snapshot_with_subagents(snap) for snap in raw_runs]


def _enrich_snapshot_with_subagents(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Attach dynamically reconstructed `subagents` list and ensure `cost_usd` is populated."""
    events = snapshot.get("trace_events") or []
    meta = snapshot.get("metadata") or {}
    subagents_list, stats = build_subagent_summaries_from_events(events, meta)
    snapshot["subagents"] = subagents_list
    snapshot["subagents_count"] = len(subagents_list)
    if snapshot.get("cost_usd") is None:
        tok = meta.get("token_usage") or {}
        if tok.get("cost_usd") is not None:
            snapshot["cost_usd"] = tok.get("cost_usd")
        elif stats["input_tokens"] or stats["output_tokens"]:
            snapshot["cost_usd"] = stats["cost_usd"]
    return snapshot


def get_run(run_id: str) -> Optional[dict[str, Any]]:
    """
    Retrieves full run snapshot dictionary from SQLite `runs` + `trace_events` by `run_id`.

    Raises:
      ValueError: If `run_id` contains path separators ('/' or '\\') or '..'
    """
    if not run_id or not isinstance(run_id, str):
        return None
    if "/" in run_id or "\\" in run_id or ".." in run_id:
        raise ValueError(f"Invalid run_id '{run_id}': cannot contain path separators or '..'")

    rec = get_run_record(run_id)
    if rec is None:
        return None
    return _enrich_snapshot_with_subagents(rec)


def get_latest_run() -> Optional[dict[str, Any]]:
    """Retrieves the most recent run snapshot from SQLite `runs`."""
    rec = get_latest_run_record()
    if rec is None:
        return None
    return _enrich_snapshot_with_subagents(rec)


def export_run_snapshot(run_id: str, hydrate_blobs: bool = False) -> Optional[dict[str, Any]]:
    """Export a run snapshot dict, optionally hydrating referenced SHA-256 `trace_blobs` inline."""
    snap = get_run(run_id)
    if snap is None:
        return None
    if not hydrate_blobs:
        return snap

    hashes: list[str] = []
    for evt in snap.get("trace_events") or []:
        data = evt.get("data") if isinstance(evt.get("data"), dict) else {}
        manifest = data.get("context_manifest")
        if isinstance(manifest, list):
            for item in manifest:
                if isinstance(item, dict) and isinstance(item.get("hash"), str):
                    hashes.append(item["hash"])

    if hashes:
        blobs = get_trace_blobs_batch(hashes)
        for evt in snap.get("trace_events") or []:
            data = evt.get("data") if isinstance(evt.get("data"), dict) else {}
            manifest = data.get("context_manifest")
            if isinstance(manifest, list):
                for item in manifest:
                    if isinstance(item, dict) and isinstance(item.get("hash"), str):
                        blob = blobs.get(item["hash"])
                        if blob is not None:
                            item["content"] = blob["content"]
    return snap


# ── Maintenance CLI ──────────────────────────────────────────────────────────

def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Nexus unified SQLite run logger & telemetry maintenance CLI.")
    parser.add_argument("--gc", action="store_true", help="Sweep unreferenced trace_blobs and orphaned upload files.")
    parser.add_argument("--dry-run", action="store_true", help="Preview GC counts without deleting.")
    parser.add_argument("--export", type=str, default=None, help="Export a run_id to JSON.")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Output file path for --export (defaults to stdout).")
    parser.add_argument("--hydrate-blobs", action="store_true", help="Inline trace_blobs content when exporting a run.")
    args = parser.parse_args()

    if args.gc:
        res = gc_unreferenced_telemetry(dry_run=args.dry_run)
        print(json.dumps({"gc": res, "dry_run": args.dry_run}, indent=2))

    if args.export:
        snap = export_run_snapshot(args.export, hydrate_blobs=args.hydrate_blobs)
        if snap is None:
            print(f"❌ Run '{args.export}' not found.", file=sys.stderr)
            sys.exit(1)
        rendered = json.dumps(snap, indent=2, ensure_ascii=False)
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
            print(f"✅ Exported run '{args.export}' to {args.output}")
        else:
            print(rendered)


if __name__ == "__main__":
    main()
