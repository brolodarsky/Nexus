"""
conftest.py — Global pytest fixtures isolating SQLite state from live workspace databases.
"""

from pathlib import Path
import pytest

import nexus.adapters.bridge as adapter_bridge
import nexus.core.chats_db as chats_db
import nexus.core.hitl_queue as hitl_queue
from nexus.core.hitl_queue import _hitl_execution_context
from nexus.shared_tools.browser_formatters import reset_version_drift_warnings


@pytest.fixture(autouse=True)
def _isolate_default_chats_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect `chats_db.DB_PATH`, `UPLOADS_DIR`, and `hitl.db` paths to `tmp_path` and reset HITL ContextVar per test."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "pytest_chats.db")
    monkeypatch.setattr(chats_db, "UPLOADS_DIR", tmp_path / "uploads")
    chats_db.init_db()

    pytest_hitl_db = tmp_path / "pytest_hitl.db"
    monkeypatch.setattr(hitl_queue, "DB_PATH", pytest_hitl_db)
    monkeypatch.setattr(adapter_bridge, "DEFAULT_DB_PATH", pytest_hitl_db)
    hitl_queue.init_db()

    reset_version_drift_warnings()
    ctx_token = _hitl_execution_context.set(None)
    try:
        yield
    finally:
        reset_version_drift_warnings()
        _hitl_execution_context.reset(ctx_token)
