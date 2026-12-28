import ctypes
from contextlib import contextmanager
import hashlib
import sqlite3
import json
# difflib: Stdlib sequence differ; SequenceMatcher yields line-level edit opcodes used by the 3-way rebase merge
import difflib
# os.replace: Atomic rename on the same volume (POSIX + Windows), so readers never see a half-written note
import os
import shutil
# threading.RLock: Re-entrant process lock allowing the same thread to acquire the lock multiple times
# (e.g., modify_file holding the lock while calling add_transaction) without causing a self-deadlock.
# defaultdict: Automatically instantiates a new RLock on first access for any unseen target file path.
import threading
from collections import defaultdict
# contextvars.ContextVar: Thread- and async-safe context storage that automatically propagates across
# LangGraph's `ContextThreadPoolExecutor` (`ToolNode`) while keeping parallel subagent branches isolated.
from contextvars import ContextVar, Token
from pathlib import Path
from datetime import datetime, timezone
import time
from typing import List, Dict, Any, Optional, Sequence, Tuple

from nexus.core.trace import resolve_thread_run_id

# DB_PATH: Resolves to `src/nexus/hitl.db`, the SQLite ledger for Two-Phase Commit (HITL) file mutations
DB_PATH = Path(__file__).resolve().parent.parent / "hitl.db"

# ── Governed Binary Asset Archival Allowlists ────────────────────────────────
# ARCHIVE_ALLOWED_SOURCE_SUBDIRS: Strict allowlist of `logs/` staging folders from which binary assets
# may be copied into `Vault/` via HITL (`archive_asset`). Blocks `.env`, `.secrets/`, DBs, and arbitrary host paths.
ARCHIVE_ALLOWED_SOURCE_SUBDIRS: tuple[str, ...] = (
    "email_attachments",
    "browser_media",
    "pdf_outputs",
    "media_audio",
    "uploads",
    "gdrive_staging",
)
# ARCHIVE_ALLOWED_EXTENSIONS: Durable document, image, office, data, audio, and video formats allowed for Vault archival.
# Deliberately excludes executables, scripts, shortcuts, HTML/XML, macros, and compressed archives.
ARCHIVE_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".tiff", ".tif", ".bmp",
    ".docx", ".xlsx", ".pptx", ".csv", ".tsv", ".txt", ".md", ".json",
    ".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac",
    ".mp4", ".webm", ".mkv", ".eml", ".ics",
})
# ARCHIVE_MAX_BYTES: Per-file size ceiling (100 MiB) preventing accidental multi-GB OBS captures from bloating Syncthing.
ARCHIVE_MAX_BYTES: int = 100 * 1024 * 1024

# _hitl_execution_context: Holds the active turn/subagent provenance (`conversation_id`, `thread_id`,
# `agent_id`, `agent_role`, `run_id`) so `modify_file` and `create_file` automatically record full lineage in `hitl.db`.
_hitl_execution_context: ContextVar[Optional[Dict[str, Optional[str]]]] = ContextVar(
    "hitl_execution_context",
    default=None,
)


def set_hitl_execution_context(
    conversation_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    agent_role: Optional[str] = None,
    run_id: Optional[str] = None,
) -> Token:
    """Sets or updates the execution provenance (`conversation_id`, `thread_id`, `agent_id`, `agent_role`, `run_id`) in the current `ContextVar`.

    Returns:
        Token: A contextvars reset token that callers (e.g. `spawn_subagent`) can pass to `reset_hitl_execution_context(token)`
        in a `finally` block so synchronous single-thread fallbacks cleanly restore the parent agent's provenance.
    """
    current = dict(_hitl_execution_context.get() or {})
    if conversation_id is not None:
        current["conversation_id"] = conversation_id
    if thread_id is not None:
        current["thread_id"] = thread_id
    if agent_id is not None:
        current["agent_id"] = agent_id
    if agent_role is not None:
        current["agent_role"] = agent_role
    if run_id is not None:
        current["run_id"] = run_id
    return _hitl_execution_context.set(current)


def reset_hitl_execution_context(token: Token) -> None:
    """Restores `_hitl_execution_context` to its prior snapshot using the `Token` returned by `set_hitl_execution_context`."""
    _hitl_execution_context.reset(token)


def get_hitl_execution_context() -> Dict[str, Optional[str]]:
    """Returns a copy of the active HITL execution provenance (`conversation_id`, `thread_id`, `agent_id`, `agent_role`, `run_id`)."""
    return dict(_hitl_execution_context.get() or {})

# _file_mutation_locks: Per-target-file mutexes ensuring concurrent tool calls serialize their
# inspection of pending staged state, surgical replacement, and transaction insertion/updates.
_file_mutation_locks: Dict[str, threading.RLock] = defaultdict(threading.RLock)
_file_mutation_locks_guard = threading.Lock()


def get_file_mutation_lock(target_file: str) -> threading.RLock:
    """Returns a process-wide re-entrant mutex (`threading.RLock`) for `target_file`.

    Ensures concurrent tool calls (e.g. LangChain `ToolNode` worker threads) modifying the same
    Vault note serialize their check of staged pending state, surgical replacements, and database
    transactions so edits stack cumulatively into a single review card rather than creating race conditions.

    Args:
        target_file: Vault-relative or normalized target file path (e.g. 'Vault/Tasks.md').

    Returns:
        threading.RLock: The dedicated re-entrant mutex for this normalized file path.
    """
    norm = _normalize_target_file(target_file)
    with _file_mutation_locks_guard:
        return _file_mutation_locks[norm]


# ── Commit-Integrity Errors ─────────────────────────────────────────────────
# Custom exceptions let the API layer map engine failures to precise HTTP codes (409 vs 400 vs 404)
# without the engine importing FastAPI (keeps `core/` framework-agnostic).


class HitlCommitError(Exception):
    """Base class for HITL commit/rollback failures (invalid state, unsafe path, nothing to roll back)."""


class TransactionNotFoundError(HitlCommitError):
    """Raised when a transaction ID does not exist in `hitl.db` (mapped to HTTP 404)."""


class StaleBaseError(HitlCommitError):
    """Raised when the note on disk no longer matches the baseline the agent's edit was staged against.

    Attributes:
        current_content: Text currently on disk (`None` if the file was deleted) so the GUI can render
            a 3-way comparison (current disk vs agent baseline vs agent proposal).
    """

    def __init__(self, message: str, current_content: Optional[str]):
        super().__init__(message)
        self.current_content = current_content


class MergeConflictError(HitlCommitError):
    """Raised when a rebase cannot cleanly merge human edits and agent edits (overlapping line regions)."""


def _normalize_target_file(target_file: str) -> str:
    """Normalizes Vault target paths (`\\` -> `/`, ensures `Vault/` prefix) so per-file queue lookups never miss."""
    clean = (target_file or "").strip().replace("\\", "/").lstrip("/")
    if clean and not clean.startswith("Vault/"):
        clean = f"Vault/{clean}"
    return clean


# @contextmanager: turns a generator into a `with`-statement resource guard that commits cleanly,
# rolls back uncommitted transactions on exceptions, and always closes the SQLite handle on exit.
@contextmanager
def get_db_connection():
    """Yield a WAL-configured SQLite connection to `hitl.db`, committing on clean exit and always closing.

    Write-Ahead Logging (WAL) ensures concurrent agent tool calls staging proposals do not block
    human review queries in the Control Panel or background approval checks, while deterministic
    `finally: conn.close()` prevents open file handles from leaking across raised errors on Windows.
    """
    # timeout=30.0: Waits up to 30 seconds for pending transactions or snapshot rollbacks to settle
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        if conn.in_transaction:
            conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT NOT NULL,
                action_type TEXT NOT NULL,
                target_file TEXT NOT NULL,
                original_content TEXT,
                proposed_content TEXT NOT NULL,
                reasoning TEXT,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                conversation_id TEXT,
                thread_id TEXT,
                agent_id TEXT,
                agent_role TEXT,
                destination_file TEXT,
                run_id TEXT,
                source_file TEXT,
                source_sha256 TEXT,
                contributors_json TEXT
            )
        ''')
        # Idempotent schema migration: add provenance, destination_file, rejection_reason, resolved_at, run_id, archive source, and contributor ledger columns
        cursor.execute("PRAGMA table_info(transactions)")
        existing_cols = {row["name"] for row in cursor.fetchall()}
        for col_name, col_type in (
            ("conversation_id", "TEXT"),
            ("thread_id", "TEXT"),
            ("agent_id", "TEXT"),
            ("agent_role", "TEXT"),
            ("destination_file", "TEXT"),
            ("rejection_reason", "TEXT"),
            ("resolved_at", "TIMESTAMP"),
            ("run_id", "TEXT"),
            ("source_file", "TEXT"),
            ("source_sha256", "TEXT"),
            ("contributors_json", "TEXT"),
        ):
            if col_name not in existing_cols:
                cursor.execute(f"ALTER TABLE transactions ADD COLUMN {col_name} {col_type}")

        # revisions: Pre-commit snapshot ledger enabling one-click rollback of approved transactions.
        #   prior_content NULL      -> file did not exist before approval (rollback deletes it)
        #   applied_content         -> exact text written on approval (rollback refuses if disk drifted, unless forced)
        #   overwritten_content     -> text clobbered by a *forced* rollback, kept so even that action is recoverable
        #   destination_file        -> target destination path for atomic file move transactions
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_id INTEGER NOT NULL,
                target_file TEXT NOT NULL,
                prior_content TEXT,
                applied_content TEXT NOT NULL,
                rolled_back INTEGER DEFAULT 0,
                overwritten_content TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                rolled_back_at TIMESTAMP,
                destination_file TEXT
            )
        ''')
        cursor.execute("PRAGMA table_info(revisions)")
        existing_rev_cols = {row["name"] for row in cursor.fetchall()}
        for col_name in ("destination_file",):
            if col_name not in existing_rev_cols:
                cursor.execute(f"ALTER TABLE revisions ADD COLUMN {col_name} TEXT")

        # hitl_outcomes: Asynchronous HITL lifecycle event ledger feeding review outcomes back to originating agents.
        #   outcome           -> 'approved' | 'rejected' | 'rolled_back' | 'rebased' | 'stale_base' | 'rebase_conflict'
        #   delivered_at      -> NULL while unread; stamped once the originating conversation persists a turn consuming it
        #   delivered_run_id  -> links delivery to `runs.run_id` so Stop/Revert can reopen notices if that turn is undone
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS hitl_outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_id INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                action_type TEXT NOT NULL,
                target_file TEXT NOT NULL,
                destination_file TEXT,
                conversation_id TEXT,
                thread_id TEXT,
                agent_id TEXT,
                agent_role TEXT,
                run_id TEXT,
                detail TEXT,
                forced INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                delivered_at TIMESTAMP,
                delivered_run_id TEXT
            )
        ''')
        # Idempotent migration for existing `hitl_outcomes` tables missing `run_id`
        cursor.execute("PRAGMA table_info(hitl_outcomes)")
        existing_outcome_cols = {row["name"] for row in cursor.fetchall()}
        for col_name, col_type in (("run_id", "TEXT"),):
            if col_name not in existing_outcome_cols:
                cursor.execute(f"ALTER TABLE hitl_outcomes ADD COLUMN {col_name} {col_type}")
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_hitl_outcomes_conv_undelivered "
            "ON hitl_outcomes (conversation_id, delivered_at, id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_hitl_outcomes_delivered_run "
            "ON hitl_outcomes (delivered_run_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_hitl_outcomes_tx_id "
            "ON hitl_outcomes (tx_id, id DESC)"
        )


def get_pending_for_file(target_file: str) -> Optional[Dict[str, Any]]:
    """Returns the active pending HITL transaction for `target_file`, if one exists.

    Also matches when `target_file` is supplied as a short filename (e.g. `"Plan.md"`) by checking
    exact normalized path first and falling back to unique basename suffix match (`%/<filename>`).
    Also matches across `destination_file` for pending file move operations.
    Used by `read_file`, `modify_file`, `move_file`, and `create_file` so agents read and stack edits
    on top of already-staged `proposed_content` instead of reading stale disk state and
    creating conflicting duplicate transactions for the same note.
    """
    norm_target = _normalize_target_file(target_file)
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT * FROM transactions
            WHERE status = 'pending' AND (
                REPLACE(target_file, '\\', '/') = ?
                OR (destination_file IS NOT NULL AND REPLACE(destination_file, '\\', '/') = ?)
            )
            ORDER BY id DESC
            LIMIT 1
            ''',
            (norm_target, norm_target),
        )
        row = cursor.fetchone()
        if row is None and "/" not in (target_file or "").strip().replace("\\", "/").lstrip("/"):
            # Fallback: match unique filename suffix (e.g., `read_file("Plan.md")` or newly staged Event note)
            basename = (target_file or "").strip()
            if not basename.endswith(".md") and "." not in basename:
                basename += ".md"
            cursor.execute(
                '''
                SELECT * FROM transactions
                WHERE status = 'pending' AND (
                    REPLACE(target_file, '\\', '/') LIKE ?
                    OR (destination_file IS NOT NULL AND REPLACE(destination_file, '\\', '/') LIKE ?)
                )
                ORDER BY id DESC
                LIMIT 1
                ''',
                (f"%/{basename}", f"%/{basename}"),
            )
            row = cursor.fetchone()
        return _enrich_transaction_dict(row) if row else None


def _merge_reasoning(existing_reasoning: Optional[str], new_reasoning: Optional[str]) -> str:
    """Combines reasoning strings into a clean bulleted audit log when multiple edits stack onto one file."""
    old_r = (existing_reasoning or "").strip()
    new_r = (new_reasoning or "").strip()
    if not old_r:
        return new_r
    if not new_r or new_r in old_r:
        return old_r
    if not old_r.startswith("• "):
        old_r = f"• {old_r}"
    if not new_r.startswith("• "):
        new_r = f"• {new_r}"
    return f"{old_r}\n{new_r}"


# Signature: `(conversation_id: Optional[str], thread_id: Optional[str]) -> Optional[str]`
# Extracts the owning root conversation ID from either `conversation_id` or a `<conv>:<subagent>` `thread_id`.
def _resolve_root_conv_from_pair(
    conversation_id: Optional[str],
    thread_id: Optional[str],
) -> Optional[str]:
    """Resolve the canonical root conversation ID from `(conversation_id, thread_id)`."""
    raw_conv = (conversation_id or "").strip()
    if raw_conv:
        return raw_conv
    # Subagent threads use `<conv_id>:subagent-<n>`; split on `:` to recover the parent conversation ID.
    raw_thread = (thread_id or "").strip()
    if raw_thread:
        return raw_thread.split(":", 1)[0].strip() or None
    return None


# Signature: `(tx: Dict[str, Any]) -> List[Dict[str, Any]]`
# Parses `contributors_json` chronologically, synthesizing a 1-element fallback from legacy/single-row columns.
def _parse_contributors(tx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return ordered contributor records for `tx` (falling back to top-level provenance columns)."""
    raw_json = tx.get("contributors_json")
    parsed: List[Dict[str, Any]] = []
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, list):
                parsed = [dict(item) for item in loaded if isinstance(item, dict)]
        except json.JSONDecodeError:
            parsed = []

    if parsed:
        return parsed

    return [
        {
            "conversation_id": _resolve_root_conv_from_pair(tx.get("conversation_id"), tx.get("thread_id")),
            "thread_id": tx.get("thread_id"),
            "agent_id": tx.get("agent_id"),
            "agent_role": tx.get("agent_role") or tx.get("agent_name"),
            "agent_name": tx.get("agent_name"),
            "run_id": tx.get("run_id"),
            "action_type": tx.get("action_type"),
            "destination_file": tx.get("destination_file"),
            "reasoning": tx.get("reasoning"),
            "base_content": tx.get("original_content"),
            "proposed_content": tx.get("proposed_content"),
            "source_file": tx.get("source_file"),
            "source_sha256": tx.get("source_sha256"),
            "created_at": tx.get("created_at"),
        }
    ]


# Signature: `(tx: Dict[str, Any]) -> List[str]` returns ordered, deduplicated contributing root conversation IDs.
def _extract_contributor_conversation_ids(tx: Dict[str, Any]) -> List[str]:
    """Return deduplicated root `conversation_id`s across all contributors on `tx` (oldest -> newest)."""
    ordered: List[str] = []
    for entry in _parse_contributors(tx):
        root_conv = _resolve_root_conv_from_pair(entry.get("conversation_id"), entry.get("thread_id"))
        if root_conv and root_conv not in ordered:
            ordered.append(root_conv)
    top_conv = _resolve_root_conv_from_pair(tx.get("conversation_id"), tx.get("thread_id"))
    if top_conv and top_conv not in ordered:
        ordered.append(top_conv)
    return ordered


# Signature: `(row: Any) -> Dict[str, Any]` converts a SQLite row to a dict enriched with `contributor_conversation_ids`.
def _enrich_transaction_dict(row: Any) -> Dict[str, Any]:
    """Materialize a `transactions` row dict with derived `contributor_conversation_ids`."""
    data = dict(row)
    data["contributor_conversation_ids"] = _extract_contributor_conversation_ids(data)
    return data


# Signature: `(raw_json: Optional[str], fallback_tx: Optional[Dict[str, Any]] = None) -> Optional[str]`
# Strips multi-KB `base_content`/`proposed_content` snapshots once a ticket leaves `'pending'` while retaining lineage.
def _compact_contributors_for_resolved(
    raw_json: Optional[str],
    fallback_tx: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Compact `contributors_json` for resolved rows, keeping contributor IDs/metadata for rollback fan-out."""
    entries: List[Dict[str, Any]] = []
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, list):
                entries = [dict(item) for item in loaded if isinstance(item, dict)]
        except json.JSONDecodeError:
            entries = []
    if not entries and fallback_tx is not None:
        entries = _parse_contributors(fallback_tx)
    if not entries:
        return None

    compacted: List[Dict[str, Any]] = []
    for item in entries:
        slim = {k: v for k, v in item.items() if k not in ("base_content", "proposed_content")}
        compacted.append(slim)
    return json.dumps(compacted, ensure_ascii=False)


# Signature: `(raw_json: Optional[str], fallback_tx: Dict[str, Any]) -> str`
# Marks all contributors `rebased=True` and strips stale pre-rebase text snapshots so outcome fan-out survives.
def _mark_contributors_rebased(
    raw_json: Optional[str],
    fallback_tx: Dict[str, Any],
) -> str:
    """Flag contributor entries as rebased so future cancellation knows a disk rebase intervened."""
    source_tx = dict(fallback_tx)
    if raw_json is not None:
        source_tx["contributors_json"] = raw_json
    marked: List[Dict[str, Any]] = []
    for item in _parse_contributors(source_tx):
        slim = {k: v for k, v in item.items() if k not in ("base_content", "proposed_content")}
        slim["rebased"] = True
        marked.append(slim)
    return json.dumps(marked, ensure_ascii=False)


def add_transaction(
    agent_name: str,
    action_type: str,
    target_file: str,
    proposed_content: str,
    original_content: str = None,
    reasoning: str = None,
    conversation_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    agent_role: Optional[str] = None,
    destination_file: Optional[str] = None,
    run_id: Optional[str] = None,
    source_file: Optional[str] = None,
    source_sha256: Optional[str] = None,
) -> int:
    """Inserts a pending HITL transaction or coalesces in-place if `target_file` already has a pending edit.

    Automatically enriches the row with `conversation_id`, `thread_id`, `agent_id`, `agent_role`, and `run_id` from
    `get_hitl_execution_context()` (or `resolve_thread_run_id()`) when not explicitly supplied by the caller.
    Supports atomic file moves (`action_type="move"` / `"move_file"`), file deletions (`action_type="delete"` / `"delete_file"`),
    and governed binary asset archival (`action_type="archive_asset"`, storing `source_file` and `source_sha256`).

    Cumulative Overlay Stacking:
      - If `target_file` already has one or more `status = 'pending'` rows, we preserve the earliest
        pending row's `original_content` (the true on-disk baseline before any pending edits),
        update the newest pending row in place with the cumulative `proposed_content` and merged `reasoning`,
        and mark any older duplicate pending rows for that file as `'superseded'`.
      - This guarantees at most ONE pending review card per file in the HITL Control Panel.
    """
    ctx = get_hitl_execution_context()
    eff_convo_id = conversation_id if conversation_id is not None else ctx.get("conversation_id")
    eff_thread_id = thread_id if thread_id is not None else ctx.get("thread_id")
    eff_agent_id = agent_id if agent_id is not None else (ctx.get("agent_id") or ("nexus" if agent_name in ("nexus_agent", "nexus", "NexusAgent") else agent_name))
    eff_agent_role = agent_role if agent_role is not None else (ctx.get("agent_role") or ("Head Agent" if agent_name in ("nexus_agent", "nexus", "NexusAgent") else agent_name))
    eff_agent_name = ctx.get("agent_role") or agent_role or agent_name
    eff_run_id = (
        run_id
        if run_id is not None
        else (
            ctx.get("run_id")
            or resolve_thread_run_id(eff_thread_id)
            or resolve_thread_run_id(eff_convo_id)
        )
    )

    norm_target = _normalize_target_file(target_file)
    norm_dest = _normalize_target_file(destination_file) if destination_file else None
    clean_source = (source_file or "").strip().replace("\\", "/") or None
    clean_source_sha = (source_sha256 or "").strip().lower() or None
    root_conv_id = _resolve_root_conv_from_pair(eff_convo_id, eff_thread_id)
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_file_mutation_lock(norm_target):
        with get_db_connection() as conn:
            cursor = conn.cursor()

            cursor.execute(
                '''
                SELECT * FROM transactions
                WHERE status = 'pending' AND REPLACE(target_file, '\\', '/') = ?
                ORDER BY id ASC
                ''',
                (norm_target,),
            )
            existing_rows = [dict(r) for r in cursor.fetchall()]

            if existing_rows:
                oldest = existing_rows[0]
                newest = existing_rows[-1]
                tx_id = int(newest["id"])

                # Preserve pending `move` when a subsequent `modify` edits the moved note; explicit move/delete/archive take precedence.
                prior_is_move = (
                    newest.get("action_type") in ("move", "move_file")
                    or oldest.get("action_type") in ("move", "move_file")
                )
                if action_type in ("delete", "delete_file", "move", "move_file", "archive_asset"):
                    baseline_action = action_type
                elif prior_is_move and action_type == "modify":
                    baseline_action = "move"
                elif oldest["action_type"] == "create":
                    baseline_action = "create"
                else:
                    baseline_action = action_type
                baseline_original = oldest["original_content"] if oldest["original_content"] is not None else original_content

                combined_reasoning = oldest.get("reasoning") or ""
                for row in existing_rows[1:]:
                    combined_reasoning = _merge_reasoning(combined_reasoning, row.get("reasoning"))
                combined_reasoning = _merge_reasoning(combined_reasoning, reasoning)

                merged_convo_id = eff_convo_id or newest.get("conversation_id") or oldest.get("conversation_id")
                merged_thread_id = eff_thread_id or newest.get("thread_id") or oldest.get("thread_id")
                merged_agent_id = eff_agent_id or newest.get("agent_id") or oldest.get("agent_id")
                merged_agent_role = eff_agent_role or newest.get("agent_role") or oldest.get("agent_role")
                # Keep destination_file strictly on `move` cards so stacked deletes/modifies never retain a stale destination.
                if baseline_action in ("move", "move_file"):
                    merged_dest = norm_dest or newest.get("destination_file") or oldest.get("destination_file")
                else:
                    merged_dest = None
                merged_run_id = eff_run_id or newest.get("run_id") or oldest.get("run_id")
                merged_source = clean_source or newest.get("source_file") or oldest.get("source_file")
                merged_source_sha = clean_source_sha or newest.get("source_sha256") or oldest.get("source_sha256")

                # Collect prior contributors chronologically across all existing pending rows so none are ever dropped.
                contributors: List[Dict[str, Any]] = []
                for row in existing_rows:
                    contributors.extend(_parse_contributors(row))
                step_base = newest.get("proposed_content")
                if (
                    contributors
                    and root_conv_id
                    and _resolve_root_conv_from_pair(
                        contributors[-1].get("conversation_id"), contributors[-1].get("thread_id")
                    ) == root_conv_id
                    and (contributors[-1].get("run_id") or None) == (eff_run_id or None)
                    and not contributors[-1].get("rebased")
                ):
                    # Coalesce consecutive edits from the same conversation+run into one contributor step.
                    contributors[-1]["proposed_content"] = proposed_content
                    contributors[-1]["reasoning"] = _merge_reasoning(contributors[-1].get("reasoning"), reasoning)
                    contributors[-1]["action_type"] = action_type
                    contributors[-1]["destination_file"] = merged_dest
                    contributors[-1]["thread_id"] = eff_thread_id or contributors[-1].get("thread_id")
                    contributors[-1]["agent_id"] = eff_agent_id or contributors[-1].get("agent_id")
                    contributors[-1]["agent_role"] = eff_agent_role or contributors[-1].get("agent_role")
                    contributors[-1]["agent_name"] = eff_agent_name or contributors[-1].get("agent_name")
                    contributors[-1]["source_file"] = clean_source or contributors[-1].get("source_file")
                    contributors[-1]["source_sha256"] = clean_source_sha or contributors[-1].get("source_sha256")
                    contributors[-1]["created_at"] = now_utc_str
                else:
                    contributors.append(
                        {
                            "conversation_id": root_conv_id,
                            "thread_id": eff_thread_id,
                            "agent_id": eff_agent_id,
                            "agent_role": eff_agent_role,
                            "agent_name": eff_agent_name,
                            "run_id": eff_run_id,
                            "action_type": action_type,
                            "destination_file": merged_dest,
                            "reasoning": reasoning,
                            "base_content": step_base,
                            "proposed_content": proposed_content,
                            "source_file": clean_source,
                            "source_sha256": clean_source_sha,
                            "created_at": now_utc_str,
                        }
                    )
                contributors_json = json.dumps(contributors, ensure_ascii=False)

                cursor.execute(
                    '''
                    UPDATE transactions
                    SET agent_name = ?,
                        action_type = ?,
                        target_file = ?,
                        original_content = ?,
                        proposed_content = ?,
                        reasoning = ?,
                        conversation_id = ?,
                        thread_id = ?,
                        agent_id = ?,
                        agent_role = ?,
                        destination_file = ?,
                        run_id = ?,
                        source_file = ?,
                        source_sha256 = ?,
                        contributors_json = ?,
                        created_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    ''',
                    (
                        eff_agent_name,
                        baseline_action,
                        norm_target,
                        baseline_original,
                        proposed_content,
                        combined_reasoning,
                        merged_convo_id,
                        merged_thread_id,
                        merged_agent_id,
                        merged_agent_role,
                        merged_dest,
                        merged_run_id,
                        merged_source,
                        merged_source_sha,
                        contributors_json,
                        tx_id,
                    ),
                )

                if len(existing_rows) > 1:
                    older_ids = [int(r["id"]) for r in existing_rows[:-1]]
                    placeholders = ",".join("?" for _ in older_ids)
                    cursor.execute(
                        f"UPDATE transactions SET status = 'superseded' WHERE id IN ({placeholders})",
                        older_ids,
                    )

                conn.commit()
                return tx_id

            initial_contributors = json.dumps(
                [
                    {
                        "conversation_id": root_conv_id,
                        "thread_id": eff_thread_id,
                        "agent_id": eff_agent_id,
                        "agent_role": eff_agent_role,
                        "agent_name": eff_agent_name,
                        "run_id": eff_run_id,
                        "action_type": action_type,
                        "destination_file": norm_dest,
                        "reasoning": reasoning,
                        "base_content": original_content,
                        "proposed_content": proposed_content,
                        "source_file": clean_source,
                        "source_sha256": clean_source_sha,
                        "created_at": now_utc_str,
                    }
                ],
                ensure_ascii=False,
            )

            cursor.execute(
                '''
                INSERT INTO transactions
                (agent_name, action_type, target_file, original_content, proposed_content, reasoning, status,
                 conversation_id, thread_id, agent_id, agent_role, destination_file, run_id, source_file, source_sha256,
                 contributors_json)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    eff_agent_name,
                    action_type,
                    norm_target,
                    original_content,
                    proposed_content,
                    reasoning,
                    eff_convo_id,
                    eff_thread_id,
                    eff_agent_id,
                    eff_agent_role,
                    norm_dest,
                    eff_run_id,
                    clean_source,
                    clean_source_sha,
                    initial_contributors,
                ),
            )
            tx_id = cursor.lastrowid
            conn.commit()
            return tx_id


def get_pending_transactions() -> List[Dict[str, Any]]:
    with get_db_connection() as conn:
        # Order oldest-first (FIFO) so reviewers walk through queued edits chronologically;
        # `id ASC` breaks ties deterministically when multiple edits stage within the same 1-second SQLite timestamp.
        rows = conn.execute(
            "SELECT * FROM transactions WHERE status = 'pending' ORDER BY created_at ASC, id ASC"
        ).fetchall()
        return [_enrich_transaction_dict(row) for row in rows]


def get_transaction(tx_id: int) -> Optional[Dict[str, Any]]:
    with get_db_connection() as conn:
        row = conn.execute('SELECT * FROM transactions WHERE id = ?', (tx_id,)).fetchone()
        return _enrich_transaction_dict(row) if row else None


def update_transaction_status(tx_id: int, status: str):
    with get_db_connection() as conn:
        conn.execute('UPDATE transactions SET status = ? WHERE id = ?', (status, tx_id))
        conn.commit()


# ── HITL Outcome Ledger & Asynchronous Agent Notice Helpers ───────────────────


# Signature: `(tx: Dict[str, Any]) -> Optional[str]` extracts the parent conversation UUID from a transaction row.
def _resolve_root_conversation_id(tx: Dict[str, Any]) -> Optional[str]:
    """Resolve the owning root conversation ID so subagent tickets route notices back to the parent chat."""
    return _resolve_root_conv_from_pair(tx.get("conversation_id"), tx.get("thread_id"))


# Signature: `(tx: Dict[str, Any], outcome: str, *, detail: Optional[str] = None, forced: bool = False, conn: Optional[sqlite3.Connection] = None) -> int`
# Keyword-only `*` params prevent positional mixups across `detail`, `forced`, and optional shared SQLite `conn`.
def record_hitl_outcome(
    tx: Dict[str, Any],
    outcome: str,
    *,
    detail: Optional[str] = None,
    forced: bool = False,
    conn: Optional[sqlite3.Connection] = None,
) -> int:
    """Append HITL lifecycle outcome row(s) (`approved`, `rejected`, `rolled_back`, `rebased`, `stale_base`, `rebase_conflict`).

    Fans out one row per distinct contributing root `conversation_id` so every conversation that stacked
    edits onto a shared pending card receives its outcome notice. When `conn` is supplied, inserts inside
    the caller's open SQLite transaction without committing or closing.
    """
    tx_id = int(tx["tx_id"] if "tx_id" in tx and "id" not in tx else tx["id"])
    action_type = str(tx.get("action_type") or "modify")
    target_file = str(tx.get("target_file") or "")
    dest_file = tx.get("destination_file")
    clean_detail = (detail or "").strip() or None
    forced_int = 1 if forced else 0

    # Group contributors by root conversation ID (preserving first-seen order; refreshing metadata with latest entry per conv).
    recipients_by_conv: Dict[str, Dict[str, Optional[str]]] = {}
    for entry in _parse_contributors(tx):
        entry_root = _resolve_root_conv_from_pair(entry.get("conversation_id"), entry.get("thread_id"))
        if not entry_root:
            continue
        recipients_by_conv[entry_root] = {
            "conversation_id": entry_root,
            "thread_id": entry.get("thread_id") or tx.get("thread_id"),
            "agent_id": entry.get("agent_id") or tx.get("agent_id"),
            "agent_role": entry.get("agent_role") or entry.get("agent_name") or tx.get("agent_role") or tx.get("agent_name"),
            "run_id": entry.get("run_id") or tx.get("run_id"),
        }

    recipients: List[Dict[str, Optional[str]]] = list(recipients_by_conv.values())
    if not recipients:
        # Preserve single-row fallback for CLI/test tickets without any root conversation ID.
        recipients = [
            {
                "conversation_id": None,
                "thread_id": tx.get("thread_id"),
                "agent_id": tx.get("agent_id"),
                "agent_role": tx.get("agent_role") or tx.get("agent_name"),
                "run_id": tx.get("run_id"),
            }
        ]

    if len(recipients) > 1:
        co_note = f"(co-staged across {len(recipients)} conversations)"
        if not clean_detail:
            clean_detail = co_note
        elif co_note not in clean_detail:
            clean_detail = f"{clean_detail} {co_note}"

    def _insert_all(active_conn: sqlite3.Connection) -> int:
        cur = active_conn.cursor()
        last_id = 0
        for rec in recipients:
            cur.execute(
                '''
                INSERT INTO hitl_outcomes (
                    tx_id, outcome, action_type, target_file, destination_file,
                    conversation_id, thread_id, agent_id, agent_role, run_id, detail, forced
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    tx_id,
                    outcome,
                    action_type,
                    target_file,
                    dest_file,
                    rec["conversation_id"],
                    rec["thread_id"],
                    rec["agent_id"],
                    rec["agent_role"],
                    rec["run_id"],
                    clean_detail,
                    forced_int,
                ),
            )
            last_id = int(cur.lastrowid)
        return last_id

    if conn is not None:
        return _insert_all(conn)

    with get_db_connection() as local_conn:
        row_id = _insert_all(local_conn)
        local_conn.commit()
        return row_id


# Signature: `(tx_id: int, reason: Optional[str] = None) -> Dict[str, Any]` atomically rejects a pending card and logs the outcome.
def reject_transaction(tx_id: int, reason: Optional[str] = None) -> Dict[str, Any]:
    """Mark a pending transaction `'rejected'`, save optional `rejection_reason`, and queue HITL outcome notice(s)."""
    tx = _require_pending(tx_id)
    clean_reason = (reason or "").strip() or None
    compacted = _compact_contributors_for_resolved(tx.get("contributors_json"), tx)

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE transactions
            SET status = 'rejected', rejection_reason = ?, resolved_at = CURRENT_TIMESTAMP, contributors_json = ?
            WHERE id = ?
            ''',
            (clean_reason, compacted, tx_id),
        )
        record_hitl_outcome(tx, "rejected", detail=clean_reason, conn=conn)
        conn.commit()

    return {
        "tx_id": tx_id,
        "target_file": tx["target_file"],
        "destination_file": tx.get("destination_file"),
        "reason": clean_reason,
    }


def get_undelivered_hitl_outcomes(conversation_id: str, limit: int = 25) -> List[Dict[str, Any]]:
    """Return chronological (`id ASC`) undelivered HITL outcomes scoped to `conversation_id`."""
    clean_conv = (conversation_id or "").strip()
    if not clean_conv:
        return []
    safe_limit = max(1, min(int(limit), 100))
    with get_db_connection() as conn:
        rows = conn.execute(
            '''
            SELECT * FROM hitl_outcomes
            WHERE conversation_id = ? AND delivered_at IS NULL
            ORDER BY id ASC
            LIMIT ?
            ''',
            (clean_conv, safe_limit),
        ).fetchall()
        return [dict(r) for r in rows]


def mark_hitl_outcomes_delivered(outcome_ids: Sequence[int], run_id: Optional[str] = None) -> int:
    """Stamp `delivered_at` and `delivered_run_id` on undelivered outcomes once an agent turn persists."""
    clean_ids = [int(oid) for oid in outcome_ids if oid is not None]
    if not clean_ids:
        return 0
    placeholders = ",".join("?" for _ in clean_ids)
    with get_db_connection() as conn:
        cursor = conn.execute(
            f'''
            UPDATE hitl_outcomes
            SET delivered_at = CURRENT_TIMESTAMP, delivered_run_id = ?
            WHERE delivered_at IS NULL AND id IN ({placeholders})
            ''',
            (run_id, *clean_ids),
        )
        conn.commit()
        return int(cursor.rowcount or 0)


def reopen_hitl_outcomes_for_runs(run_ids: Sequence[str]) -> int:
    """Clear delivery markers for outcomes consumed by reverted runs so the next turn still receives them."""
    clean_runs = [str(rid).strip() for rid in run_ids if rid and str(rid).strip()]
    if not clean_runs:
        return 0
    placeholders = ",".join("?" for _ in clean_runs)
    with get_db_connection() as conn:
        cursor = conn.execute(
            f'''
            UPDATE hitl_outcomes
            SET delivered_at = NULL, delivered_run_id = NULL
            WHERE delivered_run_id IN ({placeholders})
            ''',
            tuple(clean_runs),
        )
        conn.commit()
        return int(cursor.rowcount or 0)


def get_hitl_outcomes(
    conversation_id: Optional[str] = None,
    status: Optional[str] = None,
    only_undelivered: bool = False,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Query HITL lifecycle outcomes joined with current `transactions.status`, ordered newest-first."""
    safe_limit = max(1, min(int(limit), 100))
    clauses: List[str] = []
    params: List[Any] = []

    if conversation_id and conversation_id.strip():
        clauses.append("o.conversation_id = ?")
        params.append(conversation_id.strip())
    if status and status.strip():
        clauses.append("LOWER(o.outcome) = ?")
        params.append(status.strip().lower())
    if only_undelivered:
        clauses.append("o.delivered_at IS NULL")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(safe_limit)

    with get_db_connection() as conn:
        rows = conn.execute(
            f'''
            SELECT o.*, t.status AS tx_status
            FROM hitl_outcomes o
            LEFT JOIN transactions t ON t.id = o.tx_id
            {where_sql}
            ORDER BY o.id DESC
            LIMIT ?
            ''',
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def format_hitl_outcomes_notice(outcomes: Sequence[Dict[str, Any]], *, max_items: int = 25) -> str:
    """Render a compact, plain-text `[HITL Outcomes Since Last Turn]` notice block for turn-start prompt injection."""
    items = list(outcomes)[:max(1, int(max_items))]
    if not items:
        return ""

    lines: List[str] = ["[HITL Outcomes Since Last Turn]"]
    for item in items:
        tx_id = item.get("tx_id")
        outcome = str(item.get("outcome") or "unknown").upper()
        action = str(item.get("action_type") or "modify")
        target = str(item.get("target_file") or "")
        dest = item.get("destination_file")
        path_label = f"`{target}` -> `{dest}`" if dest else f"`{target}`"
        forced_tag = " (forced)" if item.get("forced") else ""
        detail = (item.get("detail") or "").strip()
        # Keep individual detail clauses concise so bulk reviews never bloat the turn prompt
        if detail and len(detail) > 280:
            detail = detail[:277].rstrip() + "..."
        detail_suffix = f" — {detail}" if detail else ""
        lines.append(f"- Ticket #{tx_id} [{outcome}{forced_tag}] ({action}) {path_label}{detail_suffix}")

    if len(outcomes) > len(items):
        lines.append(f"- ... and {len(outcomes) - len(items)} more outcome(s). Call `get_hitl_outcomes` to inspect all.")

    lines.append(
        "Note: Only APPROVED changes landed on disk. Do not assume REJECTED, ROLLED_BACK, STALE_BASE, or REBASE_CONFLICT edits took effect; respect any rejection reasons above."
    )
    return "\n".join(lines)


# Signature: `(tx_dict: Dict[str, Any], kept: List[Dict[str, Any]]) -> Optional[Tuple[str, List[Dict[str, Any]]]]`
# Replays surviving contributor steps onto `original_content`, using 3-way merge when an earlier contributor was removed.
def _try_unstack_kept_contributors(
    tx_dict: Dict[str, Any],
    kept: List[Dict[str, Any]],
) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    """Attempt lossless removal of cancelled contributor hunk(s) from a shared pending card."""
    if tx_dict.get("action_type") in ("delete", "delete_file", "archive_asset"):
        return None

    all_entries = _parse_contributors(tx_dict)
    if any(bool(item.get("rebased")) for item in all_entries):
        return None

    current: Optional[str] = tx_dict.get("original_content")
    updated_kept: List[Dict[str, Any]] = []

    for idx, entry in enumerate(kept):
        e_base = entry.get("base_content")
        e_prop = entry.get("proposed_content")
        if e_prop is None:
            return None

        if current is None:
            # Creating a brand-new note is only reconstructable when the surviving entry itself started from `None`.
            if idx == 0 and e_base is None:
                new_prop = str(e_prop)
            else:
                return None
        elif e_base is not None and _content_matches(current, str(e_base)):
            # Exact chain: covers trailing contributor cancellation with zero merge overhead.
            new_prop = str(e_prop)
        elif e_base is not None:
            # Non-adjacent chain: subtract earlier contributor's diff via conservative diff3 merge.
            merged = three_way_merge(
                _normalize_eol(str(e_base)),
                _normalize_eol(current),
                _normalize_eol(str(e_prop)),
            )
            if merged is None:
                return None
            new_prop = merged
        else:
            return None

        rebuilt_entry = dict(entry)
        rebuilt_entry["base_content"] = current
        rebuilt_entry["proposed_content"] = new_prop
        updated_kept.append(rebuilt_entry)
        current = new_prop

    if current is None:
        return None
    return current, updated_kept


def cancel_pending_transactions_for_conversation(conversation_id: str) -> List[int]:
    """Cancels or surgically unstacks staged pending transactions for a conversation (including `:subagent-*` children).

    For tickets solely owned by `conversation_id`, transitions `status` to `'cancelled'`.
    For shared multi-conversation tickets, attempts to reconstruct the surviving contributors' edits cleanly
    (falling back to cancelling + notifying surviving contributors if edits overlap or cannot be unstacked).
    """
    clean_conv = (conversation_id or "").strip()
    if not clean_conv:
        return []

    subagent_prefix = f"{clean_conv}:%"
    like_conv = f"%{clean_conv}%"
    with get_db_connection() as conn:
        candidates = conn.execute(
            """
            SELECT id, target_file FROM transactions
            WHERE status = 'pending' AND (
                conversation_id = ?
                OR thread_id = ?
                OR thread_id LIKE ?
                OR contributors_json LIKE ?
            )
            ORDER BY id ASC
            """,
            (clean_conv, clean_conv, subagent_prefix, like_conv),
        ).fetchall()

    cancelled_ids: List[int] = []
    for cand in candidates:
        cand_id = int(cand["id"])
        cand_target = str(cand["target_file"])
        with get_file_mutation_lock(cand_target):
            with get_db_connection() as conn:
                row = conn.execute(
                    "SELECT * FROM transactions WHERE id = ? AND status = 'pending'",
                    (cand_id,),
                ).fetchone()
                if row is None:
                    continue
                tx_dict = dict(row)
                contributors = _parse_contributors(tx_dict)
                kept: List[Dict[str, Any]] = []
                removed: List[Dict[str, Any]] = []
                for entry in contributors:
                    entry_root = _resolve_root_conv_from_pair(entry.get("conversation_id"), entry.get("thread_id"))
                    if entry_root == clean_conv:
                        removed.append(entry)
                    else:
                        kept.append(entry)

                # Guard against `LIKE '%conv%'` substring false positives.
                if not removed:
                    continue

                if not kept:
                    compacted = _compact_contributors_for_resolved(tx_dict.get("contributors_json"), tx_dict)
                    conn.execute(
                        "UPDATE transactions SET status = 'cancelled', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
                        (compacted, cand_id),
                    )
                    conn.commit()
                    cancelled_ids.append(cand_id)
                    continue

                unstacked = _try_unstack_kept_contributors(tx_dict, kept)
                if unstacked is not None:
                    rebuilt_content, updated_kept = unstacked
                    kept_is_move = any(c.get("action_type") in ("move", "move_file") for c in updated_kept)
                    if kept_is_move:
                        rebuilt_action = "move"
                    elif tx_dict.get("original_content") is None:
                        rebuilt_action = "create"
                    else:
                        rebuilt_action = str(updated_kept[-1].get("action_type") or "modify")

                    if rebuilt_action in ("move", "move_file"):
                        rebuilt_dest = next(
                            (c.get("destination_file") for c in reversed(updated_kept) if c.get("destination_file")),
                            tx_dict.get("destination_file"),
                        )
                    else:
                        rebuilt_dest = None

                    rebuilt_reasoning = ""
                    for entry in updated_kept:
                        rebuilt_reasoning = _merge_reasoning(rebuilt_reasoning, entry.get("reasoning"))

                    last_kept = updated_kept[-1]
                    conn.execute(
                        """
                        UPDATE transactions
                        SET agent_name = ?,
                            action_type = ?,
                            proposed_content = ?,
                            reasoning = ?,
                            conversation_id = ?,
                            thread_id = ?,
                            agent_id = ?,
                            agent_role = ?,
                            destination_file = ?,
                            run_id = ?,
                            contributors_json = ?
                        WHERE id = ?
                        """,
                        (
                            last_kept.get("agent_name") or last_kept.get("agent_role") or tx_dict.get("agent_name"),
                            rebuilt_action,
                            rebuilt_content,
                            rebuilt_reasoning,
                            last_kept.get("conversation_id"),
                            last_kept.get("thread_id"),
                            last_kept.get("agent_id"),
                            last_kept.get("agent_role"),
                            rebuilt_dest,
                            last_kept.get("run_id"),
                            json.dumps(updated_kept, ensure_ascii=False),
                            cand_id,
                        ),
                    )
                    conn.commit()
                    continue

                # Overlapping or non-unstackable shared card: cancel cleanly and notify surviving sibling conversation(s).
                compacted = _compact_contributors_for_resolved(tx_dict.get("contributors_json"), tx_dict)
                conn.execute(
                    "UPDATE transactions SET status = 'cancelled', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
                    (compacted, cand_id),
                )
                notify_tx = dict(tx_dict)
                notify_tx["contributors_json"] = json.dumps(kept, ensure_ascii=False)
                notify_tx["conversation_id"] = kept[-1].get("conversation_id")
                record_hitl_outcome(
                    notify_tx,
                    "rejected",
                    detail=(
                        f"Cancelled because sibling conversation {clean_conv[:8]}… reverted overlapping staged "
                        f"edits on this file; re-stage your changes if still needed."
                    ),
                    conn=conn,
                )
                conn.commit()
                cancelled_ids.append(cand_id)

    return cancelled_ids


# Signature: `(tx_id: int, caller_conversation_id: Optional[str] = None) -> None`
# Cancels an uncommitted staged `create` and notifies any other co-contributing conversations.
def discard_pending_creation(tx_id: int, caller_conversation_id: Optional[str] = None) -> None:
    """Discard a pending uncommitted `create` transaction cleanly as `'cancelled'` with outcome notices for siblings."""
    caller_root = _resolve_root_conv_from_pair(caller_conversation_id, None)
    with get_db_connection() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ? AND status = 'pending'", (tx_id,)).fetchone()
        if row is None:
            return
        tx_dict = dict(row)
        compacted = _compact_contributors_for_resolved(tx_dict.get("contributors_json"), tx_dict)
        conn.execute(
            "UPDATE transactions SET status = 'cancelled', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
            (compacted, tx_id),
        )
        other_contributors = [
            entry
            for entry in _parse_contributors(tx_dict)
            if (r := _resolve_root_conv_from_pair(entry.get("conversation_id"), entry.get("thread_id"))) and r != caller_root
        ]
        if other_contributors:
            notify_tx = dict(tx_dict)
            notify_tx["contributors_json"] = json.dumps(other_contributors, ensure_ascii=False)
            notify_tx["conversation_id"] = other_contributors[-1].get("conversation_id")
            record_hitl_outcome(
                notify_tx,
                "rejected",
                detail="Pending staged file creation was discarded before approval.",
                conn=conn,
            )
        conn.commit()


def cleanup_hitl_for_conversation(conversation_id: str) -> Dict[str, int]:
    """Cancel pending HITL tickets and purge undelivered outcome notices when a conversation is deleted."""
    clean_conv = (conversation_id or "").strip()
    if not clean_conv:
        return {"cancelled_tx_count": 0, "deleted_undelivered_outcomes": 0}

    cancelled_ids = cancel_pending_transactions_for_conversation(clean_conv)
    subagent_prefix = f"{clean_conv}:%"
    with get_db_connection() as conn:
        cursor = conn.execute(
            """
            DELETE FROM hitl_outcomes
            WHERE (conversation_id = ? OR thread_id = ? OR thread_id LIKE ?)
              AND delivered_at IS NULL
            """,
            (clean_conv, clean_conv, subagent_prefix),
        )
        conn.commit()
        deleted_outcomes = int(cursor.rowcount or 0)

    return {
        "cancelled_tx_count": len(cancelled_ids),
        "deleted_undelivered_outcomes": deleted_outcomes,
    }


def prune_hitl_history(
    retention_days: Optional[int] = None,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Prune resolved `hitl_outcomes`, `revisions`, and `transactions` older than `retention_days`.

    Preserves all `'pending'` transactions (regardless of age) and any resolved transaction that
    still has an unpruned `revisions` snapshot row. Setting `retention_days <= 0` disables pruning.
    """
    if retention_days is None:
        from nexus.core.config import EngineSettings

        days = int(EngineSettings().nexus_hitl_retention_days)
    else:
        days = int(retention_days)

    if days <= 0:
        return {
            "retention_days": days,
            "deleted_outcomes": 0,
            "deleted_revisions": 0,
            "deleted_transactions": 0,
            "deleted_adapter_rows": 0,
            "dry_run": bool(dry_run),
        }

    # SQLite `datetime('now', '-N days')` matches `CURRENT_TIMESTAMP` UTC `'YYYY-MM-DD HH:MM:SS'` strings lexicographically.
    modifier = f"-{days} days"
    cutoff_epoch = time.time() - (days * 86400.0)
    claims_cutoff_epoch = time.time() - 60.0
    del_adapter = 0
    with get_db_connection() as conn:
        existing_tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        adapter_specs = (
            ("external_seen_rules", "seen_at", cutoff_epoch),
            ("external_section_injections", "queued_at", cutoff_epoch),
            ("external_mcp_call_claims", "created_at", claims_cutoff_epoch),
        )
        if dry_run:
            del_outcomes = int(
                conn.execute(
                    "SELECT COUNT(*) FROM hitl_outcomes WHERE COALESCE(delivered_at, created_at) < datetime('now', ?)",
                    (modifier,),
                ).fetchone()[0]
            )
            del_revisions = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM revisions
                    WHERE COALESCE(rolled_back_at, created_at) < datetime('now', ?)
                      AND tx_id NOT IN (SELECT id FROM transactions WHERE status = 'pending')
                    """,
                    (modifier,),
                ).fetchone()[0]
            )
            del_transactions = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM transactions
                    WHERE status != 'pending'
                      AND COALESCE(resolved_at, created_at) < datetime('now', ?)
                      AND NOT EXISTS (
                          SELECT 1 FROM revisions r
                          WHERE r.tx_id = transactions.id
                            AND COALESCE(r.rolled_back_at, r.created_at) >= datetime('now', ?)
                      )
                    """,
                    (modifier, modifier),
                ).fetchone()[0]
            )
            for table_name, ts_col, cutoff in adapter_specs:
                if table_name in existing_tables:
                    del_adapter += int(
                        conn.execute(
                            f"SELECT COUNT(*) FROM {table_name} WHERE {ts_col} < ?",
                            (cutoff,),
                        ).fetchone()[0]
                    )
        else:
            cur_out = conn.execute(
                "DELETE FROM hitl_outcomes WHERE COALESCE(delivered_at, created_at) < datetime('now', ?)",
                (modifier,),
            )
            del_outcomes = int(cur_out.rowcount or 0)

            cur_rev = conn.execute(
                """
                DELETE FROM revisions
                WHERE COALESCE(rolled_back_at, created_at) < datetime('now', ?)
                  AND tx_id NOT IN (SELECT id FROM transactions WHERE status = 'pending')
                """,
                (modifier,),
            )
            del_revisions = int(cur_rev.rowcount or 0)

            cur_tx = conn.execute(
                """
                DELETE FROM transactions
                WHERE status != 'pending'
                  AND COALESCE(resolved_at, created_at) < datetime('now', ?)
                  AND NOT EXISTS (SELECT 1 FROM revisions r WHERE r.tx_id = transactions.id)
                """,
                (modifier,),
            )
            del_transactions = int(cur_tx.rowcount or 0)
            for table_name, ts_col, cutoff in adapter_specs:
                if table_name in existing_tables:
                    cur_ad = conn.execute(
                        f"DELETE FROM {table_name} WHERE {ts_col} < ?",
                        (cutoff,),
                    )
                    del_adapter += int(cur_ad.rowcount or 0)
            conn.commit()

    return {
        "retention_days": days,
        "deleted_outcomes": del_outcomes,
        "deleted_revisions": del_revisions,
        "deleted_transactions": del_transactions,
        "deleted_adapter_rows": del_adapter,
        "dry_run": bool(dry_run),
    }


# ── Commit Integrity: Stale-Base Detection, Snapshots, Rollback & Rebase ─────
# Why this layer exists: edits can sit in the queue for hours while the human keeps editing the same
# note in Obsidian. Blindly writing `proposed_content` on approval would silently erase those edits.
# Every disk mutation below is (1) gated on the disk still matching the agent's baseline and
# (2) preceded by a snapshot in `revisions` so it can be undone.


def _normalize_eol(text: Optional[str]) -> Optional[str]:
    """Collapses Windows CRLF to LF so line-ending churn from editors never registers as a content conflict."""
    return text.replace("\r\n", "\n") if text is not None else None


def _content_matches(a: Optional[str], b: Optional[str]) -> bool:
    """True when both sides are absent (`None`) or have identical text after EOL normalization."""
    if a is None or b is None:
        return a is None and b is None
    return _normalize_eol(a) == _normalize_eol(b)


def _resolve_commit_path(target_file: str, root: Path) -> Path:
    """Resolves a `Vault/...` target against `root` and refuses anything escaping `root/Vault` (path traversal guard)."""
    norm = _normalize_target_file(target_file)
    # .resolve(): Collapses `..` segments and symlinks to an absolute path before the containment check
    path = (root / norm).resolve()
    vault_root = (root / "Vault").resolve()
    # Path.is_relative_to (3.9+): True only if `path` sits under `vault_root`; blocks `Vault/../.env` style targets
    if not path.is_relative_to(vault_root):
        raise HitlCommitError(f"Refusing to write outside the Vault: '{target_file}'")
    return path


# Signature: `(path: Path) -> tuple[str, int]` streams a file in 64 KiB chunks to avoid loading 100 MiB binaries into RAM.
def compute_file_sha256(path: Path) -> tuple[str, int]:
    """Return `(sha256_hex, size_bytes)` for `path` using bounded 64 KiB streaming reads."""
    digest = hashlib.sha256()
    total_bytes = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            total_bytes += len(chunk)
    return digest.hexdigest(), total_bytes


def format_binary_asset_marker(path: Path) -> Optional[str]:
    """Return a deterministic `[Binary file (<bytes> bytes, sha256=<hex>)]` baseline marker, or `None` if absent."""
    if not path.exists():
        return None
    sha_hex, size_bytes = compute_file_sha256(path)
    return f"[Binary file ({size_bytes} bytes, sha256={sha_hex})]"


# Signature: `(source_path: str, root: Path) -> tuple[Path, str]` validates containment under allowlisted `logs/` subdirs.
def resolve_archive_source_path(source_path: str, root: Path) -> tuple[Path, str]:
    """Validate and resolve a staged source file inside allowlisted `logs/<subdir>/` directories.

    Raises:
        FileNotFoundError: Source path is inside the allowlist, has no symlink escape, but does not exist on disk.
        HitlCommitError: Source is empty, a symlink, outside allowlisted `logs/` subdirs, disallowed extension, or oversized.
    """
    raw = (source_path or "").strip()
    if not raw:
        raise HitlCommitError("Source path cannot be empty.")

    root_resolved = Path(root).resolve()
    logs_root = (root_resolved / "logs").resolve()
    input_path = Path(raw)
    candidate = input_path if input_path.is_absolute() else (root_resolved / input_path)

    # Check raw (pre-resolve) symlink status first so a symlink pointing inside `logs/` cannot slip past containment.
    if candidate.is_symlink():
        raise HitlCommitError(f"Refusing symlink archive source: '{source_path}'")

    # Reject any symlink component between `logs/` and the target file before calling `.resolve()`.
    try:
        un_resolved_abs = Path(os.path.normpath(str(candidate)))
        rel_check = un_resolved_abs.relative_to(Path(os.path.normpath(str(logs_root))))
    except ValueError:
        rel_check = None
    if rel_check is not None:
        walk = logs_root
        for part in rel_check.parts:
            walk = walk / part
            if walk.is_symlink():
                raise HitlCommitError(f"Refusing symlink component in archive source: '{source_path}'")

    resolved = candidate.resolve()
    allowed_match = False
    for subdir in ARCHIVE_ALLOWED_SOURCE_SUBDIRS:
        subdir_root = (logs_root / subdir).resolve()
        if resolved.is_relative_to(subdir_root) and resolved != subdir_root:
            allowed_match = True
            break
    if not allowed_match:
        allowed_list = ", ".join(f"`logs/{s}/`" for s in ARCHIVE_ALLOWED_SOURCE_SUBDIRS)
        raise HitlCommitError(
            f"Refusing archive source outside allowlisted staging folders ({allowed_list}): '{source_path}'"
        )

    if not resolved.exists():
        raise FileNotFoundError(f"Archive source file does not exist: 'logs/{resolved.relative_to(logs_root).as_posix()}'")
    if not resolved.is_file():
        raise HitlCommitError(f"Archive source must be a regular file: '{source_path}'")

    ext = resolved.suffix.lower()
    if ext not in ARCHIVE_ALLOWED_EXTENSIONS:
        raise HitlCommitError(
            f"Refusing disallowed file extension '{ext or '(none)'}' for Vault archival: '{source_path}'"
        )

    size_bytes = resolved.stat().st_size
    if size_bytes > ARCHIVE_MAX_BYTES:
        raise HitlCommitError(
            f"Refusing oversized archive source ({size_bytes:,} bytes exceeds {ARCHIVE_MAX_BYTES:,}-byte cap): '{source_path}'"
        )

    norm_rel = f"logs/{resolved.relative_to(logs_root).as_posix()}"
    return resolved, norm_rel


def _read_disk(path: Path) -> Optional[str]:
    """Reads current note text exactly as stored (`newline=""` preserves CRLF), or metadata placeholder if binary, or `None` if the file is absent."""
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError:
        return f"[Binary file ({path.stat().st_size} bytes)]"


# _WIN_EPOCH_OFFSET_100NS: Number of 100-nanosecond intervals between the Windows FILETIME epoch
# (1601-01-01T00:00:00Z) and the POSIX Unix epoch (1970-01-01T00:00:00Z) used by Python's `os.stat()`.
_WIN_EPOCH_OFFSET_100NS = 116_444_736_000_000_000


# Signature: `(path: Path) -> Optional[int]` returns the file's original birth/creation timestamp in nanoseconds, or `None` if absent.
def _get_creation_time_ns(path: Path) -> Optional[int]:
    """Reads a file's original creation/birth timestamp in nanoseconds before an atomic replace overwrites its MFT entry."""
    if not path.exists():
        return None
    try:
        st = path.stat()
        # Python 3.12+ exposes `st_birthtime_ns` on Windows/macOS; fallback to `st_ctime_ns` on older/other platforms.
        return int(getattr(st, "st_birthtime_ns", st.st_ctime_ns))
    except OSError:
        return None


# Signature: `(path: Path, ctime_ns: int) -> None` restores Windows NTFS CreationTime after `os.replace` swaps in a fresh temp file.
def _set_windows_creation_time_ns(path: Path, ctime_ns: int) -> None:
    """Restores a file's Windows NTFS CreationTime via Win32 `SetFileTime` so edits are not misclassified as newly created files."""
    if os.name != "nt" or not path.exists():
        return
    try:
        # Import `wintypes` lazily inside the Windows guard so non-Windows platforms never evaluate Win32 ctypes structures.
        from ctypes import wintypes

        # Convert POSIX nanoseconds to Windows FILETIME ticks (100ns units since 1601-01-01 UTC).
        ft_ticks = (int(ctime_ns) // 100) + _WIN_EPOCH_OFFSET_100NS
        if ft_ticks <= 0:
            return
        # FILETIME stores a 64-bit unsigned integer split into two 32-bit DWORDs (low 32 bits, high 32 bits).
        creation_ft = wintypes.FILETIME(ft_ticks & 0xFFFFFFFF, (ft_ticks >> 32) & 0xFFFFFFFF)

        kernel32 = ctypes.windll.kernel32
        # Bind explicit 64-bit HANDLE/BOOL signatures so pointers do not truncate on 64-bit Windows Python.
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.SetFileTime.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.SetFileTime.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        # FILE_WRITE_ATTRIBUTES (0x0100) grants metadata-only timestamp access;
        # share mode 0x07 (READ|WRITE|DELETE) avoids blocking Obsidian/antivirus; OPEN_EXISTING (3); FILE_FLAG_BACKUP_SEMANTICS (0x02000000).
        handle = kernel32.CreateFileW(str(path), 0x0100, 0x07, None, 3, 0x02000000, None)
        invalid_handle = ctypes.c_void_p(-1).value
        if not handle or handle == invalid_handle:
            return
        try:
            # Pass `&creation_ft` only and `None` for last-access and last-write times so `st_mtime` remains untouched.
            kernel32.SetFileTime(handle, ctypes.byref(creation_ft), None, None)
        finally:
            kernel32.CloseHandle(handle)
    except OSError:
        # Never abort an already-committed disk write if an external watcher briefly locks attribute metadata.
        pass


# Signature: `(path: Path, text: str, preserve_from: Optional[Path] = None) -> None` atomically replaces `path` while keeping original birth time.
def _atomic_write(path: Path, text: str, preserve_from: Optional[Path] = None) -> None:
    """Writes `text` via temp file + `os.replace` so a crash mid-write never leaves a truncated note.

    `newline=""` disables Python's Windows `\\n` -> `\\r\\n` translation, so notes keep the exact line
    endings in `text` (LF for agent-authored content, matching Obsidian's default).
    On Windows, `os.replace` substitutes the newly created temp file's MFT entry and overwrites `st_ctime`;
    we snapshot and restore the pre-existing file's creation time (or `preserve_from` on moves) afterward.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Snapshot original creation time before `os.replace` replaces `path` with the newly created temp file.
    orig_ctime_ns = _get_creation_time_ns(preserve_from if preserve_from is not None else path)
    tmp_path = path.with_name(f".{path.name}.hitl-tmp")
    with open(tmp_path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp_path, path)
    if orig_ctime_ns is not None:
        _set_windows_creation_time_ns(path, orig_ctime_ns)


def _require_pending(tx_id: int) -> Dict[str, Any]:
    """Fetches a transaction and asserts it is still `pending` (only pending cards may be committed or rebased)."""
    tx = get_transaction(tx_id)
    if not tx:
        raise TransactionNotFoundError(f"Transaction #{tx_id} not found")
    if tx["status"] != "pending":
        raise HitlCommitError(f"Transaction #{tx_id} is not pending (status: {tx['status']})")
    return tx


def commit_transaction(tx_id: int, root: Path, force: bool = False) -> Dict[str, Any]:
    """Applies a pending transaction to disk with stale-base detection and a pre-commit snapshot.

    Supports surgical modifications (`modify`), new file creations (`create`), atomic file
    relocations (`move` / `move_file`), and note deletions (`delete` / `delete_file`).

    Args:
        tx_id: Pending transaction to approve.
        root: Project root that `Vault/...` target paths are resolved against (normally `PROJECT_ROOT`).
        force: Skip the stale-base check and overwrite whatever is on disk (snapshot is still taken).

    Returns:
        Dict with `revision_id`, `target_file`, optional `destination_file`, and `forced`.

    Raises:
        StaleBaseError: Disk no longer matches `original_content` (human edited, deleted, or created the note).
    """
    tx = _require_pending(tx_id)
    action_type = tx.get("action_type", "")
    compacted_contributors = _compact_contributors_for_resolved(tx.get("contributors_json"), tx)

    if action_type in ("delete", "delete_file"):
        path = _resolve_commit_path(tx["target_file"], root)
        current = _read_disk(path)
        is_stale = not _content_matches(current, tx["original_content"])

        if is_stale and not force:
            if current is None:
                reason = "the note was already deleted or moved after this deletion was staged"
            else:
                reason = "the note was edited on disk after deletion was staged"
            err_msg = f"Stale base for Transaction #{tx_id}: {reason}."
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, current)

        is_forced = bool(force and is_stale)
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                INSERT INTO revisions (tx_id, target_file, prior_content, applied_content)
                VALUES (?, ?, ?, ?)
                ''',
                (tx_id, tx["target_file"], current, ""),
            )
            revision_id = cursor.lastrowid
            if path.exists():
                path.unlink()
            cursor.execute(
                "UPDATE transactions SET status = 'approved', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
                (compacted_contributors, tx_id),
            )
            record_hitl_outcome(
                tx,
                "approved",
                detail="Deletion approved and applied to disk." if not is_forced else "Deletion force-approved over disk drift.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()

        return {"revision_id": revision_id, "target_file": tx["target_file"], "forced": is_forced}

    elif action_type in ("move", "move_file"):
        src_path = _resolve_commit_path(tx["target_file"], root)
        dest_target = tx.get("destination_file")
        if not dest_target:
            raise HitlCommitError(f"Move transaction #{tx_id} is missing destination_file")
        dst_path = _resolve_commit_path(dest_target, root)

        src_current = _read_disk(src_path)
        is_src_stale = not _content_matches(src_current, tx["original_content"])
        if is_src_stale and not force:
            if src_current is None:
                reason = "the source note was deleted or moved after this move was staged"
            else:
                reason = "the source note was edited on disk after this move was staged"
            err_msg = f"Stale base for Transaction #{tx_id}: {reason}."
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, src_current)

        dst_current = _read_disk(dst_path)
        if dst_current is not None and not force:
            err_msg = f"Stale base for Transaction #{tx_id}: a note now exists at destination '{dest_target}'."
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, dst_current)

        # Check if source is a binary file (e.g. PDF, images, audio)
        is_binary = False
        if src_path.exists():
            try:
                with open(src_path, "r", encoding="utf-8", newline="") as f:
                    f.read(1024)
            except UnicodeDecodeError:
                is_binary = True

        is_forced = bool(force and (is_src_stale or dst_current is not None))
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                INSERT INTO revisions (tx_id, target_file, destination_file, prior_content, applied_content)
                VALUES (?, ?, ?, ?, ?)
                ''',
                (tx_id, tx["target_file"], dest_target, src_current, tx["proposed_content"]),
            )
            revision_id = cursor.lastrowid

            dst_path.parent.mkdir(parents=True, exist_ok=True)
            if is_binary:
                # Atomically copy and replace binary file bytes without UTF-8 string encoding corruption
                orig_ctime_ns = _get_creation_time_ns(src_path)
                tmp_dst = dst_path.with_name(f".{dst_path.name}.hitl-tmp")
                shutil.copy2(src_path, tmp_dst)
                os.replace(tmp_dst, dst_path)
                if orig_ctime_ns is not None:
                    _set_windows_creation_time_ns(dst_path, orig_ctime_ns)
                if src_path.exists() and src_path.resolve() != dst_path.resolve():
                    src_path.unlink()
            else:
                _atomic_write(dst_path, tx["proposed_content"], preserve_from=src_path)
                if src_path.exists() and src_path.resolve() != dst_path.resolve():
                    src_path.unlink()

            cursor.execute(
                "UPDATE transactions SET status = 'approved', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
                (compacted_contributors, tx_id),
            )
            record_hitl_outcome(
                tx,
                "approved",
                detail="Move approved and applied on disk." if not is_forced else "Move force-approved over disk drift.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()

        return {
            "revision_id": revision_id,
            "target_file": tx["target_file"],
            "destination_file": dest_target,
            "forced": is_forced,
        }

    elif action_type == "archive_asset":
        src_ref = (tx.get("source_file") or "").strip()
        if not src_ref:
            raise HitlCommitError(f"Archive transaction #{tx_id} is missing source_file")

        try:
            src_path, norm_src = resolve_archive_source_path(src_ref, root)
        except FileNotFoundError as exc:
            err_msg = f"Stale base for Transaction #{tx_id}: {exc}"
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, None)

        dst_path = _resolve_commit_path(tx["target_file"], root)
        dst_ext = dst_path.suffix.lower()
        src_ext = src_path.suffix.lower()
        if dst_ext not in ARCHIVE_ALLOWED_EXTENSIONS or dst_ext != src_ext:
            raise HitlCommitError(
                f"Archive destination extension '{dst_ext or '(none)'}' must match allowed source extension '{src_ext}'."
            )

        live_sha256, live_size = compute_file_sha256(src_path)
        expected_sha = (tx.get("source_sha256") or "").strip().lower()
        is_src_stale = bool(expected_sha and live_sha256 != expected_sha)
        if is_src_stale and not force:
            err_msg = f"Stale base for Transaction #{tx_id}: staged source file checksum changed after staging."
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, None)

        current_dst_marker = format_binary_asset_marker(dst_path)
        is_dst_stale = not _content_matches(current_dst_marker, tx["original_content"])
        if is_dst_stale and not force:
            if current_dst_marker is None:
                reason = "the destination binary was removed after this archival was staged"
            elif tx["original_content"] is None:
                reason = "a file was created at the destination path after this archival was staged"
            else:
                reason = "the destination binary changed after this archival was staged"
            err_msg = f"Stale base for Transaction #{tx_id}: {reason}."
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, current_dst_marker)

        is_forced = bool(force and (is_src_stale or is_dst_stale))
        applied_marker = f"[Binary file ({live_size} bytes, sha256={live_sha256})]"
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                INSERT INTO revisions (tx_id, target_file, prior_content, applied_content)
                VALUES (?, ?, ?, ?)
                ''',
                (tx_id, tx["target_file"], current_dst_marker, applied_marker),
            )
            revision_id = cursor.lastrowid

            # Copy into a sibling temp file, re-hash to detect mid-copy corruption, then atomically swap into place.
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst_path.with_name(f".{dst_path.name}.hitl-tmp")
            try:
                shutil.copy2(src_path, tmp_dst)
                copied_sha, copied_size = compute_file_sha256(tmp_dst)
                if (copied_sha, copied_size) != (live_sha256, live_size):
                    raise HitlCommitError(
                        f"Checksum mismatch while copying archive asset for Transaction #{tx_id}."
                    )
                os.replace(tmp_dst, dst_path)
            except Exception:
                if tmp_dst.exists():
                    try:
                        tmp_dst.unlink()
                    except OSError:
                        pass
                raise

            cursor.execute(
                "UPDATE transactions SET status = 'approved', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
                (compacted_contributors, tx_id),
            )
            detail_msg = (
                f"Binary asset archived ({live_size:,} B, sha256={live_sha256[:12]}...)."
                if not is_forced
                else f"Binary asset force-archived over drift ({live_size:,} B, sha256={live_sha256[:12]}...)."
            )
            record_hitl_outcome(tx, "approved", detail=detail_msg, forced=is_forced, conn=conn)
            conn.commit()

        return {
            "revision_id": revision_id,
            "target_file": tx["target_file"],
            "source_file": norm_src,
            "sha256": live_sha256,
            "size_bytes": live_size,
            "forced": is_forced,
        }

    else:
        path = _resolve_commit_path(tx["target_file"], root)
        current = _read_disk(path)
        is_stale = not _content_matches(current, tx["original_content"])

        if is_stale and not force:
            # Phase 1: Explain *how* the disk drifted so the reviewer knows what approving would clobber
            if current is None:
                reason = "the note was deleted or moved after this edit was staged"
            elif tx["original_content"] is None:
                reason = "a note was created at this path after this edit was staged"
            else:
                reason = "the note was edited on disk after this edit was staged"
            err_msg = f"Stale base for Transaction #{tx_id}: {reason}."
            record_hitl_outcome(tx, "stale_base", detail=err_msg)
            raise StaleBaseError(err_msg, current)

        is_forced = bool(force and is_stale)
        with get_db_connection() as conn:
            cursor = conn.cursor()
            # Phase 2: Stage the snapshot row (uncommitted) BEFORE touching disk, so a write failure rolls both back
            cursor.execute(
                '''
                INSERT INTO revisions (tx_id, target_file, prior_content, applied_content)
                VALUES (?, ?, ?, ?)
                ''',
                (tx_id, tx["target_file"], current, tx["proposed_content"]),
            )
            revision_id = cursor.lastrowid
            # Phase 3: Mutate disk atomically, then flip status and commit the ledger in one SQLite transaction
            _atomic_write(path, tx["proposed_content"])
            cursor.execute(
                "UPDATE transactions SET status = 'approved', resolved_at = CURRENT_TIMESTAMP, contributors_json = ? WHERE id = ?",
                (compacted_contributors, tx_id),
            )
            record_hitl_outcome(
                tx,
                "approved",
                detail="Approved and written to disk." if not is_forced else "Force-approved over disk drift.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()

        return {"revision_id": revision_id, "target_file": tx["target_file"], "forced": is_forced}


def rollback_transaction(tx_id: int, root: Path, force: bool = False) -> Dict[str, Any]:
    """Restores a note to its pre-approval snapshot (or deletes it if the approval created it).

    Refuses (StaleBaseError) if the note changed since approval, because restoring would erase those
    newer edits. With `force=True` the newer text is overwritten but preserved in `overwritten_content`.
    Correctly reverses file moves and deletions atomically.
    """
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT * FROM revisions
            WHERE tx_id = ? AND rolled_back = 0
            ORDER BY id DESC
            LIMIT 1
            ''',
            (tx_id,),
        )
        row = cursor.fetchone()
        if row is None:
            if get_transaction(tx_id) is None:
                raise TransactionNotFoundError(f"Transaction #{tx_id} not found")
            raise HitlCommitError(f"Transaction #{tx_id} has no applied revision to roll back")
        rev = dict(row)

        tx = get_transaction(tx_id)
        action_type = tx.get("action_type") if tx else None
        outcome_tx = tx or {
            "tx_id": rev["tx_id"],
            "action_type": action_type or "modify",
            "target_file": rev["target_file"],
            "destination_file": rev.get("destination_file"),
        }

        # Case 1: Rollback atomic file move
        if action_type in ("move", "move_file") or rev.get("destination_file") is not None:
            dst_dest = rev.get("destination_file")
            dst_path = _resolve_commit_path(dst_dest, root)
            src_path = _resolve_commit_path(rev["target_file"], root)

            current_dst = _read_disk(dst_path)
            drifted_dst = not _content_matches(current_dst, rev["applied_content"])
            if drifted_dst and not force:
                err_msg = f"Cannot roll back Transaction #{tx_id}: destination note changed after approval."
                record_hitl_outcome(outcome_tx, "stale_base", detail=err_msg, conn=conn)
                # Commit the `stale_base` outcome row before raising so `@contextmanager` does not roll it back.
                conn.commit()
                raise StaleBaseError(err_msg, current_dst)

            current_src = _read_disk(src_path)
            if current_src is not None and not force:
                err_msg = f"Cannot roll back Transaction #{tx_id}: a note now exists at original source path '{rev['target_file']}'."
                record_hitl_outcome(outcome_tx, "stale_base", detail=err_msg, conn=conn)
                conn.commit()
                raise StaleBaseError(err_msg, current_src)

            # Detect if destination is a binary file
            is_binary = False
            if dst_path.exists():
                try:
                    with open(dst_path, "r", encoding="utf-8", newline="") as f:
                        f.read(1024)
                except UnicodeDecodeError:
                    is_binary = True

            if is_binary and dst_path.exists():
                src_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst_path), str(src_path))
            else:
                orig_ctime_ns = _get_creation_time_ns(dst_path)
                if dst_path.exists():
                    dst_path.unlink()
                _atomic_write(src_path, rev["prior_content"] or "")
                if orig_ctime_ns is not None:
                    _set_windows_creation_time_ns(src_path, orig_ctime_ns)

            is_forced = bool(force and (drifted_dst or current_src is not None))
            cursor.execute(
                '''
                UPDATE revisions
                SET rolled_back = 1, rolled_back_at = CURRENT_TIMESTAMP, overwritten_content = ?
                WHERE id = ?
                ''',
                (current_dst if drifted_dst else None, rev["id"]),
            )
            cursor.execute(
                "UPDATE transactions SET status = 'rolled_back', resolved_at = CURRENT_TIMESTAMP WHERE id = ?",
                (tx_id,),
            )
            record_hitl_outcome(
                outcome_tx,
                "rolled_back",
                detail="Move rolled back; note restored to original source path.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()
            return {
                "revision_id": rev["id"],
                "target_file": rev["target_file"],
                "destination_file": dst_dest,
                "forced": is_forced,
            }

        # Case 2: Rollback binary asset archival (safe unlink for newly created assets; refuse overwrite rollback)
        elif action_type == "archive_asset":
            dst_path = _resolve_commit_path(rev["target_file"], root)
            if rev["prior_content"] is not None:
                raise HitlCommitError(
                    f"Cannot roll back overwritten binary asset for Transaction #{tx_id}; restore prior binary from backup/Syncthing."
                )

            current_marker = format_binary_asset_marker(dst_path)
            drifted = not _content_matches(current_marker, rev["applied_content"])
            if drifted and not force:
                err_msg = (
                    f"Cannot roll back Transaction #{tx_id}: archived binary changed on disk after approval."
                )
                record_hitl_outcome(outcome_tx, "stale_base", detail=err_msg, conn=conn)
                conn.commit()
                raise StaleBaseError(err_msg, current_marker)

            if dst_path.exists():
                dst_path.unlink()

            is_forced = bool(force and drifted)
            cursor.execute(
                '''
                UPDATE revisions
                SET rolled_back = 1, rolled_back_at = CURRENT_TIMESTAMP, overwritten_content = ?
                WHERE id = ?
                ''',
                (current_marker if drifted else None, rev["id"]),
            )
            cursor.execute(
                "UPDATE transactions SET status = 'rolled_back', resolved_at = CURRENT_TIMESTAMP WHERE id = ?",
                (tx_id,),
            )
            record_hitl_outcome(
                outcome_tx,
                "rolled_back",
                detail="Binary asset archival rolled back; newly created file removed.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()
            return {"revision_id": rev["id"], "target_file": rev["target_file"], "forced": is_forced}

        # Case 3: Rollback file deletion (restores deleted note from prior_content)
        elif action_type in ("delete", "delete_file") or (rev["applied_content"] == "" and rev["prior_content"] is not None):
            path = _resolve_commit_path(rev["target_file"], root)
            current = _read_disk(path)
            # For deletion, current is expected to be None (absent from disk)
            drifted = current is not None
            if drifted and not force:
                err_msg = f"Cannot roll back Transaction #{tx_id}: a note was created at this path after deletion."
                record_hitl_outcome(outcome_tx, "stale_base", detail=err_msg, conn=conn)
                conn.commit()
                raise StaleBaseError(err_msg, current)

            _atomic_write(path, rev["prior_content"] or "")

            is_forced = bool(force and drifted)
            cursor.execute(
                '''
                UPDATE revisions
                SET rolled_back = 1, rolled_back_at = CURRENT_TIMESTAMP, overwritten_content = ?
                WHERE id = ?
                ''',
                (current if drifted else None, rev["id"]),
            )
            cursor.execute(
                "UPDATE transactions SET status = 'rolled_back', resolved_at = CURRENT_TIMESTAMP WHERE id = ?",
                (tx_id,),
            )
            record_hitl_outcome(
                outcome_tx,
                "rolled_back",
                detail="Deletion rolled back; deleted note restored from snapshot.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()
            return {"revision_id": rev["id"], "target_file": rev["target_file"], "forced": is_forced}

        # Case 3: Standard modify / create rollback
        else:
            path = _resolve_commit_path(rev["target_file"], root)
            current = _read_disk(path)
            drifted = not _content_matches(current, rev["applied_content"])
            if drifted and not force:
                err_msg = (
                    f"Cannot roll back Transaction #{tx_id}: the note changed after approval "
                    f"(rolling back would erase those newer edits)."
                )
                record_hitl_outcome(outcome_tx, "stale_base", detail=err_msg, conn=conn)
                conn.commit()
                raise StaleBaseError(err_msg, current)

            # Restore: NULL prior_content means the approval created the file, so undo = delete it
            if rev["prior_content"] is None:
                if path.exists():
                    path.unlink()
            else:
                _atomic_write(path, rev["prior_content"])

            is_forced = bool(force and drifted)
            cursor.execute(
                '''
                UPDATE revisions
                SET rolled_back = 1, rolled_back_at = CURRENT_TIMESTAMP, overwritten_content = ?
                WHERE id = ?
                ''',
                (current if drifted else None, rev["id"]),
            )
            cursor.execute(
                "UPDATE transactions SET status = 'rolled_back', resolved_at = CURRENT_TIMESTAMP WHERE id = ?",
                (tx_id,),
            )
            record_hitl_outcome(
                outcome_tx,
                "rolled_back",
                detail="Previously approved change was rolled back to prior snapshot.",
                forced=is_forced,
                conn=conn,
            )
            conn.commit()
            return {"revision_id": rev["id"], "target_file": rev["target_file"], "forced": is_forced}


def three_way_merge(base: str, ours: str, theirs: str) -> Optional[str]:
    """Line-level diff3-style merge. Returns merged text, or `None` if the two sides' edits touch.

    Args:
        base: Common ancestor (the disk text the agent staged against).
        ours: Current disk text (human edits since staging).
        theirs: Agent's proposed text.

    Conservative by design: changes that overlap OR sit directly adjacent count as conflicts (same as git),
    because silently interleaving human and agent edits in a personal note is worse than asking.
    """
    # splitlines(keepends=True): Keeps the trailing "\n" on each line so re-joining reproduces exact text
    base_lines = base.splitlines(keepends=True)
    ours_lines = ours.splitlines(keepends=True)
    theirs_lines = theirs.splitlines(keepends=True)

    def _change_regions(side_lines: List[str]) -> List[tuple]:
        # get_opcodes(): Tuples (tag, i1, i2, j1, j2) meaning base[i1:i2] -> side[j1:j2]; we keep non-'equal' ones
        # autojunk=False: Disables the "popular line" heuristic that misfires on notes with many blank lines
        matcher = difflib.SequenceMatcher(None, base_lines, side_lines, autojunk=False)
        return [(i1, i2, side_lines[j1:j2]) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"]

    ours_regions = _change_regions(ours_lines)
    theirs_regions = _change_regions(theirs_lines)

    kept_theirs = []
    for t_region in theirs_regions:
        t1, t2, t_lines = t_region
        duplicate = False
        for o1, o2, o_lines in ours_regions:
            # Closed-interval touch test: catches overlaps, adjacency, and same-point insertions
            if t1 <= o2 and o1 <= t2:
                if (t1, t2, t_lines) == (o1, o2, o_lines):
                    duplicate = True  # Both sides made the identical change -> apply once, not a conflict
                    break
                return None
        if not duplicate:
            kept_theirs.append(t_region)

    # Regions are now non-overlapping, so a single left-to-right walk over base splices them in order
    merged: List[str] = []
    cursor_pos = 0
    for i1, i2, replacement in sorted(ours_regions + kept_theirs, key=lambda r: (r[0], r[1])):
        merged.extend(base_lines[cursor_pos:i1])
        merged.extend(replacement)
        cursor_pos = i2
    merged.extend(base_lines[cursor_pos:])
    return "".join(merged)


def rebase_transaction(tx_id: int, root: Path) -> Dict[str, Any]:
    """Re-stages a stale pending edit on top of the current disk text via `three_way_merge`.

    On success the card's `original_content` becomes current disk text and `proposed_content` becomes
    the merged result, so the diff shown in the GUI is again exactly what approval will write.
    For deletions, updates the baseline to current disk content so reviewer sees latest human edits.

    Raises:
        MergeConflictError: Note deleted/created underneath the edit, or human and agent edits touch.
    """
    tx = _require_pending(tx_id)
    action_type = tx.get("action_type", "")

    if action_type == "archive_asset":
        err_msg = "Binary asset archive transactions cannot be text-rebased; reject and re-stage or force-approve."
        record_hitl_outcome(tx, "rebase_conflict", detail=err_msg)
        raise MergeConflictError(err_msg)

    if action_type in ("delete", "delete_file"):
        path = _resolve_commit_path(tx["target_file"], root)
        current = _read_disk(path)
        if _content_matches(current, tx["original_content"]):
            return {"rebased": False, "message": "Already based on current disk content"}
        if current is None:
            err_msg = "The note no longer exists on disk; reject this edit or force-approve."
            record_hitl_outcome(tx, "rebase_conflict", detail=err_msg)
            raise MergeConflictError(err_msg)
        rebase_msg = "Rebased deletion baseline onto current disk content"
        rebased_contributors = _mark_contributors_rebased(tx.get("contributors_json"), tx)
        with get_db_connection() as conn:
            conn.execute(
                '''
                UPDATE transactions
                SET original_content = ?, reasoning = ?, contributors_json = ?
                WHERE id = ?
                ''',
                (
                    _normalize_eol(current),
                    _merge_reasoning(tx.get("reasoning"), "Rebased deletion baseline onto human edits made after staging."),
                    rebased_contributors,
                    tx_id,
                ),
            )
            record_hitl_outcome(tx, "rebased", detail=rebase_msg, conn=conn)
            conn.commit()
        return {"rebased": True, "message": rebase_msg}

    path = _resolve_commit_path(tx["target_file"], root)
    current = _read_disk(path)

    if _content_matches(current, tx["original_content"]):
        return {"rebased": False, "message": "Already based on current disk content"}
    if current is None:
        err_msg = "The note no longer exists on disk; reject this edit or force-approve to recreate it."
        record_hitl_outcome(tx, "rebase_conflict", detail=err_msg)
        raise MergeConflictError(err_msg)
    if tx["original_content"] is None:
        err_msg = "A note now exists at this path; the staged 'create' cannot be merged into it."
        record_hitl_outcome(tx, "rebase_conflict", detail=err_msg)
        raise MergeConflictError(err_msg)

    # Normalize EOLs first so CRLF-vs-LF differences never surface as phantom line conflicts
    merged = three_way_merge(
        _normalize_eol(tx["original_content"]),
        _normalize_eol(current),
        _normalize_eol(tx["proposed_content"]),
    )
    if merged is None:
        err_msg = "Your edits and the agent's edits touch the same lines; reject and re-run the agent, or force-approve."
        record_hitl_outcome(tx, "rebase_conflict", detail=err_msg)
        raise MergeConflictError(err_msg)

    rebase_msg = "Rebased onto current disk content"
    rebased_contributors = _mark_contributors_rebased(tx.get("contributors_json"), tx)
    with get_db_connection() as conn:
        conn.execute(
            '''
            UPDATE transactions
            SET original_content = ?, proposed_content = ?, reasoning = ?, contributors_json = ?
            WHERE id = ?
            ''',
            (
                _normalize_eol(current),
                merged,
                _merge_reasoning(tx.get("reasoning"), "Rebased onto human edits made after staging."),
                rebased_contributors,
                tx_id,
            ),
        )
        record_hitl_outcome(tx, "rebased", detail=rebase_msg, conn=conn)
        conn.commit()
    return {"rebased": True, "message": rebase_msg}


def get_recent_revisions(limit: int = 20) -> List[Dict[str, Any]]:
    """Lists recently applied revisions (newest first) with lightweight metadata for the GUI's Undo list."""
    with get_db_connection() as conn:
        rows = conn.execute(
            '''
            SELECT r.id, r.tx_id, r.target_file, r.destination_file, r.rolled_back, r.created_at, r.rolled_back_at,
                   t.agent_name, t.action_type, t.reasoning,
                   t.conversation_id, t.thread_id, t.agent_id, t.agent_role, t.run_id
            FROM revisions r
            JOIN transactions t ON t.id = r.tx_id
            ORDER BY r.id DESC
            LIMIT ?
            ''',
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]


# Initialize DB on import
init_db()


def main(argv: Optional[Sequence[str]] = None) -> None:
    """CLI entrypoint for `hitl.db` maintenance (`python -m nexus.core.hitl_queue --prune [--days N] [--dry-run]`)."""
    import argparse

    parser = argparse.ArgumentParser(description="Manage Nexus HITL SQLite ledger retention.")
    parser.add_argument("--prune", action="store_true", help="Prune resolved transactions, revisions, and outcomes past retention.")
    parser.add_argument("--days", type=int, default=None, help="Override `NEXUS_HITL_RETENTION_DAYS` retention window.")
    parser.add_argument("--dry-run", action="store_true", help="Report counts without deleting rows.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.prune:
        stats = prune_hitl_history(retention_days=args.days, dry_run=args.dry_run)
        print(json.dumps(stats, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
