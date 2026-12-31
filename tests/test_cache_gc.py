"""
test_cache_gc.py — Unit tests for TTL cache GC, read-only orphaned uploads GC, HITL pins, and worker lifecycle.
"""

import asyncio
import json
import os
import sqlite3
from pathlib import Path

from nexus.core.cache_gc import (
    MANAGED_CACHE_SUBDIRS,
    _gc_worker_task,
    prune_ephemeral_caches,
    prune_orphaned_uploads,
    start_cache_gc_worker,
    stop_cache_gc_worker,
)


def _touch_with_mtime(path: Path, data: bytes, mtime: float) -> Path:
    """Create a file with exact byte payload and modification timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def _create_hitl_db(db_path: Path, rows: list[tuple[str, str]]) -> Path:
    """Create a minimal `hitl.db` containing `transactions(status, source_file)`."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT, source_file TEXT)"
        )
        conn.executemany("INSERT INTO transactions (status, source_file) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return db_path


def _create_chats_db(
    db_path: Path,
    upload_refs: list[str],
    messages_images: list[list[str]],
    orphan_blobs: list[str] | None = None,
) -> Path:
    """Create a minimal `chats.db` with `upload_refs`, `messages`, and `trace_blobs` tables."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE upload_refs (id INTEGER PRIMARY KEY AUTOINCREMENT, upload_filename TEXT)")
        conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, images TEXT)")
        conn.execute("CREATE TABLE trace_blobs (hash TEXT PRIMARY KEY, content TEXT)")
        conn.executemany("INSERT INTO upload_refs (upload_filename) VALUES (?)", [(r,) for r in upload_refs])
        conn.executemany(
            "INSERT INTO messages (images) VALUES (?)",
            [(json.dumps(imgs),) for imgs in messages_images],
        )
        if orphan_blobs:
            conn.executemany(
                "INSERT INTO trace_blobs (hash, content) VALUES (?, ?)",
                [(f"deadbeef{i}", txt) for i, txt in enumerate(orphan_blobs)],
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_prune_ephemeral_caches_respects_allowlist_and_ttl(tmp_path: Path) -> None:
    """Aged files in allowlisted dirs (incl. gdrive_staging & email_quarantine) are deleted; unmanaged dirs, state, DBs, and logs survive."""
    assert "gdrive_staging" in MANAGED_CACHE_SUBDIRS
    assert "email_quarantine" in MANAGED_CACHE_SUBDIRS

    now = 1_800_000_000.0
    old_ts = now - (20 * 86_400)
    fresh_ts = now - (2 * 86_400)

    # Seed aged + fresh files across every managed ephemeral cache subdirectory.
    for subdir in MANAGED_CACHE_SUBDIRS:
        _touch_with_mtime(tmp_path / subdir / "expired_job" / "old.bin", b"A" * 100, old_ts)
        _touch_with_mtime(tmp_path / subdir / "active_job" / "fresh.bin", b"B" * 50, fresh_ts)

    # Seed protected files that must NEVER be deleted regardless of age.
    protected_upload = _touch_with_mtime(tmp_path / "uploads" / "chat_img.png", b"U" * 200, old_ts)
    protected_db = _touch_with_mtime(tmp_path / "chats.db", b"D" * 300, old_ts)
    protected_hitl = _touch_with_mtime(tmp_path / "hitl.db", b"H" * 300, old_ts)
    protected_log = _touch_with_mtime(tmp_path / "engine.log", b"L" * 150, old_ts)
    protected_custom = _touch_with_mtime(tmp_path / "custom_keep" / "doc.pdf", b"C" * 150, old_ts)
    protected_state = _touch_with_mtime(tmp_path / "vault_sync_state.json", b"{}", old_ts)

    # Dry-run predicts exact removals without modifying disk.
    dry_stats = prune_ephemeral_caches(retention_days=14, dry_run=True, logs_dir=tmp_path, now=now)
    assert dry_stats["disabled"] is False
    assert dry_stats["dry_run"] is True
    assert dry_stats["deleted_files"] == len(MANAGED_CACHE_SUBDIRS)
    assert dry_stats["deleted_dirs"] == len(MANAGED_CACHE_SUBDIRS)
    assert dry_stats["freed_bytes"] == len(MANAGED_CACHE_SUBDIRS) * 100
    assert dry_stats["retained_files"] == len(MANAGED_CACHE_SUBDIRS)
    assert (tmp_path / "email_attachments" / "expired_job" / "old.bin").exists()
    assert (tmp_path / "gdrive_staging" / "expired_job" / "old.bin").exists()

    # Real run deletes expired files & empty child dirs while preserving top-level roots and fresh files.
    stats = prune_ephemeral_caches(retention_days=14, dry_run=False, logs_dir=tmp_path, now=now)
    assert stats["deleted_files"] == len(MANAGED_CACHE_SUBDIRS)
    assert stats["deleted_dirs"] == len(MANAGED_CACHE_SUBDIRS)
    assert stats["freed_bytes"] == len(MANAGED_CACHE_SUBDIRS) * 100
    for subdir in MANAGED_CACHE_SUBDIRS:
        assert (tmp_path / subdir).is_dir()
        assert not (tmp_path / subdir / "expired_job").exists()
        assert (tmp_path / subdir / "active_job" / "fresh.bin").exists()

    # Verify protected paths survived untouched.
    for protected in (
        protected_upload,
        protected_db,
        protected_hitl,
        protected_log,
        protected_custom,
        protected_state,
    ):
        assert protected.exists()


def test_prune_ephemeral_caches_uses_30d_default_for_email_quarantine(tmp_path: Path) -> None:
    """Default retention uses 14d for scratch caches and 30d for `email_quarantine` (matching Gmail Trash)."""
    now = 1_800_000_000.0
    gdrive_20d = _touch_with_mtime(tmp_path / "gdrive_staging" / "old_drive.pdf", b"G" * 50, now - 20 * 86_400)
    quarantine_20d = _touch_with_mtime(
        tmp_path / "email_quarantine" / "mem10065_quarantine_manifest_recent.json", b"{}", now - 20 * 86_400
    )
    quarantine_35d = _touch_with_mtime(
        tmp_path / "email_quarantine" / "mem10065_quarantine_manifest_old.json", b"{}", now - 35 * 86_400
    )

    stats = prune_ephemeral_caches(retention_days=None, dry_run=False, logs_dir=tmp_path, now=now)
    assert stats["per_cache"]["email_quarantine"]["retention_days"] == 30
    assert not gdrive_20d.exists()
    assert quarantine_20d.exists()
    assert not quarantine_35d.exists()


def test_prune_ephemeral_caches_disabled_when_non_positive(tmp_path: Path) -> None:
    """Setting `retention_days <= 0` disables pruning completely."""
    now = 1_800_000_000.0
    old_file = _touch_with_mtime(tmp_path / "email_attachments" / "m1" / "a.pdf", b"x" * 10, now - 90 * 86_400)

    stats = prune_ephemeral_caches(retention_days=0, dry_run=False, logs_dir=tmp_path, now=now)
    assert stats["disabled"] is True
    assert stats["deleted_files"] == 0
    assert old_file.exists()


def test_prune_ephemeral_caches_protects_pending_hitl_sources(tmp_path: Path) -> None:
    """Aged files pinned by `status='pending'` HITL transactions survive; approved ones are pruned."""
    now = 1_800_000_000.0
    old_ts = now - (30 * 86_400)

    pending_pdf = _touch_with_mtime(tmp_path / "gdrive_staging" / "pending.pdf", b"P" * 120, old_ts)
    approved_pdf = _touch_with_mtime(tmp_path / "gdrive_staging" / "approved.pdf", b"A" * 120, old_ts)
    hitl_db = _create_hitl_db(
        tmp_path / "hitl.db",
        [
            ("pending", "logs/gdrive_staging/pending.pdf"),
            ("approved", "logs/gdrive_staging/approved.pdf"),
        ],
    )

    stats = prune_ephemeral_caches(
        retention_days=14,
        dry_run=False,
        logs_dir=tmp_path,
        hitl_db_path=hitl_db,
        now=now,
    )
    assert stats["deleted_files"] == 1
    assert stats["retained_files"] == 1
    assert pending_pdf.exists()
    assert not approved_pdf.exists()


def test_prune_orphaned_uploads_read_only_pdf_sibling_and_hitl_guard(tmp_path: Path) -> None:
    """Orphaned uploads GC opens chats.db read-only, keeps PDF siblings & HITL pins, and fails closed if DB missing."""
    now = 1_800_000_000.0
    old_ts = now - 7200
    fresh_ts = now - 600

    uploads = tmp_path / "uploads"
    ref_upload = _touch_with_mtime(uploads / "ref_upload.png", b"R" * 100, old_ts)
    page_img = _touch_with_mtime(uploads / "abcdef123456_p1.png", b"P" * 100, old_ts)
    sibling_pdf = _touch_with_mtime(uploads / "abcdef123456.pdf", b"S" * 100, old_ts)
    pending_hitl = _touch_with_mtime(uploads / "pending_hitl.png", b"H" * 100, old_ts)
    fresh_orphan = _touch_with_mtime(uploads / "fresh_orphan.png", b"F" * 100, fresh_ts)
    old_orphan = _touch_with_mtime(uploads / "old_orphan.png", b"O" * 250, old_ts)

    # Fail-closed when `chats.db` is absent.
    missing_stats = prune_orphaned_uploads(logs_dir=tmp_path, now=now)
    assert missing_stats["skipped"] is True
    assert missing_stats["skipped_reason"] == "chats_db_missing"
    assert missing_stats["deleted_files"] == 0
    assert old_orphan.exists()

    chats_db = _create_chats_db(
        tmp_path / "chats.db",
        upload_refs=["ref_upload.png"],
        messages_images=[["/api/agents/uploads/abcdef123456_p1.png?token=abc"]],
        orphan_blobs=["keep this unreferenced blob untouched"],
    )
    hitl_db = _create_hitl_db(
        tmp_path / "hitl.db",
        [("pending", "logs/uploads/pending_hitl.png")],
    )

    db_bytes_before = chats_db.read_bytes()
    db_mtime_before = chats_db.stat().st_mtime_ns

    dry_stats = prune_orphaned_uploads(
        dry_run=True,
        logs_dir=tmp_path,
        chats_db_path=chats_db,
        hitl_db_path=hitl_db,
        now=now,
    )
    assert dry_stats["skipped"] is False
    assert dry_stats["deleted_files"] == 1
    assert dry_stats["freed_bytes"] == 250
    assert dry_stats["retained_files"] == 5
    assert old_orphan.exists()

    stats = prune_orphaned_uploads(
        dry_run=False,
        logs_dir=tmp_path,
        chats_db_path=chats_db,
        hitl_db_path=hitl_db,
        now=now,
    )
    assert stats["skipped"] is False
    assert stats["deleted_files"] == 1
    assert stats["freed_bytes"] == 250
    assert stats["retained_files"] == 5
    assert not old_orphan.exists()
    for kept in (ref_upload, page_img, sibling_pdf, pending_hitl, fresh_orphan):
        assert kept.exists()

    # Verify `chats.db` was never modified (same bytes, mtime, and unreferenced `trace_blobs` row count).
    assert chats_db.read_bytes() == db_bytes_before
    assert chats_db.stat().st_mtime_ns == db_mtime_before
    conn = sqlite3.connect(chats_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM trace_blobs").fetchone()[0] == 1
    finally:
        conn.close()


def test_cache_gc_worker_lifecycle() -> None:
    """Worker ignores `interval_hours <= 0`, starts when positive, and stops cleanly."""
    from nexus.core import cache_gc

    async def _run() -> None:
        await stop_cache_gc_worker()
        await start_cache_gc_worker(interval_hours=0)
        assert cache_gc._gc_worker_task is None

        await start_cache_gc_worker(interval_hours=24)
        assert cache_gc._gc_worker_task is not None
        assert not cache_gc._gc_worker_task.done()

        await stop_cache_gc_worker()
        assert cache_gc._gc_worker_task is None
        assert _gc_worker_task is None

    asyncio.run(_run())
