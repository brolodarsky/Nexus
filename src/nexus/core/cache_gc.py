"""
cache_gc.py — Garbage collector for ephemeral local staging caches and orphaned uploads under `logs/`.

1. TTL pruning (`prune_ephemeral_caches`) over strictly allowlisted scratch/staging directories:
   - `logs/email_attachments/`  (raw Gmail attachments saved via `save_attachments=True`)
   - `logs/browser_media/`      (read-only Chrome Bridge images/PDFs saved via `save_media=True`)
   - `logs/pdf_work/`           (coordinate-gridded inspection PNGs and fill preview PNGs)
   - `logs/pdf_outputs/`        (filled PDF outputs awaiting review/attachment)
   - `logs/media_audio/`        (extracted `<20 MB` audio files & 1-FPS visual proxies)
   - `logs/tts_audio/`          (cached OpenAI TTS MP3 chunks & chunk manifests)
   - `logs/gdrive_staging/`     (staged Google Drive downloads & rendered page previews)
   - `logs/email_quarantine/`   (reversible Gmail triage manifests; 30d default TTL matching Gmail Trash)

2. Read-only reference-counted sweep (`prune_orphaned_uploads`) over `logs/uploads/`:
   - Opens `logs/chats.db` strictly in SQLite read-only URI mode (`mode=ro`) — never modifies or vacuums `chats.db`.
   - Fails closed (deletes 0 files) if `chats.db` is missing, unreadable, or lacks `messages` / `upload_refs`.
   - Protects PDF-to-page siblings (`<hex>.pdf` stays whenever any `<hex>_p<N>.png` is referenced).

3. Pending HITL archival guard (`_load_pending_hitl_source_paths`):
   - Opens `src/nexus/hitl.db` strictly read-only (`mode=ro`) and skips any file referenced by a pending `source_file`.

Strict safety invariant:
- Never modifies `chats.db` or `hitl.db`, and never touches `.log` files, triage manifests, or directories outside
  the explicit allowlist and `logs/uploads/` reference sweep.

Usage:
    python -m nexus.core.cache_gc [--days N] [--dry-run] [--json] [--skip-uploads | --uploads-only]
"""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any, Optional

from nexus.core.constants import PROJECT_ROOT

# Default retention window (days) when `EngineSettings.nexus_ephemeral_cache_retention_days` is not overridden.
DEFAULT_EPHEMERAL_CACHE_RETENTION_DAYS: int = 14
# Minimum age (seconds) before an unreferenced upload file is eligible for deletion (protects in-flight uploads).
DEFAULT_ORPHAN_UPLOAD_MIN_AGE_SECONDS: int = 3600
# Default periodic background sweep cadence (hours) when `EngineSettings.nexus_cache_gc_interval_hours` is unavailable.
DEFAULT_CACHE_GC_INTERVAL_HOURS: int = 24

# Explicit allowlist of ephemeral subdirectories inside `logs/`. Any sibling folder outside this tuple
# or top-level file (`chats.db`, `hitl.db`, `*.log`, manifests) is guaranteed untouched by TTL pruning.
MANAGED_CACHE_SUBDIRS: tuple[str, ...] = (
    "email_attachments",
    "browser_media",
    "pdf_work",
    "pdf_outputs",
    "media_audio",
    "tts_audio",
    "gdrive_staging",
    "email_quarantine",
)

# Per-subdirectory default retention overrides (days) used when `retention_days=None`.
# `email_quarantine` matches Gmail's 30-day Trash recovery window rather than the 14-day scratch cache default.
SUBDIR_DEFAULT_RETENTION_DAYS: dict[str, int] = {
    "email_quarantine": 30,
}

# Matches rendered PDF page thumbnails saved alongside `<hex>.pdf` by `api/routers/agents.py`.
_PDF_PAGE_RE = re.compile(r"^([0-9a-f]+)_p\d+\.png$", re.IGNORECASE)

# Module-level state for the FastAPI periodic GC background task (`start_cache_gc_worker` / `stop_cache_gc_worker`).
_gc_stop_event: Optional[asyncio.Event] = None
_gc_worker_task: Optional[asyncio.Task[None]] = None


def _format_bytes(num_bytes: int) -> str:
    """Format a raw byte count into a compact human-readable string (e.g. '512 B', '14.2 KB', '2.3 MB')."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _resolve_default_retention_days() -> int:
    """Read `nexus_ephemeral_cache_retention_days` from `EngineSettings` with safe fallback."""
    try:
        from nexus.core.config import settings

        return int(settings.nexus_ephemeral_cache_retention_days)
    except Exception:
        return DEFAULT_EPHEMERAL_CACHE_RETENTION_DAYS


def _resolve_default_interval_hours() -> int:
    """Read `nexus_cache_gc_interval_hours` from `EngineSettings` with safe fallback."""
    try:
        from nexus.core.config import settings

        return int(settings.nexus_cache_gc_interval_hours)
    except Exception:
        return DEFAULT_CACHE_GC_INTERVAL_HOURS


def _normalize_upload_filename(ref: Any) -> str:
    """Extract the bare filename from an upload URL or relative path (stripping query strings)."""
    if not ref:
        return ""
    cleaned = str(ref).split("?", 1)[0].replace("\\", "/").strip()
    if not cleaned:
        return ""
    return Path(cleaned).name


def _sqlite_read_only_uri(db_path: Path) -> str:
    """Build a SQLite read-only URI (`?mode=ro`) safe for Windows drive letters and spaces."""
    # `as_uri()` produces `file:///C:/...` with proper percent-encoding; `?mode=ro` forbids any writes or DB creation.
    return f"{db_path.resolve().as_uri()}?mode=ro"


# Signature breakdown:
# - logs_dir: Optional[Path] override used by unit tests; prevents leaking live `src/nexus/hitl.db` into temp-dir runs.
# - hitl_db_path: Optional[Path] explicit override pointing to a SQLite `hitl.db` with `transactions(status, source_file)`.
# - Returns set[Path]: resolved local filesystem paths currently pinned by `status = 'pending'` HITL transactions.
def _load_pending_hitl_source_paths(
    logs_dir: Optional[Path] = None,
    hitl_db_path: Optional[Path] = None,
) -> set[Path]:
    """Return resolved paths pinned by pending HITL `archive_asset` transactions (`hitl.db` opened read-only)."""
    # Test isolation: when a caller overrides `logs_dir` without explicitly passing `hitl_db_path`,
    # skip the live workspace `src/nexus/hitl.db` so unit tests stay deterministic.
    if hitl_db_path is None and logs_dir is not None:
        return set()

    db_path = Path(hitl_db_path) if hitl_db_path is not None else (PROJECT_ROOT / "src" / "nexus" / "hitl.db")
    if not db_path.is_file():
        return set()

    base_logs = Path(logs_dir) if logs_dir is not None else (PROJECT_ROOT / "logs")
    pinned: set[Path] = set()
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(_sqlite_read_only_uri(db_path), uri=True, timeout=5.0)
        rows = conn.execute(
            "SELECT source_file FROM transactions WHERE status = 'pending' AND source_file IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        return set()
    finally:
        if conn is not None:
            conn.close()

    for (raw_source,) in rows:
        if not raw_source:
            continue
        norm = str(raw_source).strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if not norm:
            continue
        # Resolve `logs/...` relative to `base_logs` so temp-dir overrides align cleanly with pending DB records.
        if norm.startswith("logs/"):
            candidate = (base_logs / norm[len("logs/") :]).resolve()
        else:
            candidate = (PROJECT_ROOT / norm).resolve()
        pinned.add(candidate)

    return pinned


# Signature breakdown:
# - retention_days: Optional[int] age cutoff in days (`<= 0` disables pruning; `None` reads `EngineSettings`).
# - dry_run: bool when True, computes exact deletion stats without removing files or directories.
# - logs_dir: Optional[Path] override for unit testing (defaults to `PROJECT_ROOT / "logs"`).
# - now: Optional[float] Unix epoch override for deterministic clock testing.
# - hitl_db_path: Optional[Path] override for `hitl.db` pending `source_file` pin protection.
# - Returns dict[str, Any]: aggregate counts/bytes plus per-subdirectory telemetry breakdown.
def prune_ephemeral_caches(
    retention_days: Optional[int] = None,
    dry_run: bool = False,
    logs_dir: Optional[Path] = None,
    now: Optional[float] = None,
    hitl_db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Delete files older than `retention_days` inside allowlisted `logs/` staging caches."""
    effective_days = _resolve_default_retention_days() if retention_days is None else int(retention_days)
    if effective_days <= 0:
        return {
            "disabled": True,
            "dry_run": dry_run,
            "retention_days": effective_days,
            "deleted_files": 0,
            "deleted_dirs": 0,
            "freed_bytes": 0,
            "freed_human": "0 B",
            "retained_files": 0,
            "retained_bytes": 0,
            "retained_human": "0 B",
            "per_cache": {},
        }

    base_logs = Path(logs_dir) if logs_dir is not None else (PROJECT_ROOT / "logs")
    current_ts = float(time.time() if now is None else now)
    cutoff_ts = current_ts - (effective_days * 86_400)
    # Load pending HITL archival sources read-only so aged staged files awaiting approval are never deleted mid-review.
    pinned_paths = _load_pending_hitl_source_paths(logs_dir=logs_dir, hitl_db_path=hitl_db_path)

    total_deleted_files = 0
    total_deleted_dirs = 0
    total_freed_bytes = 0
    total_retained_files = 0
    total_retained_bytes = 0
    per_cache: dict[str, dict[str, Any]] = {}

    for subdir in MANAGED_CACHE_SUBDIRS:
        root = base_logs / subdir
        # Apply per-subdirectory default TTL (e.g., 30d for `email_quarantine`) unless caller passed an explicit `--days` override.
        subdir_days = SUBDIR_DEFAULT_RETENTION_DAYS.get(subdir, effective_days) if retention_days is None else effective_days
        subdir_cutoff_ts = current_ts - (subdir_days * 86_400)
        bucket = {
            "exists": root.is_dir(),
            "retention_days": subdir_days,
            "deleted_files": 0,
            "deleted_dirs": 0,
            "freed_bytes": 0,
            "retained_files": 0,
            "retained_bytes": 0,
        }
        per_cache[subdir] = bucket
        if not root.is_dir():
            continue

        # Track files scheduled for removal so dry-run mode accurately predicts which child folders become empty.
        removed_paths: set[Path] = set()

        # Pass 1 (`topdown=False`): inspect files and unlink expired entries; prune empty child folders bottom-up.
        for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
            current_dir = Path(dirpath)
            for fname in filenames:
                fpath = current_dir / fname
                try:
                    # `lstat` avoids following symlinks into files outside the allowlisted staging directory.
                    st = fpath.lstat()
                    if not stat.S_ISREG(st.st_mode) or fpath.is_symlink():
                        continue
                except OSError:
                    continue

                is_pinned = False
                if pinned_paths:
                    try:
                        is_pinned = fpath.resolve() in pinned_paths
                    except OSError:
                        is_pinned = True

                if st.st_mtime < subdir_cutoff_ts and not is_pinned:
                    bucket["deleted_files"] += 1
                    bucket["freed_bytes"] += st.st_size
                    removed_paths.add(fpath)
                    if not dry_run:
                        try:
                            fpath.unlink()
                        except OSError:
                            # Roll back accounting if a concurrent reader/OS lock prevented deletion.
                            bucket["deleted_files"] -= 1
                            bucket["freed_bytes"] -= st.st_size
                            removed_paths.discard(fpath)
                else:
                    bucket["retained_files"] += 1
                    bucket["retained_bytes"] += st.st_size

            # Keep the 8 top-level staging directories intact; only prune empty nested child directories.
            if current_dir != root:
                if dry_run:
                    try:
                        # A child directory would be removed if every entry inside is already scheduled for deletion.
                        remaining = [
                            entry
                            for entry in current_dir.iterdir()
                            if entry not in removed_paths
                        ]
                        if not remaining:
                            bucket["deleted_dirs"] += 1
                            removed_paths.add(current_dir)
                    except OSError:
                        pass
                else:
                    try:
                        # `rmdir()` succeeds strictly when the directory is empty, preventing accidental data loss.
                        if not any(current_dir.iterdir()):
                            current_dir.rmdir()
                            bucket["deleted_dirs"] += 1
                    except OSError:
                        pass

        total_deleted_files += bucket["deleted_files"]
        total_deleted_dirs += bucket["deleted_dirs"]
        total_freed_bytes += bucket["freed_bytes"]
        total_retained_files += bucket["retained_files"]
        total_retained_bytes += bucket["retained_bytes"]
        bucket["freed_human"] = _format_bytes(bucket["freed_bytes"])
        bucket["retained_human"] = _format_bytes(bucket["retained_bytes"])

    return {
        "disabled": False,
        "dry_run": dry_run,
        "retention_days": effective_days,
        "deleted_files": total_deleted_files,
        "deleted_dirs": total_deleted_dirs,
        "freed_bytes": total_freed_bytes,
        "freed_human": _format_bytes(total_freed_bytes),
        "retained_files": total_retained_files,
        "retained_bytes": total_retained_bytes,
        "retained_human": _format_bytes(total_retained_bytes),
        "per_cache": per_cache,
    }


def _skipped_uploads_result(reason: str, dry_run: bool, min_age_seconds: int) -> dict[str, Any]:
    """Build a fail-closed zero-deletion result when orphaned upload sweeping cannot run safely."""
    return {
        "skipped": True,
        "skipped_reason": reason,
        "dry_run": dry_run,
        "min_age_seconds": min_age_seconds,
        "deleted_files": 0,
        "freed_bytes": 0,
        "freed_human": "0 B",
        "retained_files": 0,
        "retained_bytes": 0,
        "retained_human": "0 B",
    }


# Signature breakdown:
# - min_age_seconds: int grace window protecting freshly uploaded files not yet committed to `chats.db`.
# - dry_run: bool when True, reports candidate deletions without removing files from disk.
# - logs_dir / chats_db_path / hitl_db_path: Optional[Path] overrides for deterministic unit testing.
# - now: Optional[float] Unix epoch override for clock-independent tests.
# - Returns dict[str, Any]: summary counts/bytes plus `skipped`/`skipped_reason` when failing closed.
def prune_orphaned_uploads(
    min_age_seconds: int = DEFAULT_ORPHAN_UPLOAD_MIN_AGE_SECONDS,
    dry_run: bool = False,
    logs_dir: Optional[Path] = None,
    chats_db_path: Optional[Path] = None,
    hitl_db_path: Optional[Path] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Delete unreferenced `logs/uploads/` files older than `min_age_seconds` without mutating `chats.db`."""
    safe_min_age = max(0, int(min_age_seconds))
    base_logs = Path(logs_dir) if logs_dir is not None else (PROJECT_ROOT / "logs")
    uploads_dir = base_logs / "uploads"
    db_path = Path(chats_db_path) if chats_db_path is not None else (base_logs / "chats.db")

    if not uploads_dir.is_dir():
        return _skipped_uploads_result("uploads_dir_missing", dry_run, safe_min_age)
    # Fail closed: never delete uploads if `chats.db` is missing or unreadable.
    if not db_path.is_file():
        return _skipped_uploads_result("chats_db_missing", dry_run, safe_min_age)

    referenced: set[str] = set()
    conn: Optional[sqlite3.Connection] = None
    try:
        # Strict read-only URI guarantees zero writes, schema touches, or VACUUM operations on `chats.db`.
        conn = sqlite3.connect(_sqlite_read_only_uri(db_path), uri=True, timeout=5.0)
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if "messages" not in tables or "upload_refs" not in tables:
            return _skipped_uploads_result("chats_db_missing_tables", dry_run, safe_min_age)

        for (raw_name,) in conn.execute(
            "SELECT DISTINCT upload_filename FROM upload_refs WHERE upload_filename IS NOT NULL"
        ).fetchall():
            fn = _normalize_upload_filename(raw_name)
            if fn:
                referenced.add(fn)

        for (raw_images,) in conn.execute(
            "SELECT images FROM messages WHERE images IS NOT NULL"
        ).fetchall():
            try:
                parsed = json.loads(raw_images) or []
            except (TypeError, ValueError):
                continue
            if not isinstance(parsed, list):
                continue
            for img_ref in parsed:
                fn = _normalize_upload_filename(img_ref)
                if fn:
                    referenced.add(fn)
    except sqlite3.Error as exc:
        return _skipped_uploads_result(f"chats_db_error:{exc}", dry_run, safe_min_age)
    finally:
        if conn is not None:
            conn.close()

    # Protect source PDFs whenever any rendered page thumbnail (`<hex>_p<N>.png`) is still referenced in `chats.db`.
    pdf_siblings: set[str] = set()
    for fn in referenced:
        match = _PDF_PAGE_RE.match(fn)
        if match:
            pdf_siblings.add(f"{match.group(1)}.pdf")
    referenced.update(pdf_siblings)

    pinned_paths = _load_pending_hitl_source_paths(logs_dir=logs_dir, hitl_db_path=hitl_db_path)
    current_ts = float(time.time() if now is None else now)
    cutoff_ts = current_ts - safe_min_age

    deleted_files = 0
    freed_bytes = 0
    retained_files = 0
    retained_bytes = 0

    for entry in uploads_dir.iterdir():
        try:
            st = entry.lstat()
            if not stat.S_ISREG(st.st_mode) or entry.is_symlink():
                continue
        except OSError:
            continue

        is_pinned = False
        if pinned_paths:
            try:
                is_pinned = entry.resolve() in pinned_paths
            except OSError:
                is_pinned = True

        if entry.name in referenced or is_pinned or st.st_mtime >= cutoff_ts:
            retained_files += 1
            retained_bytes += st.st_size
            continue

        deleted_files += 1
        freed_bytes += st.st_size
        if not dry_run:
            try:
                entry.unlink()
            except OSError:
                deleted_files -= 1
                freed_bytes -= st.st_size

    return {
        "skipped": False,
        "skipped_reason": None,
        "dry_run": dry_run,
        "min_age_seconds": safe_min_age,
        "deleted_files": deleted_files,
        "freed_bytes": freed_bytes,
        "freed_human": _format_bytes(freed_bytes),
        "retained_files": retained_files,
        "retained_bytes": retained_bytes,
        "retained_human": _format_bytes(retained_bytes),
    }


def run_maintenance_gc(
    retention_days: Optional[int] = None,
    min_upload_age_seconds: int = DEFAULT_ORPHAN_UPLOAD_MIN_AGE_SECONDS,
    include_uploads: bool = True,
    dry_run: bool = False,
    logs_dir: Optional[Path] = None,
    chats_db_path: Optional[Path] = None,
    hitl_db_path: Optional[Path] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Run ephemeral TTL cache pruning and (optionally) read-only orphaned `logs/uploads/` sweeping."""
    ephemeral_stats = prune_ephemeral_caches(
        retention_days=retention_days,
        dry_run=dry_run,
        logs_dir=logs_dir,
        now=now,
        hitl_db_path=hitl_db_path,
    )
    upload_stats: Optional[dict[str, Any]] = None
    if include_uploads:
        upload_stats = prune_orphaned_uploads(
            min_age_seconds=min_upload_age_seconds,
            dry_run=dry_run,
            logs_dir=logs_dir,
            chats_db_path=chats_db_path,
            hitl_db_path=hitl_db_path,
            now=now,
        )
    return {
        "ephemeral_caches": ephemeral_stats,
        "orphaned_uploads": upload_stats,
    }


# ── Periodic Async Background Worker (FastAPI Lifespan) ───────────────────────
async def _cache_gc_worker_loop(stop_event: asyncio.Event, interval_seconds: float) -> None:
    """Sleep `interval_seconds` between off-thread maintenance GC sweeps until `stop_event` is set."""
    from nexus.core.logger import logger

    while not stop_event.is_set():
        try:
            # `wait_for` wakes immediately on shutdown while staying idle between sweeps with zero polling overhead.
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            break
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            break

        try:
            # Run blocking filesystem + read-only SQLite sweeps in a worker thread so FastAPI's event loop stays responsive.
            stats = await asyncio.to_thread(run_maintenance_gc)
            eph = stats.get("ephemeral_caches") or {}
            upl = stats.get("orphaned_uploads") or {}
            if eph.get("deleted_files", 0) > 0 or eph.get("deleted_dirs", 0) > 0:
                logger.info(
                    f"[cache_gc] Periodic sweep pruned {eph['deleted_files']} expired cache file(s) "
                    f"and {eph['deleted_dirs']} empty dir(s) (freed {eph['freed_human']})."
                )
            if upl.get("deleted_files", 0) > 0:
                logger.info(
                    f"[cache_gc] Periodic sweep pruned {upl['deleted_files']} orphaned upload(s) "
                    f"(freed {upl['freed_human']})."
                )
        except Exception as exc:
            logger.warning(f"[cache_gc] Periodic GC sweep failed: {exc}")


async def start_cache_gc_worker(interval_hours: Optional[int] = None) -> None:
    """Start the periodic FastAPI background maintenance GC worker if `interval_hours > 0`."""
    global _gc_stop_event, _gc_worker_task
    from nexus.core.logger import logger

    effective_hours = _resolve_default_interval_hours() if interval_hours is None else int(interval_hours)
    if effective_hours <= 0:
        logger.info("Periodic cache GC worker disabled via NEXUS_CACHE_GC_INTERVAL_HOURS<=0.")
        return
    if _gc_worker_task is not None and not _gc_worker_task.done():
        return

    stop_event = asyncio.Event()
    interval_seconds = float(effective_hours) * 3600.0
    _gc_stop_event = stop_event
    _gc_worker_task = asyncio.create_task(_cache_gc_worker_loop(stop_event, interval_seconds))
    logger.info(f"Periodic cache GC worker started (interval={effective_hours}h).")


async def stop_cache_gc_worker() -> None:
    """Signal the periodic GC worker to stop and await clean shutdown."""
    global _gc_stop_event, _gc_worker_task

    stop_ev = _gc_stop_event
    task = _gc_worker_task
    if stop_ev is not None:
        stop_ev.set()
    if task is not None:
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
    _gc_stop_event = None
    _gc_worker_task = None


def _format_ephemeral_section(stats: dict[str, Any]) -> str:
    """Format ephemeral TTL cache GC stats as a compact human-readable report."""
    if stats.get("disabled"):
        return f"[cache_gc] Automatic pruning disabled (retention_days={stats['retention_days']})."
    mode = "DRY RUN" if stats.get("dry_run") else "PRUNED"
    lines = [
        f"[cache_gc] {mode} (retention={stats['retention_days']}d): "
        f"would_delete/deleted {stats['deleted_files']} file(s), {stats['deleted_dirs']} dir(s), "
        f"freed={stats['freed_human']} | retained={stats['retained_files']} file(s) ({stats['retained_human']})"
    ]
    for name, bucket in stats.get("per_cache", {}).items():
        if not bucket.get("exists"):
            lines.append(f"  - logs/{name}/: (missing)")
            continue
        ttl_note = (
            f" [ttl={bucket['retention_days']}d]"
            if bucket.get("retention_days") is not None and bucket.get("retention_days") != stats.get("retention_days")
            else ""
        )
        lines.append(
            f"  - logs/{name}/: del={bucket['deleted_files']} files ({bucket['freed_human']}), "
            f"del_dirs={bucket['deleted_dirs']}, keep={bucket['retained_files']} files ({bucket['retained_human']}){ttl_note}"
        )
    return "\n".join(lines)


def _format_uploads_section(stats: dict[str, Any]) -> str:
    """Format read-only orphaned `logs/uploads/` GC stats as a compact human-readable line."""
    if stats.get("skipped"):
        return f"[uploads_gc] SKIPPED ({stats.get('skipped_reason')})"
    mode = "DRY RUN" if stats.get("dry_run") else "PRUNED"
    return (
        f"[uploads_gc] {mode} (min_age={stats['min_age_seconds']}s, chats.db=read-only): "
        f"would_delete/deleted {stats['deleted_files']} file(s), freed={stats['freed_human']} | "
        f"retained={stats['retained_files']} file(s) ({stats['retained_human']})"
    )


def _format_report(stats: dict[str, Any]) -> str:
    """Format either ephemeral-only stats or combined `run_maintenance_gc` stats."""
    if "ephemeral_caches" in stats or "orphaned_uploads" in stats:
        sections: list[str] = []
        eph = stats.get("ephemeral_caches")
        if eph is not None:
            sections.append(_format_ephemeral_section(eph))
        upl = stats.get("orphaned_uploads")
        if upl is not None:
            sections.append(_format_uploads_section(upl))
        return "\n".join(sections)
    return _format_ephemeral_section(stats)


def main() -> None:
    """CLI entrypoint for inspecting or pruning ephemeral staging caches and orphaned uploads."""
    parser = argparse.ArgumentParser(description="Prune expired staging caches and orphaned uploads under logs/.")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help=f"Retention window in days (defaults to EngineSettings / {DEFAULT_EPHEMERAL_CACHE_RETENTION_DAYS}d; <=0 disables).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report what would be deleted without modifying disk.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of human-readable text.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--skip-uploads", action="store_true", help="Only prune allowlisted ephemeral staging caches.")
    mode_group.add_argument("--uploads-only", action="store_true", help="Only sweep orphaned files in logs/uploads/.")
    args = parser.parse_args()

    if args.uploads_only:
        stats: dict[str, Any] = {
            "ephemeral_caches": None,
            "orphaned_uploads": prune_orphaned_uploads(dry_run=args.dry_run),
        }
    else:
        stats = run_maintenance_gc(
            retention_days=args.days,
            include_uploads=not args.skip_uploads,
            dry_run=args.dry_run,
        )

    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(_format_report(stats))


if __name__ == "__main__":
    main()
