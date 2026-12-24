"""
test_browser_audit_and_media.py — Unit & Security Tests for Browser Audit Replay & Media Serving.

Covers:
  1. `GET /api/agents/browser-media/{folder}/{filename}` security invariants:
     - Allows authenticated `?token=` GET requests under `NEXUS_ENFORCE_TEST_AUTH=1`
     - Rejects missing/invalid tokens (401)
     - Rejects path traversal / dot-prefixed segments (400/404), disallowed extensions (403), and missing files (404)
  2. `browser_bridge._dispatch_browser_command` connected-FastAPI timeout non-fallthrough
     (never masks a real RPC timeout as "extension disconnected" by falling back to `:8765`).
  3. `browser_audit` structured telemetry builders:
     - Blocked form fields strictly redacted (`[REDACTED — BLOCKED FIELD]`)
     - Media path conversion only emits allowlisted URLs under `/api/agents/browser-media/`
     - Thread-safe output-correlation registry (`record` / `pop`)
     - `summarize_browser_events` run-level KPI aggregation for `/audit` sidebar badges
  4. `AgentTracer.tool_result(..., metadata=...)` preserves extra metadata without clobbering core keys.
"""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from nexus.api.main import app
from nexus.api.routers import agents as agents_router
from nexus.api.security import get_or_create_api_token
from nexus.core.trace import AgentTracer, trace_bus
from nexus.shared_tools import browser_audit, browser_bridge


def _make_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=(37, 99, 235)).save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def test_browser_media_endpoint_auth_and_traversal_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Validates `?token=` auth, valid image serving, traversal blocks, and extension allowlisting."""
    media_root = tmp_path / "browser_media"
    sample_dir = media_root / "portal-example_101"
    sample_dir.mkdir(parents=True)
    img_path = sample_dir / "som_12345_abc123.jpg"
    img_bytes = _make_jpeg_bytes()
    img_path.write_bytes(img_bytes)
    bad_ext_path = sample_dir / "secret.txt"
    bad_ext_path.write_text("do not serve", encoding="utf-8")

    monkeypatch.setattr(agents_router, "BROWSER_MEDIA_DIR", media_root)
    monkeypatch.setenv("NEXUS_ENFORCE_TEST_AUTH", "1")
    token = get_or_create_api_token()
    client = TestClient(app)

    # 1. Missing token -> 401
    r_unauth = client.get("/api/agents/browser-media/portal-example_101/som_12345_abc123.jpg")
    assert r_unauth.status_code == 401

    # 2. Valid `?token=` query auth -> 200 image/jpeg with private cache header
    r_ok = client.get(f"/api/agents/browser-media/portal-example_101/som_12345_abc123.jpg?token={token}")
    assert r_ok.status_code == 200
    assert r_ok.headers["content-type"].startswith("image/jpeg")
    assert r_ok.headers.get("cache-control") == "private, max-age=3600"
    assert r_ok.content == img_bytes

    # 3. Disallowed extension (.txt) -> 403
    r_ext = client.get(f"/api/agents/browser-media/portal-example_101/secret.txt?token={token}")
    assert r_ext.status_code == 403

    # 4. Dot-prefixed / traversal segment -> 400
    r_dot = client.get(f"/api/agents/browser-media/.hidden/som_12345_abc123.jpg?token={token}")
    assert r_dot.status_code == 400
    r_dd = client.get(f"/api/agents/browser-media/portal..101/som_12345_abc123.jpg?token={token}")
    assert r_dd.status_code == 400

    # 5. Missing valid filename -> 404
    r_miss = client.get(f"/api/agents/browser-media/portal-example_101/som_99999_deadbe.jpg?token={token}")
    assert r_miss.status_code == 404


def test_dispatch_browser_command_does_not_mask_connected_fastapi_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When FastAPI reports connected=True and /read times out, do NOT fall through to ephemeral WS."""
    ephemeral_called = {"count": 0}

    async def _fake_ephemeral(*_args, **_kwargs):
        ephemeral_called["count"] += 1
        return {"ok": False, "error": "should never be called"}

    monkeypatch.setattr(browser_bridge, "_execute_via_ephemeral_ws", _fake_ephemeral)

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"connected": True, "metadata": {"bridge_version": "1.8.0"}}
            return resp

        def post(self, url, json=None):
            raise httpx.ReadTimeout("timed out waiting for /api/browser/read")

    monkeypatch.setattr(browser_bridge.httpx, "Client", _FakeClient)

    out = browser_bridge._dispatch_browser_command("read_tabs", params={"tab_ids": [1]}, timeout=40.0)
    assert out["ok"] is False
    assert "FastAPI browser bridge request failed/timed out" in out["error"]
    assert ephemeral_called["count"] == 0


def test_browser_audit_redaction_paths_correlation_and_summary() -> None:
    """Verifies blocked-field redaction, media path conversion, correlation pop, and KPI summary."""
    assert (
        browser_audit.browser_media_path_to_url(
            r"C:\Users\Willi\Documents\Projects\Nexus\logs\browser_media\demo_12\som_100_abc.jpg"
        )
        == "/api/agents/browser-media/demo_12/som_100_abc.jpg"
    )
    assert browser_audit.browser_media_path_to_url("/etc/passwd") is None
    assert browser_audit.browser_media_path_to_url("logs/browser_media/a_1/note.txt") is None
    assert browser_audit.browser_media_path_to_url("logs/browser_media/../secret/a.jpg") is None

    fill_audit = browser_audit.build_fill_form_audit(
        {
            "ok": True,
            "data": {
                "tab_id": 42,
                "url": "https://example.com/apply",
                "title": "Apply",
                "filled_count": 1,
                "blocked_count": 1,
                "results": [
                    {"ref": "f0_1", "label": "Full Name", "status": "filled", "new_value": "Jane Doe"},
                    {"ref": "f0_2", "label": "SSN", "status": "blocked", "reason": "sensitive field"},
                ],
            },
        },
        source="browser_worker",
        requested_fields={"f0_1": "Jane Doe", "f0_2": "123-45-6789"},
        duration_ms=250,
    )
    outcomes = {o["ref"]: o for o in fill_audit["fill_outcomes"]}
    assert outcomes["f0_1"]["value_preview"] == "Jane Doe"
    assert outcomes["f0_2"]["value_preview"] == browser_audit.REDACTED_BLOCKED_VALUE
    assert "123-45-6789" not in str(fill_audit)

    # Correlation registry pops once and never leaks across unrelated outputs
    browser_audit.record_browser_audit_for_output("fill_browser_form", "exact-md-output", fill_audit)
    assert browser_audit.pop_browser_audit_for_output("fill_browser_form", "different-md") is None
    popped = browser_audit.pop_browser_audit_for_output("fill_browser_form", "exact-md-output")
    assert popped is not None and popped["filled_count"] == 1
    assert browser_audit.pop_browser_audit_for_output("fill_browser_form", "exact-md-output") is None

    read_audit = browser_audit.build_read_tabs_audit(
        {
            "ok": True,
            "data": {
                "tabs": [
                    {
                        "tab_id": 42,
                        "title": "Apply",
                        "url": "https://example.com/apply",
                        "cache_delta": "changed",
                        "char_count": 1200,
                        "screenshot": {
                            "path": "C:/Nexus/logs/browser_media/apply_42/som_1_ab.jpg",
                            "width": 1280,
                            "height": 800,
                            "bytes": 45000,
                            "annotated_count": 5,
                        },
                        "layout_info": {
                            "layout_archetype": "split-pane (left-sidebar + main)",
                            "annotated_count": 5,
                            "total_refs": 7,
                            "in_viewport_refs": 5,
                            "above_fold_refs": 0,
                            "below_fold_refs": 2,
                            "viewport_width": 1280,
                            "viewport_height": 800,
                            "scroll_height": 1600,
                            "pages_tall": 2.0,
                            "regions": [{"kind": "left-sidebar", "x": 0, "y": 0, "w": 240, "h": 800}],
                        },
                    }
                ]
            },
        },
        source="browser_worker",
        request_args={"tab_id": 42, "click_ref": "f0_3"},
        leg=1,
        max_relays=3,
    )
    assert read_audit["action_kind"] == "click"
    assert read_audit["screenshot"]["url"] == "/api/agents/browser-media/apply_42/som_1_ab.jpg"
    assert read_audit["layout"]["below_fold_refs"] == 2

    summary = browser_audit.summarize_browser_events(
        [
            {"type": "tool_result", "data": {"tool": "browser_step", "browser_audit": read_audit}},
            {"type": "tool_result", "data": {"tool": "browser_fill", "browser_audit": fill_audit}},
            {
                "type": "info",
                "data": {
                    "browser_audit": browser_audit.build_baton_audit(
                        status="handoff",
                        summary="Leg 1 done",
                        remaining_steps="Finish step 2",
                        task_id="t1",
                        cache_key="cache://browser_task/t1",
                        leg=1,
                        max_relays=3,
                    )
                },
            },
            {
                "type": "tool_result",
                "data": {
                    "tool": "record_finding",
                    "browser_audit": browser_audit.build_finding_audit(
                        index=1,
                        title="Role Salary",
                        content="$150k",
                        source_url="https://example.com/apply",
                        task_id="t1",
                        cache_key="cache://browser_task/t1",
                        leg=1,
                        max_relays=3,
                        step_in_leg=2,
                    ),
                },
            },
        ]
    )
    assert summary == {"steps": 4, "screenshots": 1, "relays": 1, "findings": 1, "fills": 1, "blocked": 1}


def test_agent_tracer_tool_result_merges_metadata_without_clobbering_core_keys() -> None:
    """`AgentTracer.tool_result(..., metadata=...)` adds `browser_audit` while protecting core fields."""
    captured: list[dict] = []

    def _listener(evt: dict) -> None:
        captured.append(evt)

    unsub = trace_bus.subscribe(_listener)
    try:
        tracer = AgentTracer("TestAgent", color="cyan", agent_id="test-bw")
        tracer.tool_result(
            "browser_step",
            "ok-output",
            call_id="call_1",
            metadata={"tool": "SPOOF", "result": "SPOOF", "call_id": "SPOOF", "browser_audit": {"action_kind": "click"}},
        )
    finally:
        unsub()

    assert len(captured) == 1
    data = captured[0]["data"]
    assert data["tool"] == "browser_step"
    assert data["result"] == "ok-output"
    assert data["call_id"] == "call_1"
    assert data["browser_audit"] == {"action_kind": "click"}
