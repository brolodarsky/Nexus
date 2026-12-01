"""
conftest.py — Global pytest fixtures isolating SQLite state from live workspace databases.
"""

from pathlib import Path
import pytest

import nexus.core.chats_db as chats_db
from nexus.core.hitl_queue import _hitl_execution_context


@pytest.fixture(autouse=True)
def _isolate_default_chats_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect `chats_db.DB_PATH` and `UPLOADS_DIR` to `tmp_path` and reset HITL ContextVar per test."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "pytest_chats.db")
    monkeypatch.setattr(chats_db, "UPLOADS_DIR", tmp_path / "uploads")
    chats_db.init_db()
    ctx_token = _hitl_execution_context.set(None)
    try:
        yield
    finally:
        _hitl_execution_context.reset(ctx_token)
