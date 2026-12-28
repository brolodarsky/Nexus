"""
hook_cli.py — Synchronous JSON stdio lifecycle hook runner for external IDE/CLI harnesses.

Reads a hook event JSON payload from `stdin`, dispatches it through the pure-stdlib
`nexus.adapters.bridge` functions, and prints a strict camelCase JSON response to `stdout`.
Always exits `0` (logging any unexpected errors to `stderr`) so a hook anomaly never
deadlocks the host harness's fail-open tool loop.
"""

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict, Optional, Sequence, Tuple

from nexus.adapters.bridge import (
    PROJECT_ROOT,
    build_pending_read_overlay,
    check_vault_write_guard,
    consume_undelivered_outcomes,
    consume_undelivered_section_injections,
    record_external_mcp_call_claim,
    record_external_read,
    record_external_session,
)

# Normalized lowercase tool names across Antigravity, Claude Code, Cursor, and Codex harnesses.
_WRITE_TOOL_NAMES = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "write",
        "edit",
        "multiedit",
    }
)
_READ_TOOL_NAMES = frozenset({"read_file", "view_file", "read"})
_PATH_ARG_KEYS = ("Path", "path", "file_path", "TargetFile", "AbsolutePath", "filePath")
_START_LINE_KEYS = ("StartLine", "start_line")
_END_LINE_KEYS = ("EndLine", "end_line")
_BYTE_OFFSET_KEYS = ("ByteOffset", "byte_offset")


# Signature: `(raw_args: Any) -> Dict[str, Any]` normalizes dict or JSON-string tool arguments.
def _coerce_args(raw_args: Any) -> Dict[str, Any]:
    """Normalize tool arguments whether passed as a JSON object or a serialized JSON string."""
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {}
    return {}


# Signature: `(args: Dict[str, Any]) -> Optional[str]` extracts the target file path across harness schemas.
def _extract_path(args: Dict[str, Any]) -> Optional[str]:
    """Extract the first non-empty file path string across common IDE/CLI tool arg schemas."""
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


# Signature: `(args: Dict[str, Any], keys: Sequence[str]) -> Optional[int]` extracts optional integer line bounds.
def _extract_optional_int(args: Dict[str, Any], keys: Sequence[str]) -> Optional[int]:
    """Parse an optional positive integer line bound from `args`."""
    for key in keys:
        val = args.get(key)
        if val is None or val == "":
            continue
        try:
            parsed = int(val)
            if parsed > 0:
                return parsed
        except (TypeError, ValueError):
            continue
    return None


# Signature: `(args: Dict[str, Any], keys: Sequence[str]) -> Optional[int]` extracts optional non-negative byte offsets.
def _extract_optional_nonneg_int(args: Dict[str, Any], keys: Sequence[str]) -> Optional[int]:
    """Parse an optional non-negative integer offset (e.g. `ByteOffset=0` or `46080`) from `args`."""
    for key in keys:
        val = args.get(key)
        if val is None or val == "":
            continue
        try:
            parsed = int(val)
            if parsed >= 0:
                return parsed
        except (TypeError, ValueError):
            continue
    return None


# Signature: `(tool_name: str, args: Dict[str, Any]) -> Tuple[Optional[str], Dict[str, Any]]`
# Extracts the underlying Nexus MCP tool name + arguments across wrapped (`call_mcp_tool`) and direct tool schemas.
def _extract_mcp_target(tool_name: str, args: Dict[str, Any]) -> Tuple[Optional[str], Dict[str, Any]]:
    """Unwrap `(mcp_tool_name, mcp_tool_args)` from a harness MCP `PreToolUse` event."""
    if tool_name in ("call_mcp_tool", "mcp_tool_use"):
        raw_name = args.get("ToolName") or args.get("tool_name")
        clean_name = str(raw_name).strip().lower() if isinstance(raw_name, str) and raw_name.strip() else None
        raw_inner = args.get("Arguments") if "Arguments" in args else args.get("arguments")
        return clean_name, _coerce_args(raw_inner)

    if tool_name.startswith("nexus_nexus_"):
        return tool_name[len("nexus_nexus_") :] or None, args
    if tool_name.startswith("mcp_nexus_"):
        return tool_name[len("mcp_nexus_") :] or None, args
    if tool_name.startswith("nexus_"):
        return tool_name[len("nexus_") :] or None, args
    if tool_name.startswith("mcp_"):
        parts = tool_name.split("_", 2)
        if len(parts) == 3 and parts[2]:
            return parts[2], args
    return None, args
# Signature: `(tool_name: str, args: Dict[str, Any]) -> bool` detects MCP tool invocations across harnesses.
def _is_mcp_tool_call(tool_name: str, args: Dict[str, Any]) -> bool:
    """Return True if the tool call targets an MCP tool (generic `call_mcp_tool`, `mcp_*`, or `nexus_*`)."""
    if tool_name in ("call_mcp_tool", "mcp_tool_use"):
        return True
    if tool_name.startswith(("mcp_", "nexus_")):
        return True
    if isinstance(args.get("ServerName"), str) or isinstance(args.get("server_name"), str):
        return True
    return False


# Signature: `(payload: Dict[str, Any], harness: str, project_root: Path, db_path: Optional[Path]) -> Dict[str, Any]`
def handle_hook_event(
    payload: Dict[str, Any],
    harness: str = "external",
    project_root: Path = PROJECT_ROOT,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Dispatch a normalized lifecycle hook payload and return a strict camelCase hook response dict."""
    if not isinstance(payload, dict):
        return {}

    event_name = str(payload.get("hookEventName") or payload.get("hook_event_name") or "").strip()
    conversation_id = str(
        payload.get("conversationId") or payload.get("conversation_id") or payload.get("session_id") or ""
    ).strip()
    cwd = payload.get("cwd")
    cwd_str = str(cwd).strip() if isinstance(cwd, str) and cwd.strip() else None

    tool_call = payload.get("toolCall") or payload.get("tool_call") or {}
    if not isinstance(tool_call, dict):
        tool_call = {}
    tool_name = str(tool_call.get("name") or payload.get("tool_name") or "").strip().lower()
    tool_args = _coerce_args(tool_call.get("args") if "args" in tool_call else payload.get("tool_input"))

    if event_name == "PreInvocation":
        # Debounce outcome notices to `invocationNum == 0` so turn-level HITL feedback injects once at turn start.
        try:
            inv_num = int(payload.get("invocationNum", 0) or 0)
        except (TypeError, ValueError):
            inv_num = 0

        if not conversation_id:
            return {}

        steps: list[Dict[str, Any]] = []
        if inv_num == 0:
            record_external_session(conversation_id, source_harness=harness, db_path=db_path)
            notice = consume_undelivered_outcomes(conversation_id, db_path=db_path)
            if notice:
                steps.append({"systemMessage": {"systemMessage": notice}})

        # Drain queued on-read `Section Instructions.md` injections on ANY invocation (`0, 1, 2, ...`)
        # so unread rules arrive immediately before the next model call after a native `read_file`.
        section_notice = consume_undelivered_section_injections(
            conversation_id,
            project_root=project_root,
            db_path=db_path,
        )
        if section_notice:
            steps.append({"systemMessage": {"systemMessage": section_notice}})

        if steps:
            return {"injectSteps": steps}
        return {}

    if event_name == "PreToolUse":
        if conversation_id and _is_mcp_tool_call(tool_name, tool_args):
            mcp_target_name, mcp_target_args = _extract_mcp_target(tool_name, tool_args)
            if mcp_target_name:
                record_external_mcp_call_claim(
                    conversation_id,
                    mcp_target_name,
                    mcp_target_args,
                    source_harness=harness,
                    db_path=db_path,
                )
            else:
                record_external_session(
                    conversation_id,
                    source_harness=harness,
                    db_path=db_path,
                    update_mcp_cursor=True,
                )
            return {"decision": "allow"}

        if tool_name in _WRITE_TOOL_NAMES:
            target_path = _extract_path(tool_args)
            if target_path:
                allowed, reason = check_vault_write_guard(
                    target_path,
                    project_root=project_root,
                    cwd=cwd_str,
                )
                if not allowed:
                    return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}

    if event_name == "PostToolUse":
        if tool_name in _READ_TOOL_NAMES:
            target_path = _extract_path(tool_args)
            if not target_path:
                return {}
            start_line = _extract_optional_int(tool_args, _START_LINE_KEYS)
            end_line = _extract_optional_int(tool_args, _END_LINE_KEYS)
            byte_offset = _extract_optional_nonneg_int(tool_args, _BYTE_OFFSET_KEYS)
            effective_scope = conversation_id or "mcp_session"

            # Check pending HITL overlay BEFORE dropping host read errors so newly staged `create_file`
            # and `move_file` destination notes stay readable even before approval writes them to disk.
            overlay = build_pending_read_overlay(
                target_path,
                start_line=start_line,
                end_line=end_line,
                byte_offset=byte_offset,
                harness=harness,
                project_root=project_root,
                cwd=cwd_str,
                db_path=db_path,
            )
            if overlay:
                record_external_read(
                    effective_scope,
                    target_path,
                    start_line=start_line,
                    end_line=end_line,
                    byte_offset=byte_offset,
                    harness=harness,
                    project_root=project_root,
                    cwd=cwd_str,
                    db_path=db_path,
                )
                return {"overwriteResult": overlay}

            if payload.get("error"):
                return {}

            record_external_read(
                effective_scope,
                target_path,
                start_line=start_line,
                end_line=end_line,
                byte_offset=byte_offset,
                harness=harness,
                project_root=project_root,
                cwd=cwd_str,
                db_path=db_path,
            )
        return {}

    return {}


# Signature: `(argv: Optional[Sequence[str]]) -> int` runs the stdin->stdout hook CLI contract.
def main(argv: Optional[Sequence[str]] = None) -> int:
    """Parse CLI flags, read JSON from stdin, evaluate hook logic, and emit JSON to stdout."""
    parser = argparse.ArgumentParser(description="Nexus Universal External Agent Adapter hook CLI.")
    parser.add_argument("--harness", default="external", help="Harness identifier (e.g. antigravity, claude_code).")
    parser.add_argument("--project-root", default=None, help="Override Nexus project root (for testing).")
    parser.add_argument("--db-path", default=None, help="Override hitl.db path (for testing).")
    args = parser.parse_args(list(argv) if argv is not None else None)

    project_root = Path(args.project_root).resolve() if args.project_root else PROJECT_ROOT
    db_path = Path(args.db_path).resolve() if args.db_path else None

    result: Dict[str, Any] = {}
    try:
        raw_stdin = sys.stdin.read()
        if raw_stdin and raw_stdin.strip():
            payload = json.loads(raw_stdin)
            result = handle_hook_event(
                payload,
                harness=args.harness,
                project_root=project_root,
                db_path=db_path,
            )
    except Exception as exc:
        # Log diagnostics to stderr only; keep stdout clean JSON and exit 0 to respect host fail-open contracts.
        print(f"[nexus-adapter-hook] {type(exc).__name__}: {exc}", file=sys.stderr)
        result = {}

    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
