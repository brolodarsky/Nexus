"""
test_unified_mcp_and_tools.py — Verification suite for the unified Nexus tool registry and FastMCP server.

Covers:
1. Exact 1:1 tool-name parity between `nexus.agent.graph.TOOLS` and `nexus.mcp.server.mcp`.
2. Absence of retired tools/modules (`run_shared_tool_cli`, `generate_podcast`, `medical_xml_parser`, `tool_catalog`).
3. Slimmed `@tool` schema + description character footprint (`< 20,000` chars across descriptions).
4. `stdio` JSON-RPC safety (`NEXUS_STDIO_MCP=1` routes Loguru to `stderr`, tool `print()` stays off `stdout`).
5. `mcp.call_tool(...)` and `mcp.read_resource("nexus://instructions/master")` execution.
6. Unit tests for newly promoted tools (`read_webpage`, `get_youtube_transcript`, `modify_emails`,
   `trash_emails`, `create_email_draft`, `send_self_email`, `render_resume_documents`, `ingest_phone_chat`).
"""
import asyncio
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from langchain_core.tools import tool

from nexus.agent.graph import TOOLS
from nexus.agent.runtime import CORE_TOOLS
from nexus.core import logger as logger_mod
from nexus.mcp.server import _register_langchain_tool, mcp
from nexus.shared_tools import shared as shared_mod


def test_unified_mcp_and_agent_tool_parity() -> None:
    """`FastMCP` and `NexusAgent` (`TOOLS`) expose the exact same 40 tools, with legacy splits removed."""
    agent_names = [t.name for t in TOOLS]
    mcp_tools = mcp._tool_manager.list_tools()
    mcp_names = [t.name for t in mcp_tools]

    assert len(CORE_TOOLS) == 39
    assert len(TOOLS) == 40
    assert agent_names == mcp_names

    # Retired tools/modules must not exist
    assert "run_shared_tool_cli" not in agent_names
    assert "export_agent_conversation" not in agent_names
    assert importlib.util.find_spec("nexus.core.tool_catalog") is None
    assert importlib.util.find_spec("nexus.shared_tools.generate_podcast") is None
    assert importlib.util.find_spec("nexus.shared_tools.medical_xml_parser") is None
    assert importlib.util.find_spec("nexus.shared_tools.export_conversation") is None

    # Newly promoted unified tools must all be present
    expected_promoted = {
        "read_webpage",
        "get_youtube_transcript",
        "modify_emails",
        "trash_emails",
        "create_email_draft",
        "send_self_email",
        "render_resume_documents",
        "ingest_phone_chat",
        "get_hitl_outcomes",
        "search_contacts",
        "create_contact",
        "update_contact",
        "inspect_pdf_form",
        "fill_pdf_form",
        "extract_media_audio",
        "archive_vault_asset",
        "run_browser_task",
    }
    assert expected_promoted <= set(agent_names)


def test_slimmed_tool_descriptions_budget() -> None:
    """All 40 unified tool descriptions stay compact (< 20,000 chars) after docstring slimming."""
    total_desc_chars = sum(len(t.description) for t in TOOLS)
    assert total_desc_chars < 20_000


def test_mcp_stdio_safety_and_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    """MCP wrappers redirect stray `print()` to stderr, route Loguru off stdout, honor session env, and serve Master Instructions."""
    from mcp.server.fastmcp import FastMCP
    from nexus.core.hitl_queue import get_hitl_execution_context

    assert "IDE agents with native filesystem tools" in (mcp.instructions or "")

    temp_mcp = FastMCP("test-stdio")

    @tool
    def noisy_tool(value: str) -> str:
        """Test tool that prints to stdout and inspects HITL execution context."""
        print("stray stdout noise")
        ctx = get_hitl_execution_context()
        return f"clean:{value}:{ctx.get('conversation_id')}"

    _register_langchain_tool(temp_mcp, noisy_tool)

    captured_stdout = io.StringIO()
    captured_stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdout", captured_stdout)
    monkeypatch.setattr(sys, "stderr", captured_stderr)

    result = asyncio.run(temp_mcp.call_tool("noisy_tool", {"value": "ok"}))
    assert captured_stdout.getvalue() == ""
    assert "stray stdout noise" in captured_stderr.getvalue()
    assert "clean:ok:mcp_session" in str(result)

    # Verify NEXUS_CONVERSATION_ID overrides the generic "mcp_session" fallback cleanly
    monkeypatch.setenv("NEXUS_CONVERSATION_ID", "agy-conv-42")
    env_result = asyncio.run(temp_mcp.call_tool("noisy_tool", {"value": "scoped"}))
    assert "clean:scoped:agy-conv-42" in str(env_result)
    monkeypatch.delenv("NEXUS_CONVERSATION_ID", raising=False)

    # Verify NEXUS_STDIO_MCP=1 switches Loguru console sink to stderr without crashing
    monkeypatch.setenv("NEXUS_STDIO_MCP", "1")
    logger_mod.setup_logger()
    try:
        logger_mod.logger.info("mcp stderr log check")
        assert captured_stdout.getvalue() == ""
    finally:
        monkeypatch.delenv("NEXUS_STDIO_MCP", raising=False)
        logger_mod.setup_logger()

    # Verify master instructions resource resolves non-empty hydrated Markdown without `{shared_tools}`
    resources = asyncio.run(mcp.read_resource("nexus://instructions/master"))
    rendered_text = "".join(getattr(part, "content", "") for part in resources)
    assert "Unified Tools" in rendered_text
    assert "{shared_tools}" not in rendered_text

    # Verify frontend diagnostics resource resolves cleanly off stdout without expanding TOOLS
    diag_resources = asyncio.run(mcp.read_resource("nexus://diagnostics/frontend"))
    diag_text = "".join(getattr(part, "content", "") for part in diag_resources)
    assert "# Nexus Frontend & Runtime Diagnostics" in diag_text
    assert captured_stdout.getvalue() == ""


def test_promoted_gmail_mutation_and_draft_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """`modify_emails`, `trash_emails`, and `create_email_draft` delegate cleanly with multi-account fallback."""
    from nexus.shared_tools import gmail_engine

    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["primary", "alt"])
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": f"svc:{account}")

    def fake_modify(message_id, add=None, remove=None, account="default", service=None):
        if account == "primary":
            raise RuntimeError("404 not on primary")
        return ["Receipts"]

    monkeypatch.setattr(gmail_engine, "modify_labels", fake_modify)
    monkeypatch.setattr(gmail_engine, "trash_message", lambda message_id, account="default", service=None: True)
    captured_draft_kwargs: dict = {}

    def fake_create_draft(**kwargs):
        captured_draft_kwargs.update(kwargs)
        return {"account": kwargs["account"], "draft_id": "d1", "message_id": "m1", "thread_id": "t1"}

    monkeypatch.setattr(gmail_engine, "create_draft", fake_create_draft)
    monkeypatch.setattr(
        gmail_engine,
        "send_self_email",
        lambda **kwargs: {
            "account": "williamvolodarsky@gmail.com",
            "to": "williamvolodarsky@gmail.com",
            "subject": kwargs["subject"],
            "message_id": "m_self_1",
            "thread_id": "t_self_1",
            "format": "html+text" if kwargs.get("render_markdown", True) else "text",
        },
    )

    mod_res = json.loads(
        shared_mod.modify_emails.invoke(
            {"message_ids": ["msg-1"], "add_labels": ["Receipts"], "remove_labels": ["INBOX"], "account": "all"}
        )
    )
    assert mod_res["errors"] == []
    assert mod_res["results"][0]["account"] == "alt"

    trash_res = json.loads(shared_mod.trash_emails.invoke({"message_ids": ["msg-1", "msg-1"], "account": "primary"}))
    assert len(trash_res["results"]) == 1
    assert trash_res["results"][0]["result"] is True

    draft_res = json.loads(
        shared_mod.create_email_draft.invoke(
            {
                "to": "a@example.com",
                "subject": "Hi",
                "body": "Body",
                "account": "primary",
                "attachments": ["/tmp/filled.pdf"],
            }
        )
    )
    assert draft_res["draft_id"] == "d1"
    assert captured_draft_kwargs["attachments"] == ["/tmp/filled.pdf"]

    self_res = json.loads(
        shared_mod.send_self_email.invoke(
            {"subject": "Radar", "body": "| A |\n|---|\n| B |", "render_markdown": True}
        )
    )
    assert self_res["to"] == "williamvolodarsky@gmail.com"
    assert self_res["message_id"] == "m_self_1"
    assert self_res["format"] == "html+text"


def test_promoted_resume_and_adb_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `render_resume_documents` and `ingest_phone_chat` SystemExit safety."""
    from nexus.shared_tools.resume_engine import service as resume_service
    from nexus.shared_tools import ingest_phone

    vault_dir = tmp_path / "Vault"
    (vault_dir / "0. Inbox").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", vault_dir)

    monkeypatch.setattr(
        resume_service,
        "render_documents",
        lambda file_paths, formats=None: {"success": True, "exit_code": 0, "results": [{"name": "Resume - Master"}]},
    )
    resume_out = json.loads(shared_mod.render_resume_documents.invoke({"file_paths": ["Resume - Master.md"]}))
    assert resume_out["success"] is True

    # Ensure check_device() calling sys.exit(1) is caught cleanly as an error string
    def fake_exit(device=None):
        raise SystemExit(1)

    monkeypatch.setattr(ingest_phone, "check_device", fake_exit)
    adb_out = shared_mod.ingest_phone_chat.invoke({"screens": 1})
    assert adb_out.startswith("Error: Android ADB capture failed (exit 1)")


def test_promoted_pdf_tools_delegate_and_catch_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """`inspect_pdf_form` and `fill_pdf_form` wrappers serialize JSON and catch errors cleanly."""
    from nexus.shared_tools import pdf_engine

    monkeypatch.setattr(pdf_engine, "inspect_pdf_form", lambda **kwargs: {"mode": "flat", "pdf": kwargs["pdf_path"]})
    monkeypatch.setattr(pdf_engine, "fill_pdf_form", lambda **kwargs: {"output_path": "out.pdf", "overlays_applied": 1})

    insp = json.loads(shared_mod.inspect_pdf_form.invoke({"pdf_path": "form.pdf"}))
    assert insp["mode"] == "flat"
    filled = json.loads(shared_mod.fill_pdf_form.invoke({"pdf_path": "form.pdf", "text_overlays": []}))
    assert filled["output_path"] == "out.pdf"

    def boom(**_kwargs):
        raise FileNotFoundError("no such pdf")

    monkeypatch.setattr(pdf_engine, "inspect_pdf_form", boom)
    err_out = json.loads(shared_mod.inspect_pdf_form.invoke({"pdf_path": "missing.pdf"}))
    assert "no such pdf" in err_out["error"]


def test_mcp_inline_byte_cap_and_overflow_cache_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Oversized MCP outputs cap strictly <= 9,500 B, preserve tail landmarks, and slice cleanly via `cache://mcp/*`."""
    from mcp.server.fastmcp import FastMCP
    from nexus.core import chats_db, conversation_cache, hitl_queue as hq
    from nexus.mcp.server import _cap_mcp_inline_output

    chats_db_path = tmp_path / "chats.db"
    hitl_db_path = tmp_path / "hitl.db"
    monkeypatch.setattr(chats_db, "DB_PATH", chats_db_path)
    monkeypatch.setattr(hq, "DB_PATH", hitl_db_path)
    chats_db.init_db()
    hq.init_db()
    monkeypatch.setenv("NEXUS_CONVERSATION_ID", "mcp-cap-conv")

    # 1. Short output passes through verbatim
    short_out = "Compact result under budget."
    assert _cap_mcp_inline_output("search_vault", short_out) == short_out

    # 2. Oversized 1-line JSON (>20 KB, simulating `fetch_emails`) pretty-formats into `cache://mcp/*` and caps <= 9,500 B
    emails = [
        {
            "id": f"email_{i}",
            "subject": f"Message {i}",
            "body": ("Long newsletter content. " * 25),
            "cache_key": f"cache://email/email_{i}",
        }
        for i in range(35)
    ]
    huge_json = json.dumps(emails)
    assert len(huge_json.encode("utf-8")) > 20_000

    temp_mcp = FastMCP("test-cap")

    @tool
    def fake_fetch_emails() -> str:
        """Return oversized single-line JSON."""
        return huge_json

    @tool
    def fake_read_browser_tabs() -> str:
        """Return oversized multi-tab Markdown."""
        sections = []
        for idx in range(1, 10):
            sections.append(
                f"## {idx}. [tab_id: {100 + idx}] Tab Title {idx}\n"
                f"- **Cache Key:** `cache://tab/tab-{idx}`\n\n"
                + ("Rendered tab content paragraph with dense table rows.\n" * 60)
            )
        return "\n".join(sections)

    _register_langchain_tool(temp_mcp, fake_fetch_emails)
    _register_langchain_tool(temp_mcp, fake_read_browser_tabs)

    res_json = asyncio.run(temp_mcp.call_tool("fake_fetch_emails", {}))
    capped_json = "".join(getattr(p, "text", "") for p in res_json[0]) if isinstance(res_json, tuple) else "".join(getattr(p, "text", "") for p in res_json)
    assert len(capped_json.encode("utf-8")) <= 9_500
    assert "[MCP Inline Cap:" in capped_json
    assert "cache://mcp/fake_fetch_emails-" in capped_json
    assert "Omitted Tail Landmarks:" in capped_json
    assert "cache://email/email_34" in capped_json

    # Extract overflow key and slice cleanly via real MCP `read_file`
    import re

    m_key = re.search(r"cache://mcp/fake_fetch_emails-[0-9a-f]{8}", capped_json)
    assert m_key is not None
    overflow_key = m_key.group(0)
    cached_json = conversation_cache.get_capture("mcp-cap-conv", overflow_key)
    assert cached_json is not None
    # Verify pretty-formatting made line-based slicing feasible (not 1 giant line)
    total_cached_lines = len(cached_json["content"].splitlines())
    assert total_cached_lines > 100

    res_slice = asyncio.run(
        mcp.call_tool(
            "read_file",
            {
                "file_path": overflow_key,
                "start_line": total_cached_lines - 10,
                "end_line": total_cached_lines,
            },
        )
    )
    slice_text = "".join(getattr(p, "text", "") for p in res_slice[0]) if isinstance(res_slice, tuple) else "".join(getattr(p, "text", "") for p in res_slice)
    assert "email_34" in slice_text

    # 3. Oversized multi-tab Markdown (>25 KB) caps <= 9,500 B and surfaces omitted tail tab headings & cache keys
    res_tabs = asyncio.run(temp_mcp.call_tool("fake_read_browser_tabs", {}))
    capped_tabs = "".join(getattr(p, "text", "") for p in res_tabs[0]) if isinstance(res_tabs, tuple) else "".join(getattr(p, "text", "") for p in res_tabs)
    assert len(capped_tabs.encode("utf-8")) <= 9_500
    assert "cache://mcp/fake_read_browser_tabs-" in capped_tabs
    assert "Omitted Tail Landmarks:" in capped_tabs
    assert "cache://tab/tab-9" in capped_tabs or "## 9." in capped_tabs

    # 4. Env var `NEXUS_MCP_MAX_INLINE_BYTES=0` disables capping cleanly
    monkeypatch.setenv("NEXUS_MCP_MAX_INLINE_BYTES", "0")
    assert _cap_mcp_inline_output("fake_fetch_emails", huge_json) == huge_json


# ── Stdio Hot-Reload Supervisor Tests (`src/nexus/mcp/supervisor.py`) ──────


def _write_mock_mcp_worker(worker_path: Path, version_path: Path) -> None:
    """Write a minimal pure-stdlib JSON-RPC stdio worker script that reads `VERSION` from `version_path`."""
    worker_code = f"""
import importlib.util
import json
import sys
from pathlib import Path

VERSION_FILE = Path({str(version_path)!r})

def load_version():
    spec = importlib.util.spec_from_file_location("mock_version_mod", VERSION_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.VERSION

# Fail immediately on boot if the watched module is broken (exercises rollback).
ACTIVE_VERSION = load_version()

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        send({{
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {{
                "protocolVersion": "2024-11-05",
                "capabilities": {{"tools": {{"listChanged": False}}, "resources": {{"listChanged": False}}}},
                "serverInfo": {{"name": "mock", "version": ACTIVE_VERSION}},
            }},
        }})
    elif method == "tools/call":
        args = (msg.get("params") or {{}}).get("arguments") or {{}}
        if args.get("crash"):
            sys.exit(1)
        send({{
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {{"version": ACTIVE_VERSION}},
        }})
"""
    worker_path.write_text(worker_code, encoding="utf-8")


def _bump_file_with_new_mtime(path: Path, content: str) -> None:
    """Write `content` and force a strictly newer `mtime_ns` so tests never flake on coarse FS clocks."""
    prev_ns = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(content, encoding="utf-8")
    now_ns = max(prev_ns + 2_000_000_000, path.stat().st_mtime_ns + 1_000_000_000)
    os.utime(path, ns=(now_ns, now_ns))


def _start_supervisor_pipes(worker_script: Path, watch_root: Path):
    """Launch `StdioHotReloadSupervisor` over `os.pipe()` streams with non-blocking queue reader."""
    import queue
    import threading
    from nexus.mcp.supervisor import StdioHotReloadSupervisor

    h2s_r, h2s_w = os.pipe()
    s2h_r, s2h_w = os.pipe()
    stdin_stream = os.fdopen(h2s_r, "rb", buffering=0)
    stdout_stream = os.fdopen(s2h_w, "wb", buffering=0)
    host_in = os.fdopen(h2s_w, "wb", buffering=0)
    host_out = os.fdopen(s2h_r, "rb", buffering=0)

    supervisor = StdioHotReloadSupervisor(
        worker_cmd=[sys.executable, str(worker_script)],
        watch_root=watch_root,
        stdin_stream=stdin_stream,
        stdout_stream=stdout_stream,
        handshake_timeout_s=10.0,
        poll_interval_s=0.0,  # Disable background thread so tests stay 100% deterministic.
    )
    sup_thread = threading.Thread(target=supervisor.run, daemon=True)
    sup_thread.start()

    rx_queue: "queue.Queue[dict]" = queue.Queue()

    def _reader():
        try:
            for raw in iter(host_out.readline, b""):
                if raw.strip():
                    rx_queue.put(json.loads(raw.decode("utf-8")))
        except OSError:
            pass

    rx_thread = threading.Thread(target=_reader, daemon=True)
    rx_thread.start()

    def send(payload: dict) -> None:
        host_in.write((json.dumps(payload) + "\n").encode("utf-8"))
        host_in.flush()

    def recv_next(timeout: float = 5.0) -> dict:
        return rx_queue.get(timeout=timeout)

    def recv_until_id(target_id, timeout: float = 8.0) -> tuple[dict, list[dict]]:
        seen: list[dict] = []
        import time

        deadline = time.monotonic() + timeout
        while True:
            rem = max(0.05, deadline - time.monotonic())
            msg = rx_queue.get(timeout=rem)
            if msg.get("id") == target_id:
                return msg, seen
            seen.append(msg)

    def close() -> None:
        for f in (host_in,):
            try:
                f.close()
            except OSError:
                pass
        sup_thread.join(timeout=5.0)
        for f in (stdin_stream, stdout_stream, host_out):
            try:
                f.close()
            except OSError:
                pass

    return send, recv_next, recv_until_id, close


def test_supervisor_source_fingerprint_filters_noise(tmp_path: Path) -> None:
    """Fingerprint tracks `.py`/`.js`/`.json`, ignores caches/DBs/node_modules, and scans `src/nexus` fast."""
    import time
    from nexus.mcp.supervisor import DEFAULT_WATCH_ROOT, compute_source_fingerprint

    py_file = tmp_path / "tool.py"
    _bump_file_with_new_mtime(py_file, "X = 1\n")
    fp1 = compute_source_fingerprint(tmp_path)

    # Ignored artifacts must not perturb the fingerprint
    pycache = tmp_path / "__pycache__"
    pycache.mkdir()
    (pycache / "tool.cpython-312.pyc").write_bytes(b"bytecode")
    node_mods = tmp_path / "node_modules" / "pkg"
    node_mods.mkdir(parents=True)
    (node_mods / "index.js").write_text("module.exports = {};\n", encoding="utf-8")
    (tmp_path / "hitl.db").write_bytes(b"sqlite")
    (tmp_path / "hitl.db-wal").write_bytes(b"wal")
    assert compute_source_fingerprint(tmp_path) == fp1

    # Tracked extensions (.py, .js, .json) must update the fingerprint
    js_file = tmp_path / "ext.js"
    _bump_file_with_new_mtime(js_file, "export const v = 1;\n")
    fp2 = compute_source_fingerprint(tmp_path)
    assert fp2 != fp1

    json_file = tmp_path / "manifest.json"
    _bump_file_with_new_mtime(json_file, '{"version": "1.0"}\n')
    fp3 = compute_source_fingerprint(tmp_path)
    assert fp3 != fp2

    t0 = time.perf_counter()
    live_fp = compute_source_fingerprint(DEFAULT_WATCH_ROOT)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert live_fp[0] > 0
    assert elapsed_ms < 500.0


def test_stdio_supervisor_hot_reload_and_failed_reload_rollback(tmp_path: Path) -> None:
    """Supervisor upgrades `listChanged`, reloads cleanly on edit, hides init probe, and rolls back broken edits."""
    watch_dir = tmp_path / "watched"
    watch_dir.mkdir()
    version_file = watch_dir / "version_mod.py"
    _bump_file_with_new_mtime(version_file, 'VERSION = "v1"\n')
    worker_script = tmp_path / "mock_worker.py"
    _write_mock_mcp_worker(worker_script, version_file)

    send, _recv_next, recv_until_id, close = _start_supervisor_pipes(worker_script, watch_dir)
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {}}})
        init_resp, init_extra = recv_until_id(1)
        assert init_extra == []
        caps = init_resp["result"]["capabilities"]
        assert caps["tools"]["listChanged"] is True
        assert caps["resources"]["listChanged"] is True
        assert init_resp["result"]["serverInfo"]["version"] == "v1"

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ver", "arguments": {}}})
        call_v1, extra_v1 = recv_until_id(2)
        assert extra_v1 == []
        assert call_v1["result"]["version"] == "v1"

        # Update watched source -> supervisor swaps to v2 and pushes list_changed notifications
        _bump_file_with_new_mtime(version_file, 'VERSION = "v2"\n')
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ver", "arguments": {}}})
        call_v2, extra_v2 = recv_until_id(3)
        assert call_v2["result"]["version"] == "v2"
        methods = [m.get("method") for m in extra_v2]
        assert "notifications/tools/list_changed" in methods
        assert "notifications/resources/list_changed" in methods
        assert all(m.get("id") != "__nexus_supervisor_init__" for m in extra_v2)

        # Introduce fatal boot error -> candidate fails, supervisor rolls back and keeps serving v2
        _bump_file_with_new_mtime(version_file, 'raise RuntimeError("boom on boot")\n')
        send({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ver", "arguments": {}}})
        call_after_fail, extra_fail = recv_until_id(4)
        assert call_after_fail["result"]["version"] == "v2"
        assert all(m.get("method") != "notifications/tools/list_changed" for m in extra_fail)
    finally:
        close()


def test_stdio_supervisor_recovers_from_unexpected_worker_crash(tmp_path: Path) -> None:
    """When a worker dies mid-request, supervisor emits `-32603` immediately and respawns on the next call."""
    watch_dir = tmp_path / "watched"
    watch_dir.mkdir()
    version_file = watch_dir / "version_mod.py"
    _bump_file_with_new_mtime(version_file, 'VERSION = "v1"\n')
    worker_script = tmp_path / "mock_worker.py"
    _write_mock_mcp_worker(worker_script, version_file)

    send, _recv_next, recv_until_id, close = _start_supervisor_pipes(worker_script, watch_dir)
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {}}})
        init_resp, _ = recv_until_id(1)
        assert init_resp["result"]["serverInfo"]["version"] == "v1"
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # Trigger mid-request crash; host must receive JSON-RPC -32603 instead of hanging forever
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ver", "arguments": {"crash": True}}})
        crash_resp, _ = recv_until_id(2)
        assert crash_resp["error"]["code"] == -32603

        # Next request automatically respawns a healthy worker
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ver", "arguments": {}}})
        recover_resp, _ = recv_until_id(3)
        assert recover_resp["result"]["version"] == "v1"
    finally:
        close()
