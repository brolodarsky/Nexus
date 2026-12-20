"""
test_cache_gc.py — Unit tests for TTL garbage collection of ephemeral `logs/` staging caches.
"""

import os
from pathlib import Path

from nexus.core.cache_gc import MANAGED_CACHE_SUBDIRS, prune_ephemeral_caches


def _touch_with_mtime(path: Path, data: bytes, mtime: float) -> Path:
    """Create a file with exact byte payload and modification timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def test_prune_ephemeral_caches_respects_allowlist_and_ttl(tmp_path: Path) -> None:
    """Aged files in allowlisted dirs are deleted; recent files, uploads, DBs, and logs are untouched."""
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
    protected_gdrive = _touch_with_mtime(tmp_path / "gdrive_staging" / "doc.pdf", b"G" * 150, old_ts)

    # Dry-run predicts exact removals without modifying disk.
    dry_stats = prune_ephemeral_caches(retention_days=14, dry_run=True, logs_dir=tmp_path, now=now)
    assert dry_stats["disabled"] is False
    assert dry_stats["dry_run"] is True
    assert dry_stats["deleted_files"] == len(MANAGED_CACHE_SUBDIRS)
    assert dry_stats["deleted_dirs"] == len(MANAGED_CACHE_SUBDIRS)
    assert dry_stats["freed_bytes"] == len(MANAGED_CACHE_SUBDIRS) * 100
    assert dry_stats["retained_files"] == len(MANAGED_CACHE_SUBDIRS)
    assert (tmp_path / "email_attachments" / "expired_job" / "old.bin").exists()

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
    for protected in (protected_upload, protected_db, protected_hitl, protected_log, protected_gdrive):
        assert protected.exists()


def test_prune_ephemeral_caches_disabled_when_non_positive(tmp_path: Path) -> None:
    """Setting `retention_days <= 0` disables pruning completely."""
    now = 1_800_000_000.0
    old_file = _touch_with_mtime(tmp_path / "email_attachments" / "m1" / "a.pdf", b"x" * 10, now - 90 * 86_400)

    stats = prune_ephemeral_caches(retention_days=0, dry_run=False, logs_dir=tmp_path, now=now)
    assert stats["disabled"] is True
    assert stats["deleted_files"] == 0
    assert old_file.exists()
