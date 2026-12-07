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
    } <= mcp_names


def test_browser_tools_bound_in_core_tools() -> None:
    """Ensure browser bridge tools and `get_directory_structure` (not duplicate alias) are bound in `CORE_TOOLS`."""
    tool_names = {t.name for t in CORE_TOOLS}
    assert "list_browser_tabs" in tool_names
    assert "read_browser_tabs" in tool_names
    assert "open_browser_tabs" in tool_names
    assert "close_browser_tabs" in tool_names
    assert "fill_browser_form" in tool_names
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
            max_chars=15000,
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
