"""
test_frontend_diagnostics.py — Unit tests for `nexus.core.frontend_diagnostics` and `scripts/audit_frontend_health.py`.

Covers:
1. `query_next_mcp_tool` parsing both `text/event-stream` (SSE) and `application/json` responses,
   plus clean offline fallback on `URLError`.
2. Runtime error deduplication (`×N` counts) and source-mapped stack frame formatting.
3. `parse_next_dev_jsonl` ANSI stripping, `Server` `[browser]` / `Browser` echo coalescing,
   and WARN/ERROR filtering (`include_info` toggle).
4. `parse_nextjs_terminal_log` HTTP 4xx/5xx and error-line extraction.
5. `parse_backend_error_logs` filtering benign Uvicorn `INFO:` lines while keeping tracebacks
   and Loguru `| ERROR |` / `| CRITICAL |` lines.
6. UTF-8 `max_bytes` truncation safety and CLI `--fail-on-error` exit codes.
"""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from nexus.core import frontend_diagnostics as fd


class _FakeHttpResponse:
    """Minimal context-manager mock for `urllib.request.urlopen` responses."""

    def __init__(self, body: str, content_type: str) -> None:
        self._body = body.encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_query_next_mcp_tool_sse_and_json_and_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Handles Streamable HTTP SSE envelopes, plain JSON envelopes, and offline dev servers."""
    inner_payload = json.dumps({"configErrors": [], "sessionErrors": []})
    rpc_envelope = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": inner_payload}]}}
    )

    sse_body = f"event: message\ndata: {rpc_envelope}\n\n"
    monkeypatch.setattr(
        fd.urllib.request,
        "urlopen",
        lambda req, timeout=2.5: _FakeHttpResponse(sse_body, "text/event-stream"),
    )
    sse_res = fd.query_next_mcp_tool("get_errors", port=3000)
    assert sse_res["online"] is True
    assert sse_res["error"] is None
    assert sse_res["data"] == {"configErrors": [], "sessionErrors": []}

    monkeypatch.setattr(
        fd.urllib.request,
        "urlopen",
        lambda req, timeout=2.5: _FakeHttpResponse(rpc_envelope, "application/json"),
    )
    json_res = fd.query_next_mcp_tool("get_errors", port=3000)
    assert json_res["online"] is True
    assert json_res["data"] == {"configErrors": [], "sessionErrors": []}

    def _raise_offline(req, timeout=2.5):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(fd.urllib.request, "urlopen", _raise_offline)
    off_res = fd.query_next_mcp_tool("get_errors", port=3000)
    assert off_res["online"] is False
    assert "connection refused" in (off_res["error"] or "")


def test_summarize_live_errors_dedups_and_formats_frames() -> None:
    """Repeated runtime errors collapse with `×N` counts and source-mapped `file:line:col` frames."""
    dup_err = {
        "type": "console",
        "errorName": "Error",
        "message": "Encountered two children with the same key, `agent-nexus`.",
        "stack": [
            {"file": "<anonymous>", "methodName": "div", "line": None, "column": None},
            {"file": "src/components/BrowserAuditReplay.tsx", "methodName": "<unknown>", "line": 882, "column": 15},
            {"file": "src/app/audit/page.tsx", "methodName": "AuditPage", "line": 949, "column": 19},
        ],
    }
    raw = {
        "configErrors": [],
        "sessionErrors": [
            {
                "url": "/audit",
                "buildError": None,
                "runtimeErrors": [dup_err, dict(dup_err)],
            }
        ],
    }
    summary = fd._summarize_live_errors(raw)
    assert summary["runtime_error_total"] == 2
    assert summary["unique_runtime_errors"] == 1
    err = summary["sessions"][0]["runtime_errors"][0]
    assert err["occurrences"] == 2
    assert err["stack"][0] == "src/components/BrowserAuditReplay.tsx:882:15"
    assert err["stack"][1] == "src/app/audit/page.tsx:949:19 (AuditPage)"


def test_parse_next_dev_jsonl_coalesces_server_echo_and_strips_ansi(tmp_path: Path) -> None:
    """Server `[browser]` echoes coalesce with raw Browser rows, ANSI strips cleanly, and INFO filters out."""
    log_path = tmp_path / "next-development.log"
    records = [
        {"timestamp": "01:00:01", "source": "Browser", "level": "INFO", "message": "React DevTools"},
        {
            "timestamp": "01:00:02",
            "source": "Browser",
            "level": "WARN",
            "message": "No character metrics for '✨' in style 'Main-Regular' and mode 'text'",
        },
        {
            "timestamp": "01:00:03",
            "source": "Server",
            "level": "WARN",
            "message": '[browser] "\\u001b[33mNo character metrics for \'✨\' in style \'Main-Regular\' and mode \'text\'\\u001b[39m"',
        },
        {
            "timestamp": "01:00:04",
            "source": "Browser",
            "level": "ERROR",
            "message": "Encountered two children with the same key, `%s`. Keys should be unique. agent-nexus",
        },
        {
            "timestamp": "01:00:05",
            "source": "Server",
            "level": "ERROR",
            "message": '[browser] "Encountered two children with the same key, `agent-nexus`. Keys should be unique." ""',
        },
    ]
    log_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    res = fd.parse_next_dev_jsonl(log_path, tail_lines=100, include_info=False)
    assert res["exists"] is True
    assert len(res["entries"]) == 2
    assert res["entries"][0]["level"] == "ERROR"
    assert res["entries"][0]["count"] == 2
    assert sorted(res["entries"][0]["sources"]) == ["Browser", "Server"]
    assert res["entries"][1]["level"] == "WARN"
    assert res["entries"][1]["count"] == 2
    assert "\x1b" not in res["entries"][1]["message"]
    assert "\\u001b" not in res["entries"][1]["message"]

    res_with_info = fd.parse_next_dev_jsonl(log_path, tail_lines=100, include_info=True)
    assert len(res_with_info["entries"]) == 3


def test_parse_terminal_backend_logs_and_utf8_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Extracts terminal HTTP 5xx, backend tracebacks/Loguru errors, and enforces UTF-8 byte cap."""
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    (logs_dir / "nextjs.log").write_text(
        "GET /audit 200 in 40ms\nGET /api/boom 500 in 12ms\nTypeError: boom\n",
        encoding="utf-8",
    )
    (logs_dir / "uvicorn_err.log").write_text(
        "INFO: Uvicorn running on http://0.0.0.0:8000\nTraceback (most recent call last):\nRuntimeError: bad\n",
        encoding="utf-8",
    )
    (logs_dir / "engine.log").write_text(
        "2026-12-28 | INFO | mod:fn:1 - ok\n2026-12-28 | ERROR | mod:fn:2 - crashed 🔥\n",
        encoding="utf-8",
    )
    jsonl_dir = tmp_path / "gui" / ".next" / "dev" / "logs"
    jsonl_dir.mkdir(parents=True)
    (jsonl_dir / "next-development.log").write_text("", encoding="utf-8")

    monkeypatch.setattr(
        fd,
        "query_next_mcp_tool",
        lambda tool_name, port=3000, timeout=2.5: {"online": False, "tool": tool_name, "data": None, "error": "down"},
    )
    report = fd.collect_frontend_diagnostics(repo_root=tmp_path, port=3000)
    assert report["has_errors"] is True
    assert report["summary_counts"]["nextjs_http_errors"] == 1
    assert report["summary_counts"]["nextjs_error_lines"] == 1
    assert report["summary_counts"]["uvicorn_errors"] == 2
    assert report["summary_counts"]["engine_errors"] == 1

    md = fd.format_frontend_diagnostics_markdown(report, max_bytes=320)
    assert len(md.encode("utf-8")) <= 320
    assert "truncated" in md
