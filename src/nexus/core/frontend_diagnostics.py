"""
frontend_diagnostics.py — Pure-stdlib Next.js 16 + FastAPI runtime error aggregator.

Collects and deduplicates diagnostic signals across four local surfaces without adding any
external Python or Node dependencies:
1. Live Next.js 16 Streamable HTTP MCP endpoint (`POST http://127.0.0.1:<port>/_next/mcp`),
   querying `get_errors` (source-mapped Redbox runtime/build/config errors from open tabs)
   and `get_page_metadata`.
2. Next.js persistent dev JSONL log (`gui/.next/dev/logs/next-development.log`), coalescing
   duplicate `Server` `[browser]` echo lines against raw `Browser` entries.
3. Teed Next.js terminal log (`logs/nextjs.log`, written by `start.ps1`) for HTTP 4xx/5xx
   responses, unhandled Node/Next errors, and startup failures.
4. Correlated FastAPI backend error logs (`logs/uvicorn_err.log` and `logs/engine.log`).

Output stays UTF-8 byte-bounded (`DEFAULT_MAX_REPORT_BYTES = 8_500`) so MCP `read_resource`
and IDE shell calls fit cleanly under the 10 KiB inline offload threshold.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

# Default local port where `start.ps1` launches `next dev`
DEFAULT_NEXT_PORT = 3000
# Hard UTF-8 byte ceiling so Markdown output stays below IDE 9.9–10 KiB truncation/offload cliffs
DEFAULT_MAX_REPORT_BYTES = 8_500
# Matches terminal ANSI color/style escape sequences (e.g. `\x1b[33m`, `\x1b[39m`, `\x1b[0m`)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Matches Next.js server-echoed browser log prefixes such as `[browser] "message" ""`
_SERVER_BROWSER_PREFIX_RE = re.compile(r"^\[browser\]\s*", re.IGNORECASE)
# Matches Next.js HTTP request log lines containing a 4xx or 5xx status code (e.g. `GET /api/x 500 in 12ms`)
_NEXT_HTTP_ERROR_RE = re.compile(r"^\s*(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\S+\s+(4\d\d|5\d\d)\b")
# Matches error markers inside teed terminal output or Uvicorn stderr traces
_TERMINAL_ERROR_RE = re.compile(
    r"(?:Unhandled|TypeError|ReferenceError|SyntaxError|Error:|ERROR:|CRITICAL:|Traceback \(most recent call last\)|EADDRINUSE|Module not found)",
)
# Matches structured Loguru ERROR/CRITICAL lines inside `logs/engine.log`
_ENGINE_LOG_ERROR_RE = re.compile(r"\|\s*(?:ERROR|CRITICAL)\s*\|")
# Benign Uvicorn startup/info lines emitted to stderr that should not appear as backend errors
_BENIGN_UVICORN_INFO_RE = re.compile(r"^\s*(?:INFO|WARNING):\s*")


def _default_repo_root() -> Path:
    """Resolve the Nexus repository root relative to `src/nexus/core/frontend_diagnostics.py`."""
    return Path(__file__).resolve().parents[3]


def _clean_ansi_deep(text: str) -> str:
    """Strip both decoded ESC (`\x1b[...]`) and double-escaped (`\\u001b[...]`) ANSI codes."""
    if "\\u001b" in text:
        text = text.replace("\\u001b", "\x1b")
    return _ANSI_ESCAPE_RE.sub("", text)


def _normalize_browser_message(raw_message: str, source: str) -> str:
    """Normalize Next.js `Server` `[browser]` echo strings so they coalesce with `Browser` entries."""
    cleaned = _clean_ansi_deep(str(raw_message or "")).strip()
    is_server_echo = source.lower() == "server" and bool(_SERVER_BROWSER_PREFIX_RE.match(cleaned))
    if is_server_echo:
        cleaned = _SERVER_BROWSER_PREFIX_RE.sub("", cleaned, count=1).strip()
        # Next.js appends trailing `""` placeholders for empty console format arguments
        cleaned = re.sub(r'\s+""\s*$', "", cleaned).strip()
        # Unwrap outer JSON-style quotes added by server-side console forwarding
        if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
            try:
                decoded = json.loads(cleaned)
                if isinstance(decoded, str):
                    cleaned = decoded
            except json.JSONDecodeError:
                cleaned = cleaned[1:-1]
    # Re-strip ANSI codes in case outer quotes hid an escape sequence inside the server echo
    cleaned = _clean_ansi_deep(cleaned).strip()
    # Remove trailing empty-string argument artifacts (`""`) emitted on Browser entries too
    cleaned = re.sub(r'\s+""\s*$', "", cleaned).strip()
    # Collapse React printf-style `%s` placeholder variance (e.g. `key, `%s`. ... agent-nexus` -> `key, `agent-nexus`.`)
    if "`%s`" in cleaned:
        parts = cleaned.rsplit(" ", 1)
        if len(parts) == 2 and parts[0].endswith((".", "version.", "updates.")):
            cleaned = parts[0].replace("`%s`", f"`{parts[1]}`", 1)
    # Collapse runs of whitespace for consistent grouping keys
    return re.sub(r"\s+", " ", cleaned)


def _read_tail_lines(file_path: Path, tail_lines: int) -> list[str]:
    """Read the last `tail_lines` UTF-8 lines safely without crashing on missing or locked files."""
    if tail_lines <= 0 or not file_path.exists():
        return []
    try:
        # Read with replacement decoding so a partial multibyte write never raises UnicodeDecodeError
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = content.splitlines()
    return lines[-tail_lines:]


def _parse_mcp_http_payload(raw_body: str, content_type: str) -> Optional[dict[str, Any]]:
    """Decode either a Streamable HTTP SSE (`text/event-stream`) or plain JSON-RPC MCP response."""
    if not raw_body.strip():
        return None
    if "text/event-stream" in (content_type or "").lower() or raw_body.lstrip().startswith("event:"):
        # Streamable HTTP returns `data: <json>` lines; pick the last valid JSON-RPC payload frame
        last_payload: Optional[dict[str, Any]] = None
        for line in raw_body.splitlines():
            stripped = line.strip()
            if stripped.startswith("data:"):
                data_str = stripped[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    parsed = json.loads(data_str)
                    if isinstance(parsed, dict):
                        last_payload = parsed
                except json.JSONDecodeError:
                    continue
        return last_payload
    try:
        parsed = json.loads(raw_body)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


# Signature breakdown:
# - tool_name: Built-in Next.js 16 MCP tool name (e.g. `"get_errors"`, `"get_page_metadata"`).
# - port: Local TCP port serving `next dev` (default `3000`).
# - timeout: Socket timeout in seconds so offline dev servers fail fast without stalling diagnostics.
# - Returns dict: `{online, tool, data, error}` without raising network exceptions.
def query_next_mcp_tool(
    tool_name: str,
    port: int = DEFAULT_NEXT_PORT,
    timeout: float = 2.5,
) -> dict[str, Any]:
    """Call a tool on Next.js 16's built-in `/_next/mcp` endpoint using pure stdlib `urllib`."""
    url = f"http://127.0.0.1:{port}/_next/mcp"
    rpc_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": {}},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=rpc_body,
        headers={
            "Content-Type": "application/json",
            # Next.js StreamableHTTPServerTransport requires both JSON and SSE media types in Accept
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
            content_type = resp.headers.get("Content-Type", "")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "online": False,
            "tool": tool_name,
            "data": None,
            "error": str(getattr(exc, "reason", None) or exc),
        }

    envelope = _parse_mcp_http_payload(raw_body, content_type)
    if envelope is None:
        return {
            "online": True,
            "tool": tool_name,
            "data": None,
            "error": "Unparseable MCP HTTP response payload",
        }
    if "error" in envelope and envelope["error"]:
        return {
            "online": True,
            "tool": tool_name,
            "data": None,
            "error": str(envelope["error"]),
        }

    # Unwrap FastMCP / official SDK text content block (`result.content[0].text`)
    result_obj = envelope.get("result") or {}
    content_items = result_obj.get("content") if isinstance(result_obj, dict) else None
    text_blob = ""
    if isinstance(content_items, list) and content_items:
        first = content_items[0]
        if isinstance(first, dict):
            text_blob = str(first.get("text") or "")
    if not text_blob:
        return {"online": True, "tool": tool_name, "data": result_obj, "error": None}

    try:
        decoded_data = json.loads(text_blob)
    except json.JSONDecodeError:
        decoded_data = {"raw": text_blob}
    return {"online": True, "tool": tool_name, "data": decoded_data, "error": None}


def _format_stack_frame(frame: dict[str, Any]) -> str:
    """Format one Next.js source-mapped stack frame as `file:line:col (method)`."""
    file_name = str(frame.get("file") or "<unknown>")
    line = frame.get("line")
    column = frame.get("column")
    method = str(frame.get("methodName") or "").strip()
    loc = file_name
    if line is not None:
        loc = f"{loc}:{line}"
        if column is not None:
            loc = f"{loc}:{column}"
    if method and method != "<unknown>":
        return f"{loc} ({method})"
    return loc


def _summarize_live_errors(raw_errors: Any) -> dict[str, Any]:
    """Deduplicate Next.js `get_errors` output per route URL with `×N` counts and source-mapped frames."""
    if not isinstance(raw_errors, dict):
        return {
            "config_errors": [],
            "sessions": [],
            "runtime_error_total": 0,
            "unique_runtime_errors": 0,
            "build_error_count": 0,
            "notice": None,
        }
    if raw_errors.get("error"):
        return {
            "config_errors": [],
            "sessions": [],
            "runtime_error_total": 0,
            "unique_runtime_errors": 0,
            "build_error_count": 0,
            "notice": str(raw_errors["error"]),
        }

    config_errors = [str(e) for e in (raw_errors.get("configErrors") or [])]
    sessions_out: list[dict[str, Any]] = []
    runtime_total = 0
    unique_total = 0
    build_total = 0

    for session in raw_errors.get("sessionErrors") or []:
        if not isinstance(session, dict):
            continue
        url = str(session.get("url") or "/")
        build_error = session.get("buildError")
        if build_error:
            build_total += 1
        # Key: `(errorName, message, top_stack_frame)` preserves distinct origins while collapsing repeats
        dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
        for err in session.get("runtimeErrors") or []:
            if not isinstance(err, dict):
                continue
            runtime_total += 1
            err_name = str(err.get("errorName") or err.get("type") or "Error")
            msg = re.sub(r"\s+", " ", _clean_ansi_deep(str(err.get("message") or ""))).strip()
            raw_stack = [f for f in (err.get("stack") or []) if isinstance(f, dict)]
            # Prefer source-mapped user frames over `<anonymous>` frames for concise stack previews
            formatted_frames = [_format_stack_frame(f) for f in raw_stack]
            user_frames = [f for f in formatted_frames if not f.startswith("<anonymous>")]
            top_frames = (user_frames or formatted_frames)[:5]
            top_key = top_frames[0] if top_frames else ""
            dedup_key = (err_name, msg, top_key)
            if dedup_key in dedup:
                dedup[dedup_key]["occurrences"] += 1
            else:
                dedup[dedup_key] = {
                    "type": str(err.get("type") or "runtime"),
                    "error_name": err_name,
                    "message": msg,
                    "occurrences": 1,
                    "stack": top_frames,
                }
        unique_total += len(dedup)
        sessions_out.append(
            {
                "url": url,
                "build_error": str(build_error) if build_error else None,
                "runtime_errors": list(dedup.values()),
            }
        )

    return {
        "config_errors": config_errors,
        "sessions": sessions_out,
        "runtime_error_total": runtime_total,
        "unique_runtime_errors": unique_total,
        "build_error_count": build_total,
        "notice": None,
    }


def parse_next_dev_jsonl(
    log_path: Path,
    tail_lines: int = 300,
    include_info: bool = False,
) -> dict[str, Any]:
    """Parse `gui/.next/dev/logs/next-development.log` and coalesce echoed `[browser]` lines."""
    if not log_path.exists():
        return {"exists": False, "path": str(log_path), "entries": [], "total_matched": 0}

    allowed_levels = {"ERROR", "WARN", "WARNING"}
    if include_info:
        allowed_levels.update({"INFO", "LOG", "DEBUG"})

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    total_matched = 0

    for line in _read_tail_lines(log_path, tail_lines):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue

        raw_level = str(record.get("level") or "").upper()
        norm_level = "WARN" if raw_level == "WARNING" else raw_level
        if norm_level not in allowed_levels:
            continue

        source = str(record.get("source") or "Unknown")
        ts = str(record.get("timestamp") or "")
        msg = _normalize_browser_message(str(record.get("message") or ""), source)
        if not msg:
            continue

        total_matched += 1
        key = (norm_level, msg)
        existing = grouped.get(key)
        if existing is None:
            grouped[key] = {
                "level": norm_level,
                "message": msg,
                "count": 1,
                "first_timestamp": ts,
                "last_timestamp": ts,
                "sources": [source],
            }
        else:
            existing["count"] += 1
            if ts:
                existing["last_timestamp"] = ts
            if source not in existing["sources"]:
                existing["sources"].append(source)

    # Sort errors first, then highest occurrence count so noisy bugs float immediately to the top
    entries = sorted(
        grouped.values(),
        key=lambda e: (0 if e["level"] == "ERROR" else (1 if e["level"] == "WARN" else 2), -e["count"]),
    )
    return {
        "exists": True,
        "path": str(log_path),
        "entries": entries,
        "total_matched": total_matched,
    }


def parse_nextjs_terminal_log(log_path: Path, tail_lines: int = 200) -> dict[str, Any]:
    """Extract recent HTTP 4xx/5xx responses and Node/Next error lines from `logs/nextjs.log`."""
    if not log_path.exists():
        return {"exists": False, "path": str(log_path), "http_errors": [], "error_lines": []}

    http_errors: list[str] = []
    error_lines: list[str] = []
    for raw_line in _read_tail_lines(log_path, tail_lines):
        cleaned = _clean_ansi_deep(raw_line).strip()
        if not cleaned:
            continue
        if _NEXT_HTTP_ERROR_RE.match(cleaned):
            http_errors.append(cleaned)
        elif _TERMINAL_ERROR_RE.search(cleaned):
            error_lines.append(cleaned)

    return {
        "exists": True,
        "path": str(log_path),
        "http_errors": http_errors[-25:],
        "error_lines": error_lines[-25:],
    }


def parse_backend_error_logs(logs_dir: Path, tail_lines: int = 150) -> dict[str, Any]:
    """Extract recent FastAPI/Uvicorn tracebacks and Loguru ERROR/CRITICAL lines from `logs/`."""
    uvicorn_err_path = logs_dir / "uvicorn_err.log"
    engine_log_path = logs_dir / "engine.log"

    uvicorn_errors: list[str] = []
    if uvicorn_err_path.exists():
        for raw_line in _read_tail_lines(uvicorn_err_path, tail_lines):
            cleaned = _clean_ansi_deep(raw_line).rstrip()
            if not cleaned.strip():
                continue
            # Skip routine Uvicorn startup notices (e.g. `INFO: Uvicorn running on ...`)
            if _BENIGN_UVICORN_INFO_RE.match(cleaned):
                continue
            uvicorn_errors.append(cleaned.strip())

    engine_errors: list[str] = []
    if engine_log_path.exists():
        for raw_line in _read_tail_lines(engine_log_path, tail_lines):
            cleaned = _clean_ansi_deep(raw_line).strip()
            if _ENGINE_LOG_ERROR_RE.search(cleaned):
                engine_errors.append(cleaned)

    return {
        "uvicorn_err_path": str(uvicorn_err_path),
        "uvicorn_err_exists": uvicorn_err_path.exists(),
        "uvicorn_errors": uvicorn_errors[-30:],
        "engine_log_path": str(engine_log_path),
        "engine_log_exists": engine_log_path.exists(),
        "engine_errors": engine_errors[-25:],
    }


# Signature breakdown:
# - repo_root: Optional repository root override (useful in unit tests with `tmp_path`).
# - port: Next.js dev server port (default `3000`).
# - tail_lines: Max trailing lines scanned from `next-development.log`.
# - include_info: When True, include INFO/LOG/DEBUG JSONL entries alongside WARN/ERROR.
# - Returns dict: Structured diagnostic snapshot across all 4 surfaces plus `has_errors`.
def collect_frontend_diagnostics(
    repo_root: Optional[Path] = None,
    port: int = DEFAULT_NEXT_PORT,
    tail_lines: int = 300,
    include_info: bool = False,
) -> dict[str, Any]:
    """Aggregate live Next.js `/_next/mcp` errors, dev JSONL logs, terminal logs, and FastAPI errors."""
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    next_errors_res = query_next_mcp_tool("get_errors", port=port)
    page_meta_res = query_next_mcp_tool("get_page_metadata", port=port)
    live_summary = _summarize_live_errors(next_errors_res["data"]) if next_errors_res["online"] else None

    jsonl_path = root / "gui" / ".next" / "dev" / "logs" / "next-development.log"
    nextjs_log_path = root / "logs" / "nextjs.log"
    logs_dir = root / "logs"

    dev_jsonl = parse_next_dev_jsonl(jsonl_path, tail_lines=tail_lines, include_info=include_info)
    terminal_log = parse_nextjs_terminal_log(nextjs_log_path, tail_lines=min(200, max(50, tail_lines)))
    backend_logs = parse_backend_error_logs(logs_dir, tail_lines=min(150, max(50, tail_lines)))

    jsonl_error_groups = sum(1 for e in dev_jsonl["entries"] if e["level"] == "ERROR")
    jsonl_warn_groups = sum(1 for e in dev_jsonl["entries"] if e["level"] == "WARN")

    live_has_errors = bool(
        live_summary
        and (
            live_summary["config_errors"]
            or live_summary["build_error_count"] > 0
            or live_summary["runtime_error_total"] > 0
        )
    )
    has_errors = bool(
        live_has_errors
        or jsonl_error_groups > 0
        or terminal_log["http_errors"]
        or terminal_log["error_lines"]
        or backend_logs["uvicorn_errors"]
        or backend_logs["engine_errors"]
    )

    return {
        "port": port,
        "has_errors": has_errors,
        "summary_counts": {
            "live_unique_runtime_errors": live_summary["unique_runtime_errors"] if live_summary else 0,
            "live_runtime_error_total": live_summary["runtime_error_total"] if live_summary else 0,
            "live_build_errors": live_summary["build_error_count"] if live_summary else 0,
            "live_config_errors": len(live_summary["config_errors"]) if live_summary else 0,
            "jsonl_error_groups": jsonl_error_groups,
            "jsonl_warn_groups": jsonl_warn_groups,
            "nextjs_http_errors": len(terminal_log["http_errors"]),
            "nextjs_error_lines": len(terminal_log["error_lines"]),
            "uvicorn_errors": len(backend_logs["uvicorn_errors"]),
            "engine_errors": len(backend_logs["engine_errors"]),
        },
        "live_mcp": {
            "online": next_errors_res["online"],
            "error": next_errors_res["error"],
            "errors_summary": live_summary,
            "page_metadata": page_meta_res["data"] if page_meta_res["online"] else None,
        },
        "next_dev_jsonl": dev_jsonl,
        "nextjs_terminal_log": terminal_log,
        "backend_logs": backend_logs,
    }


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    """Trim UTF-8 text cleanly without splitting a multibyte codepoint."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix = "\n\n... [truncated to stay under byte budget]"
    budget = max(0, max_bytes - len(suffix.encode("utf-8")))
    cut = budget
    # Walk back past UTF-8 continuation bytes (`10xxxxxx`) so decoding never drops a partial character
    while cut > 0 and (raw[cut] & 0xC0) == 0x80:
        cut -= 1
    return raw[:cut].decode("utf-8", errors="ignore").rstrip() + suffix


def format_frontend_diagnostics_markdown(
    report: dict[str, Any],
    max_bytes: int = DEFAULT_MAX_REPORT_BYTES,
) -> str:
    """Render a compact, deduplicated Markdown diagnostic report capped at `max_bytes` UTF-8 bytes."""
    counts = report.get("summary_counts") or {}
    status_label = "ERRORS DETECTED" if report.get("has_errors") else "CLEAN"
    lines: list[str] = [
        "# Nexus Frontend & Runtime Diagnostics",
        f"- **Status:** {status_label} (Next.js port `{report.get('port', DEFAULT_NEXT_PORT)}`)",
        (
            f"- **Counts:** live runtime `{counts.get('live_unique_runtime_errors', 0)}` unique "
            f"(`{counts.get('live_runtime_error_total', 0)}` total), build `{counts.get('live_build_errors', 0)}`, "
            f"config `{counts.get('live_config_errors', 0)}`, JSONL `{counts.get('jsonl_error_groups', 0)}` err / "
            f"`{counts.get('jsonl_warn_groups', 0)}` warn groups, terminal `{counts.get('nextjs_http_errors', 0)}` HTTP / "
            f"`{counts.get('nextjs_error_lines', 0)}` err, FastAPI `{counts.get('uvicorn_errors', 0)}` uvicorn / "
            f"`{counts.get('engine_errors', 0)}` engine"
        ),
        "",
        "## 1. Live Next.js Dev Server (`/_next/mcp`)",
    ]

    live_mcp = report.get("live_mcp") or {}
    if not live_mcp.get("online"):
        lines.append(f"- Offline (`{live_mcp.get('error') or 'connection refused'}`).")
    else:
        err_sum = live_mcp.get("errors_summary") or {}
        if err_sum.get("notice"):
            lines.append(f"- Notice: {err_sum['notice']}")
        if err_sum.get("config_errors"):
            for ce in err_sum["config_errors"]:
                lines.append(f"- **Config Error:** {ce}")
        sessions = err_sum.get("sessions") or []
        if not sessions and not err_sum.get("config_errors") and not err_sum.get("notice"):
            lines.append("- No active build, config, or browser runtime errors.")
        for sess in sessions:
            lines.append(f"- **Route `{sess['url']}`**")
            if sess.get("build_error"):
                lines.append(f"  - **Build Error:** {sess['build_error']}")
            for err in sess.get("runtime_errors") or []:
                lines.append(f"  - `{err['error_name']}` ×{err['occurrences']}: {err['message']}")
                for frame in err.get("stack") or []:
                    lines.append(f"    - `{frame}`")
        page_meta = live_mcp.get("page_metadata")
        if isinstance(page_meta, dict) and page_meta.get("sessions"):
            routes = [str(s.get("url") or "?") for s in page_meta["sessions"] if isinstance(s, dict)]
            if routes:
                lines.append(f"- Connected tabs: {', '.join(f'`{r}`' for r in routes)}")

    lines.append("")
    lines.append("## 2. Next.js Dev JSONL Log (`gui/.next/dev/logs/next-development.log`)")
    jsonl = report.get("next_dev_jsonl") or {}
    if not jsonl.get("exists"):
        lines.append("- Log file not found.")
    elif not jsonl.get("entries"):
        lines.append("- No matching WARN/ERROR entries in recent tail.")
    else:
        for entry in jsonl["entries"][:20]:
            srcs = ", ".join(entry.get("sources") or [])
            ts = entry.get("last_timestamp") or entry.get("first_timestamp") or ""
            msg = entry["message"]
            if len(msg) > 220:
                msg = msg[:219].rstrip() + "…"
            lines.append(f"- `[{entry['level']}]` ×{entry['count']} (`{srcs}` @ `{ts}`): {msg}")

    lines.append("")
    lines.append("## 3. Teed Next.js Terminal Log (`logs/nextjs.log`)")
    term = report.get("nextjs_terminal_log") or {}
    if not term.get("exists"):
        lines.append("- Not created yet (written when started via `start.ps1`).")
    elif not term.get("http_errors") and not term.get("error_lines"):
        lines.append("- No HTTP 4xx/5xx or error lines in recent tail.")
    else:
        for hl in (term.get("http_errors") or [])[-10:]:
            lines.append(f"- HTTP: `{hl}`")
        for el in (term.get("error_lines") or [])[-10:]:
            lines.append(f"- ERR: `{el}`")

    lines.append("")
    lines.append("## 4. FastAPI Backend Errors (`logs/uvicorn_err.log` & `logs/engine.log`)")
    backend = report.get("backend_logs") or {}
    uv_errs = backend.get("uvicorn_errors") or []
    eng_errs = backend.get("engine_errors") or []
    if not uv_errs and not eng_errs:
        lines.append("- No backend ERROR/CRITICAL or Uvicorn traceback lines in recent tail.")
    else:
        for ul in uv_errs[-10:]:
            lines.append(f"- uvicorn: `{ul}`")
        for el in eng_errs[-10:]:
            lines.append(f"- engine: `{el}`")

    return _truncate_utf8_bytes("\n".join(lines), max_bytes)


def collect_frontend_diagnostics_markdown(
    repo_root: Optional[Path] = None,
    port: int = DEFAULT_NEXT_PORT,
    tail_lines: int = 300,
    include_info: bool = False,
    max_bytes: int = DEFAULT_MAX_REPORT_BYTES,
) -> str:
    """Convenience helper returning the formatted Markdown diagnostic report directly."""
    report = collect_frontend_diagnostics(
        repo_root=repo_root,
        port=port,
        tail_lines=tail_lines,
        include_info=include_info,
    )
    return format_frontend_diagnostics_markdown(report, max_bytes=max_bytes)
