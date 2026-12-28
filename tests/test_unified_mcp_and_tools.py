"""
test_unified_mcp_and_tools.py — Verification suite for the unified Nexus tool registry and FastMCP server.

Covers:
1. Exact 1:1 tool-name parity between `nexus.agent.graph.TOOLS` and `nexus.mcp.server.mcp`.
2. Absence of retired tools/modules (`run_shared_tool_cli`, `generate_podcast`, `medical_xml_parser`, `tool_catalog`).
3. Slimmed `@tool` schema + description character footprint (`< 20,000` chars across descriptions).
4. `stdio` JSON-RPC safety (`NEXUS_STDIO_MCP=1` routes Loguru to `stderr`, tool `print()` stays off `stdout`).
5. `mcp.call_tool(...)` and `mcp.read_resource("nexus://instructions/master")` execution.
6. Unit tests for newly promoted tools (`read_webpage`, `get_youtube_transcript`, `modify_emails`,
   `trash_emails`, `create_email_draft`, `send_self_email`, `render_resume_documents`, `ingest_phone_chat`, `export_agent_conversation`).
"""
import asyncio
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from langchain_core.tools import tool

from nexus.agent.graph import TOOLS
from nexus.agent.runtime import CORE_TOOLS
from nexus.core import logger as logger_mod
from nexus.mcp.server import _register_langchain_tool, mcp
from nexus.shared_tools import shared as shared_mod


def test_unified_mcp_and_agent_tool_parity() -> None:
    """`FastMCP` and `NexusAgent` (`TOOLS`) expose the exact same 41 tools, with legacy splits removed."""
    agent_names = [t.name for t in TOOLS]
    mcp_tools = mcp._tool_manager.list_tools()
    mcp_names = [t.name for t in mcp_tools]

    assert len(CORE_TOOLS) == 40
    assert len(TOOLS) == 41
    assert agent_names == mcp_names

    # Retired tools/modules must not exist
    assert "run_shared_tool_cli" not in agent_names
    assert importlib.util.find_spec("nexus.core.tool_catalog") is None
    assert importlib.util.find_spec("nexus.shared_tools.generate_podcast") is None
    assert importlib.util.find_spec("nexus.shared_tools.medical_xml_parser") is None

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
        "export_agent_conversation",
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
    """All 41 unified tool descriptions stay compact (< 20,000 chars) after docstring slimming."""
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


def test_promoted_resume_adb_and_export_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `render_resume_documents`, `ingest_phone_chat` SystemExit safety, and `export_agent_conversation` Vault guard."""
    from nexus.shared_tools.resume_engine import service as resume_service
    from nexus.shared_tools import ingest_phone, export_conversation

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

    # Verify export_agent_conversation lists recent conversations and blocks path traversal outside Vault
    monkeypatch.setattr(
        export_conversation,
        "list_conversations",
        lambda limit=15: [{"id": "conv-123", "created_at": "2026-11-27", "messages": 4, "preview": "Test"}],
    )
    list_out = shared_mod.export_agent_conversation.invoke({"list_recent": True})
    assert "conv-123" in list_out

    monkeypatch.setattr(
        export_conversation,
        "load_conversation_source",
        lambda source="latest": ("Test Session", [SimpleNamespace(role="user", content="hi")], "local"),
    )
    monkeypatch.setattr(export_conversation, "coalesce_conversation_turns", lambda msgs: ["turn1"])
    monkeypatch.setattr(export_conversation, "format_turns_to_markdown", lambda **kwargs: "# Exported Transcript")

    traversal_out = shared_mod.export_agent_conversation.invoke(
        {"source": "latest", "output_note_path": "../../evil.md"}
    )
    assert "outside the Vault" in traversal_out

    ok_export = shared_mod.export_agent_conversation.invoke(
        {"source": "latest", "output_note_path": "0. Inbox/Exported.md"}
    )
    assert "Exported 1 steps" in ok_export
    assert (vault_dir / "0. Inbox" / "Exported.md").exists()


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
