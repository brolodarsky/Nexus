"""
tests/test_conversation_archive.py — Unit and API tests for lean conversation archive segregation.

Validates:
  1. Schema migration adds `archived_at` cleanly on both fresh and pre-existing `conversations` tables.
  2. Default `get_conversations()` and `GET /api/agents/ask/conversations` exclude archived threads;
     `?archived_only=true` returns only archived threads; `?include_archived=true` returns both.
  3. `POST /api/agents/ask/conversations/{id}/archive` sets `archived_at` while preserving 100% of
     `messages`, `runs`, `trace_events`, `conversation_captures`, and `thread_messages` intact,
     returns `409` if an `ActiveRun` is in-flight, and returns `404` for unknown IDs.
  4. `POST /api/agents/ask/conversations/{id}/unarchive` clears `archived_at` (`404` if missing).
  5. `log_message(role="user", ...)` automatically clears `archived_at = NULL` (auto-unarchive on send),
     while `log_message(role="assistant", ...)` does not unarchive standalone.
"""

from pathlib import Path
import sqlite3
import threading
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage

from nexus.api.main import app
from nexus.api.routers.agents import ActiveRun, _active_runs, _active_runs_lock
import nexus.core.chats_db as chats_db
from nexus.core.chats_db import (
    _get_conn,
    append_thread_lc_messages,
    archive_conversation,
    create_conversation,
    delete_conversation,
    get_chat_history,
    get_conversation,
    get_conversations,
    get_message_trace,
    init_db,
    load_thread_lc_messages,
    log_message,
    unarchive_conversation,
)
from nexus.core.conversation_cache import put_capture


@pytest.fixture(autouse=True)
def isolated_chats_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect `chats_db.DB_PATH` to an isolated temporary SQLite database per test."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_archive_chats.db")
    init_db()


@pytest.fixture
def client():
    """FastAPI TestClient fixture for invoking HTTP routes without binding a physical port."""
    return TestClient(app)


def test_schema_migration_adds_archived_at_to_legacy_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify `init_db()` adds `archived_at` and its index to pre-existing databases lacking it."""
    legacy_db = tmp_path / "legacy_chats.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        """
        CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            title TEXT,
            created_at TEXT,
            last_updated TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO conversations (id, title, created_at, last_updated) VALUES (?, ?, ?, ?)",
        ("legacy-1", "Legacy Chat", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(chats_db, "DB_PATH", legacy_db)
    init_db()

    with _get_conn() as verify_conn:
        cols = [col[1] for col in verify_conn.execute("PRAGMA table_info(conversations)").fetchall()]
        assert "archived_at" in cols
        row = get_conversation("legacy-1")
        assert row is not None
        assert row["archived_at"] is None


def test_get_conversations_segregates_active_and_archived(client: TestClient):
    """Verify default, archived_only, and include_archived filters at both DB and API layers."""
    active_id = create_conversation(title="Active Thread")
    archived_id = create_conversation(title="Archived Thread")

    archived_at = archive_conversation(archived_id)
    assert archived_at is not None

    # DB layer filtering
    assert [c["id"] for c in get_conversations()] == [active_id]
    assert [c["id"] for c in get_conversations(archived_only=True)] == [archived_id]
    both_ids = {c["id"] for c in get_conversations(include_archived=True)}
    assert both_ids == {active_id, archived_id}

    # API layer filtering
    res_default = client.get("/api/agents/ask/conversations")
    assert res_default.status_code == 200
    assert [c["id"] for c in res_default.json()] == [active_id]

    res_archived = client.get("/api/agents/ask/conversations?archived_only=true")
    assert res_archived.status_code == 200
    assert [c["id"] for c in res_archived.json()] == [archived_id]

    res_all = client.get("/api/agents/ask/conversations?include_archived=true")
    assert res_all.status_code == 200
    assert {c["id"] for c in res_all.json()} == {active_id, archived_id}


def test_archive_preserves_messages_runs_traces_captures_and_thread_messages(client: TestClient):
    """Verify soft-archiving sets `archived_at` without touching messages, traces, captures, or thread_messages."""
    conv_id = create_conversation(title="High Signal Thread")
    log_message(role="user", content="Analyze my logs", conversation_id=conv_id)
    msg_id = log_message(
        role="assistant",
        content="Here is the analysis.",
        agent="nexus",
        trace=[{"id": "t1", "type": "info", "data": {"cost_usd": 0.0123}}],
        conversation_id=conv_id,
        model_tier="medium",
        model_name="gemini-4-hydrogen",
        cost_usd=0.0123,
    )
    append_thread_lc_messages(conv_id, [HumanMessage(content="Analyze my logs")], turn_id="turn-1")
    put_capture(
        conversation_id=conv_id,
        cache_key="cache://web/example",
        source_type="web",
        source_url="https://example.com",
        title="Example Page",
        content="Verbatim body",
    )

    arch_res = client.post(f"/api/agents/ask/conversations/{conv_id}/archive")
    assert arch_res.status_code == 200
    payload = arch_res.json()
    assert payload["status"] == "archived"
    assert payload["conversation_id"] == conv_id
    assert payload["archived_at"]

    # Idempotent re-archive preserves original timestamp
    arch_res_2 = client.post(f"/api/agents/ask/conversations/{conv_id}/archive")
    assert arch_res_2.status_code == 200
    assert arch_res_2.json()["archived_at"] == payload["archived_at"]

    # All history, traces, thread state, and captures survive untouched
    assert len(get_chat_history(conv_id)) == 2
    assert len(get_message_trace(msg_id)) == 1
    assert len(load_thread_lc_messages(conv_id)) == 1
    with _get_conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM conversation_captures WHERE conversation_id = ?", (conv_id,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM runs WHERE conversation_id = ?", (conv_id,)
        ).fetchone()[0] == 1

    # Unarchive clears `archived_at` and restores thread to default list
    unarch_res = client.post(f"/api/agents/ask/conversations/{conv_id}/unarchive")
    assert unarch_res.status_code == 200
    assert unarch_res.json() == {"status": "unarchived", "conversation_id": conv_id}
    assert get_conversation(conv_id)["archived_at"] is None
    assert any(c["id"] == conv_id for c in get_conversations())


def test_archive_and_unarchive_error_guards(client: TestClient):
    """Verify 404 for unknown IDs and 409 Conflict when archiving an actively running conversation."""
    assert client.post("/api/agents/ask/conversations/missing-id/archive").status_code == 404
    assert client.post("/api/agents/ask/conversations/missing-id/unarchive").status_code == 404

    conv_id = create_conversation(title="In-Flight Thread")
    active_run = ActiveRun(
        conversation_id=conv_id,
        query="Running turn",
        images=None,
        cancel_event=threading.Event(),
    )
    with _active_runs_lock:
        _active_runs[conv_id] = active_run

    try:
        conflict_res = client.post(f"/api/agents/ask/conversations/{conv_id}/archive")
        assert conflict_res.status_code == 409
        assert get_conversation(conv_id)["archived_at"] is None
    finally:
        with _active_runs_lock:
            _active_runs.pop(conv_id, None)
        delete_conversation(conv_id)


def test_user_message_auto_unarchives_conversation():
    """Verify sending a user prompt into an archived thread automatically clears `archived_at`."""
    conv_id = create_conversation(title="Auto Unarchive Test")
    archive_conversation(conv_id)
    assert get_conversation(conv_id)["archived_at"] is not None

    # Standalone assistant log should leave archive status unchanged
    log_message(
        role="assistant",
        content="Background system note",
        agent="branch_merge",
        conversation_id=conv_id,
    )
    assert get_conversation(conv_id)["archived_at"] is not None

    # User message automatically unarchives the thread back into Active
    log_message(
        role="user",
        content="Picking this thread back up",
        conversation_id=conv_id,
        model_tier="medium",
        model_name="gemini-4-hydrogen",
    )
    conv = get_conversation(conv_id)
    assert conv is not None
    assert conv["archived_at"] is None
    assert any(c["id"] == conv_id for c in get_conversations())
