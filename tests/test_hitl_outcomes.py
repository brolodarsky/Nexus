"""Tests for asynchronous HITL outcome notices, turn-start delivery, `get_hitl_outcomes`, and API reject reasons.

Every test runs against isolated temporary SQLite databases (`hitl.db`, `chats.db`) and a temp `Vault/`.
"""
import asyncio
from pathlib import Path
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
import pytest

from nexus.agent import api as agent_api
from nexus.agent.runtime import register_cancel_event, unregister_cancel_event
from nexus.core import chats_db
from nexus.core import hitl_queue as hq
from nexus.mcp.server import mcp
from nexus.shared_tools import shared as shared_mod


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate `hitl.db`, `chats.db`, and `Vault/` under `tmp_path`."""
    (tmp_path / "Vault").mkdir()
    monkeypatch.setattr(hq, "DB_PATH", tmp_path / "hitl.db")
    hq.init_db()
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "chats.db")
    chats_db.init_db()
    return tmp_path


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / "Vault" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return path


def _stage(
    rel: str,
    original,
    proposed: str,
    *,
    conversation_id: str | None = "conv-1",
    thread_id: str | None = None,
    action_type: str | None = None,
) -> int:
    return hq.add_transaction(
        agent_name="nexus_agent",
        action_type=action_type or ("modify" if original is not None else "create"),
        target_file=f"Vault/{rel}",
        original_content=original,
        proposed_content=proposed,
        reasoning="test staging",
        conversation_id=conversation_id,
        thread_id=thread_id if thread_id is not None else conversation_id,
    )


# ── Outcome Ledger Lifecycle Coverage ────────────────────────────────────────


def test_hitl_outcomes_record_full_lifecycle(isolated_env: Path) -> None:
    """Verify approved (clean + forced), rejected (with/without reason), stale_base, rebased, conflict, and rollback."""
    root = isolated_env

    # 1. Clean approval -> approved
    _write(root, "Clean.md", "v1\n")
    tx_clean = _stage("Clean.md", "v1\n", "v1\nv2\n", conversation_id="conv-life")
    hq.commit_transaction(tx_clean, root)
    outcomes = hq.get_hitl_outcomes(conversation_id="conv-life")
    assert outcomes[0]["outcome"] == "approved"
    assert outcomes[0]["forced"] == 0
    assert outcomes[0]["tx_id"] == tx_clean

    # 2. Clean rollback -> rolled_back
    hq.rollback_transaction(tx_clean, root)
    outcomes = hq.get_hitl_outcomes(conversation_id="conv-life")
    assert outcomes[0]["outcome"] == "rolled_back"
    assert outcomes[0]["tx_status"] == "rolled_back"

    # 3. Reject with and without reason -> rejected + transactions.rejection_reason
    _write(root, "RejectMe.md", "a\n")
    tx_rej_reason = _stage("RejectMe.md", "a\n", "b\n", conversation_id="conv-life")
    res_rej = hq.reject_transaction(tx_rej_reason, reason="Use bullet points instead of prose.")
    assert res_rej["reason"] == "Use bullet points instead of prose."
    tx_row = hq.get_transaction(tx_rej_reason)
    assert tx_row["status"] == "rejected"
    assert tx_row["rejection_reason"] == "Use bullet points instead of prose."
    assert tx_row["resolved_at"] is not None

    tx_rej_blank = _stage("RejectBlank.md", None, "new\n", conversation_id="conv-life")
    res_blank = hq.reject_transaction(tx_rej_blank, reason="   ")
    assert res_blank["reason"] is None
    assert hq.get_transaction(tx_rej_blank)["rejection_reason"] is None

    # 4. Stale base on commit -> stale_base, then rebase -> rebased, then forced commit -> approved (forced=1)
    _write(root, "Drift.md", "# Title\n\nline 1\n\nline 2\n")
    tx_drift = _stage(
        "Drift.md",
        "# Title\n\nline 1\n\nline 2\n",
        "# Title\n\nline 1\n\nline 2 agent\n",
        conversation_id="conv-life",
    )
    _write(root, "Drift.md", "# Title Human\n\nline 1\n\nline 2\n")
    with pytest.raises(hq.StaleBaseError):
        hq.commit_transaction(tx_drift, root)
    assert hq.get_hitl_outcomes(conversation_id="conv-life", status="stale_base")[0]["tx_id"] == tx_drift

    hq.rebase_transaction(tx_drift, root)
    assert hq.get_hitl_outcomes(conversation_id="conv-life", status="rebased")[0]["tx_id"] == tx_drift

    # Force approve over another drift -> approved (forced=1), then stale rollback -> stale_base, then forced rollback -> rolled_back (forced=1)
    _write(root, "Drift.md", "# Title Human 2\n\nline 1\n\nline 2\n")
    hq.commit_transaction(tx_drift, root, force=True)
    latest_approved = hq.get_hitl_outcomes(conversation_id="conv-life", status="approved")[0]
    assert latest_approved["tx_id"] == tx_drift
    assert latest_approved["forced"] == 1

    _write(root, "Drift.md", "# Title Human 3\n\nchanged after approval\n")
    with pytest.raises(hq.StaleBaseError):
        hq.rollback_transaction(tx_drift, root)
    assert hq.get_hitl_outcomes(conversation_id="conv-life", status="stale_base")[0]["tx_id"] == tx_drift

    hq.rollback_transaction(tx_drift, root, force=True)
    latest_rb = hq.get_hitl_outcomes(conversation_id="conv-life", status="rolled_back")[0]
    assert latest_rb["tx_id"] == tx_drift
    assert latest_rb["forced"] == 1

    # 5. Rebase conflict -> rebase_conflict
    _write(root, "Conflict.md", "a\nb\nc\n")
    tx_conf = _stage("Conflict.md", "a\nb\nc\n", "a\nagent\nc\n", conversation_id="conv-life")
    _write(root, "Conflict.md", "a\nhuman\nc\n")
    with pytest.raises(hq.MergeConflictError):
        hq.rebase_transaction(tx_conf, root)
    assert hq.get_hitl_outcomes(conversation_id="conv-life", status="rebase_conflict")[0]["tx_id"] == tx_conf


def test_subagent_thread_id_routes_outcome_to_parent_conversation(isolated_env: Path) -> None:
    """Tickets staged with `conversation_id=None` and `thread_id='<conv>:subagent-1'` must route to `<conv>`."""
    _write(isolated_env, "SubNote.md", "hello\n")
    tx_id = _stage(
        "SubNote.md",
        "hello\n",
        "hello subagent\n",
        conversation_id=None,
        thread_id="conv-parent-99:subagent-2",
    )
    hq.reject_transaction(tx_id, reason="Keep original greeting")
    undelivered = hq.get_undelivered_hitl_outcomes("conv-parent-99")
    assert len(undelivered) == 1
    assert undelivered[0]["tx_id"] == tx_id
    assert undelivered[0]["conversation_id"] == "conv-parent-99"


# ── Turn-Start Injection, Consumption & Revert Reopening ─────────────────────


def test_turn_start_injection_consumes_once_and_reopens_on_revert(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify turn-start injection wire order, single-delivery marking, in-flight safety, and revert reopening."""
    root = isolated_env
    conv_id = chats_db.create_conversation(title="HITL Notice Flow")
    _write(root, "Plan.md", "old\n")
    tx_id = _stage("Plan.md", "old\n", "new\n", conversation_id=conv_id)
    hq.reject_transaction(tx_id, reason="Do not overwrite Plan.md yet.")

    captured_prompts: list[str] = []

    def fake_graph_invoke(payload, config=None):
        human_text = payload["messages"][-1].content
        captured_prompts.append(human_text)
        return {"messages": list(payload["messages"]) + [AIMessage(content="Understood, keeping Plan.md unchanged.")]}

    monkeypatch.setattr(agent_api.nexus_graph, "invoke", fake_graph_invoke)

    # Turn 1 receives the undelivered rejection notice after [Current Time: ...] and before query
    res1 = agent_api.run_nexus_agent_with_trace("Check status", thread_id=conv_id, source="chat")
    assert res1["response"] == "Understood, keeping Plan.md unchanged."
    assert len(captured_prompts) == 1
    p1 = captured_prompts[0]
    assert p1.startswith("[Current Time:")
    assert "[HITL Outcomes Since Last Turn]" in p1
    assert p1.index("[Current Time:") < p1.index("[HITL Outcomes Since Last Turn]") < p1.index("Check status")
    assert "Do not overwrite Plan.md yet." in p1
    assert f"Ticket #{tx_id} [REJECTED]" in p1

    # Notice is now marked delivered with Turn 1's run_id
    assert hq.get_undelivered_hitl_outcomes(conv_id) == []

    # Turn 2 must NOT re-inject the already-delivered notice
    agent_api.run_nexus_agent_with_trace("Follow up", thread_id=conv_id, source="chat")
    assert "[HITL Outcomes Since Last Turn]" not in captured_prompts[1]

    # Log UI messages matching Turn 1 + Turn 2 and revert Turn 2 (no notices), then revert Turn 1 (reopens notice!)
    chats_db.log_message(role="user", content="Check status", conversation_id=conv_id, run_id=res1["run_id"])
    chats_db.log_message(role="assistant", content=res1["response"], conversation_id=conv_id, run_id=res1["run_id"])

    revert_res = chats_db.revert_last_turn(conv_id)
    assert revert_res is not None
    assert res1["run_id"] in revert_res["reverted_run_ids"]

    reopened = hq.get_undelivered_hitl_outcomes(conv_id)
    assert len(reopened) == 1
    assert reopened[0]["tx_id"] == tx_id
    assert reopened[0]["delivered_at"] is None


def test_in_flight_outcome_and_failed_turn_do_not_drop_notices(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify (1) outcomes arriving mid-turn stay undelivered for the next turn, and (2) failed/aborted turns don't consume notices."""
    root = isolated_env
    conv_id = chats_db.create_conversation(title="Failure & Race Safety")
    _write(root, "Initial.md", "v1\n")
    tx_initial = _stage("Initial.md", "v1\n", "v2\n", conversation_id=conv_id)
    hq.commit_transaction(tx_initial, root)

    # 1. Failing graph invoke must NOT mark tx_initial's outcome delivered
    def failing_invoke(payload, config=None):
        raise RuntimeError("Simulated LLM outage")

    monkeypatch.setattr(agent_api.nexus_graph, "invoke", failing_invoke)
    err_res = agent_api.run_nexus_agent_with_trace("Try turn", thread_id=conv_id, source="chat")
    assert "Simulated LLM outage" in err_res["response"]
    assert len(hq.get_undelivered_hitl_outcomes(conv_id)) == 1

    # 2. Cancelled turn must NOT mark notices delivered either
    cancel_ev = threading.Event()
    register_cancel_event(conv_id, cancel_ev)
    try:
        def cancelling_invoke(payload, config=None):
            cancel_ev.set()
            return {"messages": list(payload["messages"]) + [AIMessage(content="Aborted")]}

        monkeypatch.setattr(agent_api.nexus_graph, "invoke", cancelling_invoke)
        agent_api.run_nexus_agent_with_trace("Cancel mid-turn", thread_id=conv_id, source="chat")
        assert len(hq.get_undelivered_hitl_outcomes(conv_id)) == 1
    finally:
        unregister_cancel_event(conv_id)

    # 3. Outcome arriving DURING an active turn remains undelivered for the next turn
    _write(root, "MidTurn.md", "a\n")
    tx_mid = _stage("MidTurn.md", "a\n", "b\n", conversation_id=conv_id)

    def mid_turn_invoke(payload, config=None):
        # Reviewer approves tx_mid while this turn is still executing
        hq.commit_transaction(tx_mid, root)
        return {"messages": list(payload["messages"]) + [AIMessage(content="Done")]}

    monkeypatch.setattr(agent_api.nexus_graph, "invoke", mid_turn_invoke)
    agent_api.run_nexus_agent_with_trace("Proceed", thread_id=conv_id, source="chat")

    remaining = hq.get_undelivered_hitl_outcomes(conv_id)
    assert [o["tx_id"] for o in remaining] == [tx_mid]


# ── Unified Tool & FastAPI Route Coverage ────────────────────────────────────


def test_get_hitl_outcomes_tool_and_mcp_parity(isolated_env: Path) -> None:
    """Verify `@tool get_hitl_outcomes` filtering (`scope`, `status`, `only_undelivered`) and FastMCP callability."""
    root = isolated_env
    _write(root, "One.md", "1\n")
    _write(root, "Two.md", "2\n")
    tx_1 = _stage("One.md", "1\n", "1b\n", conversation_id="conv-a")
    tx_2 = _stage("Two.md", "2\n", "2b\n", conversation_id="conv-b")
    tx_pending = _stage("Pending.md", None, "pending\n", conversation_id="conv-a")

    hq.commit_transaction(tx_1, root)
    hq.reject_transaction(tx_2, reason="Wrong folder")

    tok = hq.set_hitl_execution_context(conversation_id="conv-a", thread_id="conv-a")
    try:
        current_out = shared_mod.get_hitl_outcomes.invoke({"scope": "current"})
        assert f"Ticket #{tx_1} [APPROVED]" in current_out
        assert f"Ticket #{tx_2}" not in current_out
        assert "Pending HITL tickets in scope: 1." in current_out

        pending_out = shared_mod.get_hitl_outcomes.invoke({"scope": "current", "status": "pending"})
        assert f"Ticket #{tx_pending} [PENDING]" in pending_out
        assert "Vault/Pending.md" in pending_out

        all_rej = shared_mod.get_hitl_outcomes.invoke({"scope": "all", "status": "rejected"})
        assert f"Ticket #{tx_2} [REJECTED]" in all_rej
        assert "Wrong folder" in all_rej
        assert f"Ticket #{tx_1}" not in all_rej

        # Mark conv-a outcome delivered -> only_undelivered=True excludes it
        oid = hq.get_undelivered_hitl_outcomes("conv-a")[0]["id"]
        hq.mark_hitl_outcomes_delivered([oid], run_id="run-1")
        undeliv_a = shared_mod.get_hitl_outcomes.invoke({"scope": "current", "only_undelivered": True})
        assert "No HITL outcomes found" in undeliv_a

        # FastMCP execution check
        mcp_res = asyncio.run(mcp.call_tool("get_hitl_outcomes", {"scope": "all", "status": "rejected"}))
        assert "Wrong folder" in str(mcp_res)
    finally:
        hq.reset_hitl_execution_context(tok)


def test_hitl_api_reject_reason_and_outcomes_route(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify POST /api/hitl/{id}/reject (blank & JSON reason) and GET /api/hitl/outcomes route priority."""
    from nexus.api.routers import hitl as hitl_router

    monkeypatch.setattr(hitl_router, "PROJECT_ROOT", isolated_env)
    app = FastAPI()
    app.include_router(hitl_router.router, prefix="/api/hitl")
    client = TestClient(app)

    _write(isolated_env, "ApiA.md", "a\n")
    _write(isolated_env, "ApiB.md", "b\n")
    tx_a = _stage("ApiA.md", "a\n", "a2\n", conversation_id="conv-api-1")
    tx_b = _stage("ApiB.md", "b\n", "b2\n", conversation_id="conv-api-2")

    # Empty POST body stays backward-compatible
    res_a = client.post(f"/api/hitl/{tx_a}/reject")
    assert res_a.status_code == 200
    assert res_a.json()["reason"] is None

    # JSON reason is saved and returned
    res_b = client.post(f"/api/hitl/{tx_b}/reject", json={"reason": "Too verbose"})
    assert res_b.status_code == 200
    assert res_b.json()["reason"] == "Too verbose"

    # GET /api/hitl/outcomes must resolve cleanly (not hit /{tx_id} with 422)
    out_res = client.get("/api/hitl/outcomes", params={"conversation_id": "conv-api-2", "status": "rejected"})
    assert out_res.status_code == 200
    rows = out_res.json()
    assert len(rows) == 1
    assert rows[0]["tx_id"] == tx_b
    assert rows[0]["detail"] == "Too verbose"
    assert rows[0]["tx_status"] == "rejected"

    # GET /api/hitl/{tx_id} includes rejection_reason and resolved_at
    tx_detail = client.get(f"/api/hitl/{tx_b}").json()
    assert tx_detail["rejection_reason"] == "Too verbose"
    assert tx_detail["resolved_at"] is not None


# ── Context Manager Hygiene, Delete Cleanup & Retention Pruning (Roadmap #10) ─


def test_hitl_db_context_manager_rollback_and_stale_rollback_outcome(isolated_env: Path) -> None:
    """Verify `get_db_connection()` rolls back uncommitted writes on exception and preserves `stale_base` outcomes."""
    root = isolated_env
    _write(root, "Ctx.md", "v1\n")
    tx_id = _stage("Ctx.md", "v1\n", "v2\n", conversation_id="conv-ctx")

    # 1. Uncommitted insert inside `with get_db_connection()` rolls back when an error is raised
    with pytest.raises(RuntimeError, match="boom"):
        with hq.get_db_connection() as conn:
            conn.execute(
                "INSERT INTO hitl_outcomes (tx_id, outcome, action_type, target_file) VALUES (?, 'approved', 'modify', 'Vault/Ctx.md')",
                (tx_id,),
            )
            raise RuntimeError("boom")
    assert hq.get_hitl_outcomes(conversation_id="conv-ctx") == []

    # 2. Stale rollback commits its `stale_base` outcome before raising `StaleBaseError`
    hq.commit_transaction(tx_id, root)
    _write(root, "Ctx.md", "v2\nhuman edit\n")
    with pytest.raises(hq.StaleBaseError):
        hq.rollback_transaction(tx_id, root)
    stale_rows = hq.get_hitl_outcomes(conversation_id="conv-ctx", status="stale_base")
    assert len(stale_rows) == 1
    assert stale_rows[0]["tx_id"] == tx_id


def test_delete_conversation_cleans_up_pending_hitl_and_undelivered_outcomes(isolated_env: Path) -> None:
    """Deleting a conversation cancels pending cards (including subagents) and purges undelivered outcomes."""
    root = isolated_env
    conv_id = chats_db.create_conversation(title="Delete Cleanup Thread")
    other_conv = chats_db.create_conversation(title="Unrelated Thread")

    _write(root, "Approved.md", "a\n")
    _write(root, "PendingMain.md", "b\n")
    _write(root, "PendingSub.md", "c\n")
    _write(root, "Other.md", "d\n")

    tx_approved = _stage("Approved.md", "a\n", "a2\n", conversation_id=conv_id)
    hq.commit_transaction(tx_approved, root)  # Creates undelivered outcome for conv_id

    tx_pending_main = _stage("PendingMain.md", "b\n", "b2\n", conversation_id=conv_id)
    tx_pending_sub = _stage(
        "PendingSub.md",
        "c\n",
        "c2\n",
        conversation_id=None,
        thread_id=f"{conv_id}:subagent-1",
    )
    tx_other = _stage("Other.md", "d\n", "d2\n", conversation_id=other_conv)
    hq.reject_transaction(tx_other, reason="Keep unrelated")

    chats_db.delete_conversation(conv_id)

    assert hq.get_transaction(tx_approved)["status"] == "approved"
    main_row = hq.get_transaction(tx_pending_main)
    sub_row = hq.get_transaction(tx_pending_sub)
    assert main_row["status"] == "cancelled"
    assert main_row["resolved_at"] is not None
    assert sub_row["status"] == "cancelled"
    assert sub_row["resolved_at"] is not None
    assert hq.get_undelivered_hitl_outcomes(conv_id) == []

    # Unrelated conversation's pending/outcomes stay untouched
    assert hq.get_transaction(tx_other)["status"] == "rejected"
    assert len(hq.get_undelivered_hitl_outcomes(other_conv)) == 1


def test_prune_hitl_history_respects_retention_and_preserves_pending(isolated_env: Path) -> None:
    """`prune_hitl_history()` removes expired resolved rows while keeping pending tickets and recent rows."""
    root = isolated_env
    _write(root, "OldApproved.md", "1\n")
    _write(root, "OldRejected.md", "2\n")
    _write(root, "OldPending.md", "3\n")
    _write(root, "RecentApproved.md", "4\n")

    tx_old_app = _stage("OldApproved.md", "1\n", "1b\n", conversation_id="conv-prune")
    hq.commit_transaction(tx_old_app, root)
    tx_old_rej = _stage("OldRejected.md", "2\n", "2b\n", conversation_id="conv-prune")
    hq.reject_transaction(tx_old_rej, reason="Expired")
    tx_old_pend = _stage("OldPending.md", "3\n", "3b\n", conversation_id="conv-prune")
    tx_recent = _stage("RecentApproved.md", "4\n", "4b\n", conversation_id="conv-prune")
    hq.commit_transaction(tx_recent, root)

    # Backdate the 3 "old" tickets, their revisions, and outcomes to 120 days ago
    old_ts_sql = "datetime('now', '-120 days')"
    with hq.get_db_connection() as conn:
        for tid in (tx_old_app, tx_old_rej, tx_old_pend):
            conn.execute(
                f"UPDATE transactions SET created_at = {old_ts_sql}, resolved_at = CASE WHEN status = 'pending' THEN NULL ELSE {old_ts_sql} END WHERE id = ?",
                (tid,),
            )
            conn.execute(f"UPDATE revisions SET created_at = {old_ts_sql} WHERE tx_id = ?", (tid,))
            conn.execute(
                f"UPDATE hitl_outcomes SET created_at = {old_ts_sql}, delivered_at = CASE WHEN tx_id = ? THEN {old_ts_sql} ELSE NULL END WHERE tx_id = ?",
                (tx_old_app, tid),
            )
        conn.commit()

    # Retention disabled when <= 0
    disabled = hq.prune_hitl_history(retention_days=0)
    assert disabled["deleted_outcomes"] == 0
    assert disabled["deleted_revisions"] == 0
    assert disabled["deleted_transactions"] == 0

    # Dry run reports exact counts without deleting anything
    dry = hq.prune_hitl_history(retention_days=90, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["deleted_outcomes"] == 2
    assert dry["deleted_revisions"] == 1
    assert dry["deleted_transactions"] == 2
    assert hq.get_transaction(tx_old_app) is not None

    # Live prune deletes expired resolved rows + expired outcomes (delivered and abandoned), keeping pending + recent
    pruned = hq.prune_hitl_history(retention_days=90)
    assert pruned["dry_run"] is False
    assert pruned["deleted_outcomes"] == 2
    assert pruned["deleted_revisions"] == 1
    assert pruned["deleted_transactions"] == 2

    assert hq.get_transaction(tx_old_app) is None
    assert hq.get_transaction(tx_old_rej) is None
    assert hq.get_transaction(tx_old_pend)["status"] == "pending"
    assert hq.get_transaction(tx_recent)["status"] == "approved"
    assert len(hq.get_recent_revisions(limit=10)) == 1
    assert len(hq.get_hitl_outcomes(conversation_id="conv-prune")) == 1


# ── Multi-Contributor Provenance Fan-Out & Surgical Shared-Card Unstacking ────


def test_multi_conversation_stacked_edits_fan_out_outcomes_and_scope_visibility(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stacked edits from two conversations retain both IDs, appear in both pending scopes, and fan out outcomes."""
    root = isolated_env
    monkeypatch.setattr(shared_mod, "VAULT_PATH", root / "Vault")
    from nexus.shared_tools import vault_reader as vr_mod
    monkeypatch.setattr(vr_mod, "VAULT_PATH", root / "Vault")

    _write(root, "Tasks.md", "# Tasks\n- Task A\n- Task B\n")

    # Conversation 1 (Philly) stages Task A edit
    tok1 = hq.set_hitl_execution_context(
        conversation_id="conv-philly",
        thread_id="conv-philly",
        agent_id="external:antigravity",
        agent_role="External Agent",
    )
    try:
        res1 = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "target": "- Task A",
                "replacement": "- Task A (updated)",
                "reasoning": "Philly update",
            }
        )
        assert "staged to HITL queue" in res1
    finally:
        hq.reset_hitl_execution_context(tok1)

    # Conversation 2 (Pilot) stacks Task B edit onto the same pending card
    tok2 = hq.set_hitl_execution_context(
        conversation_id="conv-pilot",
        thread_id="conv-pilot",
        agent_id="external:antigravity",
        agent_role="External Agent",
    )
    try:
        res2 = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "target": "- Task B",
                "replacement": "- Task B (updated)",
                "reasoning": "Pilot update",
            }
        )
        assert "stacked onto existing pending HITL Transaction" in res2
    finally:
        hq.reset_hitl_execution_context(tok2)

    pending = hq.get_pending_transactions()
    assert len(pending) == 1
    tx_id = pending[0]["id"]
    assert pending[0]["contributor_conversation_ids"] == ["conv-philly", "conv-pilot"]

    # Both conversations see the pending ticket via `get_hitl_outcomes(scope="current", status="pending")`
    for conv in ("conv-philly", "conv-pilot"):
        tok = hq.set_hitl_execution_context(conversation_id=conv, thread_id=conv)
        try:
            out = shared_mod.get_hitl_outcomes.invoke({"scope": "current", "status": "pending"})
            assert f"Ticket #{tx_id} [PENDING]" in out
            assert "[co-staged: 2 convs]" in out
        finally:
            hq.reset_hitl_execution_context(tok)

    # Approving notifies BOTH conversations
    hq.commit_transaction(tx_id, root)
    philly_app = hq.get_undelivered_hitl_outcomes("conv-philly")
    pilot_app = hq.get_undelivered_hitl_outcomes("conv-pilot")
    assert len(philly_app) == 1 and philly_app[0]["outcome"] == "approved"
    assert len(pilot_app) == 1 and pilot_app[0]["outcome"] == "approved"
    assert "co-staged across 2 conversations" in (philly_app[0]["detail"] or "")
    assert "co-staged across 2 conversations" in (pilot_app[0]["detail"] or "")

    # Rolling back also notifies BOTH conversations (lineage survived compaction!)
    hq.rollback_transaction(tx_id, root)
    philly_rb = [o for o in hq.get_hitl_outcomes(conversation_id="conv-philly") if o["outcome"] == "rolled_back"]
    pilot_rb = [o for o in hq.get_hitl_outcomes(conversation_id="conv-pilot") if o["outcome"] == "rolled_back"]
    assert len(philly_rb) == 1 and philly_rb[0]["tx_id"] == tx_id
    assert len(pilot_rb) == 1 and pilot_rb[0]["tx_id"] == tx_id


def test_cancel_pending_transactions_unstacks_shared_cards_or_notifies_on_overlap(isolated_env: Path) -> None:
    """Cancelling one contributor unstacks cleanly when disjoint, or cancels & notifies sibling on overlap."""
    root = isolated_env
    base = "Line 1\n\nLine 2\n\nLine 3\n\nLine 4\n\nLine 5\n"

    # Subcase A: Trailing contributor cancels -> exact chain unwind keeps conv-a intact
    _write(root, "SubA.md", base)
    tx_a = _stage("SubA.md", base, "Line 1 A\n\nLine 2\n\nLine 3\n\nLine 4\n\nLine 5\n", conversation_id="conv-a")
    _stage("SubA.md", base, "Line 1 A\n\nLine 2\n\nLine 3\n\nLine 4\n\nLine 5 B\n", conversation_id="conv-b")
    cancelled_a = hq.cancel_pending_transactions_for_conversation("conv-b")
    assert tx_a not in cancelled_a
    tx_a_after = hq.get_transaction(tx_a)
    assert tx_a_after["status"] == "pending"
    assert tx_a_after["contributor_conversation_ids"] == ["conv-a"]
    assert "Line 1 A" in tx_a_after["proposed_content"]
    assert "Line 5 B" not in tx_a_after["proposed_content"]

    # Subcase B: Earlier non-overlapping contributor cancels -> 3-way merge preserves conv-b's hunk
    _write(root, "SubB.md", base)
    tx_b = _stage("SubB.md", base, "Line 1 A\n\nLine 2\n\nLine 3\n\nLine 4\n\nLine 5\n", conversation_id="conv-a")
    _stage("SubB.md", base, "Line 1 A\n\nLine 2\n\nLine 3\n\nLine 4\n\nLine 5 B\n", conversation_id="conv-b")
    cancelled_b = hq.cancel_pending_transactions_for_conversation("conv-a")
    assert tx_b not in cancelled_b
    tx_b_after = hq.get_transaction(tx_b)
    assert tx_b_after["status"] == "pending"
    assert tx_b_after["contributor_conversation_ids"] == ["conv-b"]
    assert "Line 1 A" not in tx_b_after["proposed_content"]
    assert "Line 5 B" in tx_b_after["proposed_content"]

    # Subcase C: Overlapping edits -> cancels card and sends rejected outcome notice to surviving conv-b
    _write(root, "SubC.md", "alpha\nbeta\ngamma\n")
    tx_c = _stage("SubC.md", "alpha\nbeta\ngamma\n", "alpha\nbeta-A\ngamma\n", conversation_id="conv-a")
    _stage("SubC.md", "alpha\nbeta\ngamma\n", "alpha\nbeta-A-then-B\ngamma\n", conversation_id="conv-b")
    cancelled_c = hq.cancel_pending_transactions_for_conversation("conv-a")
    assert tx_c in cancelled_c
    assert hq.get_transaction(tx_c)["status"] == "cancelled"
    surviving_notices = hq.get_undelivered_hitl_outcomes("conv-b")
    assert len(surviving_notices) == 1
    assert surviving_notices[0]["tx_id"] == tx_c
    assert surviving_notices[0]["outcome"] == "rejected"
    assert "reverted overlapping staged edits" in (surviving_notices[0]["detail"] or "")


def test_stacked_move_plus_modify_preserves_move_and_stacked_delete_clears_destination(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stacking `modify_file` onto a pending `move_file` preserves move; stacking `delete_file` clears destination."""
    root = isolated_env
    vault = root / "Vault"
    monkeypatch.setattr(shared_mod, "VAULT_PATH", vault)
    from nexus.shared_tools import vault_reader as vr_mod
    monkeypatch.setattr(vr_mod, "VAULT_PATH", vault)

    _write(root, "MoveMe.md", "Original body\n")
    shared_mod.move_file.invoke(
        {"source_path": "MoveMe.md", "destination_path": "Archive/MoveMe.md", "reasoning": "Archive note"}
    )
    shared_mod.modify_file.invoke(
        {
            "file_path": "MoveMe.md",
            "target": "Original body",
            "replacement": "Updated body",
            "reasoning": "Polish before archive",
        }
    )
    tx_move = hq.get_pending_for_file("Vault/MoveMe.md")
    assert tx_move is not None
    assert tx_move["action_type"] == "move"
    assert tx_move["destination_file"] == "Vault/Archive/MoveMe.md"

    hq.commit_transaction(tx_move["id"], root)
    assert not (vault / "MoveMe.md").exists()
    assert (vault / "Archive" / "MoveMe.md").read_text(encoding="utf-8") == "Updated body\n"

    # Stacking delete_file onto a pending move_file must clear destination_file
    _write(root, "MoveThenDel.md", "Temp\n")
    shared_mod.move_file.invoke(
        {"source_path": "MoveThenDel.md", "destination_path": "Archive/MoveThenDel.md", "reasoning": "Move"}
    )
    shared_mod.delete_file.invoke({"file_path": "MoveThenDel.md", "reasoning": "Actually delete"})
    tx_del = hq.get_pending_for_file("Vault/MoveThenDel.md")
    assert tx_del is not None
    assert tx_del["action_type"] == "delete"
    assert tx_del["destination_file"] is None


def test_prune_hitl_history_cleans_expired_external_adapter_tables(isolated_env: Path) -> None:
    """`prune_hitl_history()` removes expired external adapter ledger rows while keeping fresh ones."""
    import time
    from nexus.adapters import bridge

    old_ts = time.time() - (120 * 86400.0)
    fresh_ts = time.time()
    old_claim_ts = time.time() - 300.0

    with bridge._connect(isolated_env / "hitl.db") as conn:
        conn.execute(
            "INSERT INTO external_seen_rules (scope_id, rel_path_lower, rel_path, start_line, end_line, content_digest, seen_at) VALUES (?, ?, ?, 0, 0, 'aaa', ?)",
            ("old-scope", "a.md", "a.md", old_ts),
        )
        conn.execute(
            "INSERT INTO external_seen_rules (scope_id, rel_path_lower, rel_path, start_line, end_line, content_digest, seen_at) VALUES (?, ?, ?, 0, 0, 'bbb', ?)",
            ("new-scope", "b.md", "b.md", fresh_ts),
        )
        conn.execute(
            "INSERT INTO external_section_injections (scope_id, sec_rel_lower, sec_rel, content_digest, delivered, queued_at) VALUES (?, ?, ?, 'aaa', 1, ?)",
            ("old-scope", "sec/section instructions.md", "sec/Section Instructions.md", old_ts),
        )
        conn.execute(
            "INSERT INTO external_mcp_call_claims (tool_name, args_sha256, conversation_id, source_harness, agent_id, agent_role, created_at) VALUES ('modify_file', '111', 'old-conv', 'antigravity', 'external:antigravity', 'External Agent', ?)",
            (old_claim_ts,),
        )
        conn.execute(
            "INSERT INTO external_mcp_call_claims (tool_name, args_sha256, conversation_id, source_harness, agent_id, agent_role, created_at) VALUES ('modify_file', '222', 'new-conv', 'antigravity', 'external:antigravity', 'External Agent', ?)",
            (fresh_ts,),
        )

    dry = hq.prune_hitl_history(retention_days=90, dry_run=True)
    assert dry["deleted_adapter_rows"] == 3

    pruned = hq.prune_hitl_history(retention_days=90)
    assert pruned["deleted_adapter_rows"] == 3

    with bridge._connect(isolated_env / "hitl.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM external_seen_rules").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM external_section_injections").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM external_mcp_call_claims").fetchone()[0] == 1

