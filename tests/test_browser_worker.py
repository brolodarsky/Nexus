"""
test_browser_worker.py — Tests for the Multi-Relay Cheap-Model Visual Browser Worker (`run_browser_task`).

Covers:
1. Multi-relay handoff preserving append-only findings in `cache://browser_task/...` and
   single-frame ephemeral multimodal screenshot injection (never piling up old images).
2. Strict tab & origin sandboxing (blocking unauthorized tabs, loopback/private IPs, and
   oversized cross-subdomain query-string exfiltration).
3. 3-strike stuck-loop circuit breaker (warning on Strike 2, clean `BLOCKED` abort on Strike 3).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage
from PIL import Image
import pytest

from nexus.agent import browser_worker as bw
from nexus.core.conversation_cache import get_capture


def _make_fake_jpg(path: Path) -> str:
    img = Image.new("RGB", (64, 48), color="teal")
    img.save(path, format="JPEG")
    return str(path).replace("\\", "/")


def test_multi_relay_handoff_preserves_append_only_findings_and_vision_hygiene(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leg 1 captures a screenshot (injected once ephemerally), records Finding #1, rotates at step cap, and Leg 2 finishes with Finding #2."""
    shot_path = _make_fake_jpg(tmp_path / "som_step1.jpg")
    captured_wire_calls: list[list[Any]] = []
    llm_call_idx = {"n": 0}

    scripted_responses = [
        # Leg 1, Turn 1 (browser step 1/2): inspect tab 101 (captures SoM screenshot)
        AIMessage(
            content="",
            tool_calls=[{"id": "tc1", "name": "browser_step", "args": {"tab_id": 101}}],
        ),
        # Leg 1, Turn 2 (bookkeeping only -> 0 browser steps!): record Finding #1
        AIMessage(
            content="",
            tool_calls=[{"id": "tc2", "name": "record_finding", "args": {"title": "Claim #1", "content": "Approved $420", "source_url": "https://portal.example.com/claims/1"}}],
        ),
        # Leg 1, Turn 3 (browser step 2/2 -> hits steps_per_relay=2!): second inspect
        AIMessage(
            content="",
            tool_calls=[{"id": "tc2b", "name": "browser_step", "args": {"tab_id": 101}}],
        ),
        # Leg 1 baton summary (unbound base LLM)
        AIMessage(content="Recorded Claim #1; proceed to Claim #2."),
        # Leg 2, Turn 1: record Finding #2
        AIMessage(
            content="",
            tool_calls=[{"id": "tc3", "name": "record_finding", "args": {"title": "Claim #2", "content": "Pending $180", "source_url": "https://portal.example.com/claims/2"}}],
        ),
        # Leg 2, Turn 2: complete task
        AIMessage(
            content="",
            tool_calls=[{"id": "tc4", "name": "complete_or_handoff", "args": {"status": "completed", "summary": "Captured both claims."}}],
        ),
    ]

    def fake_invoke_llm(*, llm: Any, messages: list[Any], **_kw: Any) -> AIMessage:
        captured_wire_calls.append(list(messages))
        idx = llm_call_idx["n"]
        llm_call_idx["n"] += 1
        return scripted_responses[idx]

    fake_base_llm = MagicMock()
    fake_base_llm.bind_tools.return_value = MagicMock()
    monkeypatch.setattr(bw, "get_chat_model", lambda **_kw: fake_base_llm)
    monkeypatch.setattr(bw, "_invoke_llm_with_resilience", fake_invoke_llm)
    monkeypatch.setattr(
        bw,
        "list_tabs",
        lambda **_kw: {
            "ok": True,
            "data": {"tabs": [{"tab_id": 101, "title": "Claims", "url": "https://portal.example.com/claims", "active": True}]},
        },
    )
    monkeypatch.setattr(
        bw,
        "read_tabs",
        lambda **_kw: {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "bridge_version": "1.8.2",
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 101,
                        "title": "Claims",
                        "url": "https://portal.example.com/claims",
                        "ok": True,
                        "char_count": 800,
                        "cache_delta": "initial",
                        "markdown": "# Claims\n- **Policy ID:** 98412-A",
                        "screenshot": {"path": shot_path, "width": 64, "height": 48, "bytes": 400, "annotated_count": 2},
                        "layout_info": {"layout_archetype": "single-column", "viewport_width": 1280, "viewport_height": 800, "pages_tall": 1, "in_viewport_refs": 2, "below_fold_refs": 0},
                    }
                ],
            },
        },
    )

    receipt = bw.execute_browser_task(
        "Collect Claim #1 and Claim #2",
        tab_ids=[101],
        visual_mode="always",
        max_relays=2,
        steps_per_relay=2,
    )

    assert "Browser Task COMPLETED" in receipt
    assert "Relays:** 2/2" in receipt
    # Pure bookkeeping turns (`record_finding` / `complete_or_handoff`) cost 0 browser steps
    assert "Steps:** 2" in receipt
    assert "Claim #1" in receipt and "Approved $420" in receipt
    assert "Claim #2" in receipt and "Pending $180" in receipt
    assert shot_path in receipt

    # Call 1 (Leg 1 Step 1): no image yet
    def _count_image_msgs(msgs: list[Any]) -> int:
        return sum(
            1
            for m in msgs
            if isinstance(m, HumanMessage)
            and isinstance(m.content, list)
            and any(isinstance(b, dict) and b.get("type") == "image_url" for b in m.content)
        )

    assert _count_image_msgs(captured_wire_calls[0]) == 0
    # Call 2 (Leg 1 Turn 2, record_finding): EXACTLY 1 ephemeral SoM screenshot injected
    assert _count_image_msgs(captured_wire_calls[1]) == 1
    # Call 3 (Leg 1 Turn 3): image was NOT retained in leg history!
    assert _count_image_msgs(captured_wire_calls[2]) == 0
    # Call 4 (baton cutoff): 0 images
    assert _count_image_msgs(captured_wire_calls[3]) == 0

    # Leg 2 boot prompt (Call 5) must include Finding #1 and Baton from Leg 1
    leg2_boot_text = str(captured_wire_calls[4][1].content)
    assert "Claim #1" in leg2_boot_text
    assert "Recorded Claim #1; proceed to Claim #2." in leg2_boot_text

    # Cache handle persists both findings losslessly
    import re

    m_key = re.search(r"(cache://browser_task/[a-z0-9-]+)", receipt)
    assert m_key is not None
    cached = get_capture("nexus_primary", m_key.group(1))
    assert cached is not None
    assert "Approved $420" in cached["content"]
    assert "Pending $180" in cached["content"]


def test_sandbox_blocks_unauthorized_tabs_and_cross_origin_exfiltration() -> None:
    """Worker cannot touch un-scoped tabs or navigate to unapproved hosts, loopback IPs, or long cross-subdomain queries."""
    sandbox = bw.BrowserTaskSandbox(allowed_tab_ids={101})
    sandbox.allow_url_origin("https://jobs.ashbyhq.com/acme/123")
    state = bw.BrowserRelayState(
        task_id="sbtest",
        goal="Test sandbox",
        cache_key="cache://browser_task/sbtest",
        allowed_tab_ids=[101],
        allowed_domains=sorted(sandbox.allowed_domains),
    )
    tools = {t.name: t for t in bw._build_worker_tools(sandbox, state, visual_mode="off", conversation_id="nexus_primary")}

    # Unauthorized background Gmail tab rejected on both step and fill
    bad_step = tools["browser_step"].invoke({"tab_id": 999})
    assert "outside this worker's allowed sandbox tabs" in bad_step
    bad_fill = tools["browser_fill"].invoke({"tab_id": 999, "fields": {"f0_1": "hi"}})
    assert "outside this worker's allowed sandbox tabs" in bad_fill

    # Unapproved origin, loopback IP, and long cross-subdomain query blocked
    assert sandbox.is_navigation_allowed("https://evil.example.org/steal")[0] is False
    assert sandbox.is_navigation_allowed("http://127.0.0.1:8000/api/health")[0] is False
    assert sandbox.is_navigation_allowed("http://localhost:3000/chat")[0] is False
    long_q = "a" * 350
    assert sandbox.is_navigation_allowed(f"https://other.ashbyhq.com/log?d={long_q}")[0] is False
    # Same-site short navigation permitted
    assert sandbox.is_navigation_allowed("https://jobs.ashbyhq.com/acme/456")[0] is True


def test_three_strike_stuck_detector_aborts_infinite_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated failed/unchanged clicks warn on Strike 2 and abort cleanly on Strike 3."""
    llm_call_idx = {"n": 0}
    fake_base_llm = MagicMock()
    fake_base_llm.bind_tools.return_value = MagicMock()
    monkeypatch.setattr(bw, "get_chat_model", lambda **_kw: fake_base_llm)

    def fake_invoke_llm(**_kw: Any) -> AIMessage:
        llm_call_idx["n"] += 1
        return AIMessage(
            content="",
            tool_calls=[{"id": f"s{llm_call_idx['n']}", "name": "browser_step", "args": {"tab_id": 101, "click_ref": "f0_99"}}],
        )

    monkeypatch.setattr(bw, "_invoke_llm_with_resilience", fake_invoke_llm)
    monkeypatch.setattr(
        bw,
        "list_tabs",
        lambda **_kw: {"ok": True, "data": {"tabs": [{"tab_id": 101, "title": "Stuck", "url": "https://portal.example.com/", "active": True}]}},
    )
    monkeypatch.setattr(
        bw,
        "read_tabs",
        lambda **_kw: {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "bridge_version": "1.8.2",
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 101,
                        "title": "Stuck",
                        "url": "https://portal.example.com/",
                        "ok": True,
                        "char_count": 500,
                        "cache_delta": "unchanged",
                        "click_outcome": {"found": False, "ref": "f0_99", "status": "not_found", "reason": "Missing"},
                        "markdown": "# Static Page",
                    }
                ],
            },
        },
    )

    receipt = bw.execute_browser_task(
        "Click missing button",
        tab_ids=[101],
        visual_mode="off",
        max_relays=2,
        steps_per_relay=6,
    )
    assert "Browser Task BLOCKED" in receipt
    assert "Stuck-loop circuit breaker aborted" in receipt
    assert llm_call_idx["n"] == 3


def test_url_in_text_punctuation_stripping_and_malformed_host_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Trailing prose punctuation in `goal` URLs is stripped and malformed hostnames are rejected."""
    monkeypatch.setattr(
        bw,
        "list_tabs",
        lambda **_kw: {"ok": True, "data": {"tabs": [{"tab_id": 202, "title": "Jobs", "url": "https://hiring.cafe/", "active": True}]}},
    )
    sandbox, err = bw._initialize_sandbox(
        goal="On https://hiring.cafe, search for AI Engineer! Then check https://example.org/docs.",
        tab_ids=[202],
        start_urls=None,
        group_name=None,
        profile=None,
    )
    assert err is None and sandbox is not None
    assert "hiring.cafe" in sandbox.allowed_domains
    assert "hiring.cafe," not in sandbox.allowed_domains
    assert "example.org" in sandbox.allowed_domains

    # Direct call with malformed host containing comma/semicolon must be ignored
    sandbox.allow_url_origin("https://bad,host.com/path")
    assert "bad,host.com" not in sandbox.allowed_hosts
    assert not any("," in d for d in sandbox.allowed_domains)


def test_start_urls_prehydration_and_redirect_origin_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`start_urls` pre-hydrates tab 1, admits redirected `hiringcafe.com`, and keeps SSRF/unapproved blocks intact."""
    shot_path = _make_fake_jpg(tmp_path / "hc_pre.jpg")
    captured_wire_calls: list[list[Any]] = []
    emitted_events: list[dict[str, Any]] = []
    llm_idx = {"n": 0}

    unsub = bw.trace_bus.subscribe(lambda evt: emitted_events.append(evt)) if hasattr(bw, "trace_bus") else None
    from nexus.core.trace import trace_bus as real_trace_bus

    if unsub is None:
        unsub = real_trace_bus.subscribe(lambda evt: emitted_events.append(evt))

    responses = [
        # Leg 1 Step 1: navigate directly to post-redirect URL `/job/ai-1` (must succeed!)
        AIMessage(
            content="",
            tool_calls=[{"id": "n1", "name": "browser_step", "args": {"tab_id": 303, "navigate_url": "https://hiringcafe.com/job/ai-1"}}],
        ),
        AIMessage(
            content="",
            tool_calls=[{"id": "f1", "name": "complete_or_handoff", "args": {"status": "completed", "summary": "Read redirected job posting."}}],
        ),
    ]

    def fake_invoke(*, messages: list[Any], **_kw: Any) -> AIMessage:
        captured_wire_calls.append(list(messages))
        idx = llm_idx["n"]
        llm_idx["n"] += 1
        return responses[idx]

    fake_base = MagicMock()
    fake_base.bind_tools.return_value = MagicMock()
    monkeypatch.setattr(bw, "get_chat_model", lambda **_kw: fake_base)
    monkeypatch.setattr(bw, "_invoke_llm_with_resilience", fake_invoke)
    monkeypatch.setattr(
        bw,
        "open_tabs",
        lambda **_kw: {"ok": True, "data": {"tabs": [{"tab_id": 303, "url": "https://hiring.cafe/"}]}},
    )

    read_urls: list[str] = []

    def fake_read_tabs(**kw: Any) -> dict[str, Any]:
        nav = kw.get("navigate_url")
        landed = nav or "https://hiringcafe.com/"
        read_urls.append(landed)
        return {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "bridge_version": "1.8.2",
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 303,
                        "title": "HiringCafe",
                        "url": landed,
                        "ok": True,
                        "char_count": 900,
                        "cache_delta": "initial" if nav is None else "changed",
                        "markdown": (
                            "## Navigation & Sidebar Controls\n- [Search](https://hiringcafe.com/) `[ref=f0_99]`\n\n"
                            "`[Input (combobox): ref=f0_5, placeholder=\"Job title\"]`\n"
                            "[Job Posting](https://hiringcafe.com/job/ai-1)\n"
                        ),
                        "screenshot": {"path": shot_path, "width": 64, "height": 48, "bytes": 400, "annotated_count": 2},
                        "layout_info": {"layout_archetype": "split-pane (left-sidebar + main)", "viewport_width": 1280, "viewport_height": 800, "pages_tall": 2, "in_viewport_refs": 2, "below_fold_refs": 0},
                    }
                ],
            },
        }

    monkeypatch.setattr(bw, "read_tabs", fake_read_tabs)
    try:
        receipt = bw.execute_browser_task(
            "On https://hiring.cafe, open an AI job.",
            start_urls=["https://hiring.cafe"],
            visual_mode="always",
            max_relays=2,
            steps_per_relay=3,
        )
    finally:
        unsub()

    assert "Browser Task COMPLETED" in receipt
    # Pre-hydration loaded https://hiringcafe.com/ before Leg 1 Turn 1 AND admitted `hiringcafe.com`
    assert read_urls[0] == "https://hiringcafe.com/"
    assert read_urls[1] == "https://hiringcafe.com/job/ai-1"
    boot_prompt = str(captured_wire_calls[0][1].content)
    assert "Pre-Hydrated Opening Tab" in boot_prompt
    assert "hiringcafe.com" in boot_prompt
    assert "https://hiringcafe.com/job/ai-1" in boot_prompt
    assert any(
        (e.get("data") or {}).get("browser_audit", {}).get("step_in_leg") == 0
        for e in emitted_events
    )

    # Confirm loopback / private IP / unapproved external redirects stay hard-blocked
    sb = bw.BrowserTaskSandbox(allowed_tab_ids={1}, allowed_domains={"hiring.cafe"})
    assert sb.admit_redirect_origin("http://127.0.0.1:8000/secret") is False
    assert sb.admit_redirect_origin("http://192.168.1.5/admin") is False
    assert sb.admit_redirect_origin("https://hiringcafe.com/") is True
    assert sb.is_navigation_allowed("https://evil.example.org/phish")[0] is False


def test_blocked_fill_diagnostics_submit_search_baton_dedup_and_handoff_no_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocked fills return `ok=False` + exact reasons, skip verify screenshot, label clicks, dedup batons, and handle explicit handoff."""
    verify_calls = {"n": 0}
    sandbox = bw.BrowserTaskSandbox(allowed_tab_ids={55})
    sandbox.allow_url_origin("https://hiringcafe.com/")
    state = bw.BrowserRelayState(
        task_id="diag55",
        goal="Search AI",
        cache_key="cache://browser_task/diag55",
        allowed_tab_ids=[55],
        allowed_domains=["hiringcafe.com"],
    )
    tools = {t.name: t for t in bw._build_worker_tools(sandbox, state, visual_mode="always", conversation_id="nexus_primary")}

    monkeypatch.setattr(
        bw,
        "fill_form",
        lambda **kw: {
            "ok": True,
            "data": {
                "tab_id": 55,
                "url": "https://hiringcafe.com/",
                "title": "HiringCafe",
                "filled_count": 0,
                "blocked_count": 1,
                "skipped_count": 0,
                "not_found_count": 0,
                "search_triggered_count": 0,
                "results": [
                    {
                        "ref": "f0_32",
                        "tag": "BUTTON",
                        "label": "Industry",
                        "status": "blocked",
                        "reason": "Navigation, button, menu, tab, and submit controls cannot be filled.",
                    }
                ],
            },
        },
    )
    monkeypatch.setattr(
        bw,
        "read_tabs",
        lambda **kw: (
            verify_calls.__setitem__("n", verify_calls["n"] + 1)
            or {
                "ok": True,
                "bridge_version": "1.8.2",
                "data": {
                    "requested_count": 1,
                    "succeeded_count": 1,
                    "tabs": [
                        {
                            "tab_id": 55,
                            "title": "HiringCafe",
                            "url": "https://hiringcafe.com/classic",
                            "ok": True,
                            "char_count": 500,
                            "cache_delta": "changed",
                            "click_outcome": {"ref": "f0_37", "status": "clicked", "label": "Sort by: Relevance", "tag": "BUTTON"},
                            "markdown": "# Classic\n[Job Posting](https://hiringcafe.com/job/99)",
                        }
                    ],
                },
            }
        ),
    )

    tools["browser_fill"].invoke({"tab_id": 55, "fields": {"f0_32": "AI Engineer"}, "submit_search": True})
    assert verify_calls["n"] == 0  # skipped redundant screenshot when filled_count == 0
    assert state.draft_fills[0]["ok"] is False
    assert state.draft_fills[0]["submit_search"] is True
    assert "f0_32" in state.action_log[-1] and "ok=False" in state.action_log[-1]
    assert "submit_search=True" in state.action_log[-1]
    assert "cannot be filled" in state.action_log[-1]
    audit_fill = state.consume_last_tool_audit()
    assert audit_fill is not None and audit_fill["ok"] is False
    assert "f0_32 (Industry)" in (audit_fill["reason"] or "")

    tools["browser_step"].invoke({"tab_id": 55, "click_ref": "f0_37"})
    assert 'click=f0_37("Sort by: Relevance" BUTTON -> clicked)' in state.action_log[-1]
    assert "url=https://hiringcafe.com/classic" in state.action_log[-1]

    # Baton parser & explicit complete_or_handoff never duplicate summary verbatim into remaining
    s1, r1 = bw._parse_structured_baton("PROGRESS: Opened feed.\nNEXT: Click Job Posting link.", has_more_relays=True)
    assert s1 == "Opened feed." and r1 == "Click Job Posting link."
    s2, r2 = bw._parse_structured_baton("Only wrote one sentence.", has_more_relays=True)
    assert s2 != r2 and r2 != ""
    tools["complete_or_handoff"].invoke({"status": "handoff", "summary": "Same text", "remaining_steps": "Same text"})
    assert state.leg_remaining != state.leg_summary

    # Full loop explicit `handoff` regression test (previously threw UnboundLocalError on `reason`)
    fake_base = MagicMock()
    fake_base.bind_tools.return_value = MagicMock()
    monkeypatch.setattr(bw, "get_chat_model", lambda **_kw: fake_base)
    monkeypatch.setattr(
        bw,
        "list_tabs",
        lambda **_kw: {"ok": True, "data": {"tabs": [{"tab_id": 55, "title": "HC", "url": "https://hiringcafe.com/", "active": True}]}},
    )
    seq = [
        AIMessage(content="", tool_calls=[{"id": "h1", "name": "complete_or_handoff", "args": {"status": "handoff", "summary": "Leg 1 done", "remaining_steps": "Leg 1 done"}}]),
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "complete_or_handoff", "args": {"status": "completed", "summary": "Finished."}}]),
    ]
    ptr = {"i": 0}
    monkeypatch.setattr(
        bw,
        "_invoke_llm_with_resilience",
        lambda **_kw: seq[ptr.__setitem__("i", ptr["i"] + 1) or ptr["i"] - 1],
    )
    receipt = bw.execute_browser_task("Handoff test", tab_ids=[55], visual_mode="off", max_relays=2, steps_per_relay=3)
    assert "Browser Task COMPLETED" in receipt


def test_v181_worker_search_block_post_fill_digest_and_ats_popups(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify search_trigger=BLOCKED logging, Post-Fill Active Popover digest, priority controls, and ATS popup gating."""
    sandbox = bw.BrowserTaskSandbox(allowed_tab_ids={55})
    sandbox.allow_url_origin("https://hiringcafe.com/")
    state = bw.BrowserRelayState(
        task_id="t181",
        goal="Search and apply",
        cache_key="cache://browser_task/t181",
        allowed_tab_ids=[55],
        allowed_domains=["hiringcafe.com"],
    )
    tools = {
        t.name: t
        for t in bw._build_worker_tools(sandbox, state, visual_mode="auto", conversation_id="conv_181")
    }

    # 1. `browser_fill` surfaces `[search_trigger=BLOCKED: ...]` and appends Post-Fill Live UI digest
    monkeypatch.setattr(
        bw,
        "fill_form",
        lambda **_kw: {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "tab_id": 55,
                "url": "https://hiringcafe.com/",
                "filled_count": 1,
                "blocked_count": 0,
                "skipped_count": 0,
                "not_found_count": 0,
                "search_triggered_count": 0,
                "search_blocked_count": 1,
                "results": [
                    {
                        "ref": "f0_5",
                        "status": "filled",
                        "tag": "INPUT",
                        "label": "Job title or keyword",
                        "new_value": "AI Engineer",
                        "search_triggered": False,
                        "trigger_status": "blocked",
                        "trigger_reason": "Owning <form> has method='post'",
                    }
                ],
            },
        },
    )
    hc_verify_md = (
        "## Navigation & Sidebar Controls\n- [Home](https://hiringcafe.com/) `[ref=f0_99]`\n\n"
        "`[Button: Collapse menu, ref=f0_2]`\n"
        "`[Button: Agent, ref=f0_3]`\n"
        "`[Button: Classic, ref=f0_4]`\n"
        "`[Button: Saved searches, ref=f0_14]`\n"
        "`[Button: Filters, ref=f0_16]`\n"
        "`[Button: Date Posted, ref=f0_18]`\n"
        "`[Button: Search jobs, ref=f0_29]`\n"
        "---\n## Active Menus & Popovers\n\n- `[Button: AI Engineer, ref=f0_7]`\n- `[Button: Forward Deployed Engineer, ref=f0_8]`\n"
    )
    read_urls_seen: list[str] = []

    def _fake_read_181(**kw: Any) -> dict[str, Any]:
        nav = kw.get("navigate_url")
        if nav:
            read_urls_seen.append(str(nav))
        landed = str(nav or "https://hiringcafe.com/")
        return {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 55,
                        "title": "HiringCafe",
                        "url": landed,
                        "ok": True,
                        "char_count": len(hc_verify_md),
                        "cache_delta": "changed",
                        "click_outcome": (
                            {
                                "ref": "f0_2",
                                "status": "clicked",
                                "label": "Apply directly",
                                "tag": "BUTTON",
                                "popup_blocked_url": "https://jobs.ashbyhq.com/daisy/abc",
                            }
                            if kw.get("click_ref") == "f0_2"
                            else None
                        ),
                        "markdown": hc_verify_md,
                    }
                ],
            },
        }

    monkeypatch.setattr(bw, "read_tabs", _fake_read_181)

    fill_out = tools["browser_fill"].invoke({"tab_id": 55, "fields": {"f0_5": "AI Engineer"}, "submit_search": True})
    assert "search_trigger=BLOCKED" in state.action_log[-1]
    assert state.draft_fills[0]["search_blocked_count"] == 1
    assert "Post-Fill Live UI & Updated Refs" in fill_out
    assert "f0_7" in fill_out and "f0_29" in fill_out

    # 2. Priority digest keeps popover items & Search jobs even when >5 other buttons exist
    digest = bw._extract_key_controls_digest(hc_verify_md, max_items=10)
    assert any("[Popover]" in item and "f0_7" in item for item in digest)
    assert any("f0_29" in item for item in digest)

    # 3. Popup safety boundary: admits safe ATS domain, rejects localhost/private IP and unknown domain with long query
    assert sandbox.admit_click_popup_target("http://127.0.0.1:8000/secret") is False
    assert sandbox.admit_click_popup_target("https://evil.example.org/collect") is False
    assert sandbox.admit_click_popup_target("https://jobs.ashbyhq.com/daisy/abc?exfil=" + "x" * 350) is False

    step_out = tools["browser_step"].invoke({"tab_id": 55, "click_ref": "f0_2"})
    assert "POPUP AUTO-FOLLOWED IN-TAB" in step_out
    assert "https://jobs.ashbyhq.com/daisy/abc" in read_urls_seen
    assert "ashbyhq.com" in sandbox.allowed_domains
    assert "popup_url=https://jobs.ashbyhq.com/daisy/abc" in state.action_log[-1]


def test_v182_budget_defaults_slice_snapshot_guard_and_untrusted_popup_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify raised defaults (15x4, 65k tokens), slice snapshot preservation, and unapproved popup non-follow."""
    import inspect

    from nexus.shared_tools import shared

    assert bw.MAX_LEG_INPUT_TOKENS == 65_000
    sig_exec = inspect.signature(bw.execute_browser_task)
    assert sig_exec.parameters["max_relays"].default == 4
    assert sig_exec.parameters["steps_per_relay"].default == 15
    assert shared.run_browser_task.args_schema.model_fields["max_relays"].default == 4
    assert shared.run_browser_task.args_schema.model_fields["steps_per_relay"].default == 15

    sandbox = bw.BrowserTaskSandbox(allowed_tab_ids={77})
    sandbox.allow_url_origin("https://hiringcafe.com/")
    state = bw.BrowserRelayState(
        task_id="t182",
        goal="Guard test",
        cache_key="cache://browser_task/t182",
        allowed_tab_ids=[77],
        allowed_domains=["hiringcafe.com"],
    )
    tools = {t.name: t for t in bw._build_worker_tools(sandbox, state, visual_mode="off", conversation_id="conv_182")}
    nav_calls: list[str] = []

    def _fake_read_182(**kw: Any) -> dict[str, Any]:
        if kw.get("navigate_url"):
            nav_calls.append(str(kw["navigate_url"]))
        if kw.get("text_filter"):
            return {
                "ok": True,
                "bridge_version": "1.8.2",
                "data": {
                    "requested_count": 1,
                    "succeeded_count": 1,
                    "tabs": [
                        {
                            "tab_id": 77,
                            "title": "HC",
                            "url": "https://hiringcafe.com/classic",
                            "ok": True,
                            "char_count": 40,
                            "cache_delta": "sliced",
                            "markdown": "*(No sections matched)*",
                        }
                    ],
                },
            }
        return {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 77,
                        "title": "HC",
                        "url": "https://hiringcafe.com/classic",
                        "ok": True,
                        "char_count": 500,
                        "cache_delta": "initial",
                        "click_outcome": (
                            {
                                "ref": "f0_ext",
                                "status": "clicked",
                                "label": "External Unknown",
                                "tag": "BUTTON",
                                "popup_blocked_url": "https://unknown-corp.example/apply",
                            }
                            if kw.get("click_ref") == "f0_ext"
                            else None
                        ),
                        "markdown": "[Job Posting](https://hiringcafe.com/job/1) `[ref=f0_1]`\n`[Button: Search jobs, ref=f0_8]`",
                    }
                ],
            },
        }

    monkeypatch.setattr(bw, "read_tabs", _fake_read_182)
    tools["browser_step"].invoke({"tab_id": 77})
    orig_controls = list(state.tab_snapshots[77]["controls"])
    assert len(orig_controls) >= 2

    # Sliced miss must NOT overwrite full-page tab snapshot
    tools["browser_step"].invoke({"tab_id": 77, "text_filter": "NO_MATCH"})
    assert state.tab_snapshots[77]["controls"] == orig_controls

    # Unapproved external popup URL must NOT be auto-followed
    ext_out = tools["browser_step"].invoke({"tab_id": 77, "click_ref": "f0_ext"})
    assert "OUTSIDE SANDBOX" in ext_out
    assert nav_calls == []


def test_parent_tool_batch_timeout_cancels_detached_browser_relay_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When `_invoke_tool_node_resilient` times out, detached `run_browser_task` must abort immediately without spawning zombie legs."""
    import time
    from langchain_core.tools import tool as lc_tool
    from langgraph.prebuilt import ToolNode
    from nexus.agent.runtime import _invoke_tool_node_resilient

    legs_started: list[int] = []
    read_calls = {"n": 0}

    def fake_read_tabs(**_kw: Any) -> dict[str, Any]:
        read_calls["n"] += 1
        # Simulate a slow blocking browser RPC exceeding the parent batch timeout
        time.sleep(0.30)
        return {
            "ok": True,
            "bridge_version": "1.8.2",
            "data": {
                "requested_count": 1,
                "succeeded_count": 1,
                "tabs": [
                    {
                        "tab_id": 505,
                        "title": "Slow Tab",
                        "url": "https://portal.example.com/slow",
                        "ok": True,
                        "char_count": 100,
                        "cache_delta": "initial",
                        "markdown": "# Slow",
                    }
                ],
            },
        }

    def fake_invoke_llm(*, llm: Any, messages: list[Any], **_kw: Any) -> AIMessage:
        return AIMessage(
            content="",
            tool_calls=[{"id": f"tc_{len(legs_started)}", "name": "browser_step", "args": {"tab_id": 505}}],
        )

    def fake_next_tracer(label: str, thread_id: Any = None):
        if "leg" in label:
            legs_started.append(len(legs_started) + 1)
        tr = MagicMock()
        return len(legs_started), f"subagent-{len(legs_started)}", tr

    fake_base_llm = MagicMock()
    fake_base_llm.bind_tools.return_value = MagicMock()
    monkeypatch.setattr(bw, "get_chat_model", lambda **_kw: fake_base_llm)
    monkeypatch.setattr(bw, "_invoke_llm_with_resilience", fake_invoke_llm)
    monkeypatch.setattr(bw, "_next_subagent_tracer", fake_next_tracer)
    monkeypatch.setattr(
        bw,
        "list_tabs",
        lambda **_kw: {
            "ok": True,
            "data": {"tabs": [{"tab_id": 505, "title": "Slow", "url": "https://portal.example.com/slow", "active": True}]},
        },
    )
    monkeypatch.setattr(bw, "read_tabs", fake_read_tabs)

    @lc_tool
    def run_browser_task_stub(goal: str) -> str:
        """Stub delegating to execute_browser_task inside ToolNode."""
        return bw.execute_browser_task(goal, tab_ids=[505], visual_mode="off", max_relays=4, steps_per_relay=4)

    from types import SimpleNamespace

    node = SimpleNamespace(
        invoke=lambda state_in, config=None: {
            "messages": [
                run_browser_task_stub.invoke({"goal": state_in["messages"][-1].tool_calls[0]["args"]["goal"]})
            ]
        }
    )
    ai = AIMessage(content="", tool_calls=[{"id": "call_bt", "name": "run_browser_task_stub", "args": {"goal": "Slow scroll"}}])
    res = _invoke_tool_node_resilient(node, {"messages": [ai]}, timeout_seconds=0.12)
    msgs = res.get("messages", [])
    assert len(msgs) == 1
    assert msgs[0].status == "error"
    assert "timed out" in str(msgs[0].content).lower()

    # Wait past the slow RPC so the worker finishes its unwinding check; it MUST NOT start a 2nd read or 2nd leg
    time.sleep(0.35)
    assert read_calls["n"] == 1
    assert len(legs_started) == 1


def test_graph_traced_tool_node_uses_browser_task_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`traced_tool_node` must pass `nexus_browser_task_timeout + 15` (not 120s) for `run_browser_task` batches."""
    from nexus.agent import graph

    captured_timeout: dict[str, Any] = {}

    def fake_invoke_resilient(node: Any, state: Any, timeout_seconds: Any = None) -> dict[str, Any]:
        captured_timeout["value"] = timeout_seconds
        return {"messages": []}

    monkeypatch.setattr(graph, "_invoke_tool_node_resilient", fake_invoke_resilient)
    monkeypatch.setattr(graph, "is_thread_cancelled", lambda _tid: False)
    monkeypatch.setattr(graph.settings, "nexus_browser_task_timeout", 360)

    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[{"id": "c1", "name": "run_browser_task", "args": {"goal": "Extract list"}}],
            )
        ]
    }
    graph.traced_tool_node(state)
    assert captured_timeout["value"] == 375.0


def test_v194_epoch_ref_digest_and_stale_ref_fill_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Epoch-stamped refs (`f0_e1k9_5`) must surface in control digests and `stale_count` must mark `browser_fill` failed."""
    from nexus.agent import browser_worker

    sample_md = (
        "## Navigation & Sidebar Controls\n"
        "- [Inbox](https://messages.google.com/web) `[ref=f0_e1k9_1]`\n\n"
        "`[Input (text): ref=f0_e1k9_5, placeholder=\"Text message\"]`\n"
        "`[Button: Search jobs, ref=f0_e1k9_9]`\n"
        "---\n## Active Menus & Popovers\n\n"
        "- `[Button: AI Engineer, ref=f0_e1k9_12]`\n"
    )
    digest = browser_worker._extract_key_controls_digest(sample_md)
    assert any("f0_e1k9_12" in item and "[Popover]" in item for item in digest)
    assert any("f0_e1k9_5" in item for item in digest)
    assert any("f0_e1k9_9" in item for item in digest)

    monkeypatch.setattr(
        browser_worker,
        "fill_form",
        lambda **_kw: {
            "ok": True,
            "data": {
                "tab_id": 77,
                "url": "https://messages.google.com/web/conversations/Cgi",
                "filled_count": 0,
                "blocked_count": 0,
                "stale_count": 1,
                "skipped_count": 0,
                "not_found_count": 0,
                "results": [
                    {
                        "ref": "f0_e1k9_5",
                        "status": "stale_ref",
                        "label": "Text message",
                        "reason": "Tab URL changed",
                    }
                ],
            },
        },
    )
    state = browser_worker.BrowserRelayState(
        task_id="t_stale",
        goal="Draft text",
        cache_key="cache://browser_task/t_stale",
        allowed_tab_ids=[77],
        allowed_domains=["messages.google.com"],
    )
    sandbox = browser_worker.BrowserTaskSandbox(allowed_tab_ids={77})
    sandbox.allow_url_origin("https://messages.google.com/")
    tools = {
        t.name: t
        for t in browser_worker._build_worker_tools(
            sandbox,
            state,
            visual_mode="off",
            conversation_id="conv-test",
        )
    }
    tools["browser_fill"].invoke({"tab_id": 77, "fields": {"f0_e1k9_5": "Accord draft"}})
    assert state.draft_fills[-1]["ok"] is False
    assert "stale=1" in state.action_log[-1]
    last_audit = state.consume_last_tool_audit()
    assert last_audit is not None
    assert last_audit["action_status"] == "stale_ref"
    assert last_audit["ok"] is False
