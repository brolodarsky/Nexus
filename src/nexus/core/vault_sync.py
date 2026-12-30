"""
vault_sync.py — Canonical two-layer automated sync engine for the nested private Vault Git repo (`Vault/.git`).

Design invariants:
  1. Never calls `os.chdir()` — every Git command uses `git -C <vault_dir>` so concurrent FastAPI threads stay isolated.
  2. Cross-process safety via `filelock.FileLock` (`logs/vault_sync.lock`) shared between FastAPI and Windows Task Scheduler.
  3. Zero headless hangs: injects `GIT_TERMINAL_PROMPT=0` and `GCM_INTERACTIVE=never` plus `CREATE_NO_WINDOW` on Windows.
  4. Zero idle network chatter: skips `git push` when the tree is clean and `ahead_count == 0`.
  5. Safe divergence handling: attempts `pull --rebase --autostash` once on non-fast-forward rejection and runs
     `rebase --abort` immediately on conflict so `Vault/` is never left stranded in a half-rebased state.
  6. Privacy-split telemetry (`S6`): `get_vault_sync_public_status()` omits filenames, commit messages, stderr, and paths.
"""

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

# FileLock provides an OS-backed cross-process mutex so FastAPI's async worker and the hourly
# Windows Scheduled Task never race inside the same `Vault/.git` repository.
from filelock import FileLock, Timeout as FileLockTimeout

from nexus.core.config import EngineSettings
from nexus.core.constants import PROJECT_ROOT, VAULT_PATH
from nexus.core.logger import logger

# Canonical runtime artifacts stored under gitignored `logs/`
VAULT_SYNC_LOCK_PATH: Path = PROJECT_ROOT / "logs" / "vault_sync.lock"
VAULT_SYNC_STATE_PATH: Path = PROJECT_ROOT / "logs" / "vault_sync_state.json"
VAULT_SYNC_LOG_PATH: Path = PROJECT_ROOT / "logs" / "vault_sync.log"
HITL_DB_PATH: Path = PROJECT_ROOT / "src" / "nexus" / "hitl.db"
SCHEDULED_TASK_NAME: str = "Nexus-VaultAutoSync"

# Maximum `[manual]` file lines appended to a `Vault/.git` commit body so bulk imports stay compact.
_MAX_MANUAL_BODY_LINES: int = 20

# `CREATE_NO_WINDOW` prevents flashing black cmd/git/powershell windows when invoked from `pythonw.exe` or FastAPI.
_SUBPROCESS_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
# Maximum paths passed per `git rm --cached` invocation to stay comfortably under Windows' 32 KB command-line limit.
_RM_CACHED_BATCH_SIZE: int = 50
# Age threshold (seconds) below which an existing `.git/index.lock` is assumed to belong to an active manual git command.
_INDEX_LOCK_FRESH_SECONDS: float = 300.0
# Initial delay (seconds) before the FastAPI background worker runs its first startup check.
_STARTUP_SYNC_DELAY_SECONDS: float = 15.0

# ── Async Worker & Debounce Scheduler State ───────────────────────────────────
# `_scheduler_lock` guards the mutable debounce variables shared between sync HTTP handlers and the asyncio loop.
_scheduler_lock = threading.Lock()
_pending_dirty: bool = False
_pending_reason: str = ""
_due_monotonic: Optional[float] = None
_worker_loop: Optional[asyncio.AbstractEventLoop] = None
_worker_wake_event: Optional[asyncio.Event] = None
_worker_stop_event: Optional[asyncio.Event] = None
_worker_task: Optional[asyncio.Task] = None


def _utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_sync_log(message: str, log_path: Path = VAULT_SYNC_LOG_PATH) -> None:
    """Append a single timestamped line to `logs/vault_sync.log` (best-effort, never raises)."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"[{stamp}] {message.rstrip()}\n")
    except OSError:
        pass


def _load_state(state_path: Path = VAULT_SYNC_STATE_PATH) -> Dict[str, Any]:
    """Read persisted sync state JSON, returning an empty dict on missing or unreadable file."""
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_state_atomic(state: Dict[str, Any], state_path: Path = VAULT_SYNC_STATE_PATH) -> None:
    """Atomically write sync state JSON via a sibling `.tmp` file + `os.replace()`."""
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, state_path)
    except OSError as exc:
        logger.warning(f"Failed to persist vault sync state to {state_path}: {exc}")


# ── Thread-Safe Git Execution Helpers ─────────────────────────────────────────
def _run_git(
    vault_dir: Path,
    args: Sequence[str],
    *,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    """Execute `git -C <vault_dir> <args>` non-interactively without mutating process `cwd`."""
    env = os.environ.copy()
    # Prevent Git or Git Credential Manager from popping interactive prompts inside headless workers.
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    return subprocess.run(
        ["git", "-C", str(vault_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=_SUBPROCESS_FLAGS,
    )


def _parse_porcelain_z(raw_output: str) -> List[str]:
    """Parse NUL-delimited `git status --porcelain -z -uall` output into unique repo-relative paths.

    Renames (`R`) and copies (`C`) emit TWO NUL-terminated path tokens (`new_path`, then `old_path`),
    so we advance the cursor by an extra token whenever status byte 0 or 1 is `R` or `C`.
    """
    if not raw_output:
        return []
    tokens = raw_output.split("\x00")
    paths: List[str] = []
    seen: set[str] = set()
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        status_xy = entry[:2]
        path_str = entry[3:]
        if path_str and path_str not in seen:
            seen.add(path_str)
            paths.append(path_str)
        # Consume the extra source-path token emitted for rename/copy records.
        if ("R" in status_xy or "C" in status_xy) and idx < len(tokens):
            idx += 1
    return paths


def _build_vault_commit_message(changed_paths: Sequence[str], now: Optional[datetime] = None) -> str:
    """Build a concise, human-readable commit message summarizing changed Vault notes."""
    ts = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    count = len(changed_paths)
    if count == 0:
        return f"chore(vault): sync [{ts}]"
    if count == 1:
        filename = Path(changed_paths[0]).name
        return f"chore(vault): sync {filename} [{ts}]"

    # Keep multi-file messages scannable: up to 3 filename stems plus remaining count.
    stems: List[str] = []
    for p in changed_paths[:3]:
        name = Path(p).stem or Path(p).name
        if len(name) > 32:
            name = name[:29].rstrip() + "..."
        stems.append(name)
    remainder = count - len(stems)
    suffix = f" +{remainder}" if remainder > 0 else ""
    summary = ", ".join(stems) + suffix
    return f"chore(vault): sync {count} files ({summary}) [{ts}]"


def _query_ahead_count(vault_dir: Path) -> Tuple[bool, int]:
    """Return `(has_upstream, ahead_count)` using `git rev-list --count @{u}..HEAD`."""
    proc = _run_git(vault_dir, ["rev-list", "--count", "@{u}..HEAD"], timeout=15.0)
    if proc.returncode != 0:
        return False, 0
    try:
        return True, max(0, int((proc.stdout or "").strip() or "0"))
    except ValueError:
        return True, 0


def _is_non_fast_forward_error(stderr_text: str) -> bool:
    """Return True if a `git push` failure indicates remote divergence rather than auth/network outage."""
    low = (stderr_text or "").lower()
    return any(
        marker in low
        for marker in ("fetch first", "non-fast-forward", "[rejected]", "remote contains work")
    )


def _trim_error(text: str, limit: int = 400) -> str:
    """Collapse whitespace and cap diagnostic error strings so state JSON stays compact."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) > limit:
        return cleaned[: limit - 3].rstrip() + "..."
    return cleaned


def _list_ignored_tracked_files(vault_dir: Path) -> List[str]:
    """Return index-tracked files that now match `.gitignore` rules (`git ls-files -i -c --exclude-standard -z`)."""
    proc = _run_git(vault_dir, ["ls-files", "-i", "-c", "--exclude-standard", "-z"], timeout=20.0)
    if proc.returncode != 0 or not proc.stdout:
        return []
    return [p for p in proc.stdout.split("\x00") if p]


def _untrack_ignored_files(vault_dir: Path, paths: Sequence[str]) -> int:
    """Remove newly gitignored files from the Git index in safe batches while preserving disk copies."""
    removed = 0
    for start in range(0, len(paths), _RM_CACHED_BATCH_SIZE):
        batch = list(paths[start : start + _RM_CACHED_BATCH_SIZE])
        if not batch:
            continue
        proc = _run_git(vault_dir, ["rm", "--cached", "--", *batch], timeout=30.0)
        if proc.returncode != 0:
            raise RuntimeError(f"git rm --cached failed: {_trim_error(proc.stderr or proc.stdout)}")
        removed += len(batch)
    return removed


def _merge_and_save_state(
    state_path: Path,
    *,
    result: Dict[str, Any],
    trigger: str,
    mark_synced: bool,
    last_synced_outcome_id: Optional[int] = None,
) -> None:
    """Update the persisted sync ledger while keeping the last successful `last_sync_at` and cursor intact on failures."""
    prev = _load_state(state_path)
    now_iso = _utc_now_iso()
    eff_outcome_id = (
        last_synced_outcome_id
        if (mark_synced and last_synced_outcome_id is not None)
        else prev.get("last_synced_outcome_id")
    )
    updated = {
        **prev,
        "last_attempt_at": now_iso,
        "last_sync_at": now_iso if mark_synced else prev.get("last_sync_at"),
        "last_status": result.get("status"),
        "last_commit_sha": result.get("commit_sha") or prev.get("last_commit_sha"),
        "last_commit_message": result.get("commit_message") or prev.get("last_commit_message"),
        "last_changed_count": int(result.get("changed_count", 0)),
        "last_pushed": bool(result.get("pushed", False)),
        "last_trigger": trigger,
        "ahead_count": int(result.get("ahead_count", 0)),
        "last_error": result.get("error"),
        "last_synced_outcome_id": eff_outcome_id,
    }
    _write_state_atomic(updated, state_path)


# ── HITL Commit-Body Provenance Helpers ───────────────────────────────────────
def _normalize_vault_rel(raw_path: Optional[str]) -> str:
    """Normalize a `hitl.db` Vault path (`Vault/6. Engineering/Log.md` or `6. Engineering/Log.md`) to repo-relative POSIX."""
    clean = (raw_path or "").strip().replace("\\", "/").lstrip("/")
    if clean.startswith("Vault/"):
        clean = clean[len("Vault/") :]
    return clean


def _iso_to_sqlite_utc(iso_str: Optional[str]) -> Optional[str]:
    """Convert ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`) to SQLite `CURRENT_TIMESTAMP` format (`YYYY-MM-DD HH:MM:SS`)."""
    if not iso_str or not isinstance(iso_str, str):
        return None
    cleaned = iso_str.strip()
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00")).astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _collect_hitl_commit_provenance(
    vault_dir: Path,
    changed_paths: Sequence[str],
    ignored_tracked_paths: Sequence[str],
    *,
    hitl_db_path: Path,
    since_outcome_id: Optional[int],
    since_iso_utc: Optional[str],
) -> Tuple[Optional[str], Optional[int]]:
    """Build structured `Vault/.git` commit-body trailers from `hitl.db` (zero LLM tokens).

    Pairs approved/rolled-back `hitl_outcomes` rows (since the last committed cursor) with the
    current changed paths, flagging post-approval manual edits (`+ manual`), pure `[manual]`
    edits, and `[untracked-ignored]` removals. Returns `(commit_body_or_none, max_outcome_id)`.
    """
    ignored_set = set(ignored_tracked_paths)
    active_paths = set(changed_paths) | ignored_set
    max_outcome_id: Optional[int] = since_outcome_id
    grouped_events: List[Dict[str, Any]] = []

    if hitl_db_path.is_file():
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(str(hitl_db_path), timeout=5.0)
            conn.row_factory = sqlite3.Row
            max_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM hitl_outcomes").fetchone()
            if max_row is not None:
                max_outcome_id = int(max_row["max_id"])

            if active_paths:
                if since_outcome_id is not None:
                    cursor_sql = "o.id > ?"
                    params: Tuple[Any, ...] = (int(since_outcome_id),)
                else:
                    sqlite_since = _iso_to_sqlite_utc(since_iso_utc)
                    if sqlite_since:
                        cursor_sql = "o.created_at >= ?"
                        params = (sqlite_since,)
                    else:
                        cursor_sql = "o.created_at >= datetime('now', '-1 day')"
                        params = ()

                rows = conn.execute(
                    f"""
                    SELECT
                        o.id AS outcome_id,
                        o.tx_id,
                        o.outcome,
                        o.action_type,
                        o.target_file,
                        o.destination_file,
                        o.conversation_id,
                        o.forced,
                        t.reasoning,
                        r.applied_content
                    FROM hitl_outcomes o
                    LEFT JOIN transactions t ON t.id = o.tx_id
                    LEFT JOIN (
                        SELECT tx_id, applied_content
                        FROM revisions
                        WHERE id IN (SELECT MAX(id) FROM revisions GROUP BY tx_id)
                    ) r ON r.tx_id = o.tx_id
                    WHERE o.outcome IN ('approved', 'rolled_back')
                      AND {cursor_sql}
                    ORDER BY o.id ASC
                    """,
                    params,
                ).fetchall()

                # Collapse multi-contributor fan-out rows for the same `(tx_id, outcome)` into one bullet.
                event_index: Dict[Tuple[int, str], Dict[str, Any]] = {}
                for row in rows:
                    tx_id = int(row["tx_id"])
                    outcome = str(row["outcome"])
                    key = (tx_id, outcome)
                    entry = event_index.get(key)
                    if entry is None:
                        entry = {
                            "tx_id": tx_id,
                            "outcome": outcome,
                            "action_type": str(row["action_type"] or "modify"),
                            "target_file": _normalize_vault_rel(row["target_file"]),
                            "destination_file": _normalize_vault_rel(row["destination_file"]),
                            "reasoning": row["reasoning"],
                            "applied_content": row["applied_content"],
                            "convs": [],
                        }
                        event_index[key] = entry
                        grouped_events.append(entry)
                    conv = str(row["conversation_id"] or "").strip()
                    if conv:
                        short_conv = conv[:8]
                        if short_conv not in entry["convs"]:
                            entry["convs"].append(short_conv)
        except sqlite3.OperationalError:
            # Fresh/minimal DBs without HITL tables gracefully fall back to `[manual]` lines.
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    if not active_paths:
        return None, max_outcome_id

    body_lines: List[str] = []
    attributed_paths: set[str] = set()

    for ev in grouped_events:
        norm_target = ev["target_file"]
        norm_dest = ev["destination_file"]
        matched = False
        if norm_target and norm_target in active_paths:
            attributed_paths.add(norm_target)
            matched = True
        if norm_dest and norm_dest in active_paths:
            attributed_paths.add(norm_dest)
            matched = True
        if not matched:
            continue

        tx_id = ev["tx_id"]
        outcome = ev["outcome"]
        action_type = ev["action_type"]
        applied_content = ev["applied_content"]
        convs = ev["convs"]

        clean_reasoning = " ".join(str(ev["reasoning"] or "").split())
        if not clean_reasoning:
            clean_reasoning = "No reasoning recorded"
        if len(clean_reasoning) > 240:
            clean_reasoning = clean_reasoning[:237].rstrip() + "..."

        if len(convs) == 1:
            conv_suffix = f" (conv: {convs[0]})"
        elif len(convs) > 1:
            conv_suffix = f" (convs: {', '.join(convs[:4])})"
        else:
            conv_suffix = ""

        # Detect manual edits made on disk after HITL approval by comparing CRLF-normalized text.
        drift_tag = ""
        if (
            outcome == "approved"
            and applied_content is not None
            and action_type not in ("delete", "delete_file", "archive_asset")
        ):
            live_rel = norm_dest or norm_target
            if live_rel:
                live_file = vault_dir / live_rel
                if live_file.is_file():
                    try:
                        disk_text = live_file.read_text(encoding="utf-8")
                        if disk_text.replace("\r\n", "\n") != str(applied_content).replace("\r\n", "\n"):
                            drift_tag = " + manual"
                    except (UnicodeDecodeError, OSError):
                        pass

        if outcome == "rolled_back":
            path_display = f"{norm_target} -> {norm_dest}" if (action_type in ("move", "move_file") and norm_dest) else norm_target
            body_lines.append(
                f"- [HITL #{tx_id} | rolled_back] {path_display} — Rolled back: {clean_reasoning}{conv_suffix}"
            )
        elif action_type in ("move", "move_file") and norm_dest:
            body_lines.append(
                f"- [HITL #{tx_id}{drift_tag} | move] {norm_target} -> {norm_dest} — {clean_reasoning}{conv_suffix}"
            )
        else:
            body_lines.append(
                f"- [HITL #{tx_id}{drift_tag} | {action_type}] {norm_target} — {clean_reasoning}{conv_suffix}"
            )

    for p in ignored_tracked_paths:
        if p not in attributed_paths:
            body_lines.append(f"- [untracked-ignored] {p}")

    manual_paths = [p for p in changed_paths if p not in attributed_paths and p not in ignored_set]
    for p in manual_paths[:_MAX_MANUAL_BODY_LINES]:
        body_lines.append(f"- [manual] {p}")
    if len(manual_paths) > _MAX_MANUAL_BODY_LINES:
        rem = len(manual_paths) - _MAX_MANUAL_BODY_LINES
        body_lines.append(f"- ... (+{rem} more manual file(s))")

    return ("\n".join(body_lines) if body_lines else None), max_outcome_id


# ── Core Synchronous Repo Sync ────────────────────────────────────────────────
def sync_vault_repo(
    vault_dir: Path = VAULT_PATH,
    *,
    trigger: str = "manual",
    push: bool = True,
    dry_run: bool = False,
    lock_timeout: float = 10.0,
    state_path: Optional[Path] = None,
    lock_path: Optional[Path] = None,
    hitl_db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Commit and push private `Vault/.git` changes safely across threads and OS processes.

    Args:
        vault_dir: Path to the nested Vault repository root (`Vault/`).
        trigger: Short caller label saved in state telemetry (e.g. `hitl_approve:3600`, `scheduled_task`, `manual`).
        push: Whether to run `git push` when upstream exists and commits are ahead.
        dry_run: Preview pending changes, commit message/body, and ahead count without mutating Git or state JSON.
        lock_timeout: Seconds to wait for the cross-process `FileLock` before returning `busy_skipped`.
        state_path: Optional override for `logs/vault_sync_state.json` (used by unit tests).
        lock_path: Optional override for `logs/vault_sync.lock` (used by unit tests).
        hitl_db_path: Optional override for `src/nexus/hitl.db` (used by unit tests for commit-body provenance).
    """
    eff_vault = Path(vault_dir).resolve()
    eff_state = Path(state_path) if state_path is not None else VAULT_SYNC_STATE_PATH
    eff_lock = Path(lock_path) if lock_path is not None else VAULT_SYNC_LOCK_PATH
    eff_hitl_db = Path(hitl_db_path) if hitl_db_path is not None else HITL_DB_PATH
    git_dir = eff_vault / ".git"

    if not git_dir.exists():
        return {
            "ok": False,
            "status": "not_initialized",
            "trigger": trigger,
            "changed_count": 0,
            "changed_files": [],
            "untracked_ignored_count": 0,
            "committed": False,
            "pushed": False,
            "commit_sha": None,
            "commit_message": None,
            "has_upstream": False,
            "ahead_count": 0,
            "error": f"Vault is not initialized as a git repository at {eff_vault}.",
        }

    eff_lock.parent.mkdir(parents=True, exist_ok=True)
    file_lock = FileLock(str(eff_lock), timeout=lock_timeout)
    try:
        file_lock.acquire(timeout=lock_timeout)
    except FileLockTimeout:
        return {
            "ok": True,
            "status": "busy_skipped",
            "trigger": trigger,
            "changed_count": 0,
            "changed_files": [],
            "untracked_ignored_count": 0,
            "committed": False,
            "pushed": False,
            "commit_sha": None,
            "commit_message": None,
            "has_upstream": False,
            "ahead_count": 0,
            "error": None,
        }

    try:
        # Respect active manual Git operations so automated sync never corrupts an interactive session.
        index_lock = git_dir / "index.lock"
        if index_lock.exists():
            try:
                lock_age = time.time() - index_lock.stat().st_mtime
            except OSError:
                lock_age = 0.0
            if lock_age < _INDEX_LOCK_FRESH_SECONDS:
                return {
                    "ok": True,
                    "status": "index_locked",
                    "trigger": trigger,
                    "changed_count": 0,
                    "changed_files": [],
                    "untracked_ignored_count": 0,
                    "committed": False,
                    "pushed": False,
                    "commit_sha": None,
                    "commit_message": None,
                    "has_upstream": False,
                    "ahead_count": 0,
                    "error": None,
                }

        for marker in ("rebase-merge", "rebase-apply", "MERGE_HEAD"):
            if (git_dir / marker).exists():
                result = {
                    "ok": False,
                    "status": "rebase_or_merge_in_progress",
                    "trigger": trigger,
                    "changed_count": 0,
                    "changed_files": [],
                    "untracked_ignored_count": 0,
                    "committed": False,
                    "pushed": False,
                    "commit_sha": None,
                    "commit_message": None,
                    "has_upstream": False,
                    "ahead_count": 0,
                    "error": f"Detected active Git operation marker `.git/{marker}` — skipping auto-sync.",
                }
                if not dry_run:
                    _merge_and_save_state(eff_state, result=result, trigger=trigger, mark_synced=False)
                return result

        # Step 1: Detect index-tracked files that now match `.gitignore` (e.g. `.trash/*.md`).
        ignored_tracked = _list_ignored_tracked_files(eff_vault)
        untracked_ignored_count = 0
        if ignored_tracked and not dry_run:
            untracked_ignored_count = _untrack_ignored_files(eff_vault, ignored_tracked)

        # Step 2: Inspect dirty paths, upstream ahead count, and HITL provenance cursor before staging.
        status_proc = _run_git(eff_vault, ["status", "--porcelain", "-z", "-uall"], timeout=20.0)
        if status_proc.returncode != 0:
            raise RuntimeError(f"git status failed: {_trim_error(status_proc.stderr or status_proc.stdout)}")
        changed_files = _parse_porcelain_z(status_proc.stdout)
        # In dry-run mode, include newly ignored tracked files that would be untracked on a real run.
        preview_paths = list(dict.fromkeys([*changed_files, *ignored_tracked])) if dry_run else changed_files
        changed_count = len(preview_paths)
        has_upstream, ahead_count = _query_ahead_count(eff_vault)
        commit_message = _build_vault_commit_message(preview_paths) if changed_count > 0 else None

        prev_state = _load_state(eff_state)
        raw_prev_cursor = prev_state.get("last_synced_outcome_id")
        since_outcome_id: Optional[int] = int(raw_prev_cursor) if raw_prev_cursor is not None else None
        commit_body, next_outcome_id = _collect_hitl_commit_provenance(
            eff_vault,
            changed_files,
            ignored_tracked,
            hitl_db_path=eff_hitl_db,
            since_outcome_id=since_outcome_id,
            since_iso_utc=prev_state.get("last_sync_at"),
        )

        if dry_run:
            return {
                "ok": True,
                "status": "dry_run",
                "trigger": trigger,
                "changed_count": changed_count,
                "changed_files": preview_paths,
                "untracked_ignored_count": len(ignored_tracked),
                "committed": False,
                "pushed": False,
                "commit_sha": None,
                "commit_message": commit_message,
                "commit_body": commit_body,
                "has_upstream": has_upstream,
                "ahead_count": ahead_count,
                "error": None,
            }

        # Step 3: Stage and commit if dirty (or if `git rm --cached` created staged removals).
        committed = False
        commit_sha: Optional[str] = None
        if changed_count > 0 or untracked_ignored_count > 0:
            add_proc = _run_git(eff_vault, ["add", "-A"], timeout=60.0)
            if add_proc.returncode != 0:
                raise RuntimeError(f"git add -A failed: {_trim_error(add_proc.stderr or add_proc.stdout)}")

            diff_proc = _run_git(eff_vault, ["diff", "--cached", "--quiet"], timeout=20.0)
            if diff_proc.returncode == 1:
                eff_msg = commit_message or _build_vault_commit_message(changed_files)
                commit_args = ["commit", "-m", eff_msg]
                if commit_body:
                    commit_args.extend(["-m", commit_body])
                commit_proc = _run_git(eff_vault, commit_args, timeout=60.0)
                if commit_proc.returncode != 0:
                    raise RuntimeError(f"git commit failed: {_trim_error(commit_proc.stderr or commit_proc.stdout)}")
                committed = True
                commit_message = eff_msg
                sha_proc = _run_git(eff_vault, ["rev-parse", "--short", "HEAD"], timeout=10.0)
                if sha_proc.returncode == 0:
                    commit_sha = (sha_proc.stdout or "").strip() or None
            elif diff_proc.returncode not in (0, 1):
                raise RuntimeError(f"git diff --cached failed: {_trim_error(diff_proc.stderr or diff_proc.stdout)}")

        # Re-query ahead count so pre-existing local commits are pushed even when the tree was clean.
        has_upstream, ahead_count = _query_ahead_count(eff_vault)
        pushed = False
        push_error: Optional[str] = None

        if push and has_upstream and (committed or ahead_count > 0):
            push_proc = _run_git(eff_vault, ["push"], timeout=90.0)
            if push_proc.returncode == 0:
                pushed = True
                ahead_count = 0
            else:
                first_err = push_proc.stderr or push_proc.stdout
                if _is_non_fast_forward_error(first_err):
                    logger.info(f"Vault push diverged ({trigger}); attempting pull --rebase --autostash...")
                    rebase_proc = _run_git(eff_vault, ["pull", "--rebase", "--autostash"], timeout=90.0)
                    if rebase_proc.returncode == 0:
                        retry_proc = _run_git(eff_vault, ["push"], timeout=90.0)
                        if retry_proc.returncode == 0:
                            pushed = True
                            ahead_count = 0
                        else:
                            push_error = _trim_error(retry_proc.stderr or retry_proc.stdout)
                    else:
                        # Always abort failed rebase immediately so `Vault/` is never left conflicted/detached.
                        _run_git(eff_vault, ["rebase", "--abort"], timeout=30.0)
                        push_error = (
                            "Remote divergence rebase failed and was aborted cleanly: "
                            + _trim_error(rebase_proc.stderr or rebase_proc.stdout)
                        )
                else:
                    push_error = _trim_error(first_err)

        if push_error:
            result = {
                "ok": False,
                "status": "push_failed",
                "trigger": trigger,
                "changed_count": changed_count,
                "changed_files": changed_files,
                "untracked_ignored_count": untracked_ignored_count,
                "committed": committed,
                "pushed": False,
                "commit_sha": commit_sha,
                "commit_message": commit_message,
                "commit_body": commit_body,
                "has_upstream": has_upstream,
                "ahead_count": ahead_count,
                "error": push_error,
            }
            _merge_and_save_state(eff_state, result=result, trigger=trigger, mark_synced=False)
            logger.warning(f"Vault auto-sync push failed ({trigger}): {push_error}")
            return result

        if committed and pushed:
            status_code = "synced"
        elif committed:
            status_code = "committed_only"
        elif pushed:
            status_code = "pushed_ahead"
        else:
            status_code = "clean"

        result = {
            "ok": True,
            "status": status_code,
            "trigger": trigger,
            "changed_count": changed_count,
            "changed_files": changed_files,
            "untracked_ignored_count": untracked_ignored_count,
            "committed": committed,
            "pushed": pushed,
            "commit_sha": commit_sha,
            "commit_message": commit_message,
            "commit_body": commit_body,
            "has_upstream": has_upstream,
            "ahead_count": ahead_count,
            "error": None,
        }
        _merge_and_save_state(
            eff_state,
            result=result,
            trigger=trigger,
            mark_synced=True,
            last_synced_outcome_id=next_outcome_id,
        )
        if committed or pushed:
            logger.info(
                f"Vault sync {status_code} ({trigger}): sha={commit_sha or '-'}, "
                f"changed={changed_count}, untracked_ignored={untracked_ignored_count}, pushed={pushed}"
            )
        return result

    except subprocess.TimeoutExpired as exc:
        err_msg = f"Git command timed out after {exc.timeout}s."
        result = {
            "ok": False,
            "status": "error",
            "trigger": trigger,
            "changed_count": 0,
            "changed_files": [],
            "untracked_ignored_count": 0,
            "committed": False,
            "pushed": False,
            "commit_sha": None,
            "commit_message": None,
            "has_upstream": False,
            "ahead_count": 0,
            "error": err_msg,
        }
        _merge_and_save_state(eff_state, result=result, trigger=trigger, mark_synced=False)
        logger.warning(f"Vault auto-sync timeout ({trigger}): {err_msg}")
        return result
    except Exception as exc:
        err_msg = _trim_error(f"{type(exc).__name__}: {exc}")
        result = {
            "ok": False,
            "status": "error",
            "trigger": trigger,
            "changed_count": 0,
            "changed_files": [],
            "untracked_ignored_count": 0,
            "committed": False,
            "pushed": False,
            "commit_sha": None,
            "commit_message": None,
            "has_upstream": False,
            "ahead_count": 0,
            "error": err_msg,
        }
        _merge_and_save_state(eff_state, result=result, trigger=trigger, mark_synced=False)
        logger.warning(f"Vault auto-sync error ({trigger}): {err_msg}")
        return result
    finally:
        try:
            file_lock.release()
        except Exception:
            pass


# ── FastAPI Debounced HITL + Periodic Background Worker ───────────────────────
def schedule_vault_sync(reason: str = "hitl", debounce_seconds: Optional[float] = None) -> bool:
    """Schedule a debounced private Vault sync after HITL mutations.

    Multiple approvals/rollbacks inside `debounce_seconds` collapse into one clean commit + push.
    Safe to call from synchronous or asynchronous threads.
    """
    global _pending_dirty, _pending_reason, _due_monotonic
    live = EngineSettings()
    if not live.nexus_vault_autosync_enabled:
        return False

    eff_debounce = (
        max(0.0, float(debounce_seconds))
        if debounce_seconds is not None
        else max(0.0, float(live.nexus_vault_autosync_debounce_seconds))
    )
    with _scheduler_lock:
        _pending_dirty = True
        _pending_reason = reason
        _due_monotonic = time.monotonic() + eff_debounce
        loop = _worker_loop
        wake = _worker_wake_event

    if loop is not None and wake is not None and not loop.is_closed():
        try:
            loop.call_soon_threadsafe(wake.set)
        except RuntimeError:
            pass
    return True


def _consume_due_pending(now_mono: float) -> Tuple[bool, str, Optional[float]]:
    """Atomically inspect debounce state: return `(is_due_now, reason, remaining_wait_seconds)`."""
    global _pending_dirty, _pending_reason, _due_monotonic
    with _scheduler_lock:
        if not _pending_dirty or _due_monotonic is None:
            return False, "", None
        remaining = _due_monotonic - now_mono
        if remaining <= 0.0:
            reason = _pending_reason or "debounced"
            _pending_dirty = False
            _pending_reason = ""
            _due_monotonic = None
            return True, reason, None
        return False, _pending_reason, remaining


async def _vault_sync_worker_loop(stop_event: asyncio.Event, wake_event: asyncio.Event) -> None:
    """Background asyncio loop running startup, debounced HITL, and periodic Vault sync sweeps."""
    # Give uvicorn startup a short breathing window before checking disk/remote state.
    next_periodic = time.monotonic() + _STARTUP_SYNC_DELAY_SECONDS
    startup_done = False

    while not stop_event.is_set():
        wake_event.clear()
        now = time.monotonic()
        is_due, reason, debounced_wait = _consume_due_pending(now)

        if is_due:
            await asyncio.to_thread(sync_vault_repo, trigger=reason)
            # Push the next periodic sweep out after a fresh sync to avoid back-to-back runs.
            interval_min = int(EngineSettings().nexus_vault_autosync_interval_minutes)
            if interval_min > 0:
                next_periodic = time.monotonic() + (interval_min * 60.0)
            continue

        if now >= next_periodic:
            trig = "startup" if not startup_done else "periodic"
            startup_done = True
            await asyncio.to_thread(sync_vault_repo, trigger=trig)
            interval_min = int(EngineSettings().nexus_vault_autosync_interval_minutes)
            if interval_min > 0:
                next_periodic = time.monotonic() + (interval_min * 60.0)
            else:
                # Periodic sweep disabled (`<= 0`): wait indefinitely for explicit debounced triggers or shutdown.
                next_periodic = float("inf")
            continue

        # Compute shortest wake horizon among debounced HITL timer and periodic sweep.
        periodic_wait = max(0.1, next_periodic - now) if next_periodic != float("inf") else None
        if debounced_wait is not None and periodic_wait is not None:
            wait_for = max(0.05, min(debounced_wait, periodic_wait))
        elif debounced_wait is not None:
            wait_for = max(0.05, debounced_wait)
        else:
            wait_for = periodic_wait

        stop_wait = asyncio.create_task(stop_event.wait())
        wake_wait = asyncio.create_task(wake_event.wait())
        try:
            done, pending = await asyncio.wait(
                {stop_wait, wake_wait},
                timeout=wait_for,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
        except asyncio.CancelledError:
            stop_wait.cancel()
            wake_wait.cancel()
            break


async def start_vault_sync_worker() -> None:
    """Start the FastAPI background Vault auto-sync worker if enabled in `EngineSettings`."""
    global _worker_loop, _worker_wake_event, _worker_stop_event, _worker_task
    live = EngineSettings()
    if not live.nexus_vault_autosync_enabled:
        logger.info("Vault auto-sync worker disabled via NEXUS_VAULT_AUTOSYNC_ENABLED=false.")
        return
    if _worker_task is not None and not _worker_task.done():
        return

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    wake_event = asyncio.Event()
    with _scheduler_lock:
        _worker_loop = loop
        _worker_stop_event = stop_event
        _worker_wake_event = wake_event
    _worker_task = asyncio.create_task(_vault_sync_worker_loop(stop_event, wake_event))
    logger.info(
        f"Vault auto-sync worker started "
        f"(debounce={live.nexus_vault_autosync_debounce_seconds}s, "
        f"interval={live.nexus_vault_autosync_interval_minutes}m)."
    )


async def stop_vault_sync_worker(
    *,
    flush_pending: bool = True,
    state_path: Optional[Path] = None,
    lock_path: Optional[Path] = None,
    vault_dir: Path = VAULT_PATH,
) -> None:
    """Stop the background Vault sync worker and optionally flush any pending debounced HITL sync."""
    global _worker_loop, _worker_wake_event, _worker_stop_event, _worker_task
    global _pending_dirty, _pending_reason, _due_monotonic

    task = _worker_task
    stop_ev = _worker_stop_event
    wake_ev = _worker_wake_event
    if stop_ev is not None:
        stop_ev.set()
    if wake_ev is not None:
        wake_ev.set()

    if task is not None:
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()

    with _scheduler_lock:
        should_flush = flush_pending and _pending_dirty
        flush_reason = _pending_reason or "hitl"
        _pending_dirty = False
        _pending_reason = ""
        _due_monotonic = None
        _worker_loop = None
        _worker_wake_event = None
        _worker_stop_event = None
        _worker_task = None

    if should_flush:
        await asyncio.to_thread(
            sync_vault_repo,
            vault_dir,
            trigger=f"shutdown_flush:{flush_reason}",
            lock_timeout=3.0,
            state_path=state_path,
            lock_path=lock_path,
        )


# ── Status Builders (`S6` Privacy Split) ──────────────────────────────────────
def get_vault_sync_public_status(state_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return privacy-redacted status safe for unauthenticated `GET /api/health`.

    Never exposes Vault filenames, commit messages, raw stderr, or local disk paths.
    """
    live = EngineSettings()
    state = _load_state(Path(state_path) if state_path is not None else VAULT_SYNC_STATE_PATH)
    with _scheduler_lock:
        pending_debounced = _pending_dirty
    worker_running = _worker_task is not None and not _worker_task.done()
    return {
        "enabled": bool(live.nexus_vault_autosync_enabled),
        "worker_running": worker_running,
        "pending_debounced": pending_debounced,
        "debounce_seconds": int(live.nexus_vault_autosync_debounce_seconds),
        "interval_minutes": int(live.nexus_vault_autosync_interval_minutes),
        "last_status": state.get("last_status"),
        "last_sync_at": state.get("last_sync_at"),
        "ahead_count": int(state.get("ahead_count", 0)),
        "has_error": bool(state.get("last_error")),
    }


def get_vault_sync_status(
    state_path: Optional[Path] = None,
    *,
    include_scheduled_task: bool = False,
) -> Dict[str, Any]:
    """Return full diagnostic Vault auto-sync status for authenticated endpoints and CLI `--status`."""
    eff_state = Path(state_path) if state_path is not None else VAULT_SYNC_STATE_PATH
    live = EngineSettings()
    state = _load_state(eff_state)
    with _scheduler_lock:
        pending_debounced = _pending_dirty
        pending_reason = _pending_reason or None
    payload: Dict[str, Any] = {
        "enabled": bool(live.nexus_vault_autosync_enabled),
        "worker_running": _worker_task is not None and not _worker_task.done(),
        "pending_debounced": pending_debounced,
        "pending_reason": pending_reason,
        "debounce_seconds": int(live.nexus_vault_autosync_debounce_seconds),
        "interval_minutes": int(live.nexus_vault_autosync_interval_minutes),
        "last_attempt_at": state.get("last_attempt_at"),
        "last_sync_at": state.get("last_sync_at"),
        "last_status": state.get("last_status"),
        "last_commit_sha": state.get("last_commit_sha"),
        "last_commit_message": state.get("last_commit_message"),
        "last_changed_count": int(state.get("last_changed_count", 0)),
        "last_pushed": bool(state.get("last_pushed", False)),
        "last_trigger": state.get("last_trigger"),
        "ahead_count": int(state.get("ahead_count", 0)),
        "last_error": state.get("last_error"),
    }
    if include_scheduled_task:
        payload["scheduled_task"] = get_vault_sync_schedule_status()
    return payload


# ── Windows Scheduled Task Helpers (OS Fallback When Control Panel Is Closed) ─
def _run_powershell(script: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    """Run a non-interactive PowerShell snippet with zero visible window."""
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_SUBPROCESS_FLAGS,
    )


def _ps_single_quote(value: str) -> str:
    """Escape a string safely for single-quoted PowerShell literals."""
    return value.replace("'", "''")


def get_vault_sync_schedule_status(task_name: str = SCHEDULED_TASK_NAME) -> Dict[str, Any]:
    """Inspect whether the `Nexus-VaultAutoSync` Windows Scheduled Task is installed and ready."""
    if sys.platform != "win32":
        return {"supported": False, "installed": False, "task_name": task_name, "state": "unsupported"}

    ps_script = (
        f"$t = Get-ScheduledTask -TaskName '{_ps_single_quote(task_name)}' -ErrorAction SilentlyContinue; "
        "if (-not $t) { '{\"installed\":false}' } else { "
        "$info = Get-ScheduledTaskInfo -TaskName $t.TaskName -ErrorAction SilentlyContinue; "
        "$obj = [ordered]@{ installed = $true; task_name = $t.TaskName; state = [string]$t.State; "
        "last_run = if ($info -and $info.LastRunTime) { $info.LastRunTime.ToString('o') } else { $null }; "
        "last_result = if ($info) { $info.LastTaskResult } else { $null }; "
        "next_run = if ($info -and $info.NextRunTime) { $info.NextRunTime.ToString('o') } else { $null } }; "
        "$obj | ConvertTo-Json -Compress }"
    )
    try:
        proc = _run_powershell(ps_script, timeout=15.0)
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return {"supported": True, "installed": False, "task_name": task_name, "error": _trim_error(proc.stderr)}
        data = json.loads(proc.stdout.strip())
        data.setdefault("supported", True)
        data.setdefault("task_name", task_name)
        return data
    except Exception as exc:
        return {"supported": True, "installed": False, "task_name": task_name, "error": _trim_error(str(exc))}


def install_vault_sync_schedule(
    interval_minutes: int = 60,
    task_name: str = SCHEDULED_TASK_NAME,
) -> Dict[str, Any]:
    """Register or replace the windowless hourly + AtLogOn Windows Scheduled Task for private Vault sync."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows Scheduled Task registration is only supported on Windows."}

    safe_interval = max(15, int(interval_minutes))
    pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = pythonw if pythonw.is_file() else (PROJECT_ROOT / ".venv" / "Scripts" / "python.exe")
    sync_script = PROJECT_ROOT / "scripts" / "sync_vault.py"
    arg_str = f'"{sync_script}" --quiet --trigger scheduled_task'

    # Register with `-Force` so re-running updates interval/paths idempotently without duplicate tasks.
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        f"$action = New-ScheduledTaskAction -Execute '{_ps_single_quote(str(python_exe))}' "
        f"-Argument '{_ps_single_quote(arg_str)}' "
        f"-WorkingDirectory '{_ps_single_quote(str(PROJECT_ROOT))}'; "
        "$tRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).Date "
        f"-RepetitionInterval (New-TimeSpan -Minutes {safe_interval}); "
        "$tLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
        "$settings = New-ScheduledTaskSettingsSet "
        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable "
        "-MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10); "
        f"Register-ScheduledTask -TaskName '{_ps_single_quote(task_name)}' "
        "-Action $action -Trigger @($tRepeat, $tLogon) -Settings $settings "
        "-Description 'Automated hourly and logon sync for the private nested Nexus Vault Git repository (brolodarsky/nexus-vault).' "
        "-Force | Out-Null; "
        "$t = Get-ScheduledTask -TaskName "
        f"'{_ps_single_quote(task_name)}'; "
        "[ordered]@{ ok = $true; task_name = $t.TaskName; state = [string]$t.State; "
        f"interval_minutes = {safe_interval}; execute = '{_ps_single_quote(str(python_exe))}' }} | ConvertTo-Json -Compress"
    )
    proc = _run_powershell(ps_script, timeout=30.0)
    if proc.returncode != 0:
        return {
            "ok": False,
            "task_name": task_name,
            "error": _trim_error(proc.stderr or proc.stdout),
        }
    try:
        return json.loads((proc.stdout or "{}").strip())
    except json.JSONDecodeError:
        return {"ok": True, "task_name": task_name, "interval_minutes": safe_interval}


def uninstall_vault_sync_schedule(task_name: str = SCHEDULED_TASK_NAME) -> Dict[str, Any]:
    """Remove the `Nexus-VaultAutoSync` Windows Scheduled Task if registered."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows Scheduled Task management is only supported on Windows."}

    ps_script = (
        f"$t = Get-ScheduledTask -TaskName '{_ps_single_quote(task_name)}' -ErrorAction SilentlyContinue; "
        "if (-not $t) { '{\"ok\":true,\"removed\":false}' } else { "
        f"Unregister-ScheduledTask -TaskName '{_ps_single_quote(task_name)}' -Confirm:$false; "
        "'{\"ok\":true,\"removed\":true}' }"
    )
    proc = _run_powershell(ps_script, timeout=20.0)
    if proc.returncode != 0:
        return {"ok": False, "task_name": task_name, "error": _trim_error(proc.stderr or proc.stdout)}
    try:
        data = json.loads((proc.stdout or "{}").strip())
        data.setdefault("task_name", task_name)
        return data
    except json.JSONDecodeError:
        return {"ok": True, "removed": True, "task_name": task_name}
