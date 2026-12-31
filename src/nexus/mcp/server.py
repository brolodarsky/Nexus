"""
server.py — Unified FastMCP Server for the Nexus Agentic Engine.

Exposes the exact same canonical tool registry (`nexus.agent.graph.TOOLS`) used in-process
by `NexusAgent`, eliminating the split between internal bound tools and standalone CLI scripts.
All tool invocations redirect stray `stdout` output to `stderr` and configure Loguru to log
exclusively to `stderr` when running over `stdio`, keeping MCP JSON-RPC frames clean.
"""
import argparse
import contextlib
import functools
import hashlib
import inspect
import json
import os
import re
import sys
import time
import uuid
from typing import Any, Callable, Optional, Sequence

# Disable interactive OAuth popup flows inside headless MCP tool execution
os.environ.setdefault("NEXUS_NONINTERACTIVE_AUTH", "1")
# When invoked directly (`python -m nexus.mcp.server`), protect stdio before importing Nexus modules
if __name__ == "__main__":
    os.environ.setdefault("NEXUS_STDIO_MCP", "1")

from langchain_core.tools import BaseTool
from mcp.server.fastmcp import FastMCP

import nexus.core.hitl_queue as hitl_queue_mod
from nexus.adapters.bridge import (
    EXTERNAL_AGENT_ROLE,
    claim_external_mcp_session,
)
from nexus.agent.graph import TOOLS
from nexus.core.cache_gc import run_maintenance_gc
from nexus.core.chats_db import start_run_record
from nexus.core.config import EngineSettings
from nexus.core.constants import resolve_model_config
from nexus.core.conversation_cache import get_active_conversation_id, put_capture
from nexus.core.engine_constitution import inject_root_instructions
from nexus.core.frontend_diagnostics import collect_frontend_diagnostics_markdown
from nexus.core.hitl_queue import (
    get_hitl_execution_context,
    reset_hitl_execution_context,
    set_hitl_execution_context,
)
from nexus.core.logger import setup_logger
# Importing `run_logger` activates its live `trace_bus` SQLite subscriber for MCP-initiated runs
import nexus.core.run_logger as _run_logger_mod  # noqa: F401
from nexus.core.run_logger import log_run
from nexus.core.trace import (
    AgentTracer,
    bind_thread_run_id,
    get_trace_run_id,
    reset_trace_run_id,
    reset_trace_thread_id,
    set_trace_run_id,
    set_trace_thread_id,
    trace_bus,
    unbind_thread_run_id,
)
from nexus.shared_tools.browser_audit import pop_browser_audit_for_output

# Tools whose standalone MCP invocations persist a `source="mcp"` run snapshot to `chats.db`
# so Visual Browser Replay and subagent executions appear inside `/audit`.
_AUDITED_MCP_TOOLS = frozenset(
    {
        "run_browser_task",
        "spawn_subagent",
        "read_browser_tabs",
        "fill_browser_form",
        "open_browser_tabs",
        "close_browser_tabs",
    }
)


def _execute_audited_mcp_tool(
    tool_name: str,
    raw_fn: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Any:
    """Execute a high-signal MCP tool while persisting its full `trace_events` and `browser_audit` run to `/audit`."""
    try:
        bound = inspect.signature(raw_fn).bind_partial(*args, **kwargs)
        bound.apply_defaults()
        call_args = dict(bound.arguments)
    except Exception:
        call_args = dict(kwargs)

    ctx = get_hitl_execution_context()
    session_id = str(ctx.get("conversation_id") or "mcp_session").strip() or "mcp_session"
    agent_id = str(ctx.get("agent_id") or "external:mcp").strip() or "external:mcp"
    agent_role = str(ctx.get("agent_role") or EXTERNAL_AGENT_ROLE).strip() or EXTERNAL_AGENT_ROLE

    preview = str(
        call_args.get("goal")
        or call_args.get("task_prompt")
        or call_args.get("urls")
        or call_args.get("tab_ids")
        or call_args.get("tab_id")
        or ""
    ).strip()
    if len(preview) > 180:
        preview = preview[:179].rstrip() + "…"
    query_summary = f"[MCP {tool_name}] {preview}" if preview else f"[MCP {tool_name}]"

    model_tier: Optional[str] = None
    model_name: Optional[str] = None
    if tool_name in ("run_browser_task", "spawn_subagent"):
        raw_tier = str(call_args.get("model_tier") or "low").strip()
        try:
            resolved = resolve_model_config(raw_tier)
            model_tier = resolved.get("tier")
            model_name = resolved.get("model_name")
        except Exception:
            model_tier = raw_tier

    mcp_run_id = uuid.uuid4().hex[:8]
    call_id = f"mcp_{uuid.uuid4().hex[:8]}"
    t0 = time.time()
    captured_events: list[dict[str, Any]] = []

    run_ctx_token = set_hitl_execution_context(
        conversation_id=session_id,
        thread_id=session_id,
        agent_id=agent_id,
        agent_role=agent_role,
        run_id=mcp_run_id,
    )
    trace_token = set_trace_thread_id(session_id)
    run_token = set_trace_run_id(mcp_run_id)
    bind_thread_run_id(session_id, mcp_run_id)
    unsub = trace_bus.subscribe(lambda evt: captured_events.append(evt), thread_id=session_id)

    mcp_tracer = AgentTracer(
        agent_role,
        color="cyan",
        agent_id="nexus",
        thread_id=session_id,
        quiet=True,
    )

    res_text = ""
    err_str = ""
    had_error = False
    try:
        start_run_record(
            run_id=mcp_run_id,
            thread_id=session_id,
            agent_name=agent_role,
            query=query_summary,
            source="mcp",
            model_tier=model_tier,
            model_name=model_name,
        )
        mcp_tracer.agent_start(query_summary, metadata={"source": "mcp", "tool": tool_name})
        mcp_tracer.tool_call(tool_name, call_args, call_id=call_id)
        result = raw_fn(*args, **kwargs)
        res_text = str(result if result is not None else "")
        b_audit = pop_browser_audit_for_output(tool_name, res_text)
        mcp_tracer.tool_result(
            tool_name,
            res_text,
            call_id=call_id,
            metadata={"browser_audit": b_audit} if b_audit else None,
        )
        mcp_tracer.agent_end(f"Completed {tool_name}")
        return result
    except Exception as exc:
        had_error = True
        err_str = f"{type(exc).__name__}: {exc}"
        mcp_tracer.tool_error(tool_name, err_str, call_id=call_id)
        mcp_tracer.agent_end(f"Failed {tool_name}: {err_str}")
        raise
    finally:
        unsub()
        try:
            meta: dict[str, Any] = {"source": "mcp", "tool": tool_name, "external_agent_id": agent_id}
            if model_tier:
                meta["model_tier"] = model_tier
            if model_name:
                meta["model_name"] = model_name
            if had_error:
                meta["error"] = err_str
            log_run(
                agent_name=agent_role,
                query=query_summary,
                response=err_str if had_error else res_text,
                thread_id=session_id,
                tool_calls=[
                    {
                        "id": call_id,
                        "name": tool_name,
                        "args": call_args,
                        "result": err_str if had_error else res_text,
                    }
                ],
                trace_events=captured_events,
                latency_seconds=round(time.time() - t0, 2),
                metadata=meta,
                run_id=mcp_run_id,
                source="mcp",
            )
        except Exception:
            pass
        unbind_thread_run_id(session_id)
        reset_trace_run_id(run_token)
        reset_trace_thread_id(trace_token)
        reset_hitl_execution_context(run_ctx_token)

# Create the unified FastMCP server instance exposing all Nexus capabilities
mcp = FastMCP(
    "nexus",
    instructions=(
        "Unified Nexus Agentic Engine MCP server (Obsidian Vault search/HITL, Gmail, Google Calendar, Google Contacts, "
        "Chrome Browser Bridge, Tavily web search, cache:// captures, <20 MB OBS/video audio extraction, YouTube/media transcription, and portfolio tools). "
        "IDE agents with native filesystem tools should use native tools for Engine code and local Vault reads "
        "(backed by the External Agent Adapter hook for HITL overlays and instruction sync), and route Vault writes "
        "(`modify_file`, `create_file`, `move_file`, `delete_file`, `archive_vault_asset`) through this server so changes stage into the "
        "Nexus HITL GUI for review. Read `nexus://diagnostics/frontend` to inspect live Next.js 16 Redbox/console and FastAPI backend errors."
    ),
)


# Regex patterns used by `_cap_mcp_inline_output` to surface omitted tail `cache://` handles,
# Markdown headings, and 1-indexed continuation line numbers on oversized MCP returns.
_MCP_CACHE_KEY_RE = re.compile(r"cache://[A-Za-z0-9_./-]+")
_MCP_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_MCP_NUMBERED_LINE_RE = re.compile(r"^(\d+):")


# Signature breakdown:
# - text: Raw UTF-8 string to trim without splitting a multibyte UTF-8 sequence.
# - max_bytes: Hard UTF-8 byte ceiling for the returned slice.
# - Returns str: Prefix of `text` whose UTF-8 encoding is `<= max_bytes`.
def _slice_utf8_bytes(text: str, max_bytes: int) -> str:
    """Slice `text` strictly at or below `max_bytes` UTF-8 bytes without breaking multibyte codepoints."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    cut = max_bytes
    # UTF-8 continuation bytes carry high bits `10xxxxxx` (`0x80..0xBF`); walk back to the start of the codepoint.
    while cut > 0 and (encoded[cut] & 0xC0) == 0x80:
        cut -= 1
    return encoded[:cut].decode("utf-8", errors="ignore")


# Signature breakdown:
# - tool_name: Canonical MCP tool name (e.g. `"fetch_emails"`, `"read_browser_tabs"`, `"read_file"`).
# - result: Raw return value produced by the tool wrapper (non-strings pass through untouched).
# - max_bytes: Optional explicit UTF-8 byte ceiling override; defaults to env `NEXUS_MCP_MAX_INLINE_BYTES`
#   or `EngineSettings().nexus_mcp_max_inline_bytes` (`9,500 B`). `<= 0` disables capping.
# - Returns Any: Original value if within budget, or a bounded inline preview + omitted tail landmarks + overflow `cache://mcp/...`.
def _cap_mcp_inline_output(
    tool_name: str,
    result: Any,
    max_bytes: Optional[int] = None,
) -> Any:
    """Keep MCP return payloads under the 10 KiB IDE offload cliff while preserving tail landmarks & overflow recovery."""
    if not isinstance(result, str):
        return result

    if max_bytes is None:
        env_raw = os.environ.get("NEXUS_MCP_MAX_INLINE_BYTES")
        if env_raw is not None and env_raw.strip() != "":
            try:
                eff_max = int(env_raw.strip())
            except ValueError:
                eff_max = int(EngineSettings().nexus_mcp_max_inline_bytes)
        else:
            eff_max = int(EngineSettings().nexus_mcp_max_inline_bytes)
    else:
        eff_max = int(max_bytes)

    if eff_max <= 0:
        return result

    raw_utf8 = result.encode("utf-8")
    total_raw_bytes = len(raw_utf8)
    if total_raw_bytes <= eff_max:
        return result

    # Pretty-format compact 1–2 line JSON payloads (e.g. `fetch_emails`) so `read_file(..., start_line=..., end_line=...)`
    # slices cleanly by line instead of returning one unreadable 40 KB line.
    working_text = result
    stripped_head = result.lstrip()
    if stripped_head.startswith(("[", "{")) and len(result.splitlines()) <= 2:
        try:
            parsed_json = json.loads(result)
            working_text = json.dumps(parsed_json, indent=2, ensure_ascii=False)
        except Exception:
            working_text = result

    lines = working_text.splitlines()
    total_lines = len(lines)

    # Persist uncached overflow under `cache://mcp/<tool>-<hash8>` (skip `read_file` to avoid caching cache slices).
    overflow_key: Optional[str] = None
    if tool_name != "read_file":
        try:
            digest8 = hashlib.sha256(raw_utf8).hexdigest()[:8]
            candidate_key = f"cache://mcp/{tool_name}-{digest8}"
            overflow_key = put_capture(
                conversation_id=get_active_conversation_id(),
                source_type="mcp",
                title=f"MCP {tool_name} full output",
                content=working_text,
                cache_key=candidate_key,
            )
        except Exception:
            overflow_key = None

    # Gather `cache://` handles and Markdown headings (`#`–`###`) once so omitted tail items can be surfaced inline.
    landmarks: list[tuple[int, str]] = []
    seen_cache_keys: set[str] = set()
    for line_no, raw_line in enumerate(lines, start=1):
        for match in _MCP_CACHE_KEY_RE.finditer(raw_line):
            ck = match.group(0).rstrip("`.,;:)'>\"")
            if ck and ck != overflow_key and ck not in seen_cache_keys:
                seen_cache_keys.add(ck)
                landmarks.append((line_no, f"`{ck}`"))
        h_match = _MCP_HEADING_RE.match(raw_line)
        if h_match:
            title_txt = h_match.group(2).strip()
            if len(title_txt) > 72:
                title_txt = title_txt[:71].rstrip() + "…"
            landmarks.append((line_no, f"`{h_match.group(1)} {title_txt}`"))

    # Helper constructs footer + tail landmark list for a chosen `shown_lines` count and continuation line.
    def _build_footer(shown_lines: int, next_line: int, include_landmarks: bool = True) -> str:
        if overflow_key:
            hint = (
                f'Use `read_file("{overflow_key}", start_line={next_line}, end_line=...)` to read more '
                f"from the full {total_lines:,}-line cached output."
            )
        elif tool_name == "read_file":
            hint = f"Re-call `read_file` with `start_line={next_line}` and a narrower `end_line` slice."
        else:
            hint = "Re-run with tighter filters/limits (`selector`, `text_filter`, `max_chars`, or `include_body=False`)."
        base = (
            f"\n\n[MCP Inline Cap: showing lines 1–{shown_lines} of {total_lines:,} "
            f"(originally {total_raw_bytes:,} B > {eff_max:,} B) to stay under the 10 KiB IDE MCP offload cliff. "
            f"{hint}]"
        )
        if not include_landmarks:
            return base
        tail_items = [(ln, lbl) for ln, lbl in landmarks if ln > shown_lines]
        if not tail_items:
            return base
        # Cap tail landmark block at 10 items and `<= 1,100` UTF-8 bytes so ample head preview always remains.
        # When >10 landmarks are omitted, show the first 7 + last 3 with a gap count so both ends stay visible.
        if len(tail_items) > 10:
            selected_items: list[Optional[tuple[int, str]]] = [
                *tail_items[:7],
                None,
                *tail_items[-3:],
            ]
            omitted_mid = len(tail_items) - 10
        else:
            selected_items = list(tail_items)
            omitted_mid = 0
        lm_lines: list[str] = ["\nOmitted Tail Landmarks:"]
        lm_bytes = len(lm_lines[0].encode("utf-8"))
        for item in selected_items:
            entry = (
                f"\n- ... (+{omitted_mid} more landmarks)"
                if item is None
                else f"\n- L{item[0]}: {item[1]}"
            )
            eb = len(entry.encode("utf-8"))
            if lm_bytes + eb > 1_100:
                break
            lm_lines.append(entry)
            lm_bytes += eb
        if len(lm_lines) == 1:
            return base
        return base + "".join(lm_lines)

    # First reserve a conservative footer budget (with landmarks), then fill whole lines into the head.
    prelim_footer = _build_footer(0, 1, include_landmarks=True)
    prelim_footer_bytes = len(prelim_footer.encode("utf-8"))
    if prelim_footer_bytes >= eff_max:
        prelim_footer = _build_footer(0, 1, include_landmarks=False)
        prelim_footer_bytes = len(prelim_footer.encode("utf-8"))
    head_budget = max(0, eff_max - prelim_footer_bytes)

    kept_lines: list[str] = []
    used_bytes = 0
    for idx, line in enumerate(lines):
        piece = line if idx == 0 else f"\n{line}"
        pb = len(piece.encode("utf-8"))
        if used_bytes + pb > head_budget:
            break
        kept_lines.append(line)
        used_bytes += pb

    # Guarantee non-empty preview when line 1 alone exceeds `head_budget` (e.g. giant single-line non-JSON blob).
    if kept_lines:
        head_text = "\n".join(kept_lines)
        shown_count = len(kept_lines)
    else:
        head_text = _slice_utf8_bytes(lines[0] if lines else working_text, head_budget)
        shown_count = 1 if lines else 0

    next_start_line = shown_count + 1
    if tool_name == "read_file" and kept_lines:
        # Advance continuation line past the last printed `N:` prefix when slicing an already-numbered `read_file` response.
        for candidate in reversed(kept_lines):
            nm = _MCP_NUMBERED_LINE_RE.match(candidate)
            if nm:
                next_start_line = int(nm.group(1)) + 1
                break

    footer = _build_footer(shown_count, next_start_line, include_landmarks=True)
    candidate = head_text + footer
    # Final hard UTF-8 byte trim if the realized footer (e.g. larger line numbers) nudged past `eff_max`.
    if len(candidate.encode("utf-8")) > eff_max:
        exact_budget = max(0, eff_max - len(footer.encode("utf-8")))
        if exact_budget < 200:
            footer = _build_footer(shown_count, next_start_line, include_landmarks=False)
            exact_budget = max(0, eff_max - len(footer.encode("utf-8")))
        head_text = _slice_utf8_bytes(head_text, exact_budget)
        candidate = head_text + footer
    if len(candidate.encode("utf-8")) > eff_max:
        candidate = _slice_utf8_bytes(candidate, eff_max)
    return candidate


# Signature breakdown:
# - mcp_server: FastMCP instance onto which the LangChain tool is registered.
# - lc_tool: LangChain `BaseTool` (created via `@tool`) whose underlying `.func`, `.name`, and `.description`
#            are wrapped and exposed as an MCP tool with identical parameter schemas.
def _register_langchain_tool(mcp_server: FastMCP, lc_tool: BaseTool) -> None:
    """Wrap a LangChain `@tool` function for stdio-safe, context-aware execution in FastMCP."""
    raw_fn: Optional[Callable[..., Any]] = getattr(lc_tool, "func", None)
    if raw_fn is None:
        raise ValueError(f"Tool '{lc_tool.name}' has no underlying callable `.func` for MCP registration.")

    # `@functools.wraps(raw_fn)` copies `__name__`, `__annotations__`, `__signature__`, and `__defaults__`
    # so `FastMCP` generates the exact same JSON schema parameters as LangChain's `.bind_tools(TOOLS)`.
    @functools.wraps(raw_fn)
    def _mcp_wrapper(*args: Any, **kwargs: Any) -> Any:
        # Ensure an execution context exists so `conversation_cache` and `hitl_queue` scope cleanly per MCP session.
        # Resolution priority: explicit `NEXUS_CONVERSATION_ID` env -> active External Agent Adapter session cursor
        # in `hitl.db` -> generic `"mcp_session"` fallback, all stamped with universal `"External Agent"` provenance.
        current_ctx = get_hitl_execution_context()
        ctx_token = None
        if not current_ctx.get("conversation_id"):
            env_conv = os.environ.get("NEXUS_CONVERSATION_ID", "").strip()
            if env_conv:
                session_id = env_conv
                ext_agent_id = os.environ.get("NEXUS_AGENT_ID", "").strip() or "external:mcp"
                ext_agent_role = os.environ.get("NEXUS_AGENT_ROLE", "").strip() or EXTERNAL_AGENT_ROLE
            else:
                try:
                    caller_args = dict(inspect.signature(raw_fn).bind_partial(*args, **kwargs).arguments)
                except Exception:
                    caller_args = dict(kwargs)
                active_ext = claim_external_mcp_session(
                    lc_tool.name,
                    caller_args,
                    db_path=hitl_queue_mod.DB_PATH,
                )
                if active_ext is not None:
                    session_id = active_ext["conversation_id"]
                    ext_agent_id = active_ext["agent_id"]
                    ext_agent_role = active_ext["agent_role"]
                else:
                    session_id = "mcp_session"
                    ext_agent_id = "external:mcp"
                    ext_agent_role = EXTERNAL_AGENT_ROLE
            ctx_token = set_hitl_execution_context(
                conversation_id=session_id,
                thread_id=session_id,
                agent_id=ext_agent_id,
                agent_role=ext_agent_role,
            )
        try:
            # Redirect any stray `print()` calls inside underlying tool libraries to stderr so stdio JSON-RPC never corrupts
            # `_execute_audited_mcp_tool` logs 100% untruncated `res_text` to `/audit`; `_cap_mcp_inline_output` runs outside it.
            with contextlib.redirect_stdout(sys.stderr):
                if lc_tool.name in _AUDITED_MCP_TOOLS and get_trace_run_id() is None:
                    raw_out = _execute_audited_mcp_tool(lc_tool.name, raw_fn, args, kwargs)
                else:
                    raw_out = raw_fn(*args, **kwargs)
                return _cap_mcp_inline_output(lc_tool.name, raw_out)
        finally:
            if ctx_token is not None:
                reset_hitl_execution_context(ctx_token)

    mcp_server.add_tool(
        _mcp_wrapper,
        name=lc_tool.name,
        description=lc_tool.description,
    )


# Register every canonical tool in `TOOLS` once at module load for exact 1:1 parity with `NexusAgent`
for _tool in TOOLS:
    _register_langchain_tool(mcp, _tool)


@mcp.resource("nexus://instructions/master")
def master_instructions_resource() -> str:
    """Return the hydrated `Vault/Master Instructions.md` constitutional prompt."""
    return inject_root_instructions()


@mcp.resource("nexus://diagnostics/frontend")
def frontend_diagnostics_resource() -> str:
    """Return deduplicated live Next.js 16 Redbox errors, browser JSONL logs, terminal logs, and FastAPI errors."""
    # Redirect any stray stdout noise to stderr so stdio JSON-RPC framing stays intact
    with contextlib.redirect_stdout(sys.stderr):
        return collect_frontend_diagnostics_markdown()


def main(argv: Optional[Sequence[str]] = None) -> None:
    """CLI entrypoint (`python -m nexus.mcp.server` or `nexus-mcp`)."""
    parser = argparse.ArgumentParser(description="Run the unified Nexus MCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--worker",
        action="store_true",
        help="Internal flag indicating this process is a supervised stdio worker.",
    )
    parser.add_argument(
        "--no-reload",
        action="store_true",
        help="Disable the zero-drop stdio hot-reload supervisor and run in-process.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    # Delegate top-level stdio launches to the pure-stdlib hot-reload supervisor unless opted out.
    if (
        args.transport == "stdio"
        and not args.worker
        and not args.no_reload
        and os.environ.get("NEXUS_MCP_WORKER") != "1"
        and os.environ.get("NEXUS_MCP_NO_RELOAD") != "1"
    ):
        from nexus.mcp.supervisor import run_stdio_supervisor

        raise SystemExit(run_stdio_supervisor([]))

    if args.transport == "stdio":
        os.environ["NEXUS_STDIO_MCP"] = "1"
        setup_logger()

    # Best-effort ephemeral staging cache & read-only orphaned uploads GC on MCP boot; stderr-only via redirect_stdout so stdio JSON-RPC stays clean
    try:
        with contextlib.redirect_stdout(sys.stderr):
            run_maintenance_gc()
    except Exception:
        pass

    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
