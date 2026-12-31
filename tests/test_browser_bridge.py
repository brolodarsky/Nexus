"""
test_browser_bridge.py — Unit and integration tests for the Read-Only Nexus Browser Bridge.

Verifies:
1. Unified `FastMCP` server registration of browser bridge tools (`list_browser_tabs`, `read_browser_tabs`, `open_browser_tabs`, `fill_browser_form`).
2. Markdown formatting (`format_tabs_as_markdown`, `format_tab_reads_as_markdown`) for Chrome Tab Groups and tabs.
3. Active Chat & Floating Overlays parsing and formatting from live rendered DOM.
4. Standalone ephemeral WebSocket RPC loop (`_execute_via_ephemeral_ws`) with a simulated Chrome Extension client.
5. FastAPI `/api/browser` router (`/status`, `/tabs`, `/read`, `/ws`) end-to-end request/response correlation.
6. LangChain `@tool` wrappers (`list_browser_tabs`, `read_browser_tabs`) registration in `CORE_TOOLS`.
"""
import asyncio
import json
import os
from typing import Any, Dict
from unittest.mock import patch

# Ensure dummy API key is present when running in isolated git worktrees without `.env`
os.environ.setdefault("OPENAI_API_KEY", "test-key")

import pytest
from fastapi.testclient import TestClient
from websockets.asyncio.client import connect

from nexus.agent.runtime import CORE_TOOLS
from nexus.api.main import app
from nexus.api.routers import browser as browser_router
from nexus.mcp.server import mcp as nexus_mcp
from nexus.shared_tools import browser_bridge
from nexus.shared_tools.shared import (
    close_browser_tabs,
    fill_browser_form,
    list_browser_tabs,
    open_browser_tabs,
    read_browser_tabs,
)


def test_browser_tools_registered_in_mcp_server() -> None:
    """Ensure all five Chrome browser tools are exposed identically by the unified FastMCP server."""
    mcp_names = {t.name for t in nexus_mcp._tool_manager.list_tools()}
    assert {
        "list_browser_tabs",
        "read_browser_tabs",
        "open_browser_tabs",
        "close_browser_tabs",
        "fill_browser_form",
        "run_browser_task",
    } <= mcp_names


def test_browser_tools_bound_in_core_tools() -> None:
    """Ensure browser bridge tools and `get_directory_structure` (not duplicate alias) are bound in `CORE_TOOLS`."""
    tool_names = {t.name for t in CORE_TOOLS}
    assert "list_browser_tabs" in tool_names
    assert "read_browser_tabs" in tool_names
    assert "open_browser_tabs" in tool_names
    assert "close_browser_tabs" in tool_names
    assert "fill_browser_form" in tool_names
    assert "run_browser_task" in tool_names
    assert "get_directory_structure" in tool_names
    assert "get_vault_structure" not in tool_names


def test_format_tabs_as_markdown() -> None:
    """Verify Markdown rendering of Chrome Tab Groups and open tabs."""
    sample = {
        "ok": True,
        "data": {
            "total_open_tabs": 5,
            "matched_tabs": 2,
            "groups": [
                {
                    "group_id": 101,
                    "title": "Job Hunt",
                    "color": "blue",
                    "collapsed": False,
                    "tab_count": 2,
                }
            ],
            "tabs": [
                {
                    "tab_id": 42,
                    "title": "Senior AI Engineer - Acme",
                    "url": "https://boards.greenhouse.io/acme/jobs/123",
                    "active": True,
                    "group_id": 101,
                    "group_title": "Job Hunt",
                    "group_color": "blue",
                },
                {
                    "tab_id": 43,
                    "title": "Forward Deployed Engineer - Palantir",
                    "url": "https://linkedin.com/jobs/view/999",
                    "active": False,
                    "group_id": 101,
                    "group_title": "Job Hunt",
                    "group_color": "blue",
                },
            ],
        },
    }
    md = browser_bridge.format_tabs_as_markdown(sample)
    assert "# Chrome Browser Tabs (2 matched / 5 total open)" in md
    assert "**Job Hunt** (`color: blue`, `group_id: 101`) — 2 tab(s)" in md
    assert "`[tab_id: 42]`" in md
    assert "`[Group: Job Hunt (blue)]`" in md
    assert "**[ACTIVE]**" in md
    assert "Senior AI Engineer - Acme" in md


def test_format_tab_reads_as_markdown() -> None:
    """Verify Markdown rendering of extracted DOM content from tabs."""
    sample = {
        "ok": True,
        "data": {
            "requested_count": 2,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 42,
                    "title": "Senior AI Engineer - Acme",
                    "url": "https://boards.greenhouse.io/acme/jobs/123",
                    "group_title": "Job Hunt",
                    "group_color": "blue",
                    "ok": True,
                    "char_count": 128,
                    "truncated": False,
                    "markdown": "### Structured Schema (JobPosting)\n- **Company:** Acme\n\n## About the Role\nBuild LangGraph agents.",
                },
                {
                    "tab_id": 99,
                    "title": "Extensions",
                    "url": "chrome://extensions",
                    "group_title": None,
                    "group_color": None,
                    "ok": False,
                    "error": "Cannot extract DOM from restricted browser URL: chrome://extensions",
                },
            ],
        },
    }
    md = browser_bridge.format_tab_reads_as_markdown(sample)
    assert "1/2 tabs read successfully" in md
    assert "[tab_id: 42] Senior AI Engineer - Acme" in md
    assert "Build LangGraph agents." in md
    assert "❌ Error — Cannot extract DOM from restricted browser URL" in md


def test_format_tab_reads_with_active_chat_overlays() -> None:
    """Verify Markdown rendering of tab content with active chat & floating overlays."""
    sample = {
        "ok": True,
        "data": {
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 101,
                    "title": "Jane Doe | LinkedIn",
                    "url": "https://www.linkedin.com/in/janedoe/",
                    "group_title": "Recruiters",
                    "group_color": "purple",
                    "ok": True,
                    "char_count": 450,
                    "truncated": False,
                    "markdown": (
                        "# Jane Doe\nStaff Technical Recruiter at Acme\n\n"
                        "---\n## Active Chat & Floating Overlays\n\n"
                        "### Jane Doe\n"
                        "- **Sender:** Jane Doe (10:14 AM)\n"
                        "> Hi William, check out this role: [AI Engineer](https://jobs.example.com/123)\n\n"
                        "- **Sender:** William (10:20 AM)\n"
                        "> Thanks Jane, reviewing now!"
                    ),
                }
            ],
        },
    }
    md = browser_bridge.format_tab_reads_as_markdown(sample)
    assert "1/1 tabs read successfully" in md
    assert "[tab_id: 101] Jane Doe | LinkedIn" in md
    assert "**Chrome Tab Group:** Recruiters (purple)" in md
    assert "## Active Chat & Floating Overlays" in md
    assert "### Jane Doe" in md
    assert "- **Sender:** Jane Doe (10:14 AM)" in md
    assert "> Hi William, check out this role: [AI Engineer](https://jobs.example.com/123)" in md
    assert "- **Sender:** William (10:20 AM)" in md
    assert "> Thanks Jane, reviewing now!" in md


def test_browser_extension_active_overlay_dom_extraction() -> None:
    """Execute extractTabMarkdownReadOnly against a simulated DOM in Node.js to verify active overlay extraction."""
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js not available on system PATH; skipping JS DOM simulation test.")

    test_script_path = Path(__file__).resolve().parent / "test_browser_extension_dom.js"
    assert test_script_path.exists(), f"test_browser_extension_dom.js not found at {test_script_path}"

    proc = subprocess.run(
        [node_bin, str(test_script_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, f"Node script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    assert "All Node.js browser extension DOM tests passed successfully!" in proc.stdout


def test_ephemeral_ws_roundtrip() -> None:
    """Verify standalone ephemeral WebSocket server round-trip with a simulated Chrome Extension client."""

    async def _run_test() -> Dict[str, Any]:
        # Launch `_execute_via_ephemeral_ws` as a background task
        server_task = asyncio.create_task(
            browser_bridge._execute_via_ephemeral_ws(
                action="list_tabs",
                params={"group_name": "Job Hunt"},
                connect_timeout=3.0,
                response_timeout=3.0,
            )
        )
        # Give server 150ms to bind port 8765
        await asyncio.sleep(0.15)

        # Simulate the Chrome Extension connecting to ws://127.0.0.1:8765
        async with connect(f"ws://127.0.0.1:{browser_bridge.CLI_WS_PORT}/api/browser/ws") as ws:
            raw_cmd = await ws.recv()
            cmd = json.loads(raw_cmd)
            assert cmd["action"] == "list_tabs"
            assert cmd["params"]["group_name"] == "Job Hunt"

            await ws.send(
                json.dumps(
                    {
                        "type": "response",
                        "request_id": cmd["request_id"],
                        "ok": True,
                        "data": {
                            "total_open_tabs": 1,
                            "matched_tabs": 1,
                            "groups": [{"group_id": 7, "title": "Job Hunt", "color": "green", "tab_count": 1}],
                            "tabs": [{"tab_id": 10, "title": "Test JD", "url": "https://example.com/job", "group_title": "Job Hunt", "group_color": "green"}],
                        },
                    }
                )
            )

        return await server_task

    res = asyncio.run(_run_test())
    assert res["ok"] is True
    assert res["data"]["matched_tabs"] == 1
    assert res["data"]["tabs"][0]["title"] == "Test JD"


def test_langchain_tool_wrappers() -> None:
    """Verify `list_browser_tabs` and `read_browser_tabs` LangChain @tool wrappers."""
    mock_list = {
        "ok": True,
        "data": {
            "total_open_tabs": 1,
            "matched_tabs": 1,
            "groups": [{"group_id": 1, "title": "Jobs", "color": "cyan", "tab_count": 1}],
            "tabs": [{"tab_id": 55, "title": "AI Engineer", "url": "https://example.com", "group_title": "Jobs", "group_color": "cyan"}],
        },
    }
    mock_read = {
        "ok": True,
        "data": {
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 55,
                    "title": "AI Engineer",
                    "url": "https://example.com",
                    "group_title": "Jobs",
                    "group_color": "cyan",
                    "ok": True,
                    "char_count": 42,
                    "truncated": False,
                    "markdown": "# Job Description\nPython, LangGraph, FastAPI.",
                }
            ],
        },
    }
    with patch("nexus.shared_tools.browser_bridge.list_tabs", return_value=mock_list):
        out_list = list_browser_tabs.invoke({"group_name": "Jobs"})
        assert "`[tab_id: 55]`" in out_list
        assert "AI Engineer" in out_list

    with patch("nexus.shared_tools.browser_bridge.read_tabs", return_value=mock_read):
        out_read = read_browser_tabs.invoke({"tab_ids": [55]})
        assert "# Job Description" in out_read
        assert "Python, LangGraph, FastAPI." in out_read


def test_fastapi_browser_router_status_when_disconnected() -> None:
    """Verify `/api/browser/status` and 503 guard on `/api/browser/tabs` when extension is not connected."""
    client = TestClient(app)
    status_res = client.get("/api/browser/status")
    assert status_res.status_code == 200
    body = status_res.json()
    assert body["connected"] is False
    assert body["mode"] == "assisted_draft"

    tabs_res = client.get("/api/browser/tabs")
    assert tabs_res.status_code == 503
    assert "chrome://extensions" in tabs_res.json()["detail"]


def test_browser_router_loopback_guard() -> None:
    """Verify non-loopback peers are rejected with 403 on HTTP and 1008 on WebSocket."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    assert browser_router.is_loopback_host("127.0.0.1") is True
    assert browser_router.is_loopback_host("::1") is True
    assert browser_router.is_loopback_host("::ffff:127.0.0.1") is True
    assert browser_router.is_loopback_host("192.168.1.42") is False
    assert browser_router.is_loopback_host("100.64.0.10") is False
    assert browser_router.is_loopback_host(None) is False

    # Direct dependency check with a spoofed LAN peer
    lan_req = SimpleNamespace(client=SimpleNamespace(host="192.168.1.42"))
    with pytest.raises(HTTPException) as exc_info:
        browser_router.require_loopback_client(lan_req)
    assert exc_info.value.status_code == 403

    # ASGI-level TestClient check overriding client=("192.168.1.42", 54321)
    lan_client = TestClient(app, client=("192.168.1.42", 54321))
    assert lan_client.get("/api/browser/status").status_code == 403
    assert lan_client.post("/api/browser/open", json={"urls": ["https://example.com"]}).status_code == 403
    assert lan_client.post("/api/browser/close", json={"tab_ids": [1]}).status_code == 403
    assert lan_client.post("/api/browser/fill", json={"tab_id": 1, "fields": {"f0_1": "x"}}).status_code == 403

    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as ws_exc:
        with lan_client.websocket_connect("/api/browser/ws"):
            pass
    assert ws_exc.value.code == 1008


def test_open_tabs_and_fill_form_local_validation() -> None:
    """Verify pure-Python validation blocks unsafe schemes, empty payloads, and oversized batches."""
    bad_scheme = browser_bridge.open_tabs(["javascript:alert(1)"])
    assert bad_scheme["ok"] is False
    assert "http://" in bad_scheme["error"]

    bad_file = browser_bridge.open_tabs(["file:///C:/Windows/System32"])
    assert bad_file["ok"] is False

    too_many_urls = browser_bridge.open_tabs([f"https://example.com/{i}" for i in range(11)])
    assert too_many_urls["ok"] is False
    assert "10" in too_many_urls["error"]

    empty_fields = browser_bridge.fill_form(tab_id=42, fields={})
    assert empty_fields["ok"] is False

    too_many_fields = browser_bridge.fill_form(tab_id=42, fields={f"f0_{i}": "x" for i in range(51)})
    assert too_many_fields["ok"] is False
    assert "50" in too_many_fields["error"]


def test_ephemeral_ws_open_tabs_and_fill_form_roundtrip() -> None:
    """Verify ephemeral WS roundtrips for `open_tabs` and `fill_form` commands."""

    async def _run_command(action: str, params: Dict[str, Any], reply_data: Dict[str, Any]) -> Dict[str, Any]:
        server_task = asyncio.create_task(
            browser_bridge._execute_via_ephemeral_ws(
                action=action,
                params=params,
                connect_timeout=3.0,
                response_timeout=3.0,
            )
        )
        await asyncio.sleep(0.15)
        async with connect(f"ws://127.0.0.1:{browser_bridge.CLI_WS_PORT}/api/browser/ws") as ws:
            cmd = json.loads(await ws.recv())
            assert cmd["action"] == action
            await ws.send(
                json.dumps(
                    {
                        "type": "response",
                        "request_id": cmd["request_id"],
                        "ok": True,
                        "data": reply_data,
                    }
                )
            )
        return await server_task

    open_res = asyncio.run(
        _run_command(
            "open_tabs",
            {"urls": ["https://example.com/therapist-1"], "group_name": "Therapists", "group_color": "green"},
            {
                "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                "opened_count": 1,
                "group_id": 12,
                "group_title": "Therapists",
                "group_color": "green",
                "tabs": [{"tab_id": 77, "url": "https://example.com/therapist-1", "active": False}],
            },
        )
    )
    assert open_res["ok"] is True
    assert open_res["data"]["group_title"] == "Therapists"

    fill_res = asyncio.run(
        _run_command(
            "fill_form",
            {"tab_id": 77, "fields": {"f0_1": "William"}},
            {
                "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                "tab_id": 77,
                "title": "Contact Therapist",
                "url": "https://example.com/therapist-1",
                "filled_count": 1,
                "blocked_count": 0,
                "skipped_count": 0,
                "not_found_count": 0,
                "results": [{"ref": "f0_1", "status": "filled", "tag": "INPUT", "label": "Name", "new_value": "William"}],
            },
        )
    )
    assert fill_res["ok"] is True
    assert fill_res["data"]["filled_count"] == 1


def test_open_and_fill_langchain_tools_and_formatters() -> None:
    """Verify `read_browser_tabs(include_refs=True)`, `open_browser_tabs`, and `fill_browser_form` wrappers."""
    with patch(
        "nexus.shared_tools.browser_bridge.read_tabs",
        return_value={
            "ok": True,
            "data": {
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 55,
                        "title": "Intake",
                        "url": "https://example.com/intake",
                        "ok": True,
                        "char_count": 40,
                        "truncated": False,
                        "markdown": "`[Input (text, required): ref=f0_1, label=\"Name\"]`",
                    }
                ],
            },
        },
    ) as mock_read:
        out = read_browser_tabs.invoke({"tab_ids": [55], "include_refs": True})
        mock_read.assert_called_once_with(
            tab_ids=[55],
            group_name=None,
            query=None,
            active_only=False,
            max_chars=35000,
            include_refs=True,
        )
        assert "ref=f0_1" in out

    with patch(
        "nexus.shared_tools.browser_bridge.open_tabs",
        return_value={
            "ok": True,
            "data": {
                "opened_count": 2,
                "group_id": 9,
                "group_title": "Therapists",
                "group_color": "teal",
                "tabs": [
                    {"tab_id": 81, "url": "https://example.com/a", "active": True},
                    {"tab_id": 82, "url": "https://example.com/b", "active": False},
                ],
            },
        },
    ):
        open_out = open_browser_tabs.invoke(
            {"urls": ["https://example.com/a", "https://example.com/b"], "group_name": "Therapists"}
        )
        assert "Opened Chrome Tabs (2 tab(s))" in open_out
        assert "`[tab_id: 81]`" in open_out
        assert "Therapists" in open_out

    with patch(
        "nexus.shared_tools.browser_bridge.fill_form",
        return_value={
            "ok": True,
            "data": {
                "tab_id": 81,
                "title": "Provider Contact",
                "url": "https://example.com/a",
                "filled_count": 1,
                "blocked_count": 1,
                "skipped_count": 0,
                "not_found_count": 0,
                "results": [
                    {"ref": "f0_1", "status": "filled", "tag": "INPUT", "label": "Name", "new_value": "William"},
                    {"ref": "f0_2", "status": "blocked", "tag": "INPUT", "label": "SSN", "reason": "Sensitive field"},
                ],
            },
        },
    ):
        fill_out = fill_browser_form.invoke({"tab_id": 81, "fields": {"f0_1": "William", "f0_2": "000"}})
        assert "1 filled | 1 blocked" in fill_out
        assert "BLOCKED" in fill_out
        assert "submit manually" in fill_out


def test_format_tab_reads_version_drift_warning() -> None:
    """Emit stale-extension reload callout only when a mismatched bridge_version is reported."""
    base_tab = {
        "tab_id": 7,
        "title": "Luma Event",
        "url": "https://luma.com/abc",
        "ok": True,
        "char_count": 25,
        "truncated": False,
        "markdown": "## Your Info\nName",
    }

    stale_res = {
        "ok": True,
        "bridge_version": "1.0.0",
        "data": {"requested_count": 1, "succeeded_count": 1, "tabs": [base_tab]},
    }
    stale_md = browser_bridge.format_tab_reads_as_markdown(stale_res)
    assert "Stale Chrome Extension Detected" in stale_md
    assert "v1.0.0" in stale_md
    assert f"v{browser_bridge.EXPECTED_BRIDGE_VERSION}" in stale_md

    current_res = {
        "ok": True,
        "data": {
            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [base_tab],
        },
    }
    current_md = browser_bridge.format_tab_reads_as_markdown(current_res)
    assert "Stale Chrome Extension Detected" not in current_md

    omitted_res = {
        "ok": True,
        "data": {"requested_count": 1, "succeeded_count": 1, "tabs": [base_tab]},
    }
    omitted_md = browser_bridge.format_tab_reads_as_markdown(omitted_res)
    assert "Stale Chrome Extension Detected" not in omitted_md


def test_get_bridge_status_flags_update_required() -> None:
    """Verify `get_bridge_status()` sets `update_required` accurately from loaded version."""
    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value={
            "ok": True,
            "transport": "fastapi:8000",
            "data": {"bridge_version": "1.0.0", "tab_count": 4, "group_count": 0},
        },
    ):
        stale_status = browser_bridge.get_bridge_status()
        assert stale_status["connected"] is True
        assert stale_status["loaded_bridge_version"] == "1.0.0"
        assert stale_status["expected_bridge_version"] == browser_bridge.EXPECTED_BRIDGE_VERSION
        assert stale_status["update_required"] is True

    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value={
            "ok": True,
            "transport": "fastapi:8000",
            "data": {"bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION, "tab_count": 4, "group_count": 0},
        },
    ):
        fresh_status = browser_bridge.get_bridge_status()
        assert fresh_status["connected"] is True
        assert fresh_status["loaded_bridge_version"] == browser_bridge.EXPECTED_BRIDGE_VERSION
        assert fresh_status["update_required"] is False


def test_close_tabs_local_validation_and_deduplication() -> None:
    """Verify `validate_tab_ids` and `close_tabs` reject invalid payloads and deduplicate IDs."""
    assert browser_bridge.close_tabs([])["ok"] is False
    assert browser_bridge.close_tabs([True])["ok"] is False  # type: ignore[list-item]
    assert browser_bridge.close_tabs([0])["ok"] is False
    assert browser_bridge.close_tabs([-4])["ok"] is False

    too_many = browser_bridge.close_tabs(list(range(1, 22)))
    assert too_many["ok"] is False
    assert "20" in too_many["error"]

    # Duplicates collapse to unique IDs preserving order before dispatch
    deduped, err = browser_bridge.validate_tab_ids([12, 15, 12, 18])
    assert err is None
    assert deduped == [12, 15, 18]

    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value={"ok": True, "data": {"requested_count": 2, "closed_count": 2, "tabs": []}},
    ) as mock_dispatch:
        res = browser_bridge.close_tabs([12, 12, 15], allow_pinned=True)
        assert res["ok"] is True
        mock_dispatch.assert_called_once_with(
            action="close_tabs",
            params={"tab_ids": [12, 15], "allow_pinned": True},
            timeout=15.0,
        )


def test_ephemeral_ws_close_tabs_roundtrip() -> None:
    """Verify standalone ephemeral WebSocket roundtrip for `close_tabs`."""

    async def _run_close_cmd() -> Dict[str, Any]:
        server_task = asyncio.create_task(
            browser_bridge._execute_via_ephemeral_ws(
                action="close_tabs",
                params={"tab_ids": [42, 43], "allow_pinned": False},
                connect_timeout=3.0,
                response_timeout=3.0,
            )
        )
        await asyncio.sleep(0.15)
        async with connect(f"ws://127.0.0.1:{browser_bridge.CLI_WS_PORT}/api/browser/ws") as ws:
            cmd = json.loads(await ws.recv())
            assert cmd["action"] == "close_tabs"
            assert cmd["params"] == {"tab_ids": [42, 43], "allow_pinned": False}
            await ws.send(
                json.dumps(
                    {
                        "type": "response",
                        "request_id": cmd["request_id"],
                        "ok": True,
                        "data": {
                            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                            "requested_count": 2,
                            "closed_count": 1,
                            "skipped_count": 1,
                            "not_found_count": 0,
                            "error_count": 0,
                            "tabs": [
                                {"tab_id": 42, "status": "closed", "title": "Temp Job", "url": "https://example.com/1", "pinned": False},
                                {"tab_id": 43, "status": "skipped", "title": "Pinned Mail", "url": "https://mail.example.com", "pinned": True, "reason": "Tab is pinned (pass allow_pinned=True to close pinned tabs)."},
                            ],
                        },
                    }
                )
            )
        return await server_task

    res = asyncio.run(_run_close_cmd())
    assert res["ok"] is True
    assert res["data"]["closed_count"] == 1
    assert res["data"]["skipped_count"] == 1


def test_close_browser_tabs_tool_and_formatter() -> None:
    """Verify `close_browser_tabs` LangChain @tool wrapper and `format_close_tabs_as_markdown`."""
    mock_result = {
        "ok": True,
        "bridge_version": "1.2.0",
        "data": {
            "requested_count": 3,
            "closed_count": 1,
            "skipped_count": 1,
            "not_found_count": 1,
            "error_count": 0,
            "tabs": [
                {"tab_id": 11, "status": "closed", "title": "Example Docs", "url": "https://example.com/docs", "pinned": False},
                {"tab_id": 12, "status": "skipped", "title": "Pinned Inbox", "url": "https://mail.example.com", "pinned": True, "reason": "Tab is pinned (pass allow_pinned=True to close pinned tabs)."},
                {"tab_id": 99, "status": "not_found", "title": "", "url": "", "pinned": False, "error": "Tab not found or already closed."},
            ],
        },
    }
    with patch("nexus.shared_tools.browser_bridge.close_tabs", return_value=mock_result) as mock_close:
        out = close_browser_tabs.invoke({"tab_ids": [11, 12, 99], "allow_pinned": False})
        mock_close.assert_called_once_with(tab_ids=[11, 12, 99], allow_pinned=False)
        assert "# Closed Chrome Tabs (1/3 closed)" in out
        assert "1 closed | 1 skipped | 1 not found | 0 errors" in out
        assert "Stale Chrome Extension Detected" in out
        assert "`[tab_id: 11]`" in out
        assert "SKIPPED" in out
        assert "NOT FOUND" in out


def test_read_tabs_v14_validation_media_staging_and_cache_delta(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify v1.4.3 `navigate_url`/`scroll_direction` validation, `save_media` disk staging, and cache state deltas."""
    import base64

    assert browser_bridge.EXPECTED_BRIDGE_VERSION == "1.9.6"

    # Local parameter validation rejects unsafe navigate_url, invalid scroll_direction, and out-of-range scroll_passes
    bad_nav = browser_bridge.read_tabs(tab_ids=[1], navigate_url="javascript:alert(1)")
    assert bad_nav["ok"] is False
    bad_dir = browser_bridge.read_tabs(tab_ids=[1], scroll_direction="sideways")
    assert bad_dir["ok"] is False
    bad_passes = browser_bridge.read_tabs(tab_ids=[1], scroll_passes=25)
    assert bad_passes["ok"] is False

    media_root = tmp_path / "browser_media"
    monkeypatch.setattr(browser_bridge, "BROWSER_MEDIA_DIR", media_root)
    sample_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 128).decode("ascii")

    def make_dispatch_reply(text_body: str, with_media: bool = False) -> Dict[str, Any]:
        tab_entry: Dict[str, Any] = {
            "tab_id": 707,
            "title": "Google Messages",
            "url": "https://messages.google.com/web/conversations/abc123",
            "ok": True,
            "char_count": len(text_body),
            "truncated": False,
            "markdown": text_body,
            "page_status": "ok",
            "form_stats": {"total": 2, "filled": 1, "empty_required": 0},
            "viewport": {
                "container": "messages-thread",
                "scroll_top": 0,
                "scroll_height": 900,
                "client_height": 450,
                "scroll_percent": 0,
                "at_top": True,
                "at_bottom": False,
            },
            "click_outcome": {"found": True, "ref": "f0_1", "status": "clicked", "label": "Load more messages"},
        }
        if with_media:
            tab_entry["media_items"] = [
                {
                    "media_id": "media_1",
                    "kind": "image",
                    "mime_type": "image/png",
                    "byte_length": 136,
                    "alt": "TV screen",
                    "base64_data": sample_png_b64,
                }
            ]
        return {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {"bridge_version": "1.8.2", "requested_count": 1, "succeeded_count": 1, "tabs": [tab_entry]},
        }

    # 1. Initial read with save_media=True -> stages PNG on disk, strips base64_data, sets cache_delta='initial'
    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value=make_dispatch_reply("**[Kathleen]:** Here is the TV screen", with_media=True),
    ) as mock_disp:
        res1 = browser_bridge.read_tabs(
            tab_ids=[707],
            navigate_url="https://messages.google.com/web/conversations/abc123",
            scroll_direction="up",
            scroll_passes=2,
            click_ref="f0_1",
            save_media=True,
        )
        assert res1["ok"] is True
        sent_params = mock_disp.call_args.kwargs["params"]
        assert sent_params["navigate_url"] == "https://messages.google.com/web/conversations/abc123"
        assert sent_params["scroll_direction"] == "up"
        assert sent_params["scroll_passes"] == 2
        assert sent_params["click_ref"] == "f0_1"
        assert sent_params["save_media"] is True

        tab1 = res1["data"]["tabs"][0]
        assert tab1["cache_delta"] == "initial"
        assert "media_items" not in tab1
        assert len(tab1["saved_media"]) == 1
        staged_path = tab1["saved_media"][0]["path"]
        assert staged_path.endswith("01_media_1.png")
        assert "### Saved Media Attachments" in tab1["markdown"]

        md1 = browser_bridge.format_tab_reads_as_markdown(res1)
        assert "Initial capture | Page: OK | Forms: 1 filled, 0 empty required" in md1
        assert "0% (at top) on `messages-thread`" in md1
        assert "Clicked `f0_1` (Load more messages)" in md1
        assert "1 attachment(s) staged locally" in md1

    # 2. Identical re-read without media -> cache_delta == 'unchanged'
    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value=make_dispatch_reply("**[Kathleen]:** Here is the TV screen\n\n### Saved Media Attachments\n- `media_1` (image/png, 136 bytes) — \"TV screen\": `" + staged_path + "`", with_media=False),
    ):
        res2 = browser_bridge.read_tabs(tab_ids=[707])
        assert res2["data"]["tabs"][0]["cache_delta"] == "unchanged"
        assert "Unchanged since last read" in browser_bridge.format_tab_reads_as_markdown(res2)

    # 3. Updated message -> cache_delta == 'changed'
    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value=make_dispatch_reply("**[Kathleen]:** Fixed it!", with_media=False),
    ):
        res3 = browser_bridge.read_tabs(tab_ids=[707])
        assert res3["data"]["tabs"][0]["cache_delta"] == "changed"
        assert "Changed since last read" in browser_bridge.format_tab_reads_as_markdown(res3)

    # 4. LangChain @tool wrapper forwards new args cleanly
    with patch("nexus.shared_tools.browser_bridge.read_tabs", return_value={"ok": True, "data": {"requested_count": 0, "succeeded_count": 0, "tabs": []}}) as mock_tool_read:
        read_browser_tabs.invoke(
            {
                "tab_ids": [707],
                "scroll_direction": "up",
                "scroll_passes": 3,
                "save_media": True,
            }
        )
        mock_tool_read.assert_called_once_with(
            tab_ids=[707],
            group_name=None,
            query=None,
            active_only=False,
            max_chars=35000,
            include_refs=False,
            scroll_direction="up",
            scroll_passes=3,
            save_media=True,
        )


def test_fastapi_browser_read_forwards_v14_fields() -> None:
    """Verify `POST /api/browser/read` forwards `navigate_url`, `scroll_direction`, `scroll_passes`, `click_ref`, `save_media`, `selector`, and `text_filter`."""
    client = TestClient(app)
    with patch.object(
        browser_router.bridge_manager,
        "send_command",
        return_value={"bridge_version": "1.5.0", "requested_count": 1, "succeeded_count": 1, "tabs": []},
    ) as mock_send:
        resp = client.post(
            "/api/browser/read",
            json={
                "tab_ids": [12],
                "navigate_url": "https://messages.google.com/web/conversations/xyz",
                "scroll_direction": "up",
                "scroll_passes": 4,
                "click_ref": "f0_2",
                "save_media": True,
                "selector": "#main-calendar",
                "text_filter": "Tue - 12/15",
            },
        )
        assert resp.status_code == 200
        mock_send.assert_called_once()
        call_kwargs = mock_send.call_args.kwargs
        assert call_kwargs["action"] == "read_tabs"
        assert call_kwargs["timeout"] == 40.0
        assert call_kwargs["params"]["navigate_url"] == "https://messages.google.com/web/conversations/xyz"
        assert call_kwargs["params"]["scroll_direction"] == "up"
        assert call_kwargs["params"]["scroll_passes"] == 4
        assert call_kwargs["params"]["click_ref"] == "f0_2"
        assert call_kwargs["params"]["save_media"] is True
        assert call_kwargs["params"]["selector"] == "#main-calendar"
        assert call_kwargs["params"]["text_filter"] == "Tue - 12/15"


def test_read_tabs_slice_forwarding_formatting_and_cache_isolation() -> None:
    """Verify `selector`/`text_filter` forwarding, slice metadata rendering, and full-URL capture isolation."""
    from nexus.core import conversation_cache
    from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context

    # 1. LangChain @tool wrapper forwards selector & text_filter when provided
    with patch(
        "nexus.shared_tools.browser_bridge.read_tabs",
        return_value={"ok": True, "data": {"requested_count": 0, "succeeded_count": 0, "tabs": []}},
    ) as mock_tool_read:
        read_browser_tabs.invoke({"tab_ids": [99], "selector": "section.cal", "text_filter": "Tue - 12/15"})
        mock_tool_read.assert_called_once_with(
            tab_ids=[99],
            group_name=None,
            query=None,
            active_only=False,
            max_chars=35000,
            include_refs=False,
            selector="section.cal",
            text_filter="Tue - 12/15",
        )

    # 2. Full-page capture is preserved when a sliced read targets the same URL
    browser_bridge.reset_tab_full_baselines("conv-slice-test")
    tok = set_hitl_execution_context(conversation_id="conv-slice-test", thread_id="conv-slice-test")
    try:
        full_reply = {
            "ok": True,
            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "data": {
                "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 501,
                        "title": "Room Calendar",
                        "url": "https://cal.example.org/reserve-room/time",
                        "ok": True,
                        "char_count": 1200,
                        "truncated": False,
                        "markdown": "### Mon - 12/14\nAll rooms\n\n### Tue - 12/15\nRoom 201 Free",
                    }
                ],
            },
        }
        sliced_reply = {
            "ok": True,
            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "data": {
                "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 501,
                        "title": "Room Calendar",
                        "url": "https://cal.example.org/reserve-room/time",
                        "ok": True,
                        "char_count": 30,
                        "unfiltered_char_count": 1200,
                        "slice_filter": {"selector": None, "text_filter": "Tue - 12/15"},
                        "truncated": False,
                        "markdown": "### Tue - 12/15\nRoom 201 Free",
                    }
                ],
            },
        }

        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=full_reply):
            r_full = browser_bridge.read_tabs(tab_ids=[501])
            full_key = r_full["data"]["tabs"][0]["cache_key"]
            assert r_full["data"]["tabs"][0]["cache_delta"] == "initial"

        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=sliced_reply):
            r_slice_1 = browser_bridge.read_tabs(tab_ids=[501], text_filter="Tue - 12/15")
            slice_tab_1 = r_slice_1["data"]["tabs"][0]
            assert slice_tab_1["cache_key"] != full_key
            assert slice_tab_1["cache_delta"] == "sliced"

            md_slice = browser_bridge.format_tab_reads_as_markdown(r_slice_1)
            assert '**Slice Filter:** `text_filter="Tue - 12/15"`' in md_slice
            assert "30 chars (filtered from 1,200 chars)" in md_slice
            assert "Sliced view" in md_slice

        # Repeating the exact same slice returns 'unchanged', while full capture at raw URL stays intact
        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=json.loads(json.dumps(sliced_reply))):
            r_slice_2 = browser_bridge.read_tabs(tab_ids=[501], text_filter="Tue - 12/15")
            assert r_slice_2["data"]["tabs"][0]["cache_delta"] == "unchanged"

        full_stored = conversation_cache.get_capture("conv-slice-test", "https://cal.example.org/reserve-room/time")
        assert full_stored is not None
        assert "### Mon - 12/14" in full_stored["content"]
    finally:
        reset_hitl_execution_context(tok)
        browser_bridge.reset_tab_full_baselines("conv-slice-test")


def test_cache_delta_preserves_full_page_baseline_across_slices_and_spa_url_changes() -> None:
    """Verify slices return `sliced` without resetting baseline, and SPA pushState URL changes return `changed`."""
    from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context

    convo = "conv-spa-delta-test"
    browser_bridge.reset_tab_full_baselines(convo)
    tok = set_hitl_execution_context(conversation_id=convo, thread_id=convo)
    try:
        def _mk_reply(url: str, md: str, text_filter: str | None = None) -> dict[str, Any]:
            tab: dict[str, Any] = {
                "tab_id": 777,
                "title": "HiringCafe",
                "url": url,
                "ok": True,
                "char_count": len(md),
                "truncated": False,
                "markdown": md,
            }
            if text_filter:
                tab["slice_filter"] = {"selector": None, "text_filter": text_filter}
                tab["unfiltered_char_count"] = 42000
            return {
                "ok": True,
                "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                "data": {"bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION, "requested_count": 1, "succeeded_count": 1, "tabs": [tab]},
            }

        # Step 1: initial full read
        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=_mk_reply("https://hiringcafe.com/", "# Homepage\n4M jobs")):
            r1 = browser_bridge.read_tabs(tab_ids=[777])
            assert r1["data"]["tabs"][0]["cache_delta"] == "initial"

        # Step 2: text_filter slice on same tab -> `sliced` (does not clobber full-page baseline)
        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=_mk_reply("https://hiringcafe.com/", "AI Engineer card", "AI Engineer")):
            r2 = browser_bridge.read_tabs(tab_ids=[777], text_filter="AI Engineer")
            assert r2["data"]["tabs"][0]["cache_delta"] == "sliced"

        # Step 3: SPA pushState changed URL to `/classic?searchState=...` -> `changed` (NOT `initial`)
        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=_mk_reply("https://hiringcafe.com/classic?searchState=AI", "# Classic\n24k AI jobs")):
            r3 = browser_bridge.read_tabs(tab_ids=[777])
            assert r3["data"]["tabs"][0]["cache_delta"] == "changed"

        # Step 4: identical content at a different SPA URL still reports `unchanged` against tab baseline
        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=_mk_reply("https://hiringcafe.com/classic?searchState=AI&p=0", "# Classic\n24k AI jobs")):
            r4 = browser_bridge.read_tabs(tab_ids=[777])
            assert r4["data"]["tabs"][0]["cache_delta"] == "unchanged"
    finally:
        reset_hitl_execution_context(tok)
        browser_bridge.reset_tab_full_baselines(convo)


def test_version_drift_callout_deduplicated_per_conversation() -> None:
    """Emit stale-extension banner once per conversation, repeat for new conversations, and reset on reload/delete."""
    from nexus.core import chats_db
    from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context

    stale_read = {
        "ok": True,
        "bridge_version": "1.4.0",
        "data": {
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [{"tab_id": 1, "title": "Tab", "url": "https://example.com", "ok": True, "char_count": 4, "markdown": "Body"}],
        },
    }
    stale_open = {
        "ok": True,
        "bridge_version": "1.4.0",
        "data": {"opened_count": 1, "tabs": [{"tab_id": 2, "url": "https://example.com", "active": False}]},
    }
    stale_list = {
        "ok": True,
        "bridge_version": "1.4.0",
        "data": {"total_open_tabs": 1, "matched_tabs": 1, "groups": [], "tabs": [{"tab_id": 1, "title": "Tab", "url": "https://example.com"}]},
    }
    fresh_read = {
        "ok": True,
        "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
        "data": {
            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [{"tab_id": 1, "title": "Tab", "url": "https://example.com", "ok": True, "char_count": 4, "markdown": "Body"}],
        },
    }

    tok_a = set_hitl_execution_context(conversation_id="conv-drift-a", thread_id="conv-drift-a")
    try:
        # First call in conv-drift-a emits banner; subsequent calls across other formatters suppress it
        assert "Stale Chrome Extension Detected" in browser_bridge.format_tabs_as_markdown(stale_list)
        assert "Stale Chrome Extension Detected" not in browser_bridge.format_open_tabs_as_markdown(stale_open)
        assert "Stale Chrome Extension Detected" not in browser_bridge.format_tab_reads_as_markdown(stale_read)
    finally:
        reset_hitl_execution_context(tok_a)

    # Distinct conversation conv-drift-b emits the banner once independently
    tok_b = set_hitl_execution_context(conversation_id="conv-drift-b", thread_id="conv-drift-b")
    try:
        assert "Stale Chrome Extension Detected" in browser_bridge.format_tab_reads_as_markdown(stale_read)
        assert "Stale Chrome Extension Detected" not in browser_bridge.format_open_tabs_as_markdown(stale_open)
        # Reloading to EXPECTED_BRIDGE_VERSION clears the recorded marker so a subsequent downgrade alerts once again
        assert "Stale Chrome Extension Detected" not in browser_bridge.format_tab_reads_as_markdown(fresh_read)
        assert "Stale Chrome Extension Detected" in browser_bridge.format_tab_reads_as_markdown(stale_read)
    finally:
        reset_hitl_execution_context(tok_b)

    # Deleting conv-drift-a clears its recorded drift state cleanly
    chats_db.delete_conversation("conv-drift-a")
    tok_a2 = set_hitl_execution_context(conversation_id="conv-drift-a", thread_id="conv-drift-a")
    try:
        assert "Stale Chrome Extension Detected" in browser_bridge.format_tab_reads_as_markdown(stale_read)
    finally:
        reset_hitl_execution_context(tok_a2)


# ── v1.5.0 Multi-Profile Bridge Tests ────────────────────────────────────────


def test_multi_profile_status_live_rename_and_legacy_fallback() -> None:
    """Verify multi-profile registration, live label updates via hello, and legacy extension fallback ID."""
    import time

    browser_router.bridge_manager._sessions.clear()
    browser_router.bridge_manager._tab_profile_map.clear()
    client = TestClient(app)

    try:
        with client.websocket_connect("/api/browser/ws") as ws_bill, client.websocket_connect(
            "/api/browser/ws"
        ) as ws_mom, client.websocket_connect("/api/browser/ws") as ws_legacy:
            ws_bill.send_json(
                {
                    "type": "hello",
                    "bridge_version": "1.5.0",
                    "mode": "assisted_draft",
                    "profile_id": "11111111-1111-4111-8111-111111111111",
                    "profile_label": "Bill",
                    "tab_count": 3,
                    "group_count": 1,
                }
            )
            ws_mom.send_json(
                {
                    "type": "hello",
                    "bridge_version": "1.5.0",
                    "mode": "assisted_draft",
                    "profile_id": "22222222-2222-4222-8222-222222222222",
                    "profile_label": "Mom",
                    "tab_count": 2,
                    "group_count": 1,
                }
            )
            # Legacy extension omits profile_id -> auto-assigned `legacy-...` session ID
            ws_legacy.send_json(
                {
                    "type": "hello",
                    "bridge_version": "1.4.3",
                    "mode": "assisted_draft",
                    "tab_count": 1,
                    "group_count": 0,
                }
            )

            # Give portal loop a moment to process hello frames before querying status with ping=false
            time.sleep(0.05)
            status_res = client.get("/api/browser/status?ping=false")
            assert status_res.status_code == 200
            body = status_res.json()
            assert body["connected"] is True
            assert body["session_count"] == 3
            assert body["mode"] == "assisted_draft"
            assert "extension_dir" in body
            assert "metadata" in body
            labels = {s["profile_label"] for s in body["sessions"]}
            assert "Bill" in labels
            assert "Mom" in labels
            assert any(s["profile_id"].startswith("legacy-") for s in body["sessions"])

            # Live rename on Mom's open socket updates backend immediately
            ws_mom.send_json(
                {
                    "type": "hello",
                    "bridge_version": "1.5.0",
                    "mode": "assisted_draft",
                    "profile_id": "22222222-2222-4222-8222-222222222222",
                    "profile_label": "Mom (MEM Billing)",
                    "tab_count": 2,
                    "group_count": 1,
                }
            )
            time.sleep(0.05)
            updated_labels = {s["profile_label"] for s in client.get("/api/browser/status?ping=false").json()["sessions"]}
            assert "Mom (MEM Billing)" in updated_labels
            assert "Mom" not in updated_labels
    finally:
        browser_router.bridge_manager._sessions.clear()
        browser_router.bridge_manager._tab_profile_map.clear()


def test_multi_profile_fanout_autoroute_collision_and_disconnect_isolation() -> None:
    """Verify multi-profile `list_tabs` fan-out, `tab_id` auto-routing, 409 collisions, `open` default, and disconnect isolation."""

    async def _run_scenarios() -> None:
        from unittest.mock import AsyncMock

        mgr = browser_router.BrowserBridgeManager()

        class FakeWebSocket:
            def __init__(self, handler) -> None:
                self.sent_cmds: list[dict[str, Any]] = []
                self.closed = False
                self._handler = handler

            async def accept(self) -> None:
                return None

            async def close(self) -> None:
                self.closed = True

            async def send_json(self, payload: dict[str, Any]) -> None:
                self.sent_cmds.append(payload)
                await self._handler(self, payload)

        async def bill_handler(_ws: FakeWebSocket, payload: dict[str, Any]) -> None:
            action = payload["action"]
            req_id = payload["request_id"]
            p = payload.get("params") or {}
            if action == "list_tabs":
                sess = mgr._sessions["bill-uuid-1111"]
                fut = sess.pending_requests.pop(req_id, None)
                if fut and not fut.done():
                    fut.set_result(
                        {
                            "type": "response",
                            "request_id": req_id,
                            "ok": True,
                            "data": {
                                "bridge_version": "1.5.0",
                                "total_open_tabs": 2,
                                "matched_tabs": 2,
                                "groups": [{"group_id": 1, "title": "Career", "color": "blue", "tab_count": 1}],
                                "tabs": [
                                    {"tab_id": 10, "title": "LinkedIn", "url": "https://linkedin.com", "active": True, "group_title": "Career", "group_color": "blue"},
                                    {"tab_id": 42, "title": "Bill Gmail", "url": "https://mail.google.com", "active": False},
                                ],
                            },
                        }
                    )
            elif action == "read_tabs":
                sess = mgr._sessions["bill-uuid-1111"]
                fut = sess.pending_requests.pop(req_id, None)
                if fut and not fut.done():
                    tids = p.get("tab_ids") or [10]
                    fut.set_result(
                        {
                            "type": "response",
                            "request_id": req_id,
                            "ok": True,
                            "data": {
                                "bridge_version": "1.5.0",
                                "requested_count": len(tids),
                                "succeeded_count": len(tids),
                                "tabs": [
                                    {"tab_id": tid, "title": f"Bill Tab {tid}", "url": f"https://bill.example/{tid}", "ok": True, "char_count": 12, "markdown": f"Bill body {tid}"}
                                    for tid in tids
                                ],
                            },
                        }
                    )
            elif action == "open_tabs":
                sess = mgr._sessions["bill-uuid-1111"]
                fut = sess.pending_requests.pop(req_id, None)
                if fut and not fut.done():
                    fut.set_result(
                        {
                            "type": "response",
                            "request_id": req_id,
                            "ok": True,
                            "data": {
                                "bridge_version": "1.5.0",
                                "opened_count": len(p["urls"]),
                                "tabs": [{"tab_id": 100 + i, "url": u, "active": False} for i, u in enumerate(p["urls"])],
                            },
                        }
                    )

        async def mom_handler(_ws: FakeWebSocket, payload: dict[str, Any]) -> None:
            action = payload["action"]
            req_id = payload["request_id"]
            p = payload.get("params") or {}
            sess = mgr._sessions["mom-uuid-2222"]
            fut = sess.pending_requests.pop(req_id, None)
            if not fut or fut.done():
                return
            if action == "list_tabs":
                fut.set_result(
                    {
                        "type": "response",
                        "request_id": req_id,
                        "ok": True,
                        "data": {
                            "bridge_version": "1.5.0",
                            "total_open_tabs": 2,
                            "matched_tabs": 2,
                            "groups": [{"group_id": 9, "title": "MEM Billing", "color": "green", "tab_count": 2}],
                            "tabs": [
                                {"tab_id": 20, "title": "Availity Portal", "url": "https://apps.availity.com", "active": True, "group_title": "MEM Billing", "group_color": "green"},
                                {"tab_id": 42, "title": "CAQH ProView", "url": "https://proview.caqh.org", "active": False, "group_title": "MEM Billing", "group_color": "green"},
                            ],
                        },
                    }
                )
            elif action == "read_tabs":
                tids = p.get("tab_ids") or [20]
                fut.set_result(
                    {
                        "type": "response",
                        "request_id": req_id,
                        "ok": True,
                        "data": {
                            "bridge_version": "1.5.0",
                            "requested_count": len(tids),
                            "succeeded_count": len(tids),
                            "tabs": [
                                {"tab_id": tid, "title": f"Mom Tab {tid}", "url": f"https://mom.example/{tid}", "ok": True, "char_count": 11, "markdown": f"Mom body {tid}"}
                                for tid in tids
                            ],
                        },
                    }
                )
            elif action == "close_tabs":
                tids = p.get("tab_ids") or []
                fut.set_result(
                    {
                        "type": "response",
                        "request_id": req_id,
                        "ok": True,
                        "data": {
                            "bridge_version": "1.5.0",
                            "requested_count": len(tids),
                            "closed_count": len(tids),
                            "skipped_count": 0,
                            "not_found_count": 0,
                            "error_count": 0,
                            "tabs": [{"tab_id": tid, "status": "closed", "title": f"Mom {tid}", "url": "https://mom.example", "pinned": False} for tid in tids],
                        },
                    }
                )
            elif action == "fill_form":
                fut.set_result(
                    {
                        "type": "response",
                        "request_id": req_id,
                        "ok": True,
                        "data": {
                            "bridge_version": "1.5.0",
                            "tab_id": p["tab_id"],
                            "title": "Availity",
                            "url": "https://apps.availity.com",
                            "filled_count": 1,
                            "blocked_count": 0,
                            "skipped_count": 0,
                            "not_found_count": 0,
                            "results": [{"ref": "f0_1", "status": "filled", "label": "NPI", "new_value": "1801817374"}],
                        },
                    }
                )
            elif action == "open_tabs":
                fut.set_result(
                    {
                        "type": "response",
                        "request_id": req_id,
                        "ok": True,
                        "data": {
                            "bridge_version": "1.5.0",
                            "opened_count": len(p["urls"]),
                            "tabs": [{"tab_id": 200 + i, "url": u, "active": False} for i, u in enumerate(p["urls"])],
                        },
                    }
                )

        ws_bill = FakeWebSocket(bill_handler)
        ws_mom = FakeWebSocket(mom_handler)
        mgr._sessions["bill-uuid-1111"] = browser_router.BrowserSession(
            profile_id="bill-uuid-1111",
            profile_label="Bill",
            websocket=ws_bill,  # type: ignore[arg-type]
            bridge_version="1.5.0",
            connected_at=100.0,
            last_seen_at=100.0,
        )
        mgr._sessions["mom-uuid-2222"] = browser_router.BrowserSession(
            profile_id="mom-uuid-2222",
            profile_label="Mom",
            websocket=ws_mom,  # type: ignore[arg-type]
            bridge_version="1.5.0",
            connected_at=101.0,
            last_seen_at=105.0,
        )

        # 1. Explicit `read_tabs` BEFORE `list_tabs`: auto-refreshes tab map and routes tab 10->Bill, tab 20->Mom concurrently!
        auto_read = await mgr.send_command("read_tabs", {"tab_ids": [10, 20]})
        assert auto_read["requested_count"] == 2
        assert auto_read["succeeded_count"] == 2
        assert [t["profile_label"] for t in auto_read["tabs"]] == ["Bill", "Mom"]
        assert auto_read["tabs"][0]["markdown"] == "Bill body 10"
        assert auto_read["tabs"][1]["markdown"] == "Mom body 20"

        # 2. Duplicate tab_id=42 across BOTH profiles returns 409 asking caller to pass `profile`
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_409:
            await mgr.send_command("read_tabs", {"tab_ids": [42]})
        assert exc_409.value.status_code == 409
        assert "Bill" in exc_409.value.detail
        assert "Mom" in exc_409.value.detail

        # Passing `profile="mom"` (case-insensitive) resolves collision cleanly
        mom_42 = await mgr.send_command("read_tabs", {"tab_ids": [42]}, profile="mom")
        assert mom_42["profile_label"] == "Mom"
        assert mom_42["tabs"][0]["markdown"] == "Mom body 42"

        # 3. `list_tabs` fan-out attaches profile_id/profile_label and returns `profiles` summary
        listed = await mgr.send_command("list_tabs", {})
        assert listed["total_open_tabs"] == 4
        assert len(listed["profiles"]) == 2
        assert all("profile_label" in t for t in listed["tabs"])
        assert all("profile_label" in g for g in listed["groups"])

        # Unmatched profile -> 404 listing available profiles
        with pytest.raises(HTTPException) as exc_404:
            await mgr.send_command("list_tabs", {}, profile="Nonexistent")
        assert exc_404.value.status_code == 404
        assert "Bill" in exc_404.value.detail
        assert "Mom" in exc_404.value.detail

        # 4. `fill_form` and `close_tabs` auto-route tab 20 strictly to Mom
        fill_res = await mgr.send_command("fill_form", {"tab_id": 20, "fields": {"f0_1": "1801817374"}})
        assert fill_res["profile_label"] == "Mom"
        assert fill_res["filled_count"] == 1

        close_res = await mgr.send_command("close_tabs", {"tab_ids": [20], "allow_pinned": False})
        assert close_res["closed_count"] == 1
        assert close_res["tabs"][0]["profile_label"] == "Mom"
        # Closing tab 20 removes Mom from `_tab_profile_map[20]`
        assert 20 not in mgr._tab_profile_map

        # 5. `open_tabs` with explicit profile vs deterministic fallback
        opened_bill = await mgr.send_command("open_tabs", {"urls": ["https://example.com"]}, profile="Bill")
        assert opened_bill["profile_label"] == "Bill"
        assert opened_bill.get("defaulted_profile") is not True

        opened_default = await mgr.send_command("open_tabs", {"urls": ["https://example.com/default"]})
        assert opened_default["profile_label"] == "Mom"  # most recently active (last_seen_at=105.0)
        assert opened_default["defaulted_profile"] is True

        # 6. Disconnect isolation: failing Bill's in-flight future does NOT fail Mom's concurrent future
        loop = asyncio.get_running_loop()
        bill_sess = mgr._sessions["bill-uuid-1111"]
        mom_sess = mgr._sessions["mom-uuid-2222"]
        bill_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        mom_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        bill_sess.pending_requests["req-bill"] = bill_fut
        mom_sess.pending_requests["req-mom"] = mom_fut

        # Simulate Bill disconnecting while Mom stays healthy
        mgr._sessions.pop("bill-uuid-1111", None)
        mgr._remove_profile_from_tab_map("bill-uuid-1111")
        for f in list(bill_sess.pending_requests.values()):
            if not f.done():
                f.set_exception(RuntimeError("Bill disconnected"))
        bill_sess.pending_requests.clear()

        assert bill_fut.done()
        with pytest.raises(RuntimeError):
            bill_fut.result()
        assert not mom_fut.done()
        mom_fut.set_result({"ok": True, "data": {"ok": True}})
        assert (await mom_fut)["ok"] is True

    asyncio.run(_run_scenarios())


def test_ephemeral_ws_multi_profile_routing() -> None:
    """Verify standalone `_execute_via_ephemeral_ws` supports multi-profile fan-out and `--profile` targeting."""

    async def _run_multi_standalone() -> tuple[Dict[str, Any], Dict[str, Any]]:
        async def sim_client(pid: str, label: str, tab_id: int, title: str, stop_evt: asyncio.Event) -> None:
            async with connect(f"ws://127.0.0.1:{browser_bridge.CLI_WS_PORT}/api/browser/ws") as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "hello",
                            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                            "mode": "assisted_draft",
                            "profile_id": pid,
                            "profile_label": label,
                            "tab_count": 1,
                            "group_count": 0,
                        }
                    )
                )
                while not stop_evt.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.25)
                    except asyncio.TimeoutError:
                        continue
                    except Exception:
                        break
                    cmd = json.loads(raw)
                    await ws.send(
                        json.dumps(
                            {
                                "type": "response",
                                "request_id": cmd["request_id"],
                                "ok": True,
                                "data": {
                                    "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                                    "profile_id": pid,
                                    "profile_label": label,
                                    "total_open_tabs": 1,
                                    "matched_tabs": 1,
                                    "groups": [],
                                    "tabs": [
                                        {
                                            "tab_id": tab_id,
                                            "title": title,
                                            "url": f"https://{label.lower()}.example",
                                            "profile_id": pid,
                                            "profile_label": label,
                                        }
                                    ],
                                },
                            }
                        )
                    )
                    break

        # 1. Fan-out list_tabs collects both Bill and Mom
        stop1 = asyncio.Event()
        srv_task = asyncio.create_task(
            browser_bridge._execute_via_ephemeral_ws(
                action="list_tabs",
                params={},
                connect_timeout=3.0,
                response_timeout=3.0,
                multi_profile_wait=0.25,
            )
        )
        await asyncio.sleep(0.1)
        c1 = asyncio.create_task(sim_client("pid-bill-1", "Bill", 11, "Bill Tab", stop1))
        c2 = asyncio.create_task(sim_client("pid-mom-2", "Mom", 22, "Availity", stop1))
        fanout_res = await srv_task
        stop1.set()
        await asyncio.gather(c1, c2, return_exceptions=True)

        # 2. Targeted profile="Mom" ignores Bill and dispatches strictly to Mom
        stop2 = asyncio.Event()
        srv_task2 = asyncio.create_task(
            browser_bridge._execute_via_ephemeral_ws(
                action="list_tabs",
                params={},
                connect_timeout=3.0,
                response_timeout=3.0,
                profile="mom",
                multi_profile_wait=0.25,
            )
        )
        await asyncio.sleep(0.1)
        c3 = asyncio.create_task(sim_client("pid-bill-1", "Bill", 11, "Bill Tab", stop2))
        c4 = asyncio.create_task(sim_client("pid-mom-2", "Mom", 22, "Availity", stop2))
        mom_only_res = await srv_task2
        stop2.set()
        await asyncio.gather(c3, c4, return_exceptions=True)

        return fanout_res, mom_only_res

    fanout_res, mom_only_res = asyncio.run(_run_multi_standalone())
    assert fanout_res["ok"] is True
    assert fanout_res["data"]["matched_tabs"] == 2
    assert {t["profile_label"] for t in fanout_res["data"]["tabs"]} == {"Bill", "Mom"}
    assert len(fanout_res["data"]["profiles"]) == 2

    assert mom_only_res["ok"] is True
    assert mom_only_res["data"]["profile_label"] == "Mom"
    assert [t["title"] for t in mom_only_res["data"]["tabs"]] == ["Availity"]


def test_multi_profile_formatters_drift_and_tool_forwarding() -> None:
    """Verify multi-profile Markdown formatters, per-profile drift detection, and `profile` tool plumbing."""
    # 1. `format_tabs_as_markdown` renders Chrome Profiles summary + [Profile: ...] tags
    tabs_payload = {
        "ok": True,
        "data": {
            "bridge_version": "1.5.0",
            "total_open_tabs": 2,
            "matched_tabs": 2,
            "profiles": [
                {"profile_id": "11111111-aaa", "profile_label": "Bill", "bridge_version": "1.5.0", "matched_tabs": 1, "total_open_tabs": 1, "group_count": 0, "ok": True},
                {"profile_id": "22222222-bbb", "profile_label": "Mom", "bridge_version": "1.4.3", "matched_tabs": 1, "total_open_tabs": 1, "group_count": 1, "ok": True},
            ],
            "groups": [
                {"group_id": 9, "title": "MEM Billing", "color": "green", "tab_count": 1, "profile_id": "22222222-bbb", "profile_label": "Mom"}
            ],
            "tabs": [
                {"tab_id": 10, "title": "Nexus", "url": "http://localhost:3000", "active": True, "profile_id": "11111111-aaa", "profile_label": "Bill"},
                {"tab_id": 20, "title": "Availity", "url": "https://apps.availity.com", "active": False, "group_title": "MEM Billing", "group_color": "green", "profile_id": "22222222-bbb", "profile_label": "Mom"},
            ],
        },
    }
    from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context

    tok = set_hitl_execution_context(conversation_id="conv-multi-prof-fmt", thread_id="conv-multi-prof-fmt")
    try:
        md = browser_bridge.format_tabs_as_markdown(tabs_payload)
        assert "**Chrome Profiles:**" in md
        assert "**Bill**" in md and "**Mom**" in md
        assert "`[Profile: Mom]`" in md
        assert "`[Profile: Bill]`" in md
        # Stale profile Mom (1.4.3) triggers drift callout even while Bill is 1.5.0
        assert "Stale Chrome Extension Detected" in md
        assert "Mom (`v1.4.3`)" in md
    finally:
        reset_hitl_execution_context(tok)

    # 2. `format_open_tabs_as_markdown` & `format_fill_form_as_markdown` surface profile label
    open_md = browser_bridge.format_open_tabs_as_markdown(
        {
            "ok": True,
            "data": {
                "profile_id": "22222222-bbb",
                "profile_label": "Mom",
                "defaulted_profile": True,
                "opened_count": 1,
                "tabs": [{"tab_id": 77, "url": "https://apps.availity.com", "active": False, "profile_label": "Mom"}],
            },
        }
    )
    assert "**Chrome Profile:** Mom (`22222222`)" in open_md
    assert "defaulted from multiple profiles" in open_md

    fill_md = browser_bridge.format_fill_form_as_markdown(
        {
            "ok": True,
            "data": {
                "profile_id": "22222222-bbb",
                "profile_label": "Mom",
                "tab_id": 77,
                "title": "Availity",
                "url": "https://apps.availity.com",
                "filled_count": 1,
                "blocked_count": 0,
                "skipped_count": 0,
                "not_found_count": 0,
                "results": [{"ref": "f0_1", "status": "filled", "label": "NPI", "new_value": "1801817374"}],
            },
        }
    )
    assert "**Chrome Profile:** Mom (`22222222`)" in fill_md

    # 3. All 5 LangChain @tool wrappers forward explicit `profile="Mom"`
    with patch("nexus.shared_tools.browser_bridge.list_tabs", return_value={"ok": True, "data": {"tabs": [], "groups": []}}) as m_list:
        list_browser_tabs.invoke({"profile": "Mom"})
        m_list.assert_called_once_with(group_name=None, query=None, active_only=False, profile="Mom")

    with patch("nexus.shared_tools.browser_bridge.read_tabs", return_value={"ok": True, "data": {"tabs": []}}) as m_read:
        read_browser_tabs.invoke({"tab_ids": [20], "profile": "Mom"})
        m_read.assert_called_once_with(tab_ids=[20], group_name=None, query=None, active_only=False, max_chars=35000, include_refs=False, profile="Mom")

    with patch("nexus.shared_tools.browser_bridge.open_tabs", return_value={"ok": True, "data": {"tabs": []}}) as m_open:
        open_browser_tabs.invoke({"urls": ["https://example.com"], "profile": "Mom"})
        m_open.assert_called_once_with(urls=["https://example.com"], group_name=None, group_color="blue", activate_first=False, profile="Mom")

    with patch("nexus.shared_tools.browser_bridge.close_tabs", return_value={"ok": True, "data": {"tabs": []}}) as m_close:
        close_browser_tabs.invoke({"tab_ids": [20], "profile": "Mom"})
        m_close.assert_called_once_with(tab_ids=[20], allow_pinned=False, profile="Mom")

    with patch("nexus.shared_tools.browser_bridge.fill_form", return_value={"ok": True, "data": {"tab_id": 20, "results": []}}) as m_fill:
        fill_browser_form.invoke({"tab_id": 20, "fields": {"f0_1": "x"}, "profile": "Mom"})
        m_fill.assert_called_once_with(tab_id=20, fields={"f0_1": "x"}, profile="Mom")


def test_multi_profile_fastapi_routes_ambiguity_reconnect_filter_fanout_and_cache() -> None:
    """Verify FastAPI `/tabs`/`/open`/`/close`/`/fill` profile forwarding, 400 ambiguity, reconnect race guard, filter fan-out, and cache isolation."""
    from fastapi import HTTPException
    from nexus.core import conversation_cache
    from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context

    # 1. FastAPI routes forward `profile` to `bridge_manager.send_command`
    client = TestClient(app)
    with patch.object(
        browser_router.bridge_manager,
        "send_command",
        return_value={"bridge_version": "1.5.0", "tabs": [], "groups": [], "profiles": []},
    ) as mock_send:
        assert client.get("/api/browser/tabs", params={"profile": "Mom", "group_name": "Billing"}).status_code == 200
        assert mock_send.call_args.kwargs["profile"] == "Mom"

        assert client.post("/api/browser/open", json={"urls": ["https://apps.availity.com"], "profile": "Mom"}).status_code == 200
        assert mock_send.call_args.kwargs["profile"] == "Mom"

        assert client.post("/api/browser/close", json={"tab_ids": [20], "profile": "Mom"}).status_code == 200
        assert mock_send.call_args.kwargs["profile"] == "Mom"

        assert client.post("/api/browser/fill", json={"tab_id": 20, "fields": {"f0_1": "x"}, "profile": "Mom"}).status_code == 200
        assert mock_send.call_args.kwargs["profile"] == "Mom"

    # 2. Ambiguous substring `profile`, filter-based `read_tabs` fan-out, and reconnect race guard
    async def _run_async() -> None:
        mgr = browser_router.BrowserBridgeManager()

        class DummyWS:
            def __init__(self, frames: list[dict[str, Any]] | None = None) -> None:
                self._frames = list(frames or [])
                self.closed = False
                self.sent: list[dict[str, Any]] = []

            async def accept(self) -> None:
                return None

            async def close(self) -> None:
                self.closed = True

            async def receive_json(self) -> dict[str, Any]:
                if self._frames:
                    return self._frames.pop(0)
                await asyncio.sleep(0.2)
                from fastapi import WebSocketDisconnect

                raise WebSocketDisconnect()

            async def send_json(self, payload: dict[str, Any]) -> None:
                self.sent.append(payload)
                sess = next((s for s in mgr._sessions.values() if s.websocket is self), None)
                if sess:
                    fut = sess.pending_requests.pop(payload["request_id"], None)
                    if fut and not fut.done():
                        fut.set_result(
                            {
                                "type": "response",
                                "request_id": payload["request_id"],
                                "ok": True,
                                "data": {
                                    "bridge_version": "1.5.0",
                                    "requested_count": 1,
                                    "succeeded_count": 1,
                                    "tabs": [
                                        {
                                            "tab_id": 1 if sess.profile_label == "Profile Alpha" else 2,
                                            "title": sess.profile_label,
                                            "url": "https://portal.example",
                                            "ok": True,
                                            "char_count": 5,
                                            "markdown": f"Body {sess.profile_label}",
                                        }
                                    ],
                                },
                            }
                        )

        ws1 = DummyWS()
        ws2 = DummyWS()
        mgr._sessions["uuid-1"] = browser_router.BrowserSession(
            profile_id="uuid-1",
            profile_label="Profile Alpha",
            websocket=ws1,  # type: ignore[arg-type]
            bridge_version="1.5.0",
        )
        mgr._sessions["uuid-2"] = browser_router.BrowserSession(
            profile_id="uuid-2",
            profile_label="Profile Beta",
            websocket=ws2,  # type: ignore[arg-type]
            bridge_version="1.5.0",
        )

        # Ambiguous substring `"Profile"` triggers 400 on single-target routes
        with pytest.raises(HTTPException) as exc_amb:
            await mgr.send_command("open_tabs", {"urls": ["https://example.com"]}, profile="Profile")
        assert exc_amb.value.status_code == 400
        assert "Ambiguous" in exc_amb.value.detail

        # Exact match wins even if another label shares prefix; filter-based `read_tabs` fans out cleanly
        fanout_read = await mgr.send_command("read_tabs", {"query": "portal"})
        assert fanout_read["requested_count"] == 2
        assert fanout_read["succeeded_count"] == 2
        assert [t["profile_label"] for t in fanout_read["tabs"]] == ["Profile Alpha", "Profile Beta"]

        # Reconnect race: old ws for uuid-1 closes AFTER new ws registered uuid-1 -> must NOT evict new ws
        ws1_old = DummyWS([
            {"type": "hello", "profile_id": "uuid-1", "profile_label": "Profile Alpha", "bridge_version": "1.5.0"}
        ])
        ws1_new = DummyWS([
            {"type": "hello", "profile_id": "uuid-1", "profile_label": "Profile Alpha New", "bridge_version": "1.5.0"}
        ])
        mgr2 = browser_router.BrowserBridgeManager()
        task_old = asyncio.create_task(mgr2.accept_connection(ws1_old))  # type: ignore[arg-type]
        await asyncio.sleep(0.03)
        task_new = asyncio.create_task(mgr2.accept_connection(ws1_new))  # type: ignore[arg-type]
        await asyncio.sleep(0.03)
        assert mgr2._sessions["uuid-1"].websocket is ws1_new
        assert mgr2._sessions["uuid-1"].profile_label == "Profile Alpha New"
        await asyncio.gather(task_old, task_new)

    asyncio.run(_run_async())

    # 3. Same-URL captures across 2 profiles do not clobber each other in `conversation_cache`
    tok = set_hitl_execution_context(conversation_id="conv-multi-prof-cache", thread_id="conv-multi-prof-cache")
    try:
        dual_reply = {
            "ok": True,
            "bridge_version": "1.5.0",
            "data": {
                "bridge_version": "1.5.0",
                "requested_count": 2,
                "succeeded_count": 2,
                "tabs": [
                    {
                        "tab_id": 10,
                        "title": "Availity Portal",
                        "url": "https://apps.availity.com/login",
                        "profile_id": "111111-bill",
                        "profile_label": "Bill",
                        "ok": True,
                        "char_count": 15,
                        "markdown": "Bill portal view",
                    },
                    {
                        "tab_id": 20,
                        "title": "Availity Portal",
                        "url": "https://apps.availity.com/login",
                        "profile_id": "222222-mom",
                        "profile_label": "Mom",
                        "ok": True,
                        "char_count": 14,
                        "markdown": "Mom portal view",
                    },
                ],
            },
        }
        with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=dual_reply):
            res = browser_bridge.read_tabs(query="Availity")
        k1 = res["data"]["tabs"][0]["cache_key"]
        k2 = res["data"]["tabs"][1]["cache_key"]
        assert k1 != k2
        assert "Bill portal view" in conversation_cache.get_capture("conv-multi-prof-cache", k1)["content"]
        assert "Mom portal view" in conversation_cache.get_capture("conv-multi-prof-cache", k2)["content"]
    finally:
        reset_hitl_execution_context(tok)


def test_cli_profile_flag_and_status_output(capsys: pytest.CaptureFixture[str]) -> None:
    """Verify `--profile` CLI forwarding and multi-profile `--status` output formatting."""
    import sys

    with patch.object(
        browser_bridge,
        "get_bridge_status",
        return_value={
            "connected": True,
            "session_count": 2,
            "transport": "fastapi:8000",
            "mode": "assisted_draft",
            "expected_bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "loaded_bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "update_required": True,
            "sessions": [
                {"profile_id": "11111111-aa", "profile_label": "Bill", "bridge_version": "1.5.0", "tab_count": 4, "group_count": 1, "responsive": True},
                {"profile_id": "22222222-bb", "profile_label": "Mom", "bridge_version": "1.4.3", "tab_count": 2, "group_count": 1, "responsive": True},
            ],
            "stale_sessions": [
                {"profile_id": "22222222-bb", "profile_label": "Mom", "bridge_version": "1.4.3"},
            ],
            "metadata": {"tab_count": 4, "group_count": 1},
        },
    ) as m_status, patch.object(sys, "argv", ["browser_bridge", "--status", "--profile", "Mom"]):
        browser_bridge.main()
        m_status.assert_called_once_with(profile="Mom")
        out = capsys.readouterr().out
        assert "2 profile(s)" in out
        assert "Bill" in out and "Mom" in out
        assert "Stale Chrome Extension detected on: Mom (v1.4.3)" in out


def test_hover_ref_forwarding_formatting_and_multi_profile_guard() -> None:
    """Verify `hover_ref` forwarding across @tool, bridge, FastAPI router, formatter, and multi-profile guard."""
    # 1. LangChain @tool forwards hover_ref without breaking omitted-arg tests
    with patch(
        "nexus.shared_tools.browser_bridge.read_tabs",
        return_value={
            "ok": True,
            "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
            "data": {
                "bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION,
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 88,
                        "title": "Temu | Home",
                        "url": "https://seller.temu.com/home.html",
                        "ok": True,
                        "char_count": 48,
                        "truncated": False,
                        "hover_outcome": {"found": True, "ref": "f0_2", "status": "hovered", "label": "Products"},
                        "markdown": "## Active Menus & Popovers\n\n`[MenuItem: Manage products, ref=f0_9]`",
                    }
                ],
            },
        },
    ) as mock_read:
        md = read_browser_tabs.invoke({"tab_ids": [88], "include_refs": True, "hover_ref": "f0_2"})
        mock_read.assert_called_once_with(
            tab_ids=[88],
            group_name=None,
            query=None,
            active_only=False,
            max_chars=35000,
            include_refs=True,
            hover_ref="f0_2",
        )
        assert "**Hover Action:** ✅ Hovered `f0_2` (Products)" in md
        assert "Manage products" in md

    # 2. Formatter renders blocked hover outcome clearly
    blocked_md = browser_bridge.format_tab_reads_as_markdown(
        {
            "ok": True,
            "data": {
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 88,
                        "title": "Security",
                        "url": "https://example.com",
                        "ok": True,
                        "char_count": 10,
                        "hover_outcome": {"found": True, "ref": "f0_5", "status": "blocked", "label": "Password", "reason": "Sensitive field."},
                        "markdown": "Account",
                    }
                ],
            },
        }
    )
    assert "**Hover Action:** ⛔ BLOCKED `f0_5` (Password)" in blocked_md

    # 3. `browser_bridge.read_tabs` forwards `hover_ref` and bumps timeout to 40.0s
    with patch(
        "nexus.shared_tools.browser_bridge._dispatch_browser_command",
        return_value={"ok": True, "data": {"requested_count": 0, "succeeded_count": 0, "tabs": []}},
    ) as mock_disp:
        browser_bridge.read_tabs(tab_ids=[88], hover_ref=" f0_2 ", include_refs=True)
        assert mock_disp.call_args.kwargs["params"]["hover_ref"] == "f0_2"
        assert mock_disp.call_args.kwargs["timeout"] == 40.0

    # 4. FastAPI `POST /api/browser/read` forwards `hover_ref` with 40.0s timeout
    client = TestClient(app)
    with patch.object(
        browser_router.bridge_manager,
        "send_command",
        return_value={"bridge_version": browser_bridge.EXPECTED_BRIDGE_VERSION, "requested_count": 1, "succeeded_count": 1, "tabs": []},
    ) as mock_send:
        resp = client.post(
            "/api/browser/read",
            json={"tab_ids": [88], "include_refs": True, "hover_ref": "f0_2"},
        )
        assert resp.status_code == 200
        assert mock_send.call_args.kwargs["params"]["hover_ref"] == "f0_2"
        assert mock_send.call_args.kwargs["timeout"] == 40.0

    # 5. Multi-profile filter-based `read_tabs` rejects `hover_ref` without `tab_ids`/`profile`
    from fastapi import HTTPException

    async def _check_multi_profile_hover_guard() -> None:
        mgr = browser_router.BrowserBridgeManager()

        class DummyWs:
            pass

        mgr._sessions["u1"] = browser_router.BrowserSession(profile_id="u1", profile_label="Bill", websocket=DummyWs())  # type: ignore[arg-type]
        mgr._sessions["u2"] = browser_router.BrowserSession(profile_id="u2", profile_label="Mom", websocket=DummyWs())  # type: ignore[arg-type]
        with pytest.raises(HTTPException) as exc:
            await mgr.send_command("read_tabs", {"hover_ref": "f0_2"})
        assert exc.value.status_code == 400
        assert "hover_ref" in exc.value.detail

    asyncio.run(_check_multi_profile_hover_guard())


def test_v17_pdf_staging_embedded_docs_and_submit_search_forwarding(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify v1.7.0 PDF staging, media_errors/embedded_documents formatting, and opt-in `submit_search` forwarding."""
    import base64

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from nexus.api.routers import browser as browser_router
    from nexus.api.security import verify_api_token
    from nexus.shared_tools import shared

    assert browser_bridge.EXPECTED_BRIDGE_VERSION == "1.9.6"

    # 1. PDF staging writes `.pdf` under BROWSER_MEDIA_DIR and rejects oversized blobs
    media_root = tmp_path / "browser_media"
    monkeypatch.setattr(browser_bridge, "BROWSER_MEDIA_DIR", media_root)
    sample_pdf_bytes = b"%PDF-1.4\n" + b"0" * 200
    oversized_b64 = base64.b64encode(b"x" * (browser_bridge._MAX_MEDIA_BYTES + 1)).decode("ascii")
    tab_pdf: Dict[str, Any] = {
        "tab_id": 88,
        "title": "Plumbing Notice PDF",
        "url": "https://www.buildinglink.com/documents-dashboard/resident/view-document/1234",
        "ok": True,
        "markdown": "## Embedded Documents & Viewers",
        "embedded_documents": [
            {"kind": "embed", "url": "blob:https://www.buildinglink.com/1234", "mime_type": "application/pdf", "media_id": "media_1"}
        ],
        "media_errors": [{"media_id": "media_2", "url": "https://cdn.example.com/a.png", "reason": "CORS blocked"}],
        "media_items": [
            {
                "media_id": "media_1",
                "kind": "document",
                "mime_type": "application/pdf",
                "byte_length": len(sample_pdf_bytes),
                "alt": "Plumbing Notice",
                "base64_data": base64.b64encode(sample_pdf_bytes).decode("ascii"),
            },
            {
                "media_id": "media_huge",
                "kind": "document",
                "mime_type": "application/pdf",
                "byte_length": browser_bridge._MAX_MEDIA_BYTES + 1,
                "alt": "Too Big",
                "base64_data": oversized_b64,
            },
        ],
    }
    browser_bridge._save_tab_media_items(tab_pdf)
    assert "media_items" not in tab_pdf
    assert len(tab_pdf["saved_media"]) == 1
    assert tab_pdf["saved_media"][0]["path"].endswith("01_media_1.pdf")
    assert tab_pdf["saved_media"][0]["kind"] == "document"

    md_pdf = browser_bridge.format_tab_reads_as_markdown(
        {"ok": True, "bridge_version": "1.8.2", "data": {"bridge_version": "1.8.2", "requested_count": 1, "succeeded_count": 1, "tabs": [tab_pdf]}}
    )
    assert "Embedded Documents:** 1 viewer/document URL(s) surfaced" in md_pdf
    assert "Media Capture Notes:** `media_2`: CORS blocked" in md_pdf
    assert "inspect images/PDFs via `read_file`" in md_pdf

    # 2. `fill_form` / `fill_browser_form` omit `submit_search` by default and forward when True
    fake_fill_resp = {
        "ok": True,
        "bridge_version": "1.8.2",
        "data": {
            "bridge_version": "1.8.2",
            "tab_id": 88,
            "title": "Documents",
            "url": "https://www.buildinglink.com/documents-dashboard/resident",
            "filled_count": 2,
            "blocked_count": 0,
            "skipped_count": 0,
            "not_found_count": 0,
            "search_triggered_count": 1,
            "search_blocked_count": 1,
            "results": [
                {"ref": "f0_1", "status": "filled", "tag": "INPUT", "label": "Search documents", "new_value": "bylaws", "fill_method": "execCommand", "search_triggered": True, "trigger_method": "enter_event"},
                {"ref": "f0_2", "status": "filled", "tag": "INPUT", "label": "q", "new_value": "x", "search_triggered": False, "trigger_status": "blocked", "trigger_reason": "Owning <form> has method='post'."},
            ],
        },
    }
    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=fake_fill_resp) as mock_disp:
        browser_bridge.fill_form(tab_id=88, fields={"f0_1": "bylaws"})
        assert "submit_search" not in mock_disp.call_args.kwargs["params"]

        md_fill = shared.fill_browser_form.invoke({"tab_id": 88, "fields": {"f0_1": "bylaws", "f0_2": "x"}, "submit_search": True})
        assert mock_disp.call_args.kwargs["params"]["submit_search"] is True
        assert "*(via `execCommand`)*" in md_fill
        assert "Search Triggered" in md_fill
        assert "Search Trigger BLOCKED" in md_fill
        assert "method='post'" in md_fill

    # 3. FastAPI `POST /api/browser/fill` forwards `submit_search`
    app = FastAPI()
    app.include_router(browser_router.router, prefix="/api/browser")
    app.dependency_overrides[verify_api_token] = lambda: None
    captured: Dict[str, Any] = {}

    async def fake_send_command(action: str, params: Dict[str, Any], timeout: float = 15.0, profile: Any = None) -> Dict[str, Any]:
        captured["action"] = action
        captured["params"] = params
        return {"filled_count": 1, "results": []}

    monkeypatch.setattr(browser_router.bridge_manager, "send_command", fake_send_command)
    client = TestClient(app)
    resp = client.post("/api/browser/fill", json={"tab_id": 88, "fields": {"f0_1": "bylaws"}, "submit_search": True})
    assert resp.status_code == 200
    assert captured["action"] == "fill_form"
    assert captured["params"]["submit_search"] is True


def test_v180_version_sync_and_hydration_outcome_compat() -> None:
    """Verify v1.9.6 version alignment across Python, manifest.json, and background.js plus popup/hydration formatting."""
    import re
    from pathlib import Path

    assert browser_bridge.EXPECTED_BRIDGE_VERSION == "1.9.6"
    ext_dir = Path(browser_bridge.EXTENSION_DIR)
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.9.6"
    bg_src = (ext_dir / "background.js").read_text(encoding="utf-8")
    m_ver = re.search(r'const\s+BRIDGE_VERSION\s*=\s*"([^"]+)"', bg_src)
    assert m_ver is not None and m_ver.group(1) == "1.9.6"

    # Formatter must tolerate optional `hydration_outcome` metadata cleanly without drift banners
    sample = {
        "ok": True,
        "bridge_version": "1.9.6",
        "data": {
            "bridge_version": "1.9.6",
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 201,
                    "title": "HiringCafe",
                    "url": "https://hiringcafe.com/saved?feed=abc",
                    "ok": True,
                    "char_count": 900,
                    "truncated": False,
                    "click_outcome": {
                        "found": True,
                        "ref": "f0_2",
                        "status": "clicked",
                        "label": "Apply directly on employer's site",
                        "popup_blocked_url": "https://jobs.ashbyhq.com/daisy/123",
                    },
                    "hydration_outcome": {
                        "waited": True,
                        "initial_ready": False,
                        "retried": True,
                        "focus_attempted": True,
                        "focus_restored": True,
                        "hydrated": True,
                        "initial_reason": "hiringcafe_hydrating",
                        "final_reason": "hiringcafe_hydrated",
                    },
                    "markdown": "# Saved Jobs\n- [AI Engineer — Acme](https://hiringcafe.com/viewjob/123)",
                }
            ],
        },
    }
    md = browser_bridge.format_tab_reads_as_markdown(sample)
    assert "Stale Chrome Extension Detected" not in md
    assert "AI Engineer — Acme" in md
    assert "Popup blocked by Chrome; captured target URL: https://jobs.ashbyhq.com/daisy/123" in md

    sample["data"]["tabs"][0]["click_outcome"] = {
        "found": True,
        "ref": "f0_2",
        "status": "clicked",
        "label": "Apply",
        "opened_tab_id": 99,
        "opened_url": "https://jobs.ashbyhq.com/daisy/123",
    }
    md_opened = browser_bridge.format_tab_reads_as_markdown(sample)
    assert "Opened tab `[tab_id: 99]` (https://jobs.ashbyhq.com/daisy/123)" in md_opened


def test_v180_som_screenshot_downscaling_layout_formatting_and_api_forwarding(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Pillow downscaling, base64 stripping, API forwarding, and Markdown layout/ref-map formatting."""
    import base64
    import io
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from PIL import Image

    from nexus.api.routers import browser as browser_router
    from nexus.api.security import verify_api_token

    media_root = tmp_path / "browser_media"
    monkeypatch.setattr(browser_bridge, "BROWSER_MEDIA_DIR", media_root)

    # Create oversized 2400x1600 JPEG -> expect downscale to 1440x960
    img = Image.new("RGB", (2400, 1600), color="navy")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    raw_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    fake_resp = {
        "ok": True,
        "bridge_version": "1.8.2",
        "data": {
            "bridge_version": "1.8.2",
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 55,
                    "title": "Claims Portal",
                    "url": "https://portal.example.com/claims",
                    "ok": True,
                    "char_count": 120,
                    "truncated": False,
                    "markdown": "- **Policy ID:** 98412-A",
                    "form_stats": {"total": 2, "filled": 1, "empty_required": 0, "collapsed_disclosures": 3},
                    "layout_info": {
                        "annotated_count": 5,
                        "total_refs": 9,
                        "in_viewport_refs": 5,
                        "above_fold_refs": 1,
                        "below_fold_refs": 3,
                        "viewport_width": 1280,
                        "viewport_height": 800,
                        "pages_tall": 2.4,
                        "layout_archetype": "split-pane (left-sidebar + main)",
                        "regions": [{"kind": "left-sidebar"}, {"kind": "main"}],
                    },
                    "screenshot_base64": raw_b64,
                    "screenshot_mime": "image/jpeg",
                }
            ],
        },
    }
    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", return_value=fake_resp) as mock_disp:
        out = browser_bridge.read_tabs(tab_ids=[55], include_refs=True, capture_screenshot=True, annotate_refs=True)
        assert mock_disp.call_args.kwargs["params"]["capture_screenshot"] is True
        assert mock_disp.call_args.kwargs["params"]["annotate_refs"] is True

    tab = out["data"]["tabs"][0]
    assert "screenshot_base64" not in tab
    assert tab["screenshot"]["width"] == 1440
    assert tab["screenshot"]["height"] == 960
    assert tab["screenshot"]["annotated_count"] == 5

    md = browser_bridge.format_tab_reads_as_markdown(out)
    assert "Collapsed sections: 3" in md
    assert "**Layout:** split-pane (left-sidebar + main) (1280×800px, ~2.4× viewport tall | regions: left-sidebar, main)" in md
    assert "**Ref Map:** 5 badged in viewport | 3 below fold | 1 above fold" in md
    assert "**Annotated Screenshot:**" in md

    # Verify FastAPI POST /api/browser/read forwards capture_screenshot & annotate_refs
    app = FastAPI()
    app.include_router(browser_router.router, prefix="/api/browser")
    app.dependency_overrides[verify_api_token] = lambda: None
    captured: Dict[str, Any] = {}

    async def fake_send_command(action: str, params: Dict[str, Any], timeout: float = 15.0, profile: Any = None) -> Dict[str, Any]:
        captured["action"] = action
        captured["params"] = params
        return {"requested_count": 1, "succeeded_count": 1, "tabs": []}

    monkeypatch.setattr(browser_router.bridge_manager, "send_command", fake_send_command)
    client = TestClient(app)
    resp = client.post("/api/browser/read", json={"tab_ids": [55], "include_refs": True, "capture_screenshot": True, "annotate_refs": False})
    assert resp.status_code == 200
    assert captured["action"] == "read_tabs"
    assert captured["params"]["capture_screenshot"] is True
    assert captured["params"]["annotate_refs"] is False


def test_v190_allowlisted_file_upload_and_allow_save_plumbing(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify v1.9.0 allowlisted upload validation, magic-byte checks, base64 redaction, and allow_save routing."""
    from fastapi import FastAPI
    from nexus.api.security import verify_api_token
    from nexus.shared_tools import browser_audit

    assert browser_bridge.EXPECTED_BRIDGE_VERSION == "1.9.6"

    # Point PROJECT_ROOT and Path.home() to isolated temp dirs for safe allowlist testing
    fake_root = tmp_path / "proj"
    fake_home = tmp_path / "home"
    vault_resumes = fake_root / "Vault" / "Resumes"
    downloads = fake_home / "Downloads"
    secrets_dir = fake_root / ".secrets"
    vault_resumes.mkdir(parents=True)
    downloads.mkdir(parents=True)
    secrets_dir.mkdir(parents=True)

    good_pdf = downloads / "resume.pdf"
    good_pdf.write_bytes(b"%PDF-1.4\n%valid resume\n")
    bad_pdf = vault_resumes / "spoofed.pdf"
    bad_pdf.write_bytes(b"NOT_A_PDF_HEADER")
    env_file = fake_root / ".env"
    env_file.write_text("SECRET=123", encoding="utf-8")
    token_file = secrets_dir / "api_token"
    token_file.write_text("tok", encoding="utf-8")
    db_file = fake_root / "Vault" / "hitl.db"
    db_file.write_bytes(b"SQLite format 3\x00")
    exe_file = downloads / "evil.exe"
    exe_file.write_bytes(b"MZ")
    outside_file = tmp_path / "outside.pdf"
    outside_file.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(browser_bridge, "PROJECT_ROOT", fake_root)
    monkeypatch.setattr(browser_bridge.Path, "home", classmethod(lambda cls: fake_home))

    # Allowlisted valid PDF encodes cleanly
    enc, err = browser_bridge.resolve_and_encode_browser_upload_files({"f0_4": str(good_pdf)})
    assert err is None
    assert enc is not None and enc["f0_4"]["filename"] == "resume.pdf"
    assert enc["f0_4"]["mime_type"] == "application/pdf"
    assert enc["f0_4"]["size_bytes"] == len(b"%PDF-1.4\n%valid resume\n")

    # Blocked paths & invalid files must fail cleanly
    for label, bad_path in [
        ("env", env_file),
        ("secrets", token_file),
        ("sqlite", db_file),
        ("exe", exe_file),
        ("outside", outside_file),
        ("magic", bad_pdf),
    ]:
        out_enc, out_err = browser_bridge.resolve_and_encode_browser_upload_files({"f0_4": str(bad_path)})
        assert out_enc is None and out_err, f"Expected rejection for {label}: {bad_path}"

    # Verify fill_form forwards encoded files & audit redacts base64 completely
    captured_dispatch: Dict[str, Any] = {}

    def fake_dispatch(action: str, params: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        captured_dispatch["action"] = action
        captured_dispatch["params"] = params
        return {
            "ok": True,
            "data": {
                "bridge_version": "1.9.0",
                "tab_id": 77,
                "url": "https://my.greenhouse.io/profile",
                "filled_count": 1,
                "blocked_count": 0,
                "skipped_count": 0,
                "not_found_count": 0,
                "results": [
                    {
                        "ref": "f0_4",
                        "status": "filled",
                        "tag": "INPUT",
                        "label": "Upload resume",
                        "new_value": "resume.pdf (23 B)",
                        "fill_method": "file_datatransfer",
                    }
                ],
            },
        }

    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", side_effect=fake_dispatch):
        res = browser_bridge.fill_form(tab_id=77, files={"f0_4": str(good_pdf)})
    assert captured_dispatch["action"] == "fill_form"
    assert "data_base64" in captured_dispatch["params"]["files"]["f0_4"]
    md = browser_bridge.format_fill_form_as_markdown(res)
    assert "resume.pdf (23 B)" in md
    assert "file_datatransfer" in md
    assert captured_dispatch["params"]["files"]["f0_4"]["data_base64"] not in md

    audit = browser_audit.build_fill_form_audit(
        res,
        source="direct_tool",
        requested_files={"f0_4": str(good_pdf)},
    )
    assert captured_dispatch["params"]["files"]["f0_4"]["data_base64"] not in json.dumps(audit)
    assert audit["fill_outcomes"][0]["fill_method"] == "file_datatransfer"

    # Verify read_tabs + FastAPI /api/browser/read forward allow_save=True and /fill accepts files-only payloads
    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", side_effect=fake_dispatch):
        browser_bridge.read_tabs(tab_ids=[77], include_refs=True, allow_save=True)
    assert captured_dispatch["params"]["allow_save"] is True

    app = FastAPI()
    app.include_router(browser_router.router, prefix="/api/browser")
    app.dependency_overrides[verify_api_token] = lambda: None
    api_captured: Dict[str, Any] = {}

    async def fake_send_command(action: str, params: Dict[str, Any], timeout: float = 15.0, profile: Any = None) -> Dict[str, Any]:
        api_captured["action"] = action
        api_captured["params"] = params
        return {"requested_count": 1, "succeeded_count": 1, "tabs": []}

    monkeypatch.setattr(browser_router.bridge_manager, "send_command", fake_send_command)
    client = TestClient(app)
    r_read = client.post("/api/browser/read", json={"tab_ids": [77], "include_refs": True, "allow_save": True})
    assert r_read.status_code == 200
    assert api_captured["params"]["allow_save"] is True

    r_fill = client.post("/api/browser/fill", json={"tab_id": 77, "files": enc})
    assert r_fill.status_code == 200
    assert api_captured["action"] == "fill_form"
    assert api_captured["params"]["files"]["f0_4"]["filename"] == "resume.pdf"

    r_empty = client.post("/api/browser/fill", json={"tab_id": 77})
    assert r_empty.status_code == 422


def test_v192_focus_tab_and_blur_after_fill_forwarding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify v1.9.2 focus_tab and blur_after_fill flags forward cleanly through bridge and FastAPI routes."""
    from fastapi import FastAPI
    from nexus.api.security import verify_api_token

    captured_dispatch: Dict[str, Any] = {}

    def fake_dispatch(action: str, params: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        captured_dispatch["action"] = action
        captured_dispatch["params"] = params
        return {"ok": True, "data": {"bridge_version": "1.9.3", "tabs": [], "results": []}}

    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", side_effect=fake_dispatch):
        browser_bridge.read_tabs(tab_ids=[12], include_refs=True, focus_tab=True)
    assert captured_dispatch["action"] == "read_tabs"
    assert captured_dispatch["params"]["focus_tab"] is True

    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", side_effect=fake_dispatch):
        browser_bridge.fill_form(tab_id=12, fields={"f0_1": "Nexus"}, blur_after_fill=False)
    assert captured_dispatch["action"] == "fill_form"
    assert captured_dispatch["params"]["blur_after_fill"] is False

    with patch("nexus.shared_tools.browser_bridge._dispatch_browser_command", side_effect=fake_dispatch):
        browser_bridge.fill_form(tab_id=12, fields={"f0_1": "Nexus"}, blur_after_fill=True)
    assert captured_dispatch["params"]["blur_after_fill"] is True

    app = FastAPI()
    app.include_router(browser_router.router, prefix="/api/browser")
    app.dependency_overrides[verify_api_token] = lambda: None
    api_captured: Dict[str, Any] = {}

    async def fake_send_command(action: str, params: Dict[str, Any], timeout: float = 15.0, profile: Any = None) -> Dict[str, Any]:
        api_captured["action"] = action
        api_captured["params"] = params
        return {"requested_count": 1, "succeeded_count": 1, "tabs": []}

    monkeypatch.setattr(browser_router.bridge_manager, "send_command", fake_send_command)
    client = TestClient(app)

    r_read = client.post("/api/browser/read", json={"tab_ids": [12], "include_refs": True, "focus_tab": True})
    assert r_read.status_code == 200
    assert api_captured["params"]["focus_tab"] is True

    r_fill = client.post("/api/browser/fill", json={"tab_id": 12, "fields": {"f0_1": "Nexus"}, "blur_after_fill": False})
    assert r_fill.status_code == 200
    assert api_captured["params"]["blur_after_fill"] is False


def test_v194_cooperative_tab_lease_and_stale_ref_formatting() -> None:
    """Verify v1.9.4 co-operative tab leasing, TTL auto-expiry, and stale_ref formatting + audit redaction."""
    import time
    from unittest.mock import MagicMock
    from nexus.shared_tools import browser_audit

    async def _run_lease_checks() -> None:
        mgr = browser_router.BrowserBridgeManager()
        mgr._lease_ttl = 0.4
        sess = browser_router.BrowserSession(
            profile_id="prof-bill",
            profile_label="Bill",
            websocket=MagicMock(),
            bridge_version="1.9.4",
        )
        mgr._sessions["prof-bill"] = sess
        mgr._tab_profile_map[1690616318] = {"prof-bill"}

        timeline = []

        async def fake_send(s, action, params=None, timeout=15.0):
            timeline.append((action, (params or {}).get("caller_id"), time.monotonic()))
            await asyncio.sleep(0.01)
            if action == "read_tabs":
                return {
                    "requested_count": 1,
                    "succeeded_count": 1,
                    "tabs": [{"tab_id": 1690616318, "ok": True, "url": "https://messages.google.com/web"}],
                }
            return {"tab_id": 1690616318, "filled_count": 1, "results": []}

        mgr._send_command_to_session = fake_send  # type: ignore[method-assign]

        # 1. Conversation A acquires a short lease via include_refs=True
        await mgr.send_command(
            "read_tabs",
            {"tab_ids": [1690616318], "include_refs": True, "caller_id": "conv-dad"},
        )
        assert ("prof-bill", 1690616318) in mgr._tab_leases

        # 2. Conversation B starts an interfering read on the same tab -> waits for conv-dad's lease
        b_start = time.monotonic()
        b_task = asyncio.create_task(
            mgr.send_command(
                "read_tabs",
                {"tab_ids": [1690616318], "click_ref": "f0_e1aa_2", "include_refs": True, "caller_id": "conv-mom"},
            )
        )
        await asyncio.sleep(0.04)
        assert not b_task.done()

        # 3. Conversation A fills (does NOT block on its own lease) and releases immediately, waking B before TTL
        await mgr.send_command(
            "fill_form",
            {"tab_id": 1690616318, "fields": {"f0_e1aa_27": "draft"}, "caller_id": "conv-dad"},
        )
        await b_task
        b_elapsed = time.monotonic() - b_start
        assert b_elapsed < 0.30, f"Expected immediate wake on release, waited {b_elapsed:.3f}s"
        assert [(a, c) for a, c, _ in timeline] == [
            ("read_tabs", "conv-dad"),
            ("fill_form", "conv-dad"),
            ("read_tabs", "conv-mom"),
        ]

        # 4. TTL auto-expiry when owner never calls fill_form
        mgr._tab_leases.clear()
        mgr._acquire_tab_lease("prof-bill", 1690616318, "conv-dad")
        t0 = time.monotonic()
        await mgr._await_foreign_lease("prof-bill", 1690616318, "conv-mom")
        assert 0.30 <= (time.monotonic() - t0) <= 0.85

        # 5. Profile disconnect cleans up leases & idle locks
        mgr._acquire_tab_lease("prof-bill", 1690616318, "conv-dad")
        mgr._tab_locks[("prof-bill", 1690616318)] = asyncio.Lock()
        mgr._remove_profile_from_tab_map("prof-bill")
        assert not mgr._tab_leases
        assert not mgr._tab_locks

    asyncio.run(_run_lease_checks())

    # 6. Verify formatter & privacy redaction for stale_ref
    stale_fill_res = {
        "ok": True,
        "bridge_version": "1.9.4",
        "data": {
            "bridge_version": "1.9.4",
            "tab_id": 1690616318,
            "title": "Google Messages",
            "url": "https://messages.google.com/web/conversations/CgiLXr6jHiqEcxICMTU",
            "filled_count": 0,
            "blocked_count": 0,
            "stale_count": 1,
            "skipped_count": 0,
            "not_found_count": 0,
            "results": [
                {
                    "ref": "f0_e1aa_27",
                    "status": "stale_ref",
                    "tag": "DIV",
                    "label": "Text message",
                    "reason": "Tab URL changed after ref was stamped.",
                }
            ],
        },
    }
    fill_md = browser_bridge.format_fill_form_as_markdown(stale_fill_res)
    assert "1 stale" in fill_md
    assert "STALE REF" in fill_md
    assert "f0_e1aa_27" in fill_md

    audit = browser_audit.build_fill_form_audit(
        stale_fill_res,
        source="direct_tool",
        requested_fields={"f0_e1aa_27": "PRIVATE DRAFT FOR DAD"},
    )
    assert audit["ok"] is False
    assert audit["action_status"] == "stale_ref"
    assert audit["stale_count"] == 1
    assert audit["fill_outcomes"][0]["value_preview"] == browser_audit.REDACTED_BLOCKED_VALUE
    assert "PRIVATE DRAFT FOR DAD" not in json.dumps(audit)

    stale_read_res = {
        "ok": True,
        "bridge_version": "1.9.4",
        "data": {
            "bridge_version": "1.9.4",
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 1690616318,
                    "title": "Google Messages",
                    "url": "https://messages.google.com/web/conversations/CgiLXr6jHiqEcxICMTU",
                    "ok": True,
                    "char_count": 100,
                    "markdown": "Thread",
                    "click_outcome": {"ref": "f0_e1aa_3", "status": "stale_ref", "reason": "Re-indexed"},
                    "hover_outcome": {"ref": "f0_e1aa_4", "status": "stale_ref", "reason": "URL changed"},
                }
            ],
        },
    }
    read_md = browser_bridge.format_tab_reads_as_markdown(stale_read_res)
    assert "**Click Action:** 🔄 **STALE REF** `f0_e1aa_3`" in read_md
    assert "**Hover Action:** 🔄 **STALE REF** `f0_e1aa_4`" in read_md
