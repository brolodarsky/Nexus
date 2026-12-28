"""
bridge.py — Pure-stdlib SQLite & filesystem bridge for external IDE/CLI agents.

IMPORTANT PERFORMANCE CONSTRAINT:
  This module intentionally imports ONLY Python standard library modules (`sqlite3`,
  `pathlib`, `hashlib`, `re`, `time`, `contextlib`, `typing`). Never import `nexus.core.constants`,
  `nexus.shared_tools`, or `langchain*` here so synchronous lifecycle hooks (`hook_cli.py`)
  complete in <60 ms instead of paying a multi-second framework import penalty.
"""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

# Resolve workspace, Vault, and HITL SQLite paths purely from __file__ to avoid heavy package imports.
PROJECT_ROOT: Path = Path(__file__).resolve().parents[3]
VAULT_PATH: Path = PROJECT_ROOT / "Vault"
DEFAULT_DB_PATH: Path = PROJECT_ROOT / "src" / "nexus" / "hitl.db"

# Canonical GUI-facing role label shared across all external IDE/CLI harnesses.
EXTERNAL_AGENT_ROLE: str = "External Agent"
# TTL window (seconds) during which a recorded external session cursor remains valid for MCP provenance.
ACTIVE_SESSION_TTL_SECONDS: int = 900
# TTL window (seconds) during which a `PreToolUse` MCP call claim waits for `FastMCP` to pop it.
MCP_CALL_CLAIM_TTL_SECONDS: int = 60
# Native Antigravity `read_file` inline byte ceiling per call (`ByteOffset` continues past this boundary).
ANTIGRAVITY_READ_BYTE_LIMIT: int = 46_080
# Filename & machine-detectable marker shared with `nexus.core.instruction_guard` (duplicated here to stay pure stdlib).
SECTION_INSTRUCTIONS_FILENAME: str = "Section Instructions.md"
AUTO_HYDRATED_SECTION_MARKER: str = "[Auto-Hydrated Section Instructions — Read Once Per Section]"


# Signature: `(conn: sqlite3.Connection) -> None` creates adapter ledger tables if missing.
def ensure_adapter_schema(conn: sqlite3.Connection) -> None:
    """Idempotently initialize adapter-namespaced tables inside `hitl.db`."""
    # external_adapter_sessions: Maps `"active"` -> latest external harness provenance (`conversation_id`, `source_harness`, `agent_id`).
    # Using a Unix epoch float (`updated_at`) avoids SQLite timezone string parsing during TTL expiry checks.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS external_adapter_sessions (
            adapter_key TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            source_harness TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            agent_role TEXT NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    # external_seen_rules: Persists Vault note reads performed by native IDE/CLI read tools so `instruction_guard.py`
    # sees them across separate hook/MCP OS processes without triggering duplicate retry turns.
    # `start_line = 0, end_line = 0` encodes an unbounded (full-file) read.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS external_seen_rules (
            scope_id TEXT NOT NULL,
            rel_path_lower TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            start_line INTEGER NOT NULL DEFAULT 0,
            end_line INTEGER NOT NULL DEFAULT 0,
            content_digest TEXT NOT NULL,
            seen_at REAL NOT NULL,
            PRIMARY KEY (scope_id, rel_path_lower, start_line, end_line, content_digest)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_external_seen_scope ON external_seen_rules (scope_id)"
    )
    # external_section_injections: Tracks queued/delivered once-per-scope `Section Instructions.md`
    # injections triggered by native IDE/CLI `PostToolUse` reads and delivered on the next `PreInvocation`.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS external_section_injections (
            scope_id TEXT NOT NULL,
            sec_rel_lower TEXT NOT NULL,
            sec_rel TEXT NOT NULL,
            content_digest TEXT NOT NULL,
            delivered INTEGER NOT NULL DEFAULT 0,
            queued_at REAL NOT NULL,
            PRIMARY KEY (scope_id, sec_rel_lower, content_digest)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_external_sec_inj_pending ON external_section_injections (scope_id, delivered)"
    )
    # external_mcp_call_claims: Short-lived FIFO queue matching each `PreToolUse` MCP call in a specific
    # external conversation to its execution inside a shared long-lived stdio `FastMCP` server process.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS external_mcp_call_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tool_name TEXT NOT NULL,
            args_sha256 TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            source_harness TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            agent_role TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_external_mcp_claims_lookup ON external_mcp_call_claims (tool_name, created_at, id)"
    )


# `@contextmanager` turns a generator into a `with`-statement guard that auto-commits and closes handles.
@contextmanager
def _connect(db_path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    """Open a WAL-configured SQLite connection to `hitl.db` with adapter schema ready."""
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    target_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target_db, timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.row_factory = sqlite3.Row
    try:
        ensure_adapter_schema(conn)
        yield conn
        if conn.in_transaction:
            conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


# Signature: `(text: str) -> str` returns a 16-char CRLF-normalized SHA-256 hex digest matching `instruction_guard._digest`.
def _digest_text(text: str) -> str:
    """Compute a 16-char SHA-256 content digest (CRLF -> LF normalized) for instruction cache invalidation."""
    normalized = (text or "").replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


# Signature: `(raw_path: str, project_root: Path, cwd: Optional[str]) -> Tuple[bool, Optional[str], Optional[Path]]`
def resolve_vault_target(
    raw_path: str,
    project_root: Path = PROJECT_ROOT,
    cwd: Optional[str] = None,
) -> Tuple[bool, Optional[str], Optional[Path]]:
    """Resolve `raw_path` and report whether it targets inside `<project_root>/Vault`.

    Returns:
        `(is_in_vault, normalized_vault_rel, resolved_abs_path)` where `normalized_vault_rel`
        uses forward slashes with a leading `"Vault/"` prefix (e.g. `"Vault/6. Engineering/Log.md"`).
        Path traversal attempts like `"Vault/../.env"` resolve outside `Vault/` and return `(False, None, abs_path)`.
    """
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return False, None, None

    root_resolved = Path(project_root).resolve()
    vault_resolved = (root_resolved / "Vault").resolve()
    candidate_input = Path(cleaned)

    if candidate_input.is_absolute():
        resolved_abs = candidate_input.resolve()
    else:
        base_dir = Path(cwd).resolve() if (cwd and cwd.strip()) else root_resolved
        resolved_abs = (base_dir / candidate_input).resolve()
        # Fallback: if an agent passes a repo-relative `"Vault/..."` path while `cwd` is a subfolder, anchor at `project_root`.
        if not resolved_abs.is_relative_to(vault_resolved):
            posix_clean = cleaned.replace("\\", "/").lstrip("./")
            if posix_clean == "Vault" or posix_clean.startswith("Vault/"):
                resolved_abs = (root_resolved / posix_clean).resolve()

    if not resolved_abs.is_relative_to(vault_resolved):
        return False, None, resolved_abs

    rel_inside = resolved_abs.relative_to(vault_resolved)
    if str(rel_inside) in ("", "."):
        return True, "Vault", resolved_abs
    return True, f"Vault/{rel_inside.as_posix()}", resolved_abs


# Signature: `(raw_path: str, project_root: Path, cwd: Optional[str]) -> Tuple[bool, Optional[str]]`
def check_vault_write_guard(
    raw_path: str,
    project_root: Path = PROJECT_ROOT,
    cwd: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """Block direct native disk writes inside `Vault/` so external agents route them through Nexus HITL MCP tools."""
    in_vault, vault_rel, _ = resolve_vault_target(raw_path, project_root=project_root, cwd=cwd)
    if not in_vault or not vault_rel:
        return True, None
    return (
        False,
        (
            f"Blocked direct Vault write to `{vault_rel}`. "
            "Route Vault mutations through the `nexus` MCP server (`modify_file`, `create_file`, "
            "`move_file`, `delete_file`, or `archive_vault_asset`) so changes stage cleanly into the Nexus HITL GUI for review."
        ),
    )


# Signature: `(args: Optional[Dict[str, Any]]) -> str` hashes non-None tool args deterministically for claim matching.
def _canonical_mcp_args_sha256(args: Optional[Dict[str, Any]]) -> str:
    """Compute a 24-char SHA-256 fingerprint of non-null MCP arguments (order-independent)."""
    cleaned: Dict[str, Any] = {}
    if isinstance(args, dict):
        for k, v in args.items():
            if v is not None:
                cleaned[str(k)] = v
    canonical = json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


# Signature: `(conversation_id: str, source_harness: str, agent_role: str, db_path: Optional[Path], update_mcp_cursor: bool) -> None`
def record_external_session(
    conversation_id: str,
    source_harness: str = "external",
    agent_role: str = EXTERNAL_AGENT_ROLE,
    db_path: Optional[Path] = None,
    update_mcp_cursor: bool = False,
) -> None:
    """Persist the active external harness conversation cursor so stdio MCP calls inherit real session provenance.

    Always refreshes `'active'` (used by standalone CLI fallbacks); updates `'active_mcp'` only when
    `update_mcp_cursor=True` so a read-only `PreInvocation` in another tab never hijacks an in-flight MCP call.
    """
    clean_conv = (conversation_id or "").strip()
    if not clean_conv:
        return

    clean_harness = re.sub(r"[^a-z0-9_-]+", "_", (source_harness or "external").strip().lower()) or "external"
    agent_id = f"external:{clean_harness}"
    eff_role = (agent_role or "").strip() or EXTERNAL_AGENT_ROLE
    now = time.time()

    keys_to_update = ("active", "active_mcp") if update_mcp_cursor else ("active",)
    with _connect(db_path) as conn:
        for adapter_key in keys_to_update:
            conn.execute(
                """
                INSERT INTO external_adapter_sessions (
                    adapter_key, conversation_id, source_harness, agent_id, agent_role, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(adapter_key) DO UPDATE SET
                    conversation_id = excluded.conversation_id,
                    source_harness = excluded.source_harness,
                    agent_id = excluded.agent_id,
                    agent_role = excluded.agent_role,
                    updated_at = excluded.updated_at
                """,
                (adapter_key, clean_conv, clean_harness, agent_id, eff_role, now),
            )


# Signature: `(conversation_id: str, tool_name: str, tool_args: Optional[Dict[str, Any]], ...) -> None`
def record_external_mcp_call_claim(
    conversation_id: str,
    tool_name: str,
    tool_args: Optional[Dict[str, Any]] = None,
    source_harness: str = "external",
    agent_role: str = EXTERNAL_AGENT_ROLE,
    db_path: Optional[Path] = None,
) -> None:
    """Enqueue a per-call provenance claim emitted by `PreToolUse` before a shared `FastMCP` worker runs."""
    clean_conv = (conversation_id or "").strip()
    clean_tool = (tool_name or "").strip().lower()
    if not clean_conv or not clean_tool:
        return

    clean_harness = re.sub(r"[^a-z0-9_-]+", "_", (source_harness or "external").strip().lower()) or "external"
    agent_id = f"external:{clean_harness}"
    eff_role = (agent_role or "").strip() or EXTERNAL_AGENT_ROLE
    args_hash = _canonical_mcp_args_sha256(tool_args)
    now = time.time()
    cutoff = now - MCP_CALL_CLAIM_TTL_SECONDS

    with _connect(db_path) as conn:
        conn.execute("DELETE FROM external_mcp_call_claims WHERE created_at < ?", (cutoff,))
        conn.execute(
            """
            INSERT INTO external_mcp_call_claims (
                tool_name, args_sha256, conversation_id, source_harness, agent_id, agent_role, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (clean_tool, args_hash, clean_conv, clean_harness, agent_id, eff_role, now),
        )
        for adapter_key in ("active", "active_mcp"):
            conn.execute(
                """
                INSERT INTO external_adapter_sessions (
                    adapter_key, conversation_id, source_harness, agent_id, agent_role, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(adapter_key) DO UPDATE SET
                    conversation_id = excluded.conversation_id,
                    source_harness = excluded.source_harness,
                    agent_id = excluded.agent_id,
                    agent_role = excluded.agent_role,
                    updated_at = excluded.updated_at
                """,
                (adapter_key, clean_conv, clean_harness, agent_id, eff_role, now),
            )


# Signature: `(tool_name: str, tool_args: Optional[Dict[str, Any]], db_path: Optional[Path], ttl_seconds: int) -> Optional[Dict[str, str]]`
def claim_external_mcp_session(
    tool_name: str,
    tool_args: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
    ttl_seconds: int = ACTIVE_SESSION_TTL_SECONDS,
) -> Optional[Dict[str, str]]:
    """Pop the matching `PreToolUse` provenance claim for `(tool_name, tool_args)` or fall back to active cursor."""
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not target_db.exists():
        return None

    clean_tool = (tool_name or "").strip().lower()
    args_hash = _canonical_mcp_args_sha256(tool_args)
    cutoff = time.time() - MCP_CALL_CLAIM_TTL_SECONDS

    matched: Optional[Dict[str, str]] = None
    if clean_tool:
        with _connect(target_db) as conn:
            conn.execute("DELETE FROM external_mcp_call_claims WHERE created_at < ?", (cutoff,))
            exact_row = conn.execute(
                """
                SELECT id, conversation_id, source_harness, agent_id, agent_role
                FROM external_mcp_call_claims
                WHERE tool_name = ? AND args_sha256 = ?
                ORDER BY id ASC
                LIMIT 1
                """,
                (clean_tool, args_hash),
            ).fetchone()
            chosen = exact_row
            if chosen is None:
                # Fallback when harness arg serialization differs slightly (e.g. default values injected by FastMCP):
                # only claim if all pending claims for this tool belong to a single unambiguous conversation.
                tool_rows = conn.execute(
                    """
                    SELECT id, conversation_id, source_harness, agent_id, agent_role
                    FROM external_mcp_call_claims
                    WHERE tool_name = ?
                    ORDER BY id ASC
                    """,
                    (clean_tool,),
                ).fetchall()
                if len(tool_rows) == 1 or (
                    tool_rows and len({str(r["conversation_id"]) for r in tool_rows}) == 1
                ):
                    chosen = tool_rows[0]
            if chosen is not None:
                conn.execute("DELETE FROM external_mcp_call_claims WHERE id = ?", (int(chosen["id"]),))
                matched = {
                    "conversation_id": str(chosen["conversation_id"]),
                    "source_harness": str(chosen["source_harness"]),
                    "agent_id": str(chosen["agent_id"]),
                    "agent_role": str(chosen["agent_role"]),
                }

    if matched is not None:
        return matched
    return resolve_active_external_session(db_path=target_db, ttl_seconds=ttl_seconds)


# Signature: `(db_path: Optional[Path], ttl_seconds: int) -> Optional[Dict[str, str]]`
def resolve_active_external_session(
    db_path: Optional[Path] = None,
    ttl_seconds: int = ACTIVE_SESSION_TTL_SECONDS,
) -> Optional[Dict[str, str]]:
    """Return the active external session provenance (preferring `'active_mcp'` over `'active'`) if within TTL."""
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not target_db.exists():
        return None

    max_age = max(0, int(ttl_seconds))
    now = time.time()
    with _connect(target_db) as conn:
        for adapter_key in ("active_mcp", "active"):
            row = conn.execute(
                """
                SELECT conversation_id, source_harness, agent_id, agent_role, updated_at
                FROM external_adapter_sessions
                WHERE adapter_key = ?
                LIMIT 1
                """,
                (adapter_key,),
            ).fetchone()
            if row is None:
                continue
            if (now - float(row["updated_at"])) <= max_age:
                return {
                    "conversation_id": str(row["conversation_id"]),
                    "source_harness": str(row["source_harness"]),
                    "agent_id": str(row["agent_id"]),
                    "agent_role": str(row["agent_role"]),
                }
    return None


# Signature: `(conn: sqlite3.Connection, vault_target: str) -> Optional[Dict[str, Any]]`
def _get_pending_tx_for_vault_path(conn: sqlite3.Connection, vault_target: str) -> Optional[Dict[str, Any]]:
    """Fetch the latest pending HITL transaction matching `vault_target` (or `None` if table/row absent)."""
    norm_target = vault_target.replace("\\", "/")
    try:
        row = conn.execute(
            """
            SELECT * FROM transactions
            WHERE status = 'pending' AND (
                REPLACE(target_file, '\\', '/') = ?
                OR (destination_file IS NOT NULL AND REPLACE(destination_file, '\\', '/') = ?)
            )
            ORDER BY id DESC
            LIMIT 1
            """,
            (norm_target, norm_target),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.OperationalError:
        # `transactions` may not exist yet in a fresh DB initialized solely by the adapter.
        return None


# Signature: `(vault_rel: str, abs_path: Path, conn: sqlite3.Connection) -> Optional[str]`
def _read_effective_vault_text(
    vault_rel: str,
    abs_path: Path,
    conn: sqlite3.Connection,
) -> Optional[str]:
    """Read effective note text (pending HITL `proposed_content` if non-deleted, else UTF-8 disk content)."""
    pending_tx = _get_pending_tx_for_vault_path(conn, vault_rel)
    if pending_tx is not None:
        if pending_tx.get("action_type") in ("delete", "delete_file"):
            return None
        if pending_tx.get("proposed_content") is not None:
            return str(pending_tx["proposed_content"])

    if not abs_path.is_file():
        return None
    try:
        return abs_path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


# Signature: `(rel_no_prefix: str, conn: sqlite3.Connection, project_root: Path) -> List[Tuple[str, str, str]]`
# Pure-stdlib mirror of `instruction_guard.find_ancestor_section_instructions` returning `(sec_rel, sec_text, sha256_16)`.
def _find_ancestor_section_instructions_stdlib(
    rel_no_prefix: str,
    conn: sqlite3.Connection,
    project_root: Path = PROJECT_ROOT,
) -> List[Tuple[str, str, str]]:
    """Resolve active ancestor `Section Instructions.md` files (outermost -> innermost) honoring pending HITL edits."""
    cleaned = (rel_no_prefix or "").strip().replace("\\", "/").lstrip("/")
    if cleaned.startswith("Vault/"):
        cleaned = cleaned[len("Vault/") :]
    parts = [p for p in cleaned.split("/") if p]
    # Root-level notes (`len(parts) <= 1`) live directly under `Master Instructions.md`.
    if len(parts) <= 1:
        return []

    vault_root = (Path(project_root).resolve() / "Vault").resolve()
    ancestors: List[Tuple[str, str, str]] = []
    for depth in range(1, len(parts)):
        cand_rel = f"{'/'.join(parts[:depth])}/{SECTION_INSTRUCTIONS_FILENAME}"
        # Never treat a `Section Instructions.md` file as its own ancestor requirement.
        if cand_rel.lower() == cleaned.lower():
            continue
        sec_text = _read_effective_vault_text(f"Vault/{cand_rel}", vault_root / cand_rel, conn)
        if sec_text is None:
            continue
        ancestors.append((cand_rel, sec_text, _digest_text(sec_text)))
    return ancestors


# Signature: `(text: str, start_line: Optional[int], end_line: Optional[int], byte_offset: Optional[int], byte_limit: Optional[int]) -> Tuple[int, int, bool]`
# Computes exact 1-indexed line bounds actually visible inside a host harness's line + UTF-8 byte window.
def _compute_effective_line_bounds_for_bytes(
    text: str,
    start_line: Optional[int],
    end_line: Optional[int],
    byte_offset: Optional[int],
    byte_limit: Optional[int],
) -> Tuple[int, int, bool]:
    """Return `(rec_start_line, rec_end_line, is_complete_file)` for a native line/byte-sliced read.

    `(0, 0, True)` is returned ONLY when the caller received the complete file with zero truncation.
    """
    raw_lines = text.splitlines(keepends=True)
    total_lines = len(raw_lines)
    if total_lines == 0:
        return 0, 0, True

    s_1idx = max(1, int(start_line)) if start_line is not None else 1
    e_1idx = min(total_lines, max(s_1idx, int(end_line))) if end_line is not None else total_lines
    if s_1idx > total_lines:
        return 0, 0, False

    selected_lines = raw_lines[s_1idx - 1 : e_1idx]
    total_bytes = len("".join(selected_lines).encode("utf-8"))

    # Fast path: no ByteOffset and selected range fits inside byte_limit (or harness has no inline cap).
    if byte_offset is None and (byte_limit is None or total_bytes <= byte_limit):
        if s_1idx == 1 and e_1idx >= total_lines:
            return 0, 0, True
        return s_1idx, e_1idx, False

    eff_offset = max(0, int(byte_offset or 0))
    eff_limit = byte_limit if byte_limit is not None else ANTIGRAVITY_READ_BYTE_LIMIT
    win_end = eff_offset + eff_limit
    if eff_offset >= total_bytes:
        return 0, 0, False

    full_covered: List[int] = []
    partial_covered: List[int] = []
    pos = 0
    for idx, line_str in enumerate(selected_lines):
        line_len = len(line_str.encode("utf-8"))
        line_start = pos
        line_end = pos + line_len
        pos = line_end
        ln = s_1idx + idx
        if line_start >= eff_offset and line_end <= win_end:
            full_covered.append(ln)
        if line_end > eff_offset and line_start < win_end:
            partial_covered.append(ln)

    chosen = full_covered if full_covered else partial_covered
    if not chosen:
        return 0, 0, False

    is_complete = (
        s_1idx == 1
        and e_1idx >= total_lines
        and eff_offset == 0
        and win_end >= total_bytes
    )
    if is_complete:
        return 0, 0, True
    return chosen[0], chosen[-1], False


# Signature: `(scope_id: str, raw_path: str, start_line: Optional[int], end_line: Optional[int], ...) -> bool`
def record_external_read(
    scope_id: str,
    raw_path: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    byte_offset: Optional[int] = None,
    harness: str = "external",
    project_root: Path = PROJECT_ROOT,
    cwd: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> bool:
    """Record a native external read of a `Vault/` note and queue unread ancestor `Section Instructions.md`."""
    clean_scope = (scope_id or "").strip()
    if not clean_scope:
        return False

    in_vault, vault_rel, abs_path = resolve_vault_target(raw_path, project_root=project_root, cwd=cwd)
    if not in_vault or not vault_rel or vault_rel == "Vault" or abs_path is None:
        return False

    rel_no_prefix = vault_rel[len("Vault/") :] if vault_rel.startswith("Vault/") else vault_rel
    byte_limit = ANTIGRAVITY_READ_BYTE_LIMIT if (harness or "").strip().lower() == "antigravity" else None
    now = time.time()

    with _connect(db_path) as conn:
        text = _read_effective_vault_text(vault_rel, abs_path, conn)
        if text is not None:
            rec_s_line, rec_e_line, is_complete_file = _compute_effective_line_bounds_for_bytes(
                text,
                start_line=start_line,
                end_line=end_line,
                byte_offset=byte_offset,
                byte_limit=byte_limit,
            )
            digest = _digest_text(text)
            if is_complete_file or (rec_s_line > 0 and rec_e_line > 0):
                conn.execute(
                    """
                    INSERT INTO external_seen_rules (
                        scope_id, rel_path_lower, rel_path, start_line, end_line, content_digest, seen_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(scope_id, rel_path_lower, start_line, end_line, content_digest)
                    DO UPDATE SET
                        rel_path = excluded.rel_path,
                        seen_at = excluded.seen_at
                    """,
                    (clean_scope, rel_no_prefix.lower(), rel_no_prefix, rec_s_line, rec_e_line, digest, now),
                )
            # Suppress pending injection ONLY when the external agent received the complete `Section Instructions.md`.
            if (
                Path(rel_no_prefix).name.lower() == SECTION_INSTRUCTIONS_FILENAME.lower()
                and is_complete_file
            ):
                conn.execute(
                    """
                    INSERT INTO external_section_injections (
                        scope_id, sec_rel_lower, sec_rel, content_digest, delivered, queued_at
                    )
                    VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(scope_id, sec_rel_lower, content_digest)
                    DO UPDATE SET delivered = 1
                    """,
                    (clean_scope, rel_no_prefix.lower(), rel_no_prefix, digest, now),
                )

        # Queue unread ancestor `Section Instructions.md` even for binary PDFs that exist on disk/HITL.
        target_exists = text is not None or abs_path.is_file() or (
            _get_pending_tx_for_vault_path(conn, vault_rel) is not None
        )
        if target_exists:
            for sec_rel, _sec_text, sec_digest in _find_ancestor_section_instructions_stdlib(
                rel_no_prefix, conn, project_root=project_root
            ):
                already_seen = conn.execute(
                    """
                    SELECT 1 FROM external_seen_rules
                    WHERE scope_id = ? AND rel_path_lower = ? AND start_line = 0 AND end_line = 0 AND content_digest = ?
                    LIMIT 1
                    """,
                    (clean_scope, sec_rel.lower(), sec_digest),
                ).fetchone()
                if already_seen is not None:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO external_section_injections (
                        scope_id, sec_rel_lower, sec_rel, content_digest, delivered, queued_at
                    )
                    VALUES (?, ?, ?, ?, 0, ?)
                    """,
                    (clean_scope, sec_rel.lower(), sec_rel, sec_digest, now),
                )

    return text is not None


# Signature: `(scope_id: str, project_root: Path, db_path: Optional[Path]) -> Optional[str]`
def consume_undelivered_section_injections(
    scope_id: str,
    project_root: Path = PROJECT_ROOT,
    db_path: Optional[Path] = None,
) -> Optional[str]:
    """Drain queued `Section Instructions.md` injections once per scope/hash and mark them seen in `external_seen_rules`."""
    clean_scope = (scope_id or "").strip()
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not clean_scope or not target_db.exists():
        return None

    vault_root = (Path(project_root).resolve() / "Vault").resolve()
    now = time.time()
    blocks: List[str] = []

    with _connect(target_db) as conn:
        pending_rows = conn.execute(
            """
            SELECT sec_rel_lower, sec_rel, content_digest
            FROM external_section_injections
            WHERE scope_id = ? AND delivered = 0
            ORDER BY queued_at ASC, sec_rel ASC
            """,
            (clean_scope,),
        ).fetchall()
        if not pending_rows:
            return None

        for row in pending_rows:
            sec_rel_lower = str(row["sec_rel_lower"])
            sec_rel = str(row["sec_rel"])
            queued_digest = str(row["content_digest"])

            # Mark the queued row delivered upfront so deleted or superseded rows never retry forever.
            conn.execute(
                """
                UPDATE external_section_injections
                SET delivered = 1
                WHERE scope_id = ? AND sec_rel_lower = ? AND content_digest = ?
                """,
                (clean_scope, sec_rel_lower, queued_digest),
            )

            live_text = _read_effective_vault_text(f"Vault/{sec_rel}", vault_root / sec_rel, conn)
            if live_text is None:
                continue
            live_digest = _digest_text(live_text)

            # Parallel-batch suppression: skip if the agent already read this exact version in full before `PreInvocation`.
            already_seen = conn.execute(
                """
                SELECT 1 FROM external_seen_rules
                WHERE scope_id = ? AND rel_path_lower = ? AND start_line = 0 AND end_line = 0 AND content_digest = ?
                LIMIT 1
                """,
                (clean_scope, sec_rel_lower, live_digest),
            ).fetchone()
            if already_seen is not None:
                conn.execute(
                    """
                    INSERT INTO external_section_injections (
                        scope_id, sec_rel_lower, sec_rel, content_digest, delivered, queued_at
                    )
                    VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(scope_id, sec_rel_lower, content_digest)
                    DO UPDATE SET delivered = 1
                    """,
                    (clean_scope, sec_rel_lower, sec_rel, live_digest, now),
                )
                continue

            # Skip if this exact live digest was already delivered earlier in the same batch.
            already_delivered = conn.execute(
                """
                SELECT 1 FROM external_section_injections
                WHERE scope_id = ? AND sec_rel_lower = ? AND content_digest = ? AND delivered = 1
                LIMIT 1
                """,
                (clean_scope, sec_rel_lower, live_digest),
            ).fetchone()
            if already_delivered is not None and live_digest != queued_digest:
                continue

            # Record full read in `external_seen_rules` so follow-up MCP writes pass `instruction_guard` on Try 1.
            conn.execute(
                """
                INSERT INTO external_seen_rules (
                    scope_id, rel_path_lower, rel_path, start_line, end_line, content_digest, seen_at
                )
                VALUES (?, ?, ?, 0, 0, ?, ?)
                ON CONFLICT(scope_id, rel_path_lower, start_line, end_line, content_digest)
                DO UPDATE SET
                    rel_path = excluded.rel_path,
                    seen_at = excluded.seen_at
                """,
                (clean_scope, sec_rel_lower, sec_rel, live_digest, now),
            )
            conn.execute(
                """
                INSERT INTO external_section_injections (
                    scope_id, sec_rel_lower, sec_rel, content_digest, delivered, queued_at
                )
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(scope_id, sec_rel_lower, content_digest)
                DO UPDATE SET delivered = 1
                """,
                (clean_scope, sec_rel_lower, sec_rel, live_digest, now),
            )
            blocks.append(f"### Section Instructions: `Vault/{sec_rel}`\n{live_text.strip()}")

    if not blocks:
        return None

    header = (
        f"{AUTO_HYDRATED_SECTION_MARKER}\n"
        "The following governing `Section Instructions.md` file(s) apply to Vault note(s) you just read. "
        "Obey them before advising, planning, or editing in this section."
    )
    return header + "\n\n" + "\n\n".join(blocks)


# Signature: `(scope_id: str, db_path: Optional[Path]) -> List[Dict[str, Any]]`
def get_external_seen_reads(
    scope_id: str,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Return recorded external `Vault/` reads for `scope_id`, ordered oldest-first."""
    clean_scope = (scope_id or "").strip()
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not clean_scope or not target_db.exists():
        return []

    with _connect(target_db) as conn:
        rows = conn.execute(
            """
            SELECT scope_id, rel_path_lower, rel_path, start_line, end_line, content_digest, seen_at
            FROM external_seen_rules
            WHERE scope_id = ?
            ORDER BY seen_at ASC
            """,
            (clean_scope,),
        ).fetchall()
        return [dict(r) for r in rows]


# Signature: `(scope_or_prefix: Optional[str], db_path: Optional[Path]) -> None`
def clear_external_seen_reads(
    scope_or_prefix: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> None:
    """Clear external seen-read records globally (`None`) or for a scope and its `:subagent-*` children."""
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not target_db.exists():
        return

    with _connect(target_db) as conn:
        if scope_or_prefix is None:
            conn.execute("DELETE FROM external_seen_rules")
            conn.execute("DELETE FROM external_section_injections")
            return
        prefix = scope_or_prefix.strip()
        if not prefix:
            return
        conn.execute(
            "DELETE FROM external_seen_rules WHERE scope_id = ? OR scope_id LIKE ?",
            (prefix, f"{prefix}:%"),
        )
        conn.execute(
            "DELETE FROM external_section_injections WHERE scope_id = ? OR scope_id LIKE ?",
            (prefix, f"{prefix}:%"),
        )


# Signature: `(raw_path: str, start_line: Optional[int], end_line: Optional[int], byte_offset: Optional[int], harness: str, ...) -> Optional[str]`
def build_pending_read_overlay(
    raw_path: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    byte_offset: Optional[int] = None,
    harness: str = "external",
    project_root: Path = PROJECT_ROOT,
    cwd: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Optional[str]:
    """Return an HITL-aware `overwriteResult` string if `raw_path` has a pending `hitl.db` transaction."""
    in_vault, vault_rel, _ = resolve_vault_target(raw_path, project_root=project_root, cwd=cwd)
    if not in_vault or not vault_rel or vault_rel == "Vault":
        return None

    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not target_db.exists():
        return None

    with _connect(target_db) as conn:
        pending_tx = _get_pending_tx_for_vault_path(conn, vault_rel)

    if pending_tx is None:
        return None

    tx_id = pending_tx.get("id")
    target_name = str(pending_tx.get("target_file") or vault_rel)
    action_type = str(pending_tx.get("action_type") or "modify")

    if action_type in ("delete", "delete_file"):
        orig_text = pending_tx.get("original_content") or ""
        return (
            f"[STAGED FOR DELETION IN HITL QUEUE (Tx #{tx_id} on `{target_name}`) — "
            f"Awaiting human approval]\n\n"
            f"--- {target_name} (Content prior to proposed deletion) ---\n{orig_text}"
        )

    proposed_content = pending_tx.get("proposed_content")
    if proposed_content is None:
        return None

    staged_text = str(proposed_content)
    lines = staged_text.splitlines()
    total_lines = len(lines)

    if action_type in ("move", "move_file"):
        dest_name = pending_tx.get("destination_file") or "unknown"
        banner = (
            f"[STAGED TO MOVE IN HITL QUEUE (Tx #{tx_id}: `{target_name}` → `{dest_name}`) — "
            f"Showing cumulative pending content awaiting human approval]"
        )
    else:
        banner = (
            f"[STAGED IN HITL QUEUE (Tx #{tx_id} on `{target_name}`) — "
            f"Showing cumulative pending content awaiting human approval]"
        )

    if total_lines == 0:
        return f"{banner}\nShowing lines 0-0 of 0\n"

    s_1idx = max(1, int(start_line)) if start_line is not None else 1
    e_1idx = min(total_lines, max(s_1idx, int(end_line))) if end_line is not None else total_lines

    if s_1idx > total_lines:
        return f"{banner}\nShowing lines {s_1idx}-{e_1idx} of {total_lines} (requested range past EOF)\n"

    numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(s_1idx, e_1idx + 1))
    encoded = numbered.encode("utf-8")
    total_b = len(encoded)
    should_paginate = byte_offset is not None or (
        (harness or "").strip().lower() == "antigravity" and total_b > ANTIGRAVITY_READ_BYTE_LIMIT
    )
    if should_paginate:
        eff_offset = max(0, int(byte_offset or 0))
        if eff_offset >= total_b:
            return (
                f"{banner}\nPartial staged read (lines {s_1idx}-{e_1idx} of {total_lines}). "
                f"ByteOffset={eff_offset} is past end ({total_b} bytes).\n"
            )
        end_b = min(total_b, eff_offset + ANTIGRAVITY_READ_BYTE_LIMIT)
        # Back up across UTF-8 continuation bytes (`10xxxxxx`) so multibyte characters never split mid-codepoint.
        while end_b < total_b and end_b > eff_offset and (encoded[end_b] & 0xC0) == 0x80:
            end_b -= 1
        chunk_text = encoded[eff_offset:end_b].decode("utf-8", errors="ignore")
        if eff_offset > 0 or end_b < total_b:
            cont_hint = f"; call again with ByteOffset={end_b} to continue." if end_b < total_b else "."
            return (
                f"{banner}\nPartial staged read (lines {s_1idx}-{e_1idx} of {total_lines}). "
                f"Showing bytes {eff_offset}-{end_b} of {total_b}{cont_hint}\n{chunk_text}"
            )
    return f"{banner}\nShowing lines {s_1idx}-{e_1idx} of {total_lines}\n{numbered}"


# Signature: `(conversation_id: str, db_path: Optional[Path], max_items: int) -> Optional[str]`
def consume_undelivered_outcomes(
    conversation_id: str,
    db_path: Optional[Path] = None,
    max_items: int = 25,
) -> Optional[str]:
    """Fetch, format, and mark delivered any unread `hitl_outcomes` for `conversation_id`."""
    clean_conv = (conversation_id or "").strip()
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not clean_conv or not target_db.exists():
        return None

    safe_limit = max(1, min(int(max_items), 100))
    with _connect(target_db) as conn:
        try:
            # Query `safe_limit + 1` so we know whether to append the "+N more" footer without counting everything.
            rows = conn.execute(
                """
                SELECT * FROM hitl_outcomes
                WHERE conversation_id = ? AND delivered_at IS NULL
                ORDER BY id ASC
                LIMIT ?
                """,
                (clean_conv, safe_limit + 1),
            ).fetchall()
        except sqlite3.OperationalError:
            return None

        if not rows:
            return None

        all_rows = [dict(r) for r in rows]
        shown = all_rows[:safe_limit]
        shown_ids = [int(item["id"]) for item in shown]
        placeholders = ",".join("?" for _ in shown_ids)
        conn.execute(
            f"""
            UPDATE hitl_outcomes
            SET delivered_at = CURRENT_TIMESTAMP, delivered_run_id = 'external_adapter'
            WHERE delivered_at IS NULL AND id IN ({placeholders})
            """,
            tuple(shown_ids),
        )

    lines: List[str] = ["[HITL Outcomes Since Last Turn]"]
    for item in shown:
        tx_id = item.get("tx_id")
        outcome = str(item.get("outcome") or "unknown").upper()
        action = str(item.get("action_type") or "modify")
        target = str(item.get("target_file") or "")
        dest = item.get("destination_file")
        path_label = f"`{target}` -> `{dest}`" if dest else f"`{target}`"
        forced_tag = " (forced)" if item.get("forced") else ""
        detail = (item.get("detail") or "").strip()
        if detail and len(detail) > 280:
            detail = detail[:277].rstrip() + "..."
        detail_suffix = f" — {detail}" if detail else ""
        lines.append(f"- Ticket #{tx_id} [{outcome}{forced_tag}] ({action}) {path_label}{detail_suffix}")

    if len(all_rows) > len(shown):
        lines.append("- ... and more outcome(s). Call `get_hitl_outcomes` to inspect all.")

    lines.append(
        "Note: Only APPROVED changes landed on disk. Do not assume REJECTED, ROLLED_BACK, STALE_BASE, or REBASE_CONFLICT edits took effect; respect any rejection reasons above."
    )
    return "\n".join(lines)
