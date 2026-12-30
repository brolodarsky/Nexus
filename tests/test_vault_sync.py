"""
test_vault_sync.py — Isolated unit and API tests for `nexus.core.vault_sync`.

All Git tests use ephemeral `tmp_path` working + bare remote repositories and never touch
the real `Vault/` directory or GitHub.
"""

import asyncio
from pathlib import Path
import subprocess
from unittest.mock import patch

from fastapi.testclient import TestClient
from filelock import FileLock
import pytest

from nexus.api.main import app
from nexus.api.security import get_or_create_api_token
from nexus.core import vault_sync


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "vault"
    remote.mkdir()
    work.mkdir()
    _git(remote, "init", "--bare", "-b", "main")
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Vault Tester")
    _git(work, "remote", "add", "origin", str(remote))
    (work / "README.md").write_text("seed\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "initial commit")
    _git(work, "push", "-u", "origin", "main")
    return work, remote


def test_dirty_sync_commit_message_and_idle_clean_no_push(tmp_path: Path):
    work, remote = _init_repo_with_bare_remote(tmp_path)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"

    # Single dirty file -> concise single-file commit message + push
    (work / "Gameplan.md").write_text("hello\n", encoding="utf-8")
    res = vault_sync.sync_vault_repo(
        work,
        trigger="manual",
        state_path=state_file,
        lock_path=lock_file,
    )
    assert res["ok"] is True
    assert res["status"] == "synced"
    assert res["committed"] is True
    assert res["pushed"] is True
    assert "Gameplan.md" in res["commit_message"]
    assert res["commit_sha"]

    # Second run with clean tree & ahead==0 must skip push completely
    real_run_git = vault_sync._run_git
    called_args: list[list[str]] = []

    def spy_run_git(vault_dir, args, **kwargs):
        called_args.append(list(args))
        return real_run_git(vault_dir, args, **kwargs)

    with patch.object(vault_sync, "_run_git", side_effect=spy_run_git):
        idle_res = vault_sync.sync_vault_repo(
            work,
            trigger="periodic",
            state_path=state_file,
            lock_path=lock_file,
        )
    assert idle_res["ok"] is True
    assert idle_res["status"] == "clean"
    assert idle_res["committed"] is False
    assert idle_res["pushed"] is False
    assert all(cmd[0] != "push" for cmd in called_args)

    # Verify remote actually received the single commit
    remote_log = _git(remote, "log", "--oneline", "-n", "2").stdout
    assert "Gameplan.md" in remote_log


def test_dry_run_and_multi_file_commit_message(tmp_path: Path):
    work, _remote = _init_repo_with_bare_remote(tmp_path)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"

    for name in ("Alpha.md", "Beta.md", "Gamma.md", "Delta.md"):
        (work / name).write_text("x\n", encoding="utf-8")

    preview = vault_sync.sync_vault_repo(
        work,
        trigger="manual",
        dry_run=True,
        state_path=state_file,
        lock_path=lock_file,
    )
    assert preview["ok"] is True
    assert preview["status"] == "dry_run"
    assert preview["changed_count"] == 4
    assert "sync 4 files (" in preview["commit_message"]
    assert "+1" in preview["commit_message"]
    assert not state_file.exists()


def test_clean_tree_with_ahead_commit_pushes_without_empty_commit(tmp_path: Path):
    work, remote = _init_repo_with_bare_remote(tmp_path)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"

    (work / "LocalOnly.md").write_text("draft\n", encoding="utf-8")
    _git(work, "add", "LocalOnly.md")
    _git(work, "commit", "-m", "local ahead commit")
    before_head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = vault_sync.sync_vault_repo(
        work,
        trigger="startup",
        state_path=state_file,
        lock_path=lock_file,
    )
    assert res["ok"] is True
    assert res["status"] == "pushed_ahead"
    assert res["committed"] is False
    assert res["pushed"] is True
    assert _git(work, "rev-parse", "HEAD").stdout.strip() == before_head
    assert _git(remote, "rev-parse", "main").stdout.strip() == before_head


def test_auto_untracks_newly_gitignored_files_keeping_disk_copy(tmp_path: Path):
    work, _remote = _init_repo_with_bare_remote(tmp_path)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"

    trash_dir = work / ".trash"
    trash_dir.mkdir()
    trash_note = trash_dir / "old.md"
    trash_note.write_text("archived locally\n", encoding="utf-8")
    _git(work, "add", ".trash/old.md")
    _git(work, "commit", "-m", "track trash before ignore")
    _git(work, "push")

    (work / ".gitignore").write_text(".trash/\n", encoding="utf-8")
    res = vault_sync.sync_vault_repo(
        work,
        trigger="manual",
        state_path=state_file,
        lock_path=lock_file,
    )
    assert res["ok"] is True
    assert res["status"] == "synced"
    assert res["untracked_ignored_count"] == 1
    assert trash_note.is_file()
    tracked_after = _git(work, "ls-files", ".trash/old.md").stdout.strip()
    assert tracked_after == ""


def test_remote_divergence_recovers_via_rebase_and_aborts_on_conflict(tmp_path: Path):
    work, remote = _init_repo_with_bare_remote(tmp_path)
    peer = tmp_path / "peer"
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"

    # Clone a peer repo simulating another device pushing first
    subprocess.run(["git", "clone", str(remote), str(peer)], capture_output=True, check=True)
    _git(peer, "config", "user.email", "peer@example.com")
    _git(peer, "config", "user.name", "Peer")

    # Non-conflicting divergence -> auto pull --rebase --autostash + push succeeds
    (peer / "RemoteNote.md").write_text("from peer\n", encoding="utf-8")
    _git(peer, "add", "RemoteNote.md")
    _git(peer, "commit", "-m", "peer change")
    _git(peer, "push")

    (work / "LocalNote.md").write_text("from local\n", encoding="utf-8")
    res = vault_sync.sync_vault_repo(
        work,
        trigger="manual",
        state_path=state_file,
        lock_path=lock_file,
    )
    assert res["ok"] is True
    assert res["status"] == "synced"
    assert res["pushed"] is True
    assert (work / "RemoteNote.md").is_file()

    # Conflicting divergence on the same line -> sync peer first, then create conflict
    _git(peer, "pull", "--rebase")
    (peer / "README.md").write_text("peer conflict line\n", encoding="utf-8")
    _git(peer, "add", "README.md")
    _git(peer, "commit", "-m", "peer conflict")
    _git(peer, "push")

    (work / "README.md").write_text("local conflict line\n", encoding="utf-8")
    conflict_res = vault_sync.sync_vault_repo(
        work,
        trigger="manual",
        state_path=state_file,
        lock_path=lock_file,
    )
    assert conflict_res["ok"] is False
    assert conflict_res["status"] == "push_failed"
    assert "aborted" in (conflict_res["error"] or "").lower()
    assert not (work / ".git" / "rebase-merge").exists()
    assert not (work / ".git" / "rebase-apply").exists()


def test_file_lock_contention_returns_busy_skipped(tmp_path: Path):
    work, _remote = _init_repo_with_bare_remote(tmp_path)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"

    external_lock = FileLock(str(lock_file), timeout=0.0)
    external_lock.acquire()
    try:
        res = vault_sync.sync_vault_repo(
            work,
            trigger="scheduled_task",
            lock_timeout=0.05,
            state_path=state_file,
            lock_path=lock_file,
        )
    finally:
        external_lock.release()

    assert res["ok"] is True
    assert res["status"] == "busy_skipped"


def test_debounced_scheduler_coalescing_and_shutdown_flush(tmp_path: Path):
    work, _remote = _init_repo_with_bare_remote(tmp_path)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "sync.lock"
    (work / "Queued.md").write_text("pending hitl write\n", encoding="utf-8")

    async def _run():
        assert vault_sync.schedule_vault_sync("hitl_approve:1", debounce_seconds=60.0) is True
        assert vault_sync.schedule_vault_sync("hitl_approve:2", debounce_seconds=60.0) is True
        assert vault_sync.get_vault_sync_public_status(state_path=state_file)["pending_debounced"] is True
        await vault_sync.stop_vault_sync_worker(
            flush_pending=True,
            state_path=state_file,
            lock_path=lock_file,
            vault_dir=work,
        )

    asyncio.run(_run())
    st = vault_sync.get_vault_sync_status(state_path=state_file)
    assert st["pending_debounced"] is False
    assert st["last_status"] == "synced"
    assert st["last_trigger"] == "shutdown_flush:hitl_approve:2"


def test_health_redaction_vs_authenticated_vault_sync_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_state = tmp_path / "vault_sync_state.json"
    vault_sync._write_state_atomic(
        {
            "last_attempt_at": "2026-12-30T21:40:00Z",
            "last_sync_at": "2026-12-30T21:40:00Z",
            "last_status": "push_failed",
            "last_commit_sha": "abc1234",
            "last_commit_message": "chore(vault): sync PrivateMedicalNote.md [2026-12-30 16:40]",
            "last_changed_count": 1,
            "last_pushed": False,
            "last_trigger": "hitl_approve:99",
            "ahead_count": 1,
            "last_error": "fatal: C:/SecretPath/PrivateMedicalNote.md rejected",
        },
        fake_state,
    )
    monkeypatch.setattr(vault_sync, "VAULT_SYNC_STATE_PATH", fake_state)
    monkeypatch.setattr(
        vault_sync,
        "get_vault_sync_schedule_status",
        lambda: {"supported": True, "installed": True, "task_name": "Nexus-VaultAutoSync", "state": "Ready"},
    )

    monkeypatch.setenv("NEXUS_ENFORCE_TEST_AUTH", "1")
    client = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
    health_res = client.get("/api/health")
    assert health_res.status_code == 200
    public_vs = health_res.json()["vault_sync"]
    public_blob = str(public_vs)
    assert public_vs["has_error"] is True
    assert public_vs["ahead_count"] == 1
    assert "PrivateMedicalNote" not in public_blob
    assert "SecretPath" not in public_blob
    assert "last_commit_message" not in public_vs
    assert "last_error" not in public_vs

    # Unauthenticated request to `/api/vault/sync/status` must be rejected (`S6`)
    assert client.get("/api/vault/sync/status").status_code == 401

    token = get_or_create_api_token()
    auth_res = client.get("/api/vault/sync/status", headers={"Authorization": f"Bearer {token}"})
    assert auth_res.status_code == 200
    body = auth_res.json()
    assert body["last_commit_message"].endswith("[2026-12-30 16:40]")
    assert body["scheduled_task"]["task_name"] == "Nexus-VaultAutoSync"
