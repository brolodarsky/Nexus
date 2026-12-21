"""
cache_gc.py — TTL garbage collector for ephemeral local staging caches under `logs/`.

Prunes aged files from strictly allowlisted scratch/staging directories:
- `logs/email_attachments/`  (raw Gmail attachments saved via `save_attachments=True`)
- `logs/browser_media/`      (read-only Chrome Bridge images/PDFs saved via `save_media=True`)
- `logs/pdf_work/`           (coordinate-gridded inspection PNGs and fill preview PNGs)
- `logs/pdf_outputs/`        (filled PDF outputs awaiting review/attachment)
- `logs/media_audio/`        (extracted `<20 MB` audio files & 1-FPS visual proxies)
- `logs/tts_audio/`          (cached OpenAI TTS MP3 chunks & chunk manifests)

Strict safety invariant:
- Never touches `logs/uploads/` (referenced by persisted `chats.db` messages), SQLite DBs
  (`chats.db`, `hitl.db`), `.log` files, or any directory outside the explicit allowlist.

Usage:
    python -m nexus.core.cache_gc [--days N] [--dry-run] [--json]
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

from nexus.core.constants import PROJECT_ROOT

# Default retention window (days) when `EngineSettings.nexus_ephemeral_cache_retention_days` is not overridden.
DEFAULT_EPHEMERAL_CACHE_RETENTION_DAYS: int = 14

# Explicit allowlist of ephemeral subdirectories inside `logs/`. Any sibling folder (e.g. `uploads/`, `gdrive_staging/`)
# or top-level file (`chats.db`, `hitl.db`, `*.log`, manifests) is guaranteed untouched by this collector.
MANAGED_CACHE_SUBDIRS: tuple[str, ...] = (
    "email_attachments",
    "browser_media",
    "pdf_work",
    "pdf_outputs",
    "media_audio",
    "tts_audio",
)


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


# Signature breakdown:
# - retention_days: Optional[int] age cutoff in days (`<= 0` disables pruning; `None` reads `EngineSettings`).
# - dry_run: bool when True, computes exact deletion stats without removing files or directories.
# - logs_dir: Optional[Path] override for unit testing (defaults to `PROJECT_ROOT / "logs"`).
# - now: Optional[float] Unix epoch override for deterministic clock testing.
# - Returns dict[str, Any]: aggregate counts/bytes plus per-subdirectory telemetry breakdown.
def prune_ephemeral_caches(
    retention_days: Optional[int] = None,
    dry_run: bool = False,
    logs_dir: Optional[Path] = None,
    now: Optional[float] = None,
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

    total_deleted_files = 0
    total_deleted_dirs = 0
    total_freed_bytes = 0
    total_retained_files = 0
    total_retained_bytes = 0
    per_cache: dict[str, dict[str, Any]] = {}

    for subdir in MANAGED_CACHE_SUBDIRS:
        root = base_logs / subdir
        bucket = {
            "exists": root.is_dir(),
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
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            current_dir = Path(dirpath)
            for fname in filenames:
                fpath = current_dir / fname
                try:
                    # `lstat` avoids following symlinks into files outside the allowlisted staging directory.
                    st = fpath.lstat()
                    if not fpath.is_file() or fpath.is_symlink():
                        continue
                except OSError:
                    continue

                if st.st_mtime < cutoff_ts:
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

            # Keep the 5 top-level staging directories intact; only prune empty nested child directories.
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


def _format_report(stats: dict[str, Any]) -> str:
    """Format GC stats as a compact human-readable report."""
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
        lines.append(
            f"  - logs/{name}/: del={bucket['deleted_files']} files ({bucket['freed_human']}), "
            f"del_dirs={bucket['deleted_dirs']}, keep={bucket['retained_files']} files ({bucket['retained_human']})"
        )
    return "\n".join(lines)


def main() -> None:
    """CLI entrypoint for inspecting or pruning ephemeral staging caches."""
    parser = argparse.ArgumentParser(description="Prune expired ephemeral staging caches under logs/.")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help=f"Retention window in days (defaults to EngineSettings / {DEFAULT_EPHEMERAL_CACHE_RETENTION_DAYS}d; <=0 disables).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report what would be deleted without modifying disk.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of human-readable text.")
    args = parser.parse_args()

    stats = prune_ephemeral_caches(retention_days=args.days, dry_run=args.dry_run)
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(_format_report(stats))


if __name__ == "__main__":
    main()
