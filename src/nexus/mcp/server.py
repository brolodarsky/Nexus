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
import inspect
import os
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
from nexus.core.cache_gc import prune_ephemeral_caches
from nexus.core.chats_db import start_run_record
from nexus.core.constants import resolve_model_config
from nexus.core.engine_constitution import inject_root_instructions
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
        "Nexus HITL GUI for review."
    ),
)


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
            with contextlib.redirect_stdout(sys.stderr):
                if lc_tool.name in _AUDITED_MCP_TOOLS and get_trace_run_id() is None:
                    return _execute_audited_mcp_tool(lc_tool.name, raw_fn, args, kwargs)
                return raw_fn(*args, **kwargs)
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


def main(argv: Optional[Sequence[str]] = None) -> None:
    """CLI entrypoint (`python -m nexus.mcp.server` or `nexus-mcp`)."""
    parser = argparse.ArgumentParser(description="Run the unified Nexus MCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.transport == "stdio":
        os.environ["NEXUS_STDIO_MCP"] = "1"
        setup_logger()

    # Best-effort ephemeral staging cache GC on MCP boot; stderr-only via redirect_stdout so stdio JSON-RPC stays clean
    try:
        with contextlib.redirect_stdout(sys.stderr):
            prune_ephemeral_caches()
    except Exception:
        pass

    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
