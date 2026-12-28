"""
test_chats_db_telemetry.py — Unit tests for decoupled chat telemetry and lazy trace loading.
Validates:
  1. `message_traces` table schema isolation and `messages` metadata columns.
  2. `log_message` keeps `messages.trace` NULL and writes diagnostic telemetry to `message_traces`.
  3. `get_chat_history` returns lean payloads (~1KB/turn) by default without trace blobs.
  4. `get_message_trace` retrieves full untruncated telemetry arrays on demand.
  5. Cascade deletion in `delete_conversation` and `revert_last_turn` cleans up `message_traces`.
  6. Bounded string summaries in `AgentTracer` prevent multi-megabyte string duplication.
  7. `GET /api/agents/messages/{message_id}/trace` API endpoint returns on-demand telemetry.
"""
import sqlite3
import uuid
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

import nexus.core.chats_db as chats_db
from nexus.core.chats_db import (
    _get_conn,
    append_trace_event_record,
    create_conversation,
    delete_conversation,
    get_chat_history,
    get_conversation,
    get_message_trace,
    get_run_record,
    init_db,
    log_message,
    revert_last_turn,
    start_run_record,
)
from nexus.core.run_logger import reconcile_interrupted_runs
from nexus.core.trace import AgentTracer, trace_bus
from nexus.api.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_chats_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect `chats_db.DB_PATH` to an isolated temporary SQLite database per test."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_chats.db")
    init_db()


@pytest.fixture
def temp_conv():
    """Provides a fresh temporary conversation thread for testing and cleans it up afterward."""
    conv_id = create_conversation(title="Test Telemetry Decoupling")
    yield conv_id
    delete_conversation(conv_id)


def test_messages_table_schema_and_columns():
    """Verify messages columns and unified runs/trace_events schema replace legacy message_traces."""
    init_db()
    with _get_conn() as conn:
        cols = [col[1] for col in conn.execute("PRAGMA table_info(messages)").fetchall()]
        assert "model_tier" in cols
        assert "model_name" in cols
        assert "cost_usd" in cols
        assert "has_trace" in cols
        assert "run_id" in cols

        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_traces'"
        ).fetchone() is None
        trace_cols = [col[1] for col in conn.execute("PRAGMA table_info(trace_events)").fetchall()]
        assert "run_id" in trace_cols
        assert "event_json" in trace_cols


def test_log_message_decouples_trace_into_trace_events(temp_conv):
    """Verify log_message keeps messages.trace NULL and normalizes inline traces into runs + trace_events."""
    mock_trace = [
        {"id": "step1", "type": "agent_start", "message": "Starting turn"},
        {"id": "step2", "type": "info", "data": {"cost_usd": 0.0042, "input_tokens": 100, "output_tokens": 50}},
        {"id": "step3", "type": "tool_result", "data": {"tool": "read_file", "result": "sample content"}},
    ]

    msg_id = log_message(
        role="assistant",
        content="Here is the retrieved answer.",
        agent="nexus",
        domain="engineering",
        confidence=0.98,
        trace=mock_trace,
        conversation_id=temp_conv,
        model_tier="flash",
        model_name="gemini-2.5-flash",
        cost_usd=0.0042,
    )
    assert msg_id is not None

    with _get_conn() as conn:
        # Verify primary messages row has trace = NULL and links via run_id to normalized trace_events
        msg_row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        assert msg_row["trace"] is None
        assert msg_row["has_trace"] == 1
        assert msg_row["run_id"] is not None
        assert msg_row["model_tier"] == "flash"
        assert msg_row["model_name"] == "gemini-2.5-flash"
        assert abs(msg_row["cost_usd"] - 0.0042) < 1e-6

        evt_rows = conn.execute(
            "SELECT event_json FROM trace_events WHERE run_id = ? ORDER BY seq ASC",
            (msg_row["run_id"],),
        ).fetchall()
        assert len(evt_rows) == 3
        assert any("read_file" in r["event_json"] for r in evt_rows)


def test_get_chat_history_is_lean_by_default(temp_conv):
    """Verify get_chat_history excludes trace blobs by default, keeping payloads tiny."""
    mock_trace = [{"id": "evt1", "type": "tool_call", "message": "Heavy tool invocation" * 50}]
    log_message(
        role="assistant",
        content="Summary output",
        trace=mock_trace,
        conversation_id=temp_conv,
        model_tier="pro",
        model_name="gemini-2.5-pro",
        cost_usd=0.0125,
    )

    # Default fetch: trace must be empty array, but metadata flags present
    history = get_chat_history(temp_conv)
    assert len(history) == 1
    entry = history[0]
    assert entry["content"] == "Summary output"
    assert entry["trace"] == []
    assert entry["has_trace"] is True
    assert entry["model_tier"] == "pro"
    assert entry["model_name"] == "gemini-2.5-pro"
    assert abs(entry["cost_usd"] - 0.0125) < 1e-6

    # Explicit eager-load fetch: trace is populated
    eager_history = get_chat_history(temp_conv, include_trace=True)
    assert len(eager_history) == 1
    assert len(eager_history[0]["trace"]) == 1
    assert eager_history[0]["trace"][0]["id"] == "evt1"


def test_get_message_trace_on_demand(temp_conv):
    """Verify get_message_trace fetches the full untruncated trace array for a message ID."""
    mock_trace = [
        {"id": "stepA", "type": "tool_result", "data": {"tool": "web_search", "result": "Search hits"}},
    ]
    msg_id = log_message(
        role="assistant",
        content="Search answer",
        trace=mock_trace,
        conversation_id=temp_conv,
    )

    fetched_trace = get_message_trace(msg_id)
    assert len(fetched_trace) == 1
    assert fetched_trace[0]["id"] == "stepA"
    assert fetched_trace[0]["data"]["result"] == "Search hits"


def test_message_trace_endpoint(temp_conv):
    """Verify GET /api/agents/messages/{message_id}/trace returns on-demand telemetry."""
    mock_trace = [
        {"id": "stepX", "type": "llm_call", "message": "Invoking model..."},
    ]
    msg_id = log_message(
        role="assistant",
        content="Final response",
        trace=mock_trace,
        conversation_id=temp_conv,
    )

    response = client.get(f"/api/agents/messages/{msg_id}/trace")
    assert response.status_code == 200
    data = response.json()
    assert data["message_id"] == msg_id
    assert len(data["trace"]) == 1
    assert data["trace"][0]["id"] == "stepX"


def test_delete_conversation_cleans_run_traces(temp_conv):
    """Verify delete_conversation purges messages, auto-created runs, and normalized trace_events rows."""
    msg_id = log_message(
        role="assistant",
        content="Response to delete",
        trace=[{"id": "e1"}],
        conversation_id=temp_conv,
    )

    with _get_conn() as conn:
        run_id = conn.execute("SELECT run_id FROM messages WHERE id = ?", (msg_id,)).fetchone()["run_id"]
        assert run_id is not None
        assert conn.execute("SELECT COUNT(*) FROM trace_events WHERE run_id = ?", (run_id,)).fetchone()[0] == 1

    delete_conversation(temp_conv)

    with _get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM trace_events WHERE run_id = ?", (run_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE id = ?", (msg_id,)).fetchone()[0] == 0


def test_revert_last_turn_cleans_run_traces(temp_conv):
    """Verify revert_last_turn purges normalized runs and trace_events along with deleted messages."""
    log_message(role="user", content="User prompt to revert", conversation_id=temp_conv)
    msg_id = log_message(
        role="assistant",
        content="Assistant response to revert",
        trace=[{"id": "t1"}],
        conversation_id=temp_conv,
    )

    with _get_conn() as conn:
        run_id = conn.execute("SELECT run_id FROM messages WHERE id = ?", (msg_id,)).fetchone()["run_id"]
        assert run_id is not None
        assert conn.execute("SELECT COUNT(*) FROM trace_events WHERE run_id = ?", (run_id,)).fetchone()[0] == 1

    revert_result = revert_last_turn(temp_conv)
    assert revert_result is not None
    assert revert_result["deleted_count"] == 2

    with _get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM trace_events WHERE run_id = ?", (run_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0] == 0


def test_agent_tracer_bounded_string_summaries():
    """Verify AgentTracer preserves full data payloads while bounding string summary bloat."""
    emitted = []
    unsub = trace_bus.subscribe(lambda evt: emitted.append(evt))

    try:
        tracer = AgentTracer("TestAgent", color="cyan", agent_id="test_agent")

        # Huge result string (e.g. 5000 chars)
        big_result = "R" * 5000
        tracer.tool_result("read_file", result=big_result, call_id="c1")

        assert len(emitted) == 1
        res_evt = emitted[0]
        # Data payload retains 100% untruncated content for DAG/audit inspection
        assert res_evt["data"]["result"] == big_result
        # Event message summary is bounded to prevent duplicate multi-megabyte string serialization
        assert "5,000 chars output" in res_evt["message"]
        assert len(res_evt["message"]) < 200

        # Huge args dict (e.g. 3000 chars replacement)
        big_arg = "A" * 3000
        tracer.tool_call("modify_file", args={"target": "old", "replacement": big_arg}, call_id="c2")

        assert len(emitted) == 2
        call_evt = emitted[1]
        assert call_evt["data"]["args"]["replacement"] == big_arg
        assert len(call_evt["message"]) < 500
    finally:
        unsub()


def test_conversations_table_has_last_model_columns():
    """Verify conversations table includes last_model_tier and last_model_name columns."""
    init_db()
    with _get_conn() as conn:
        cols = [col[1] for col in conn.execute("PRAGMA table_info(conversations)").fetchall()]
        assert "last_model_tier" in cols
        assert "last_model_name" in cols


def test_legacy_conversations_migration_backfills_last_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify init_db() migrates legacy databases and backfills last_model_* from the latest attributed message."""
    legacy_db = tmp_path / "legacy_chats.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute("""
        CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            title TEXT,
            created_at TEXT,
            last_updated TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT,
            role TEXT,
            content TEXT,
            agent TEXT,
            domain TEXT,
            confidence REAL,
            trace TEXT,
            timestamp TEXT,
            images TEXT,
            model_tier TEXT,
            model_name TEXT,
            cost_usd REAL,
            has_trace INTEGER DEFAULT 0
        )
    """)
    # Conv A: switched from Argon -> Haiku 5.5
    conn.execute("INSERT INTO conversations (id, title, created_at, last_updated) VALUES ('conv-a', 'A', 't1', 't2')")
    conn.execute(
        "INSERT INTO messages (conversation_id, role, content, model_tier, model_name, timestamp) VALUES ('conv-a', 'assistant', 'r1', 'strong', 'gemini-4-argon', 't1')"
    )
    conn.execute(
        "INSERT INTO messages (conversation_id, role, content, model_tier, model_name, timestamp) VALUES ('conv-a', 'assistant', 'r2', 'low', 'claude-haiku-5-5', 't2')"
    )
    # Conv B: Argon turn followed by a synthetic branch_merge entry with NULL model metadata
    conn.execute("INSERT INTO conversations (id, title, created_at, last_updated) VALUES ('conv-b', 'B', 't1', 't3')")
    conn.execute(
        "INSERT INTO messages (conversation_id, role, content, model_tier, model_name, timestamp) VALUES ('conv-b', 'assistant', 'r1', 'strong', 'gemini-4-argon', 't1')"
    )
    conn.execute(
        "INSERT INTO messages (conversation_id, role, content, agent, model_tier, model_name, timestamp) VALUES ('conv-b', 'assistant', 'merged', 'branch_merge', NULL, NULL, 't3')"
    )
    # Conv C: empty conversation
    conn.execute("INSERT INTO conversations (id, title, created_at, last_updated) VALUES ('conv-c', 'C', 't1', 't1')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(chats_db, "DB_PATH", legacy_db)
    init_db()

    conv_a = get_conversation("conv-a")
    conv_b = get_conversation("conv-b")
    conv_c = get_conversation("conv-c")
    assert conv_a is not None and conv_a["last_model_tier"] == "low" and conv_a["last_model_name"] == "claude-haiku-5-5"
    assert conv_b is not None and conv_b["last_model_tier"] == "strong" and conv_b["last_model_name"] == "gemini-4-argon"
    assert conv_c is not None and conv_c["last_model_tier"] is None and conv_c["last_model_name"] is None


def test_log_message_updates_and_preserves_last_model(temp_conv):
    """Verify log_message records model metadata on conversations and skips clobbering on metadata-less entries."""
    log_message(
        role="assistant",
        content="Sonnet turn",
        conversation_id=temp_conv,
        model_tier="medium",
        model_name="claude-sonnet-5-5",
    )
    conv = get_conversation(temp_conv)
    assert conv is not None
    assert conv["last_model_tier"] == "medium"
    assert conv["last_model_name"] == "claude-sonnet-5-5"

    # Synthetic or error message without model metadata must preserve the remembered model
    log_message(
        role="assistant",
        content="Error or synthetic note",
        agent="branch_merge",
        conversation_id=temp_conv,
    )
    conv_after = get_conversation(temp_conv)
    assert conv_after is not None
    assert conv_after["last_model_tier"] == "medium"
    assert conv_after["last_model_name"] == "claude-sonnet-5-5"


def test_revert_last_turn_restores_previous_last_model(temp_conv):
    """Verify revert_last_turn recalculates last_model_* from the newest remaining attributed message."""
    log_message(role="user", content="Q1", conversation_id=temp_conv, model_tier="strong", model_name="gemini-4-argon")
    log_message(role="assistant", content="A1", conversation_id=temp_conv, model_tier="strong", model_name="gemini-4-argon")
    log_message(role="user", content="Q2", conversation_id=temp_conv, model_tier="low", model_name="claude-haiku-5-5")
    log_message(role="assistant", content="A2", conversation_id=temp_conv, model_tier="low", model_name="claude-haiku-5-5")

    assert get_conversation(temp_conv)["last_model_name"] == "claude-haiku-5-5"

    revert_last_turn(temp_conv)
    conv_after_one = get_conversation(temp_conv)
    assert conv_after_one["last_model_tier"] == "strong"
    assert conv_after_one["last_model_name"] == "gemini-4-argon"

    revert_last_turn(temp_conv)
    conv_after_all = get_conversation(temp_conv)
    assert conv_after_all["last_model_tier"] is None
    assert conv_after_all["last_model_name"] is None


def test_create_and_list_conversations_last_model_api():
    """Verify POST/GET /api/agents/ask/conversations round-trips optional initial remembered model metadata."""
    create_res = client.post(
        "/api/agents/ask/conversations",
        json={
            "title": "Model Seeded Thread",
            "last_model_tier": "strong",
            "last_model_name": "claude-opus-5-5",
        },
    )
    assert create_res.status_code == 200
    conv_id = create_res.json()["conversation_id"]
    try:
        list_res = client.get("/api/agents/ask/conversations")
        assert list_res.status_code == 200
        match = next((c for c in list_res.json() if c["id"] == conv_id), None)
        assert match is not None
        assert match["last_model_tier"] == "strong"
        assert match["last_model_name"] == "claude-opus-5-5"
    finally:
        delete_conversation(conv_id)


def test_run_records_join_conversation_title_and_filter_by_conv(temp_conv):
    """Verify `list_run_records` and `get_run_record` populate `conversation_title` and support `conversation_id` filtering."""
    from nexus.core.chats_db import finalize_run_record, get_run_record, list_run_records, update_conversation_title

    update_conversation_title(temp_conv, "Ari Spotify Playlist Audit")
    run_id = "run_title_test_1"
    finalize_run_record(
        run_id=run_id,
        timestamp="2026-12-28T18:00:00+00:00",
        ended_at="2026-12-28T18:00:10+00:00",
        status="done",
        source="chat",
        thread_id=temp_conv,
        agent_name="nexus",
        domain=None,
        confidence=None,
        reasoning=None,
        input_query="Convert Ari's playlist",
        output_response="Done",
        model_tier="low",
        model_name="gemini-3.5-flash-lite",
        input_tokens=100,
        output_tokens=20,
        cached_tokens=0,
        reasoning_tokens=0,
        cost_usd=0.001,
        cache_savings_usd=0.0,
        latency_seconds=10.0,
        tool_calls=[],
        subagents_count=0,
        trace_events=[],
        metadata={},
    )

    filtered = list_run_records(limit=20, conversation_id=temp_conv)
    assert len(filtered) >= 1
    row = next(r for r in filtered if r["run_id"] == run_id)
    assert row["conversation_title"] == "Ari Spotify Playlist Audit"

    snap = get_run_record(run_id)
    assert snap is not None
    assert snap["conversation_title"] == "Ari Spotify Playlist Audit"


def test_list_audit_conversations_pagination_grouping_and_thread_runs(temp_conv):
    """Verify paginated `/audit/conversations` grouping, historical UUID grouping, search, empty-stub hiding & batched runs."""
    from nexus.core.chats_db import (
        finalize_run_record,
        get_audit_conversation_runs,
        list_audit_conversations,
        update_conversation_title,
    )

    update_conversation_title(temp_conv, "Paginated Audit Thread")
    legacy_uuid = "99999999-aaaa-bbbb-cccc-000000000001"

    def _seed(run_id: str, ts: str, thread_id: str, query: str, status: str = "done", cost: float = 0.01):
        finalize_run_record(
            run_id=run_id,
            timestamp=ts,
            ended_at=ts,
            status=status,
            source="chat",
            thread_id=thread_id,
            agent_name="nexus",
            domain=None,
            confidence=None,
            reasoning=None,
            input_query=query,
            output_response="ok",
            model_tier="low",
            model_name="gemini-3.5-flash-lite",
            input_tokens=100,
            output_tokens=10,
            cached_tokens=0,
            reasoning_tokens=0,
            cost_usd=cost,
            cache_savings_usd=0.0,
            latency_seconds=5.0,
            tool_calls=[],
            subagents_count=0,
            trace_events=[{"id": f"e-{run_id}", "type": "agent_start", "agent": "Head Agent", "message": query, "timestamp": ts}],
            metadata={},
        )

    _seed("aud_pg_1", "2099-01-01T10:00:00+00:00", temp_conv, "Turn 1 prompt", cost=0.02)
    _seed("aud_pg_2", "2099-01-01T10:05:00+00:00", temp_conv, "Turn 2 prompt", cost=0.03)
    _seed("aud_pg_empty", "2099-01-01T10:06:00+00:00", temp_conv, "", status="interrupted", cost=0.0)
    _seed("aud_leg_1", "2099-01-01T09:00:00+00:00", legacy_uuid, "Historical turn A", cost=0.01)
    _seed("aud_leg_2", "2099-01-01T09:05:00+00:00", legacy_uuid, "Historical turn B", cost=0.02)

    try:
        # Search scoped strictly to our test thread
        res = list_audit_conversations(limit=10, offset=0, query="Paginated Audit Thread", hide_empty=True)
        assert res["total_count"] == 1
        assert res["empty_hidden_count"] == 1
        item = res["items"][0]
        assert item["thread_key"] == temp_conv
        assert item["runs_count"] == 2
        assert abs(item["total_cost_usd"] - 0.05) < 1e-6

        # Batched chronological loader returns Run 1 -> Run 2 -> empty stub
        thread_runs = get_audit_conversation_runs(temp_conv)
        assert [r["run_id"] for r in thread_runs] == ["aud_pg_1", "aud_pg_2", "aud_pg_empty"]
        assert all(len(r["trace_events"]) == 1 for r in thread_runs)

        # Historical runs sharing UUID thread_id group together cleanly
        hist = list_audit_conversations(limit=10, offset=0, query=legacy_uuid, hide_empty=True)
        assert hist["total_count"] == 1
        assert hist["items"][0]["runs_count"] == 2

        # FastAPI endpoints honor limit/offset & return chronological list
        api_page = client.get(f"/api/agents/audit/conversations?limit=1&offset=0&q={legacy_uuid}")
        assert api_page.status_code == 200
        assert api_page.json()["total_count"] == 1
        api_runs = client.get(f"/api/agents/audit/conversations/{legacy_uuid}/runs")
        assert api_runs.status_code == 200
        assert [r["run_id"] for r in api_runs.json()] == ["aud_leg_1", "aud_leg_2"]
    finally:
        with _get_conn() as conn:
            conn.execute("DELETE FROM runs WHERE run_id IN ('aud_pg_1', 'aud_pg_2', 'aud_pg_empty', 'aud_leg_1', 'aud_leg_2')")
            conn.commit()


def test_reconcile_interrupted_runs_recovers_stranded_chat_turn(temp_conv):
    """Verify orphaned running turns are finalized as interrupted and recover subagent output + trace into Chat."""
    log_message(
        role="user",
        content="Check my emails",
        conversation_id=temp_conv,
        model_tier="medium",
        model_name="gemini-4-hydrogen",
    )
    run_id = "deadbeef"
    start_run_record(
        run_id=run_id,
        thread_id=temp_conv,
        agent_name="nexus",
        query="Check my emails",
        source="chat",
        model_tier="medium",
        model_name="gemini-4-hydrogen",
        timestamp="2026-12-02T22:00:00+00:00",
    )
    append_trace_event_record(
        run_id,
        {
            "id": "e1",
            "type": "agent_start",
            "agent": "Head Agent",
            "agent_id": "nexus",
            "thread_id": temp_conv,
            "timestamp": "2026-12-02T22:00:01+00:00",
            "data": {"model_tier": "medium", "model_name": "gemini-4-hydrogen"},
        },
    )
    append_trace_event_record(
        run_id,
        {
            "id": "e2",
            "type": "info",
            "agent": "Subagent #1 (low)",
            "agent_id": "subagent-1",
            "parent_id": "nexus",
            "thread_id": temp_conv,
            "timestamp": "2026-12-02T22:01:00+00:00",
            "data": {
                "input_tokens": 1000,
                "output_tokens": 200,
                "cached_tokens": 0,
                "cost_usd": 0.0123,
                "model_tier": "low",
                "model_name": "gemini-3.8-flash",
            },
        },
    )
    append_trace_event_record(
        run_id,
        {
            "id": "e3",
            "type": "llm_response",
            "agent": "Subagent #1 (low)",
            "agent_id": "subagent-1",
            "parent_id": "nexus",
            "thread_id": temp_conv,
            "timestamp": "2026-12-02T22:02:00+00:00",
            "message": "## Recovered Checklist\n- Email A\n- Email B",
        },
    )

    reconciled = reconcile_interrupted_runs()
    assert len(reconciled) == 1
    assert reconciled[0]["run_id"] == run_id
    assert reconciled[0]["recovered_message_id"] is not None

    run_rec = get_run_record(run_id)
    assert run_rec is not None
    assert run_rec["status"] == "interrupted"
    assert run_rec["conversation_id"] == temp_conv
    assert run_rec["latency_seconds"] == pytest.approx(120.0, abs=0.1)
    assert run_rec["cost_usd"] == pytest.approx(0.0123, abs=1e-6)
    assert run_rec["subagents_count"] == 1

    history = get_chat_history(temp_conv)
    assert len(history) == 2
    asst = history[1]
    assert asst["role"] == "assistant"
    assert asst["run_id"] == run_id
    assert asst["run_status"] == "interrupted"
    assert asst["has_trace"] is True
    assert "Run interrupted by server restart" in asst["content"]
    assert "## Recovered Checklist" in asst["content"]

    trace = get_message_trace(asst["id"])
    assert len(trace) == 3

    # Idempotency: second run finds zero running runs and inserts no duplicate message
    assert reconcile_interrupted_runs() == []
    assert len(get_chat_history(temp_conv)) == 2


def test_reconcile_interrupted_runs_skips_message_when_not_stranded(temp_conv):
    """Verify runs whose conversation already moved past the turn are marked interrupted without adding stray messages."""
    log_message(role="user", content="Q1", conversation_id=temp_conv)
    log_message(role="assistant", content="A1", conversation_id=temp_conv, run_id="prevrun1")

    run_id = "orphan01"
    start_run_record(
        run_id=run_id,
        thread_id=temp_conv,
        agent_name="nexus",
        query="",
        source="chat",
        timestamp="2026-12-02T22:00:00+00:00",
    )
    append_trace_event_record(
        run_id,
        {
            "id": "e1",
            "type": "agent_start",
            "agent": "Head Agent",
            "agent_id": "nexus",
            "thread_id": temp_conv,
            "timestamp": "2026-12-02T22:00:05+00:00",
        },
    )

    reconciled = reconcile_interrupted_runs()
    assert len(reconciled) == 1
    assert reconciled[0]["recovered_message_id"] is None
    assert get_run_record(run_id)["status"] == "interrupted"
    assert len(get_chat_history(temp_conv)) == 2


def test_revert_last_turn_cleans_recovered_interrupted_turn(temp_conv):
    """Verify revert_last_turn deletes a recovered interrupted assistant message, its user prompt, and its run."""
    log_message(role="user", content="Stranded prompt", conversation_id=temp_conv)
    run_id = "intrev01"
    start_run_record(run_id=run_id, thread_id=temp_conv, query="Stranded prompt")
    append_trace_event_record(run_id, {"id": "e1", "type": "agent_start", "timestamp": "2026-12-02T22:00:01+00:00"})

    reconcile_interrupted_runs()
    assert len(get_chat_history(temp_conv)) == 2

    res = revert_last_turn(temp_conv)
    assert res is not None
    assert res["restored_query"] == "Stranded prompt"
    assert res["deleted_count"] == 2
    assert get_chat_history(temp_conv) == []
    assert get_run_record(run_id) is None
