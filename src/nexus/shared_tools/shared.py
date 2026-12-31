"""
shared.py — Canonical Unified @tool Registry for NexusAgent and the Nexus MCP Server.
Defines every typed Nexus capability once (Vault navigation, surgical HITL file edits,
capture-cached web/YouTube/email readers, Gmail mutations, Google Calendar, Google Contacts, Chrome Browser
Bridge, Tavily search, Telegram notifications, media transcription, resume compiler,
Android ADB ingestion, conversation export, and branch spawning).
"""
import contextlib
import contextvars
import hashlib
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from langchain_core.tools import tool

from nexus.core.constants import PROJECT_ROOT, VAULT_PATH

# Thread-safe ledger of Chrome `tab_id` handles explicitly opened by `open_browser_tabs` in this process.
# Guards `read_browser_tabs(navigate_url=...)` against hijacking pre-existing user tabs unless explicitly authorized.
_AGENT_OPENED_TAB_IDS_LOCK = threading.Lock()
_AGENT_OPENED_TAB_IDS: set[int] = set()


# ContextVar mapping `rel_vault_path_lower -> (sha256_hex, line_count)` for full files pre-hydrated into an active subagent.
# Prevents ReAct loops from re-reading multi-thousand-token notes that are already verbatim in `# Pre-Hydrated Disk Context`,
# while letting reads pass through immediately if the file was modified in HITL (changing its SHA-256) or sliced.
_prehydrated_subagent_digests: contextvars.ContextVar[Optional[Dict[str, tuple[str, int]]]] = contextvars.ContextVar(
    "_prehydrated_subagent_digests",
    default=None,
)


def set_prehydrated_subagent_digests(
    digests: Dict[str, tuple[str, int]],
) -> contextvars.Token[Optional[Dict[str, tuple[str, int]]]]:
    """Bind full pre-hydrated file SHA-256 digests to the active subagent execution context."""
    return _prehydrated_subagent_digests.set(dict(digests))


def reset_prehydrated_subagent_digests(
    token: contextvars.Token[Optional[Dict[str, tuple[str, int]]]],
) -> None:
    """Restore the previous pre-hydrated digest map when a subagent exits."""
    _prehydrated_subagent_digests.reset(token)


# ── 1. Vault Directory & Navigation Tools ────────────────────────────────────

# Media extensions refused by `read_file` with a pointer to dedicated audio/video tools.
_MEDIA_AUDIO_VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".mp4", ".wav", ".m4a"})

# Denied extensions/filenames inside `logs/` so agents never read live SQLite DBs, lockfiles, or poller state.
_DENIED_LOGS_EXTENSIONS: frozenset[str] = frozenset({".db", ".sqlite", ".sqlite3", ".lock"})
_DENIED_LOGS_FILENAMES: frozenset[str] = frozenset({"telegram_state.json"})


def _is_denied_logs_entry(path_obj: Path, rel_parts: tuple[str, ...] | list[str]) -> Optional[str]:
    """Return a refusal reason if a `logs/` entry matches the sensitive/live-state deny list, else None."""
    if any(seg.startswith(".") for seg in rel_parts):
        return "hidden dotfile/dotdir entries are denied"
    low_name = path_obj.name.lower()
    if low_name in _DENIED_LOGS_FILENAMES:
        return f"'{path_obj.name}' is protected runtime state"
    if low_name.endswith(("-wal", "-shm")):
        return "SQLite WAL/SHM sidecar files are denied"
    if path_obj.suffix.lower() in _DENIED_LOGS_EXTENSIONS:
        return f"extension '{path_obj.suffix.lower()}' is denied (live database/lock file)"
    return None


def _get_logs_root() -> Path:
    """Return the resolved `PROJECT_ROOT / 'logs'` directory dynamically so tests can monkeypatch `PROJECT_ROOT`."""
    return (PROJECT_ROOT / "logs").resolve()


def _list_logs_directory_tree(clean_path: str, max_depth: int, max_entries: int = 300) -> str:
    """List a read-only directory tree under `PROJECT_ROOT / 'logs'`, filtering out denied live-state files."""
    logs_root = _get_logs_root()
    norm = clean_path.replace("\\", "/").strip("/")
    rel_sub = norm[len("logs") :].strip("/") if norm.lower().startswith("logs") else ""
    parts = [seg for seg in rel_sub.split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in parts):
        return f"Error: Refusing to traverse outside `logs/`: '{clean_path}'"
    target = logs_root
    for seg in parts:
        target = target / seg
        if target.is_symlink():
            return f"Error: Refusing symlink path inside `logs/`: '{clean_path}'"
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(logs_root):
        return f"Error: Refusing to access path outside `logs/`: '{clean_path}'"
    if not target_resolved.exists():
        return f"Error: Directory not found under `logs/`: '{clean_path}'"
    if not target_resolved.is_dir():
        return f"Error: Path under `logs/` is a file, not a directory: '{clean_path}'"

    display_root = f"logs/{rel_sub}" if rel_sub else "logs"
    lines: List[str] = [f"📁 {display_root}/ (read-only)"]
    shown = 0
    total_seen = 0

    def _walk(curr: Path, depth: int, prefix: str) -> None:
        nonlocal shown, total_seen
        try:
            children = sorted(curr.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for child in children:
            try:
                if child.is_symlink():
                    continue
                rel_c = child.relative_to(logs_root)
            except ValueError:
                continue
            if _is_denied_logs_entry(child, rel_c.parts) is not None:
                continue
            total_seen += 1
            if shown < max_entries:
                shown += 1
                if child.is_dir():
                    lines.append(f"{prefix}├── {child.name}/")
                    if depth < max_depth:
                        _walk(child, depth + 1, prefix + "│   ")
                else:
                    lines.append(f"{prefix}├── {child.name}")
            elif child.is_dir() and depth < max_depth:
                _walk(child, depth + 1, prefix + "│   ")

    _walk(target_resolved, 1, "")
    if total_seen > max_entries:
        lines.append(f"... (+{total_seen - max_entries} more entries truncated — pass a narrower `logs/<subdir>` path or smaller `max_depth`)")
    return "\n".join(lines)


# Optional[str] / Optional[int] allow calling with no path to inspect the Vault root, or a section path + depth cap.
@tool
def get_directory_structure(
    path: Optional[str] = None,
    max_depth: Optional[int] = None,
) -> str:
    """List Vault folders (when `path` omitted), root files (`path=""`), a section tree, or read-only `logs/`.

    Args:
        path: Optional Vault-relative folder path (e.g. "3. Operations/3.1. Career Strategy & Revenue") or `"logs/..."`.
        max_depth: Optional folder depth cap (defaults to 1 for Vault root aliases, 2 for subfolders; pass 3+ for deeper trees).
    """
    from nexus.shared_tools.vault_reader import get_directory_tree

    # Clamp explicit max_depth >= 1 so invalid inputs never yield empty or unbounded traversals.
    clamped_depth = max(1, int(max_depth)) if max_depth is not None else None

    # If path is omitted, show folders only for fast orientation; root aliases list depth-1 files + folders only.
    if path is None:
        return get_directory_tree(path=None, show_files=False, max_depth=clamped_depth)
    clean_path = path.strip()
    norm_low = clean_path.replace("\\", "/").strip("/").lower()
    if norm_low == "logs" or norm_low.startswith("logs/"):
        return _list_logs_directory_tree(clean_path, max_depth=clamped_depth if clamped_depth is not None else 2)
    if clean_path in ("", ".", "/", "Vault", "Vault/"):
        return get_directory_tree(path=None, show_files=True, max_depth=clamped_depth if clamped_depth is not None else 1)
    # Default non-root subfolder scans to depth 2 so deep Archive/YYYY trees collapse inline unless caller passes max_depth >= 3.
    effective_depth = clamped_depth if clamped_depth is not None else 2
    return get_directory_tree(path=path, show_files=True, max_depth=effective_depth)


# ── 2. Vault File Reading & Search Tools ─────────────────────────────────────

def _format_missing_cache_keys_hint(conversation_id: str) -> str:
    """Formats valid `cache://...` external captures and `cache://chat/...` draft block handles."""
    from nexus.core.conversation_cache import list_captures, list_chat_blocks

    entries = list_captures(conversation_id)
    chat_blocks = list_chat_blocks(conversation_id, limit=10)
    if not entries and not chat_blocks:
        return f"No external captures or chat draft blocks are currently cached in conversation `{conversation_id}`."
    bullets = []
    for item in entries:
        url_note = f" ({item['source_url']})" if item.get("source_url") else ""
        bullets.append(f"- `{item['cache_key']}` — {item['title']}{url_note}")
    for blk in chat_blocks:
        bullets.append(f"- `{blk['cache_key']}` — {blk['title']} (chat {blk['role']}, {blk['char_count']:,} chars)")
    return f"Valid cached keys in conversation `{conversation_id}`:\n" + "\n".join(bullets)


def _format_cached_capture_for_read(
    capture: dict,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    apply_default_cap: bool = True,
) -> str:
    """Formats a per-conversation cached external capture for `read_file` with line slicing and default unbounded caps."""
    cache_key = capture["cache_key"]
    short_key = cache_key[len("cache://") :] if cache_key.startswith("cache://") else cache_key
    title = capture.get("title") or cache_key
    src_type = capture.get("source_type") or "capture"
    char_count = int(capture.get("char_count") or len(capture.get("content") or ""))
    src_url = capture.get("source_url")
    url_part = f" | URL: {src_url}" if src_url else ""
    banner = (
        f"[CONVERSATION CACHE CAPTURE (`{cache_key}`) — {title} | {src_type} | "
        f"{char_count:,} chars{url_part}]\n"
        f"*(Embed verbatim in `create_file` / `modify_file` via `{{{{cache:{short_key}}}}}`)*\n\n"
    )
    body = capture.get("content") or ""
    lines = body.splitlines()
    total_lines = len(lines)
    s_idx = max(0, (start_line or 1) - 1) if start_line is not None else 0
    was_truncated = False
    selected_override: Optional[List[str]] = None
    if end_line is not None and apply_default_cap and total_lines > 0:
        from nexus.core.config import EngineSettings
        from nexus.shared_tools.vault_reader import compute_explicit_read_slice

        cfg = EngineSettings()
        selected_override, e_idx, was_truncated = compute_explicit_read_slice(
            lines,
            s_idx,
            end_line,
            max_chars=max(500, int(cfg.nexus_read_file_explicit_max_chars or 24_000)),
        )
    elif end_line is not None:
        e_idx = min(total_lines, max(s_idx, end_line))
    elif apply_default_cap and total_lines > 0:
        from nexus.core.config import EngineSettings
        from nexus.shared_tools.vault_reader import compute_unbounded_read_end_idx

        cfg = EngineSettings()
        e_idx, was_truncated = compute_unbounded_read_end_idx(
            lines,
            s_idx,
            max_lines=max(1, int(cfg.nexus_read_file_default_max_lines or 250)),
            max_chars=max(500, int(cfg.nexus_read_file_default_max_chars or 14_000)),
        )
    else:
        e_idx = total_lines

    if start_line is not None or end_line is not None or was_truncated:
        eff_lines = selected_override if selected_override is not None else lines[s_idx:e_idx]
        sliced = "\n".join(f"{s_idx + idx + 1}: {ln}" for idx, ln in enumerate(eff_lines))
        footer = ""
        if was_truncated:
            from nexus.shared_tools.vault_reader import format_heading_outline

            outline = format_heading_outline(body)
            outline_block = f"\n{outline}" if outline else ""
            footer = (
                f"\n\n[Truncated: showing lines {s_idx + 1}–{e_idx} of {total_lines} "
                f"({len(sliced):,} of {len(body):,} chars). "
                f"Use `read_file(\"{cache_key}\", start_line={e_idx + 1}, end_line=...)` to inspect specific sections, "
                f"or embed full capture via `{{{{cache:{short_key}}}}}`.]"
                f"{outline_block}"
            )
        return f"{banner}--- {cache_key} (Lines {s_idx + 1}-{e_idx} of {total_lines}) ---\n{sliced}{footer}"
    return f"{banner}{body}"


# Document, log, and image extensions permitted for read-only inspection inside `logs/`.
_READABLE_LOGS_EXTENSIONS: frozenset[str] = frozenset({
    ".pdf", ".docx", ".xlsx", ".csv", ".tsv", ".txt", ".md", ".log", ".json", ".ics", ".eml",
    ".jpg", ".jpeg", ".png", ".webp", ".gif",
})


# Resolve strictly read-only paths inside `PROJECT_ROOT / "logs"` (generalized from `email_attachments/`).
# Returns `(resolved_path, None)` when allowed, `(None, error_msg)` when explicitly targeting `logs/`
# with traversal/symlink/deny-list/unsupported extension/missing file, or `(None, None)` for non-logs paths.
def _resolve_allowlisted_logs_path(file_path: str) -> tuple[Optional[Path], Optional[str]]:
    """Allow strictly read-only access to non-sensitive documents, logs, and images under `logs/`."""
    clean = (file_path or "").strip()
    if not clean:
        return None, None

    logs_root = _get_logs_root()
    raw_norm = clean.replace("\\", "/")
    rel_part: Optional[str] = None

    if raw_norm.lower().startswith("logs/"):
        rel_part = raw_norm[len("logs/") :]
    elif raw_norm.lower() == "logs":
        return None, "Error: Specify a file path inside `logs/`, not the root folder. Use `get_directory_structure(\"logs\")` to browse."
    else:
        logs_root_posix = logs_root.as_posix()
        # Case-insensitive prefix match handles Windows drive-letter casing (`C:/` vs `c:/`).
        if raw_norm.lower().startswith(logs_root_posix.lower() + "/"):
            rel_part = raw_norm[len(logs_root_posix) + 1 :]
        else:
            return None, None

    parts = [seg for seg in rel_part.split("/") if seg not in ("", ".")]
    if not parts or any(seg == ".." for seg in parts):
        return None, f"Error: Refusing to access path outside allowlisted `logs/` directory: '{file_path}'"

    # Walk components checking symlinks before `.resolve()` so symlinks inside `logs/` cannot escape.
    walk = logs_root
    for seg in parts:
        walk = walk / seg
        if walk.is_symlink():
            return None, f"Error: Refusing symlink path inside `logs/`: '{file_path}'"

    resolved = walk.resolve()
    if not resolved.is_relative_to(logs_root) or resolved == logs_root:
        return None, f"Error: Refusing to access path outside allowlisted `logs/` directory: '{file_path}'"

    deny_reason = _is_denied_logs_entry(resolved, parts)
    if deny_reason is not None:
        return None, f"Error: Refusing to read '{file_path}' from `logs/` ({deny_reason})."

    if not resolved.exists() or not resolved.is_file():
        return None, f"Error: File not found inside `logs/`: '{file_path}'"

    ext = resolved.suffix.lower()
    if ext in _MEDIA_AUDIO_VIDEO_EXTENSIONS:
        return None, (
            f"Error: Cannot read binary media file '{ext}' directly from `logs/`: '{file_path}'. "
            "Use `transcribe_media` or `extract_media_audio` instead."
        )
    if ext not in _READABLE_LOGS_EXTENSIONS:
        return None, (
            f"Error: Refusing to read unsupported file extension '{ext or '(none)'}' "
            f"from `logs/`: '{file_path}'"
        )
    return resolved, None


# Pure-Python shared helper used by both `@tool read_file` and `spawn_subagent(context_files=...)`
# so HITL staged-edit overlays, disk reads, and per-conversation `cache://` captures share one canonical path.
def read_vault_file_with_hitl_overlay(
    file_path: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    start_page: Optional[int] = None,
    end_page: Optional[int] = None,
    record_seen: bool = True,
    apply_default_cap: bool = True,
    inject_section_instructions: bool = True,
) -> str:
    """Resolve and read a Vault note (with HITL overlays), staged email attachment, or `cache://` capture."""
    from nexus.core.config import EngineSettings
    from nexus.core.conversation_cache import (
        format_captures_manifest,
        format_chat_blocks_manifest,
        get_active_conversation_id,
        get_capture,
        is_cache_ref,
    )
    from nexus.core.hitl_queue import get_pending_for_file
    from nexus.core.instruction_guard import (
        collect_on_read_section_instructions,
        record_read_instructions,
    )
    from nexus.shared_tools.vault_reader import (
        BINARY_DOCUMENT_EXTENSIONS,
        _format_extracted_document_output,
        _read_office_content,
        _read_pdf_content,
        compute_unbounded_read_end_idx,
        extract_frontmatter_description,
        format_heading_outline,
        format_partial_read_context,
        read_note_content,
        resolve_vault_note_path,
    )

    # Appends unread ancestor `Section Instructions.md` once per scope/hash after recording the target read.
    def _append_section_instructions(body: str, rel_vault_path: str) -> str:
        if not (record_seen and inject_section_instructions) or not rel_vault_path:
            return body
        sec_block = collect_on_read_section_instructions(rel_vault_path, vault_path=VAULT_PATH)
        if not sec_block:
            return body
        return f"{body}\n\n{sec_block}"

    cleaned_ref = (file_path or "").strip()
    # 0. Support per-conversation external capture & chat-draft lookups (`cache://`, `cache://chat`, `cache://<key>`, or cached URLs)
    if cleaned_ref.lower().rstrip("/") in ("cache:", "cache://", "cache://list", "cache://*"):
        return format_captures_manifest(get_active_conversation_id())
    if cleaned_ref.lower().rstrip("/") in ("cache://chat", "cache://chat/list", "cache://chat/*"):
        return format_chat_blocks_manifest(get_active_conversation_id())

    if is_cache_ref(cleaned_ref) or cleaned_ref.lower().startswith(("http://", "https://")):
        active_convo = get_active_conversation_id()
        capture = get_capture(active_convo, cleaned_ref)
        if capture is not None:
            return _format_cached_capture_for_read(
                capture,
                start_line=start_line,
                end_line=end_line,
                apply_default_cap=apply_default_cap,
            )
        hint = _format_missing_cache_keys_hint(active_convo)
        return (
            f"Error: Cached capture `{cleaned_ref}` was not found in conversation `{active_convo}`.\n\n"
            f"{hint}"
        )

    # 0b. Read-only access to non-sensitive documents, logs, and images under `logs/` (never touches Vault/HITL).
    logs_path, logs_err = _resolve_allowlisted_logs_path(cleaned_ref)
    if logs_err is not None:
        return logs_err
    if logs_path is not None:
        from nexus.core.image_attachments import IMAGE_EXTENSIONS, format_image_marker

        logs_root = _get_logs_root()
        rel_logs = Path("logs") / logs_path.relative_to(logs_root)
        logs_ext = logs_path.suffix.lower()
        if logs_ext in IMAGE_EXTENSIONS:
            return format_image_marker(logs_path, str(rel_logs))
        if logs_ext == ".pdf":
            return _read_pdf_content(
                logs_path,
                rel_path=rel_logs,
                start_page=start_page,
                end_page=end_page,
                start_line=start_line,
                end_line=end_line,
            )
        if logs_ext in (".xlsx", ".docx"):
            return _read_office_content(
                logs_path,
                rel_path=rel_logs,
                kind=logs_ext[1:],
                start_line=start_line,
                end_line=end_line,
                apply_default_cap=apply_default_cap,
                header_prefix="Logs File (read-only)",
            )
        try:
            raw_logs_text = logs_path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return f"Error reading logs file {rel_logs}: {exc}"
        return _format_extracted_document_output(
            rel_path=rel_logs,
            extracted_text=raw_logs_text,
            start_line=start_line,
            end_line=end_line,
            apply_default_cap=apply_default_cap,
            header_prefix="Logs File (read-only)",
        )

    # 1. Check if this file has a pending transaction in the HITL queue (`hitl.db`).
    # First resolve on disk if it exists so short filenames ("Plan.md") map to their canonical `Vault/...` path.
    resolved_path, err = resolve_vault_note_path(file_path)
    if err and ("outside the Vault" in err or "cannot be empty" in err):
        return err

    # Route Vault images straight to a nonce-authenticated visual inspection marker (skip HITL overlay / UTF-8 read).
    if resolved_path is not None:
        from nexus.core.image_attachments import IMAGE_EXTENSIONS, format_image_marker

        if resolved_path.suffix.lower() in IMAGE_EXTENSIONS:
            try:
                rel_img = resolved_path.relative_to(VAULT_PATH.resolve())
            except ValueError:
                rel_img = resolved_path
            return format_image_marker(resolved_path, str(rel_img))

    lookup_target = (
        f"Vault/{str(resolved_path.relative_to(VAULT_PATH.resolve())).replace(chr(92), '/')}"
        if resolved_path is not None
        else file_path
    )
    pending_tx = get_pending_for_file(lookup_target)
    if pending_tx and pending_tx.get("proposed_content") is not None:
        staged_text: str = pending_tx["proposed_content"]
        tx_id = pending_tx.get("id")
        target_name = pending_tx.get("target_file", lookup_target)
        norm_target_rel = target_name.replace("\\", "/")
        if norm_target_rel.startswith("Vault/"):
            norm_target_rel = norm_target_rel[len("Vault/") :]
        action_type = pending_tx.get("action_type", "")

        # Branch on staged action type to display high-signal context
        if action_type in ("delete", "delete_file"):
            orig_text = pending_tx.get("original_content") or ""
            banner = (
                f"[STAGED FOR DELETION IN HITL QUEUE (Tx #{tx_id} on `{target_name}`) — "
                f"Awaiting human approval]\n\n"
            )
            return f"{banner}--- {target_name} (Content prior to proposed deletion) ---\n{orig_text}"

        is_unbounded = end_line is None
        desc_text = extract_frontmatter_description(staged_text) if is_unbounded else None
        desc_banner = f"[Description: {desc_text}]\n" if desc_text else ""

        lines = staged_text.splitlines()
        total_lines = len(lines)
        s_idx = max(0, (start_line or 1) - 1) if start_line is not None else 0
        was_truncated = False
        selected_override: Optional[List[str]] = None
        if end_line is not None and apply_default_cap and total_lines > 0:
            from nexus.shared_tools.vault_reader import compute_explicit_read_slice

            cfg = EngineSettings()
            selected_override, e_idx, was_truncated = compute_explicit_read_slice(
                lines,
                s_idx,
                end_line,
                max_chars=max(500, int(cfg.nexus_read_file_explicit_max_chars or 24_000)),
            )
        elif end_line is not None:
            e_idx = min(total_lines, end_line)
        elif apply_default_cap and total_lines > 0:
            cfg = EngineSettings()
            e_idx, was_truncated = compute_unbounded_read_end_idx(
                lines,
                s_idx,
                max_lines=max(1, int(cfg.nexus_read_file_default_max_lines or 250)),
                max_chars=max(500, int(cfg.nexus_read_file_default_max_chars or 14_000)),
            )
        else:
            e_idx = total_lines

        def _slice_staged_text() -> str:
            eff_lines = selected_override if selected_override is not None else lines[s_idx:e_idx]
            return "\n".join(f"{s_idx + idx + 1}: {ln}" for idx, ln in enumerate(eff_lines))

        eff_seen_start = (s_idx + 1) if (start_line is not None or was_truncated) else None
        eff_seen_end = e_idx if (end_line is not None or was_truncated) else None
        if record_seen:
            record_read_instructions(
                norm_target_rel,
                staged_text,
                start_line=eff_seen_start,
                end_line=eff_seen_end,
            )

        def _format_staged_truncation_footer(shown_chars: int) -> str:
            if not was_truncated:
                return ""
            outline = format_heading_outline(staged_text)
            outline_block = f"\n{outline}" if outline else ""
            return (
                f"\n\n[Truncated: showing lines {s_idx + 1}–{e_idx} of {total_lines} "
                f"({shown_chars:,} of {len(staged_text):,} chars). "
                f"Use `read_file(\"{norm_target_rel}\", start_line={e_idx + 1}, end_line=...)` or "
                f"`search_vault(keyword=..., path=\"{norm_target_rel}\")` to inspect specific sections.]"
                f"{outline_block}"
            )

        if action_type in ("move", "move_file"):
            dest_name = pending_tx.get("destination_file", "unknown")
            banner = (
                f"[STAGED TO MOVE IN HITL QUEUE (Tx #{tx_id}: `{target_name}` → `{dest_name}`) — "
                f"Showing proposed content awaiting human approval]\n\n"
            )
            if start_line is not None or end_line is not None or was_truncated:
                sliced = _slice_staged_text()
                ctx_banner = format_partial_read_context(staged_text, s_idx + 1, e_idx)
                header_line = f"--- {target_name} → {dest_name} (Lines {s_idx + 1}-{e_idx} of {total_lines}) ---"
                footer = _format_staged_truncation_footer(len(sliced))
                if ctx_banner:
                    return _append_section_instructions(
                        f"{banner}{header_line}\n{desc_banner}{ctx_banner}\n\n{sliced}{footer}",
                        norm_target_rel,
                    )
                return _append_section_instructions(
                    f"{banner}{header_line}\n{desc_banner}{sliced}{footer}",
                    norm_target_rel,
                )
            return _append_section_instructions(
                f"{banner}--- {target_name} → {dest_name} ---\n{desc_banner}{staged_text}",
                norm_target_rel,
            )

        banner = (
            f"[STAGED IN HITL QUEUE (Tx #{tx_id} on `{target_name}`) — "
            f"Showing cumulative pending content awaiting human approval]\n\n"
        )
        if start_line is not None or end_line is not None or was_truncated:
            sliced = _slice_staged_text()
            ctx_banner = format_partial_read_context(staged_text, s_idx + 1, e_idx)
            header_line = f"--- {target_name} (Lines {s_idx + 1}-{e_idx} of {total_lines}) ---"
            footer = _format_staged_truncation_footer(len(sliced))
            if ctx_banner:
                return _append_section_instructions(
                    f"{banner}{header_line}\n{desc_banner}{ctx_banner}\n\n{sliced}{footer}",
                    norm_target_rel,
                )
            return _append_section_instructions(
                f"{banner}{header_line}\n{desc_banner}{sliced}{footer}",
                norm_target_rel,
            )
        return _append_section_instructions(
            f"{banner}--- {target_name} ---\n{desc_banner}{staged_text}",
            norm_target_rel,
        )

    # 2. Otherwise read directly from disk
    disk_result = read_note_content(
        note_path=file_path,
        domain_path=None,
        start_line=start_line,
        end_line=end_line,
        start_page=start_page,
        end_page=end_page,
        apply_default_cap=apply_default_cap,
    )
    if (
        resolved_path is not None
        and not disk_result.startswith(("Error", "File not found", "Multiple files found"))
    ):
        rel_vault_path = str(resolved_path.relative_to(VAULT_PATH.resolve())).replace("\\", "/")
        if record_seen and resolved_path.suffix.lower() not in BINARY_DOCUMENT_EXTENSIONS:
            try:
                raw_disk_text = resolved_path.read_text(encoding="utf-8")
                eff_start = start_line
                eff_end = end_line
                if end_line is None and apply_default_cap:
                    raw_lines = raw_disk_text.splitlines()
                    s_0 = max(0, (start_line - 1) if start_line and start_line > 0 else 0)
                    if raw_lines:
                        cfg = EngineSettings()
                        e_0, truncated = compute_unbounded_read_end_idx(
                            raw_lines,
                            s_0,
                            max_lines=max(1, int(cfg.nexus_read_file_default_max_lines or 250)),
                            max_chars=max(500, int(cfg.nexus_read_file_default_max_chars or 14_000)),
                        )
                        if truncated:
                            eff_start = s_0 + 1
                            eff_end = e_0
                record_read_instructions(
                    rel_vault_path,
                    raw_disk_text,
                    start_line=eff_start,
                    end_line=eff_end,
                )
            except (OSError, UnicodeDecodeError):
                pass
        # Inject unread ancestor `Section Instructions.md` for both Markdown/text and PDF reads inside governed sections.
        return _append_section_instructions(disk_result, rel_vault_path)
    return disk_result


# Matches optional line-slice suffixes on `context_files` entries, e.g.:
# - `"2. Health/2.3. Psych/Log.md:1-60"`
# - `"2. Health/2.3. Psych/Log.md:tail:40"` / `"Log.md:head:30"`
# - `"2. Health/2.3. Psych/Log.md:1-60,tail:40"`
_CONTEXT_FILE_SLICE_RE = re.compile(
    r"^(.+?):((?:\d+-\d+|head:\d+|tail:\d+)(?:,(?:\d+-\d+|head:\d+|tail:\d+))*)$",
    re.IGNORECASE,
)


# `raw_ref: str` is a single entry from `spawn_subagent(context_files=[...])`.
# `-> tuple[str, Optional[str]]` returns `(base_vault_ref, slice_spec_or_none)`.
def _split_context_file_slice_spec(raw_ref: str) -> tuple[str, Optional[str]]:
    """Separate an optional `:1-60` / `:tail:40` slice suffix from a Vault note path without touching `cache://` or URLs."""
    low = raw_ref.lower()
    if low.startswith(("cache:", "http://", "https://")):
        return raw_ref, None
    m = _CONTEXT_FILE_SLICE_RE.match(raw_ref.strip())
    if not m:
        return raw_ref, None
    return m.group(1).strip(), m.group(2).strip()


# `slice_spec: str` is a comma-separated list of `A-B`, `head:N`, or `tail:N` selectors; `total_lines: int` is note length.
# `-> List[tuple[int, int]]` returns sorted, coalesced 1-indexed inclusive `(start_line, end_line)` spans.
def _resolve_slice_spec_spans(slice_spec: str, total_lines: int) -> List[tuple[int, int]]:
    """Convert a `1-60,tail:40` slice expression into merged 1-indexed `(start_line, end_line)` spans."""
    if total_lines <= 0:
        return [(1, 1)]
    raw_spans: List[tuple[int, int]] = []
    for token in slice_spec.split(","):
        part = token.strip().lower()
        if not part:
            continue
        if part.startswith("head:"):
            n = max(1, int(part.split(":", 1)[1]))
            raw_spans.append((1, min(total_lines, n)))
        elif part.startswith("tail:"):
            n = max(1, int(part.split(":", 1)[1]))
            raw_spans.append((max(1, total_lines - n + 1), total_lines))
        elif "-" in part:
            s_str, e_str = part.split("-", 1)
            s_val = max(1, int(s_str))
            e_val = min(total_lines, max(s_val, int(e_str)))
            if s_val <= total_lines:
                raw_spans.append((s_val, e_val))
    if not raw_spans:
        return [(1, total_lines)]
    raw_spans.sort(key=lambda sp: (sp[0], sp[1]))
    merged: List[tuple[int, int]] = [raw_spans[0]]
    for s_val, e_val in raw_spans[1:]:
        prev_s, prev_e = merged[-1]
        # Coalesce overlapping or directly adjacent line windows so overlapping `1-60,tail:40` never prints lines twice
        if s_val <= prev_e + 1:
            merged[-1] = (prev_s, max(prev_e, e_val))
        else:
            merged.append((s_val, e_val))
    return merged


# `context_files: Optional[List[str]]` lists Vault paths (with optional `:1-60` / `:tail:40` slices), titles, or `cache://...` captures.
# `task_prompt: Optional[str]` enables deterministic auto-discovery of touched `Section Instructions.md` files.
# `out_full_digests: Optional[Dict[str, tuple[str, int]]]` optionally collects `(sha256, line_count)` for full pre-hydrated Vault notes.
# -> tuple[Optional[str], Optional[str]] returns (prehydrated_markdown, None) on success or (None, fail_fast_error) if any path fails.
def hydrate_subagent_context_files(
    context_files: Optional[List[str]],
    *,
    task_prompt: Optional[str] = None,
    auto_discover_section_instructions: bool = True,
    out_full_digests: Optional[Dict[str, tuple[str, int]]] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Pre-hydrates Vault files (full or line-sliced), auto-discovered `Section Instructions.md`, and `cache://` captures."""
    from nexus.core.conversation_cache import (
        format_captures_manifest,
        format_chat_blocks_manifest,
        get_active_conversation_id,
        get_capture,
        is_cache_ref,
    )
    from nexus.core.hitl_queue import get_pending_for_file
    from nexus.core.instruction_guard import (
        discover_section_instructions_for_subagent,
        read_raw_vault_text_with_hitl,
        record_read_instructions,
    )
    from nexus.shared_tools.vault_reader import (
        BINARY_DOCUMENT_EXTENSIONS,
        find_nearest_directory_and_matches,
        resolve_vault_note_path,
    )

    if not context_files and not (auto_discover_section_instructions and (task_prompt or "").strip()):
        return None, None

    active_convo = get_active_conversation_id()

    # Deduplicate requested paths while preserving caller order so identical files are never injected twice.
    seen_refs: set[str] = set()
    ordered_refs: List[str] = []
    for raw in (context_files or []):
        cleaned = (raw or "").strip()
        key = cleaned.lower()
        if not cleaned:
            ordered_refs.append("")
            continue
        if key not in seen_refs:
            seen_refs.add(key)
            ordered_refs.append(cleaned)

    resolved_sections: List[str] = []
    seen_resolved_labels: set[str] = set()
    failure_blocks: List[str] = []
    resolved_vault_rel_paths: List[str] = []
    # Tuple holds `(rel_label, raw_text, optional_slice_spans)` where `None` spans indicate full-file hydration
    prehydrated_records: List[tuple[str, str, Optional[List[tuple[int, int]]]]] = []

    # Step 1: Resolve explicit `context_files` (with fail-fast diagnostics before any LLM call).
    for ref in ordered_refs:
        if not ref:
            failure_blocks.append("- `<empty string>`: Error: Path cannot be empty.")
            continue

        # Support `cache://` / `cache://chat` manifests and individual `cache://...` keys (or cached URLs) in this conversation
        if ref.lower().rstrip("/") in ("cache:", "cache://", "cache://list", "cache://*"):
            if "cache://" in seen_resolved_labels:
                continue
            seen_resolved_labels.add("cache://")
            resolved_sections.append(
                f"## `cache://` (Conversation Capture Manifest)\n\n{format_captures_manifest(active_convo)}"
            )
            continue
        if ref.lower().rstrip("/") in ("cache://chat", "cache://chat/list", "cache://chat/*"):
            if "cache://chat" in seen_resolved_labels:
                continue
            seen_resolved_labels.add("cache://chat")
            resolved_sections.append(
                f"## `cache://chat` (Chat Draft Blocks Manifest)\n\n{format_chat_blocks_manifest(active_convo)}"
            )
            continue

        if is_cache_ref(ref) or ref.lower().startswith(("http://", "https://")):
            capture = get_capture(active_convo, ref)
            if capture is not None:
                cache_key = capture["cache_key"]
                if cache_key.lower() in seen_resolved_labels:
                    continue
                seen_resolved_labels.add(cache_key.lower())
                short_key = cache_key[len("cache://") :] if cache_key.startswith("cache://") else cache_key
                url_line = f"- **Source URL:** {capture['source_url']}\n" if capture.get("source_url") else ""
                resolved_sections.append(
                    f"## `{cache_key}` — {capture['title']}\n"
                    f"{url_line}"
                    f"- **Embed Verbatim Placeholder:** `{{{{cache:{short_key}}}}}`\n\n"
                    f"{capture['content']}"
                )
                continue

            hint = _format_missing_cache_keys_hint(active_convo)
            failure_blocks.append(f"- `{ref}`: Cached capture not found in conversation `{active_convo}`.\n  {hint}")
            continue

        base_ref, slice_spec = _split_context_file_slice_spec(ref)
        # Support read-only `logs/` documents and images directly inside `spawn_subagent(context_files=[...])`.
        logs_ctx_path, logs_ctx_err = _resolve_allowlisted_logs_path(base_ref)
        if logs_ctx_err is not None:
            failure_blocks.append(f"- `{ref}`: {logs_ctx_err}")
            continue
        if logs_ctx_path is not None:
            rel_logs_label = str(Path("logs") / logs_ctx_path.relative_to(_get_logs_root())).replace("\\", "/")
            if rel_logs_label.lower() in seen_resolved_labels:
                continue
            logs_content = read_vault_file_with_hitl_overlay(
                file_path=base_ref, record_seen=False, apply_default_cap=False
            )
            if logs_content.startswith("Error"):
                failure_blocks.append(f"- `{ref}`: {logs_content}")
                continue
            seen_resolved_labels.add(rel_logs_label.lower())
            resolved_sections.append(f"## `{rel_logs_label}`\n\n{logs_content}")
            continue

        resolved_path, err = resolve_vault_note_path(base_ref)
        if err and ("outside the Vault" in err or "cannot be empty" in err):
            failure_blocks.append(f"- `{ref}`: {err}")
            continue

        if resolved_path is not None:
            rel_label = str(resolved_path.relative_to(VAULT_PATH.resolve())).replace("\\", "/")
            dedup_key = f"{rel_label.lower()}:{slice_spec.lower()}" if slice_spec else rel_label.lower()
            if dedup_key in seen_resolved_labels or rel_label.lower() in seen_resolved_labels:
                continue
            raw_text = read_raw_vault_text_with_hitl(rel_label, vault_path=VAULT_PATH)
            if slice_spec and raw_text is not None and resolved_path.suffix.lower() not in BINARY_DOCUMENT_EXTENSIONS:
                spans = _resolve_slice_spec_spans(slice_spec, len(raw_text.splitlines()))
                slice_chunks = [
                    read_vault_file_with_hitl_overlay(
                        file_path=base_ref,
                        start_line=sp_s,
                        end_line=sp_e,
                        record_seen=False,
                    )
                    for sp_s, sp_e in spans
                ]
                seen_resolved_labels.add(dedup_key)
                resolved_sections.append(f"## `{rel_label}` *(slice `{slice_spec}`)*\n\n" + "\n\n".join(slice_chunks))
                resolved_vault_rel_paths.append(rel_label)
                prehydrated_records.append((rel_label, raw_text, spans))
                continue

            content = read_vault_file_with_hitl_overlay(file_path=base_ref, record_seen=False, apply_default_cap=False)
            if content.startswith("Error reading "):
                failure_blocks.append(f"- `{ref}`: {content}")
                continue
            seen_resolved_labels.add(rel_label.lower())
            resolved_sections.append(f"## `{rel_label}`\n\n{content}")
            resolved_vault_rel_paths.append(rel_label)
            if raw_text is not None:
                prehydrated_records.append((rel_label, raw_text, None))
            continue

        # Allow newly staged HITL `create_file` notes that are not yet committed to disk.
        pending_tx = get_pending_for_file(base_ref)
        if pending_tx and pending_tx.get("proposed_content") is not None:
            rel_label = pending_tx.get("target_file", base_ref)
            norm_rel = rel_label.replace("\\", "/")
            if norm_rel.startswith("Vault/"):
                norm_rel = norm_rel[len("Vault/") :]
            staged_str = str(pending_tx["proposed_content"])
            dedup_key = f"{norm_rel.lower()}:{slice_spec.lower()}" if slice_spec else norm_rel.lower()
            if dedup_key in seen_resolved_labels or norm_rel.lower() in seen_resolved_labels:
                continue
            if slice_spec:
                spans = _resolve_slice_spec_spans(slice_spec, len(staged_str.splitlines()))
                slice_chunks = [
                    read_vault_file_with_hitl_overlay(
                        file_path=base_ref,
                        start_line=sp_s,
                        end_line=sp_e,
                        record_seen=False,
                    )
                    for sp_s, sp_e in spans
                ]
                seen_resolved_labels.add(dedup_key)
                resolved_sections.append(f"## `{rel_label}` *(slice `{slice_spec}`)*\n\n" + "\n\n".join(slice_chunks))
                resolved_vault_rel_paths.append(norm_rel)
                prehydrated_records.append((norm_rel, staged_str, spans))
                continue

            content = read_vault_file_with_hitl_overlay(file_path=base_ref, record_seen=False, apply_default_cap=False)
            seen_resolved_labels.add(rel_label.lower())
            seen_resolved_labels.add(norm_rel.lower())
            resolved_sections.append(f"## `{rel_label}`\n\n{content}")
            resolved_vault_rel_paths.append(norm_rel)
            prehydrated_records.append((norm_rel, staged_str, None))
            continue

        # Fail-fast hallucination catch: surface nearest directory contents and similar filenames on disk.
        msg_lines = [f"- `{ref}`: {err or 'File not found on disk.'}"]
        if not err or "Multiple files found" not in err:
            diag = find_nearest_directory_and_matches(base_ref)
            if diag.get("nearest_dir") and diag.get("directory_listing"):
                msg_lines.append(
                    f"  Actual files in nearest matching directory (`{diag['nearest_dir']}`):\n"
                    f"  ```\n{diag['directory_listing']}\n  ```"
                )
            if diag.get("similar_files"):
                similar_list = ", ".join(f"`{p}`" for p in diag["similar_files"])
                msg_lines.append(f"  Closest matching Vault files on disk: {similar_list}")
        failure_blocks.append("\n".join(msg_lines))

    # Step 2: Fail fast on invalid explicit `context_files` before auto-discovery or ledger writes.
    if failure_blocks:
        error_report = (
            "❌ Fail-Fast Context Hydration Error: One or more `context_files` passed to `spawn_subagent` "
            "could not be resolved on disk or in the conversation cache. Subagent execution aborted before wasting LLM turns.\n\n"
            + "\n\n".join(failure_blocks)
            + "\n\nVerify actual on-disk filenames (`get_directory_structure`) or cached captures (`read_file(\"cache://\")`) and re-invoke `spawn_subagent`."
        )
        return None, error_report

    # Step 3: Auto-discover governing `Section Instructions.md` files from `context_files` and `task_prompt`.
    if auto_discover_section_instructions:
        discovered_sections = discover_section_instructions_for_subagent(
            task_prompt or "",
            resolved_context_rel_paths=resolved_vault_rel_paths,
            vault_path=VAULT_PATH,
        )
        for sec_rel in discovered_sections:
            if sec_rel.lower() in seen_resolved_labels:
                continue
            sec_content = read_vault_file_with_hitl_overlay(file_path=sec_rel, record_seen=False, apply_default_cap=False)
            if sec_content.startswith(("Error", "File not found", "Multiple files found")):
                continue
            seen_resolved_labels.add(sec_rel.lower())
            resolved_sections.append(
                f"## `{sec_rel}` *(Auto-Hydrated Section Instructions)*\n\n{sec_content}"
            )
            raw_sec = read_raw_vault_text_with_hitl(sec_rel, vault_path=VAULT_PATH)
            if raw_sec is not None:
                prehydrated_records.append((sec_rel, raw_sec, None))

    # Step 4: Return None when neither explicit `context_files` nor governed section instructions applied.
    if not resolved_sections:
        return None, None

    # Step 5: Mark pre-hydrated files & section instructions as seen before Turn 1 so Turn-1 writes pass cleanly,
    # and record SHA-256 digests for full (unsliced) files so duplicate subagent `read_file` calls short-circuit.
    for rel_label, raw_text, slice_spans in prehydrated_records:
        if slice_spans is None:
            record_read_instructions(rel_label, raw_text, prehydrated=True)
            if out_full_digests is not None:
                digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
                out_full_digests[rel_label.lower()] = (digest, len(raw_text.splitlines()))
        else:
            for sp_s, sp_e in slice_spans:
                record_read_instructions(
                    rel_label,
                    raw_text,
                    start_line=sp_s,
                    end_line=sp_e,
                    prehydrated=True,
                )

    # Step 6: Assemble the `# Pre-Hydrated Disk Context` block prepended to the subagent's `HumanMessage`.
    prehydrated_block = (
        "# Pre-Hydrated Disk Context\n\n"
        "The following Vault files and/or cached external captures were resolved directly before execution:\n\n"
        + "\n\n---\n\n".join(resolved_sections)
    )
    return prehydrated_block, None


# Optional[int] parameters let the agent inspect specific line ranges of large logs or TOC files without blowing token budget.
# Optional[int] start_page / end_page allow inspecting specific page ranges of PDF documents.
@tool
def read_file(
    file_path: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    start_page: Optional[int] = None,
    end_page: Optional[int] = None,
) -> str:
    """Read Vault notes/images, PDF/XLSX/DOCX, any read-only `logs/` file (docs, text, logs, images; never DBs), or `cache://`.

    Sliced reads prepend frontmatter/heading rules; first read in a governed section auto-injects unread `Section Instructions.md`.

    Args:
        file_path: Vault path, unique filename, `logs/<path>`, `"cache://..."`, or cached URL.
        start_line: Optional 1-indexed start line (inclusive).
        end_line: Optional 1-indexed end line (inclusive).
        start_page: Optional 1-indexed PDF start page (inclusive).
        end_page: Optional 1-indexed PDF end page (inclusive).
    """
    # Short-circuit redundant full-file re-reads inside a subagent when the exact unmodified text is already
    # verbatim in `# Pre-Hydrated Disk Context` (prevents multi-turn context duplication spirals).
    active_digests = _prehydrated_subagent_digests.get()
    if (
        active_digests
        and start_line is None
        and end_line is None
        and start_page is None
        and end_page is None
        and not file_path.strip().lower().startswith(("cache:", "http://", "https://"))
    ):
        from nexus.core.image_attachments import IMAGE_EXTENSIONS
        from nexus.core.instruction_guard import read_raw_vault_text_with_hitl
        from nexus.shared_tools.vault_reader import BINARY_DOCUMENT_EXTENSIONS, resolve_vault_note_path

        resolved_p, _ = resolve_vault_note_path(file_path)
        if (
            resolved_p is not None
            and resolved_p.suffix.lower() not in BINARY_DOCUMENT_EXTENSIONS
            and resolved_p.suffix.lower() not in IMAGE_EXTENSIONS
        ):
            rel_v = str(resolved_p.relative_to(VAULT_PATH.resolve())).replace("\\", "/")
            cached_meta = active_digests.get(rel_v.lower())
            if cached_meta is not None:
                live_raw = read_raw_vault_text_with_hitl(rel_v, vault_path=VAULT_PATH)
                if live_raw is not None:
                    live_sha = hashlib.sha256(live_raw.encode("utf-8")).hexdigest()
                    if live_sha == cached_meta[0]:
                        return (
                            f"[Already pre-hydrated verbatim in `# Pre-Hydrated Disk Context` above "
                            f"(`{rel_v}`, {cached_meta[1]} lines) — use that content directly without re-reading.]"
                        )

    return read_vault_file_with_hitl_overlay(
        file_path=file_path,
        start_line=start_line,
        end_line=end_line,
        start_page=start_page,
        end_page=end_page,
    )


@tool
def search_vault(
    keyword: Optional[str] = None,
    path: Optional[str] = None,
    tags: Optional[List[str]] = None,
    keywords: Optional[List[str]] = None,
) -> str:
    """Search Vault notes (or line-grep a single note) by keyword, `keywords=[...]` (OR-ranked), or YAML `tags`.

    Args:
        keyword: Optional single case-insensitive search term.
        path: Optional Vault-relative folder path or single note path.
        tags: Optional YAML frontmatter tags filter.
        keywords: Optional list of search terms evaluated together in one pass.
    """
    from nexus.shared_tools.vault_reader import search_within

    return search_within(keyword=keyword, root_path=path, tags=tags, keywords=keywords)


@tool
def get_recent_modifications(
    hours: Optional[float] = None,
    since_date: Optional[str] = None,
    path: Optional[str] = None,
    limit: int = 50,
) -> str:
    """List Vault notes created or modified today (default) or within a lookback window, newest-first.

    Args:
        hours: Optional rolling lookback in hours (omit for edits since local midnight).
        since_date: Optional ISO date `'YYYY-MM-DD'`.
        path: Optional Vault-relative folder scope.
        limit: Max notes to return (default: 50).
    """
    from nexus.shared_tools.vault_reader import get_recent_modifications as _get_recent_modifications

    return _get_recent_modifications(
        hours=hours,
        since_date=since_date,
        root_path=path,
        limit=limit,
    )


# ── 3. Surgical File Modification & Creation Tools (HITL Two-Phase Commit) ──

def _normalize_line_endings(text: str) -> str:
    """Normalizes CRLF (`\\r\\n`) to LF (`\\n`) so multi-line string matching works across Windows and Unix files."""
    return text.replace("\r\n", "\n")


# `source_text: str` is full note text; `needle: str` is the normalized target string matched multiple times.
# `file_label: str` is the display path used in the error message.
# `-> str` formats exact 1-indexed line numbers and enclosing Markdown heading paths for every match.
def _format_ambiguous_target_error(source_text: str, needle: str, file_label: str) -> str:
    """Build an actionable fail-fast diagnostic when `target` appears `>1` times in a Vault note."""
    from nexus.shared_tools.vault_reader import extract_heading_context_for_line

    norm_source = _normalize_line_endings(source_text)
    norm_needle = _normalize_line_endings(needle)
    locations: List[str] = []
    search_pos = 0
    while True:
        idx = norm_source.find(norm_needle, search_pos)
        if idx == -1:
            break
        line_1idx = norm_source.count("\n", 0, idx) + 1
        ancestors = extract_heading_context_for_line(norm_source, line_1idx, inclusive=True)
        heading_path = " > ".join(h["raw_heading"] for h in ancestors) if ancestors else "top-of-file"
        locations.append(f"L{line_1idx} (`{heading_path}`)")
        search_pos = idx + max(1, len(norm_needle))

    joined = ", ".join(locations[:8])
    more = f" (+{len(locations) - 8} more)" if len(locations) > 8 else ""
    return (
        f"Error: Ambiguous `target` matched {len(locations)} locations in `{file_label}`: {joined}{more}. "
        f"Include 2–3 surrounding lines in `target` or use `section_heading='Parent > Child'` so text is never duplicated."
    )


# `source_text: str`, `target: str`, `replacement: str`, `file_label: str` -> `(patched_or_none, ambiguity_error_or_none)`.
def _apply_surgical_replacement_checked(
    source_text: str,
    target: str,
    replacement: str,
    file_label: str = "note",
) -> tuple[Optional[str], Optional[str]]:
    """Apply a strictly unique (`count == 1`) replacement, returning `(None, ambiguity_err)` if `target` matches `>1` times."""
    exact_hits = source_text.count(target)
    if exact_hits > 1:
        return None, _format_ambiguous_target_error(source_text, target, file_label)
    if exact_hits == 1:
        return source_text.replace(target, replacement, 1), None

    norm_source = _normalize_line_endings(source_text)
    norm_target = _normalize_line_endings(target)
    norm_hits = norm_source.count(norm_target)
    if norm_hits > 1:
        return None, _format_ambiguous_target_error(source_text, target, file_label)
    if norm_hits == 1:
        uses_crlf = "\r\n" in source_text
        norm_replacement = _normalize_line_endings(replacement)
        patched_lf = norm_source.replace(norm_target, norm_replacement, 1)
        return (patched_lf.replace("\n", "\r\n") if uses_crlf else patched_lf), None
    return None, None


def _apply_surgical_replacement(source_text: str, target: str, replacement: str) -> Optional[str]:
    """Applies exact unique `target -> replacement` matching (with CRLF/LF fallback). Returns None if missing or ambiguous."""
    patched, _ = _apply_surgical_replacement_checked(source_text, target, replacement)
    return patched


# `added_texts: List[str]` contains newly written Markdown blocks; `current_target_file: Optional[str]` includes self-links.
# `-> str` returns a trailing warning suffix ONLY when non-code `[[Wiki-Links]]` fail to resolve on disk or pending HITL.
def _format_unresolved_wikilink_warning(
    added_texts: List[str],
    current_target_file: Optional[str] = None,
) -> str:
    """Deterministically verify newly staged `[[Wiki-Links]]` in <1ms/cached walk so agents skip manual link-search turns."""
    combined = "\n".join(t for t in added_texts if t and "[[" in t)
    if not combined:
        return ""
    from nexus.core.hitl_queue import get_pending_transactions
    from nexus.shared_tools.vault_reader import find_unresolved_wikilinks

    extra_paths: set[str] = set()
    if current_target_file:
        extra_paths.add(current_target_file)
    try:
        for tx in get_pending_transactions():
            tf = tx.get("target_file")
            df = tx.get("destination_file")
            if tf:
                extra_paths.add(str(tf))
            if df:
                extra_paths.add(str(df))
    except Exception:
        pass

    unresolved = find_unresolved_wikilinks(combined, extra_valid_paths=extra_paths)
    if not unresolved:
        return ""
    formatted = ", ".join(f"`[[{u}]]`" for u in unresolved[:6])
    more = f" (+{len(unresolved) - 6} more)" if len(unresolved) > 6 else ""
    return f"\n⚠️ Unresolved Wiki-Link(s) not found in Vault: {formatted}{more}."


# Matches universal `{{cache:<key>}}` or `{{cache:cache://<key>}}` placeholders in `create_file` / `modify_file`
_CACHE_PLACEHOLDER_RE = re.compile(r"\{\{\s*cache\s*:\s*([^{}\r\n]+?)\s*\}\}", re.IGNORECASE)


def _is_literal_cache_placeholder(text: str, match: re.Match[str]) -> bool:
    """Return True when a `{{cache:...}}` match is documentation/metasyntax rather than an active splice key.

    Leaves inline-backticked syntax examples (`` `{{cache:...}}` ``) and metasyntax placeholders
    containing `...`, `<...>`, `*`, or whitespace untouched so documenting Nexus cache syntax inside
    instruction notes never trips fail-fast cache validation.
    """
    start, end = match.span()
    if start > 0 and end < len(text) and text[start - 1] == "`" and text[end] == "`":
        return True
    inner_ref = match.group(1).strip()
    if "..." in inner_ref or any(ch in "<>*" for ch in inner_ref) or re.search(r"\s", inner_ref):
        return True
    return False


def _resolve_cache_placeholders(
    text: str,
    conversation_id: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], int]:
    """Deterministically replaces `{{cache:<key>}}` placeholders with verbatim text from `conversation_cache`.

    Uses a single-pass regex lambda callback so backslashes (e.g. `\\1`, Windows paths) inside
    cached captures are inserted literally, literal `{{cache:...}}` strings inside captured
    bodies are never recursively expanded, and inline-backticked/metasyntax doc examples pass through.
    """
    from nexus.core.conversation_cache import get_active_conversation_id, get_capture

    if not text or "{{" not in text:
        return text, None, 0

    matches = list(_CACHE_PLACEHOLDER_RE.finditer(text))
    if not matches:
        return text, None, 0

    active_matches = [m for m in matches if not _is_literal_cache_placeholder(text, m)]
    if not active_matches:
        return text, None, 0

    convo_id = (conversation_id or "").strip() or get_active_conversation_id()
    resolved_by_token: dict[str, str] = {}
    missing_refs: list[str] = []

    for match in active_matches:
        raw_token = match.group(0)
        if raw_token in resolved_by_token:
            continue
        inner_ref = match.group(1).strip()
        capture = get_capture(convo_id, inner_ref)
        if capture is None:
            if inner_ref not in missing_refs:
                missing_refs.append(inner_ref)
        else:
            resolved_by_token[raw_token] = str(capture.get("content") or "")

    if missing_refs:
        missing_display = ", ".join(f"`{{{{cache:{ref}}}}}`" for ref in missing_refs)
        hint = _format_missing_cache_keys_hint(convo_id)
        return (
            None,
            (
                f"Error: Unresolved cache placeholder(s) {missing_display} in conversation `{convo_id}`. "
                f"Check the key name (`read_file(\"cache://\")` / `read_file(\"cache://chat\")`) or capture the source first.\n\n"
                f"{hint}"
            ),
            0,
        )

    spliced = _CACHE_PLACEHOLDER_RE.sub(
        lambda m: m.group(0) if _is_literal_cache_placeholder(text, m) else resolved_by_token[m.group(0)],
        text,
    )
    return spliced, None, len(active_matches)


@tool
def modify_file(
    file_path: str,
    target: str = "",
    replacement: str = "",
    reasoning: str = "",
    edits: Optional[List[Dict[str, str]]] = None,
    section_heading: Optional[str] = None,
    section_mode: Optional[Literal["append", "replace"]] = None,
) -> str:
    """Patch a Vault note using ONE mode: `target`/`replacement`, `edits`, or `section_heading`.

    Rejects mixed modes/ambiguous matches; stacks HITL edits; checks `[[Wiki-Links]]` & `{{cache:<key>}}`.

    Args:
        file_path: Vault path or unique filename.
        target: Unique text block to replace.
        replacement: New text (or section body with `section_heading`; supports `{{cache:<key>}}`).
        reasoning: HITL review reason.
        edits: Atomic list of `{"target", "replacement"}` dicts.
        section_heading: Heading or `'# Parent > ## Child'` path (never pair with `target`/`edits`).
        section_mode: `'append'` (default) or `'replace'` (full section body).
    """
    from nexus.core.hitl_queue import add_transaction, get_file_mutation_lock, get_pending_for_file
    from nexus.shared_tools.vault_reader import apply_markdown_section_edit, resolve_vault_note_path

    # Treat whitespace-only optional strings and empty `edits=[]` as unset so serialized empty defaults do not false-positive.
    has_section = bool(section_heading and section_heading.strip())
    has_section_mode = bool(section_mode and section_mode.strip())
    has_batch = bool(edits)
    has_target = bool(target)
    has_replacement = bool(replacement)

    # Reject mixed edit modes up front before file resolution or HITL locking; otherwise `if has_section:` silently
    # discards `target`/`edits` and `section_mode='replace'` overwrites the entire section body (incident #2147 / run 5e8ba4b5).
    if has_section_mode and not has_section:
        return "Error: `section_mode` can only be used together with `section_heading` in `modify_file`."

    if has_section and has_target:
        return (
            "Error: Cannot combine `section_heading` with `target` in `modify_file` — they are mutually exclusive edit modes. "
            "For a surgical replacement inside a section, omit `section_heading` and `section_mode` and pass only `target` + `replacement`. "
            "To append to or rewrite an entire section, omit `target` and pass `section_heading` + `section_mode` (`'append'` or `'replace'`) + `replacement`."
        )

    if has_section and has_batch:
        return (
            "Error: Cannot combine `section_heading` with `edits` in `modify_file` — they are mutually exclusive edit modes. "
            "Use either `edits` for multi-hunk replacements or `section_heading` + `replacement` for a section-level edit."
        )

    if has_batch and (has_target or has_replacement):
        return (
            "Error: Cannot combine `edits` with top-level `target` or `replacement` in `modify_file` — "
            "pass all hunks inside `edits=[{\"target\": ..., \"replacement\": ...}]`."
        )

    if not has_section and not has_batch and not has_target:
        return (
            "Error: `target` cannot be empty in `modify_file` (unless `edits` or `section_heading` is provided). "
            "Read the file first and pass a unique text block to replace, or use `create_file` for new files."
        )

    # Expand `{{cache:<key>}}` placeholders across whichever edit mode was invoked
    total_spliced = 0
    added_texts: List[str] = []
    normalized_hunks: List[tuple[str, str]] = []

    if has_batch:
        assert edits is not None
        for idx, item in enumerate(edits, start=1):
            if not isinstance(item, dict):
                return f"Error: `edits[{idx}]` must be a dict with `'target'` and `'replacement'` keys."
            h_target = str(item.get("target") or "")
            h_repl = str(item.get("replacement") or "")
            if not h_target:
                return f"Error: `edits[{idx}]['target']` cannot be empty."
            sp_repl, sp_err, sp_cnt = _resolve_cache_placeholders(h_repl)
            if sp_err:
                return sp_err
            assert sp_repl is not None
            total_spliced += sp_cnt
            normalized_hunks.append((h_target, sp_repl))
            added_texts.append(sp_repl)
    else:
        spliced_replacement, splice_err, spliced_count = _resolve_cache_placeholders(replacement)
        if splice_err:
            return splice_err
        assert spliced_replacement is not None
        replacement = spliced_replacement
        total_spliced += spliced_count
        added_texts.append(replacement)
        if not has_section:
            normalized_hunks.append((target, replacement))

    resolved_path, err = resolve_vault_note_path(file_path)
    if err and ("outside the Vault" in err or "cannot be empty" in err):
        return err
    if resolved_path is not None:
        rel_vault_path = str(resolved_path.relative_to(VAULT_PATH.resolve())).replace("\\", "/")
        hitl_target_file = f"Vault/{rel_vault_path}"
    else:
        # File may not exist on disk yet because it was staged via `create_file` earlier in this session!
        pending_new = get_pending_for_file(file_path)
        if pending_new is None:
            return err or f"Error: Could not resolve existing or pending staged file '{file_path}'."
        hitl_target_file = pending_new["target_file"]

    # Critical Section: Serialize concurrent tool calls (e.g. parallel LangChain ToolNode worker threads)
    # targeting the same note so they cleanly inspect, stack, and coalesce edits instead of racing.
    with get_file_mutation_lock(hitl_target_file):
        if resolved_path is not None:
            try:
                disk_content: Optional[str] = resolved_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                disk_content = f"[Binary file ({resolved_path.stat().st_size} bytes)]"
            except Exception as e:
                return f"Error reading existing file '{file_path}': {e}"
        else:
            pending_new = get_pending_for_file(file_path)
            disk_content = pending_new.get("original_content") if pending_new else None

        if disk_content and disk_content.startswith("[Binary file:"):
            return f"Error: Cannot perform text patch on binary file '{file_path}'. Binary files cannot be modified via `modify_file`."

        # Check if there is already a pending HITL edit for this file so we stack on top of `proposed_content`
        pending_tx = get_pending_for_file(hitl_target_file)
        if pending_tx and pending_tx.get("action_type") in ("delete", "delete_file"):
            return (
                f"Error: `{hitl_target_file}` is currently staged for deletion in HITL Transaction #{pending_tx['id']}. "
                f"Reject the pending deletion before modifying it."
            )
        working_base = (
            pending_tx["proposed_content"]
            if (pending_tx and pending_tx.get("proposed_content") is not None)
            else (disk_content or "")
        )
        baseline_original = (
            pending_tx.get("original_content")
            if (pending_tx and pending_tx.get("original_content") is not None)
            else disk_content
        )
        if pending_tx and pending_tx.get("action_type") in ("move", "move_file"):
            action_type = "move"
        elif pending_tx and pending_tx.get("action_type") == "create" and baseline_original is None:
            action_type = "create"
        else:
            action_type = "modify"

        gate_targets: List[str] = []
        if has_section:
            assert section_heading is not None
            eff_mode = section_mode or "append"
            proposed_content, gate_anchor, sec_err = apply_markdown_section_edit(
                working_base,
                section_heading=section_heading,
                section_mode=eff_mode,
                new_body=replacement,
            )
            if sec_err is not None:
                return sec_err
            assert proposed_content is not None
            if gate_anchor:
                gate_targets.append(gate_anchor)
        else:
            current_buf = working_base
            for idx, (h_target, h_repl) in enumerate(normalized_hunks, start=1):
                patched_buf, ambig_err = _apply_surgical_replacement_checked(
                    current_buf,
                    h_target,
                    h_repl,
                    file_label=hitl_target_file,
                )
                if ambig_err is not None:
                    return ambig_err
                if patched_buf is None:
                    hunk_prefix = f"Hunk #{idx} " if len(normalized_hunks) > 1 else ""
                    if disk_content is not None and working_base != disk_content:
                        return (
                            f"Error: {hunk_prefix}`target` text was not found in the active staged version of `{hitl_target_file}` "
                            f"(Pending HITL Tx #{pending_tx['id']}). Call `read_file(\"{file_path}\")` to see the current staged text "
                            f"and apply your surgical edit on top of it."
                        )
                    return (
                        f"Error: {hunk_prefix}`target` text was not found in `{hitl_target_file}`. "
                        f"Call `read_file` to inspect the exact current lines and whitespace before calling `modify_file`."
                    )
                gate_targets.append(h_target)
                current_buf = patched_buf
            proposed_content = current_buf

        # Write-time instruction hydration gate: block until ancestor Section Instructions, frontmatter, & inline rules are seen.
        from nexus.core.instruction_guard import check_write_instruction_gate, record_read_instructions

        rel_for_gate = hitl_target_file[len("Vault/") :] if hitl_target_file.startswith("Vault/") else hitl_target_file
        for gt in (gate_targets or [None]):
            explicit_line: Optional[int] = None
            eff_target_txt: Optional[str] = gt
            if isinstance(gt, str) and gt.startswith("__LINE__:"):
                explicit_line = int(gt.split(":", 1)[1])
                eff_target_txt = None
            gate_msg = check_write_instruction_gate(
                rel_for_gate,
                working_base=working_base,
                target_text=eff_target_txt,
                target_line_1idx=explicit_line,
                is_create=False,
                vault_path=VAULT_PATH,
            )
            if gate_msg is not None:
                return gate_msg

        tx_id = add_transaction(
            agent_name="nexus_agent",
            action_type=action_type,
            target_file=hitl_target_file,
            proposed_content=proposed_content,
            original_content=baseline_original,
            reasoning=reasoning or "Surgical Vault note update",
        )
        # Register any headings/rules modified by this agent's own approved staging so subsequent stacked edits don't self-block
        record_read_instructions(rel_for_gate, proposed_content, prehydrated=True)
        splice_note = f" (spliced {total_spliced} cached capture(s) verbatim)" if total_spliced > 0 else ""
        hunk_note = f" ({len(normalized_hunks)} hunks)" if len(normalized_hunks) > 1 else ""
        link_warn = _format_unresolved_wikilink_warning(added_texts, current_target_file=hitl_target_file)
        if pending_tx:
            return (
                f"✅ Surgical modification{hunk_note} stacked onto existing pending HITL Transaction #{tx_id} on `{hitl_target_file}`"
                f"{splice_note} (cumulative diff updated in place). Awaiting human approval.{link_warn}"
            )
        return (
            f"✅ Surgical modification{hunk_note} staged to HITL queue (Transaction #{tx_id} on `{hitl_target_file}`)"
            f"{splice_note}. Awaiting human approval.{link_warn}"
        )


@tool
def create_file(
    file_path: str,
    content: str,
    reasoning: str,
    overwrite: bool = False,
) -> str:
    """Stage creation of a new Vault note (or `overwrite=True` replacement) into the HITL review queue.

    Enforces section instruction hydration and expands `{{cache:<key>}}` placeholders verbatim before staging.

    Args:
        file_path: Vault-relative path for the note.
        content: Full Markdown body (include YAML frontmatter, `**Back to:**`, and optional `{{cache:<key>}}`).
        reasoning: Concise justification for HITL review.
        overwrite: Set True only to replace an entire existing file (default: False).
    """
    from nexus.core.hitl_queue import add_transaction, get_file_mutation_lock

    clean_rel = file_path.strip().replace("\\", "/").lstrip("/")
    if clean_rel.startswith("Vault/"):
        clean_rel = clean_rel[len("Vault/"):]
    if not clean_rel.endswith(".md") and "." not in clean_rel.split("/")[-1]:
        clean_rel += ".md"

    resolved_vault = VAULT_PATH.resolve()
    candidate_target = (resolved_vault / clean_rel).resolve()
    if not candidate_target.is_relative_to(resolved_vault):
        return f"Error: Refusing to stage file outside the Vault: '{file_path}'"

    # Universal deterministic cache-splice: expand any {{cache:<key>}} placeholders verbatim before staging
    spliced_content, splice_err, spliced_count = _resolve_cache_placeholders(content)
    if splice_err:
        return splice_err
    assert spliced_content is not None
    content = spliced_content

    hitl_target_file = f"Vault/{clean_rel}"
    with get_file_mutation_lock(hitl_target_file):
        full_path = VAULT_PATH / clean_rel
        original_content: Optional[str] = None

        if full_path.exists():
            if not overwrite:
                return (
                    f"Error: File 'Vault/{clean_rel}' already exists. "
                    f"Use `modify_file(file_path, target, replacement, reasoning)` to surgically edit existing files, "
                    f"or pass `overwrite=True` if you intentionally need a full-file replacement."
                )
            try:
                original_content = full_path.read_text(encoding="utf-8")
            except Exception:
                original_content = None

        # Write-time instruction hydration gate: block until ancestor `Section Instructions.md` (and overwritten frontmatter) are seen.
        from nexus.core.instruction_guard import check_write_instruction_gate

        gate_msg = check_write_instruction_gate(
            clean_rel,
            working_base=original_content,
            target_text=None,
            is_create=True,
            vault_path=VAULT_PATH,
        )
        if gate_msg is not None:
            return gate_msg

        tx_id = add_transaction(
            agent_name="nexus_agent",
            action_type="modify" if original_content is not None else "create",
            target_file=hitl_target_file,
            proposed_content=content,
            original_content=original_content,
            reasoning=reasoning,
        )
        splice_note = f" (spliced {spliced_count} cached capture(s) verbatim)" if spliced_count > 0 else ""
        link_warn = _format_unresolved_wikilink_warning([content], current_target_file=hitl_target_file)
        return (
            f"✅ File {'overwrite' if original_content is not None else 'creation'} staged to HITL queue "
            f"(Transaction #{tx_id} on `{hitl_target_file}`){splice_note}. Awaiting human approval.{link_warn}"
        )


# Signature breakdown for move_file:
# - source_path: Relative Vault path (or unique filename) of the existing note to move
# - destination_path: Target relative path where the note will live after approval
# - reasoning: Plain-English justification explaining the move for human review in the HITL panel
# - overwrite: Boolean guard preventing accidental overwrites if a file already exists at destination_path
@tool
def move_file(
    source_path: str,
    destination_path: str,
    reasoning: str,
    overwrite: bool = False,
) -> str:
    """Stage an atomic Vault note move/rename/archival into the HITL review queue.

    Args:
        source_path: Existing Vault-relative path or unique note filename.
        destination_path: Target Vault-relative destination path.
        reasoning: Concise justification for moving or archiving the note.
        overwrite: Set True only to replace an existing file at `destination_path` (default: False).
    """
    from nexus.core.hitl_queue import add_transaction, get_file_mutation_lock, get_pending_for_file
    from nexus.shared_tools.vault_reader import resolve_vault_note_path

    # Phase 1: Validate input parameters and prevent empty path operations
    if not source_path or not source_path.strip():
        return "Error: `source_path` cannot be empty in `move_file`."
    if not destination_path or not destination_path.strip():
        return "Error: `destination_path` cannot be empty in `move_file`."
    if not reasoning or not reasoning.strip():
        return "Error: `reasoning` cannot be empty in `move_file`. Provide context for HITL review."

    # Phase 2: Normalize and validate destination path containment within Vault
    clean_dst = destination_path.strip().replace("\\", "/").lstrip("/")
    if clean_dst.startswith("Vault/"):
        clean_dst = clean_dst[len("Vault/"):]
    if not clean_dst.endswith(".md") and "." not in clean_dst.split("/")[-1]:
        clean_dst += ".md"

    clean_src_raw = source_path.strip().replace("\\", "/").lstrip("/")
    if clean_src_raw.startswith("Vault/"):
        clean_src_raw = clean_src_raw[len("Vault/"):]
    if not clean_src_raw.endswith(".md") and "." not in clean_src_raw.split("/")[-1]:
        clean_src_raw += ".md"

    if clean_src_raw.lower() == clean_dst.lower():
        return f"Error: Source and destination paths are identical ('Vault/{clean_src_raw}')."

    resolved_vault = VAULT_PATH.resolve()
    candidate_dst = (resolved_vault / clean_dst).resolve()
    if not candidate_dst.is_relative_to(resolved_vault):
        return f"Error: Refusing to move file outside the Vault: '{destination_path}'"

    # Phase 3: Resolve source note on disk (or verify pending staged status)
    resolved_src, err = resolve_vault_note_path(source_path)
    if err and ("outside the Vault" in err or "cannot be empty" in err):
        return err

    if resolved_src is not None:
        rel_src = str(resolved_src.relative_to(resolved_vault)).replace("\\", "/")
        hitl_source_file = f"Vault/{rel_src}"
    else:
        pending_src = get_pending_for_file(source_path)
        if pending_src is None:
            return err or f"Error: Source file '{source_path}' does not exist in the Vault."
        hitl_source_file = pending_src["target_file"]

    hitl_dest_file = f"Vault/{clean_dst}"

    # Phase 4: Guard against identity moves (source == destination)
    if hitl_source_file.lower() == hitl_dest_file.lower():
        return f"Error: Source and destination paths are identical ('{hitl_source_file}')."

    # Phase 5: Check destination collision guard (unless overwrite=True)
    full_dst_path = resolved_vault / clean_dst
    if full_dst_path.exists() and not overwrite:
        return (
            f"Error: Destination file '{hitl_dest_file}' already exists on disk. "
            f"Pass `overwrite=True` if you intentionally intend to replace it."
        )

    # Phase 6: Thread-safe locking across both source and destination target paths
    with get_file_mutation_lock(hitl_source_file):
        with get_file_mutation_lock(hitl_dest_file):
            # Check if source has pending staged edits so proposed content carries edits forward
            pending_tx = get_pending_for_file(hitl_source_file)
            if resolved_src is not None:
                try:
                    disk_content: Optional[str] = resolved_src.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    disk_content = f"[Binary file ({resolved_src.stat().st_size} bytes)]"
                except Exception as e:
                    return f"Error reading source file '{source_path}': {e}"
            else:
                disk_content = pending_tx.get("original_content") if pending_tx else None

            # Carry pending content if source was already modified in queue; otherwise use disk baseline
            content_to_move = (
                pending_tx["proposed_content"]
                if (pending_tx and pending_tx.get("proposed_content") is not None)
                else (disk_content or "")
            )
            baseline_original = (
                pending_tx.get("original_content")
                if (pending_tx and pending_tx.get("original_content") is not None)
                else disk_content
            )

            # Write-time instruction hydration gate: verify governing source note & destination section rules are seen.
            from nexus.core.instruction_guard import check_write_instruction_gate

            rel_src_for_gate = hitl_source_file[len("Vault/") :] if hitl_source_file.startswith("Vault/") else hitl_source_file
            src_working_base = None if str(content_to_move or "").startswith("[Binary file") else content_to_move
            gate_msg = check_write_instruction_gate(
                rel_src_for_gate,
                working_base=src_working_base,
                target_text=None,
                is_create=False,
                vault_path=VAULT_PATH,
            )
            if gate_msg is not None:
                return gate_msg
            dest_gate_msg = check_write_instruction_gate(
                clean_dst,
                working_base=None,
                target_text=None,
                is_create=True,
                vault_path=VAULT_PATH,
            )
            if dest_gate_msg is not None:
                return dest_gate_msg

            tx_id = add_transaction(
                agent_name="nexus_agent",
                action_type="move",
                target_file=hitl_source_file,
                destination_file=hitl_dest_file,
                proposed_content=content_to_move,
                original_content=baseline_original,
                reasoning=reasoning,
            )
            return (
                f"✅ File move staged to HITL queue (Transaction #{tx_id}: `{hitl_source_file}` → `{hitl_dest_file}`). "
                f"Awaiting human approval."
            )


# Signature breakdown for delete_file:
# - file_path: Relative Vault path (or unique filename) of the existing note to delete
# - reasoning: Plain-English explanation justifying the deletion for human HITL review
@tool
def delete_file(
    file_path: str,
    reasoning: str,
) -> str:
    """Stage deletion of a Vault note into the HITL review queue (prefer `move_file` for archival).

    Args:
        file_path: Vault-relative path or unique filename to delete.
        reasoning: Concise justification for HITL review.
    """
    from nexus.core.hitl_queue import (
        add_transaction,
        discard_pending_creation,
        get_file_mutation_lock,
        get_hitl_execution_context,
        get_pending_for_file,
    )
    from nexus.shared_tools.vault_reader import resolve_vault_note_path

    # Phase 1: Validate input parameters
    if not file_path or not file_path.strip():
        return "Error: `file_path` cannot be empty in `delete_file`."
    if not reasoning or not reasoning.strip():
        return "Error: `reasoning` cannot be empty in `delete_file`. Explain why deletion is warranted."

    # Phase 2: Resolve note on disk or check pending staged queue
    resolved_path, err = resolve_vault_note_path(file_path)
    if err and ("outside the Vault" in err or "cannot be empty" in err):
        return err

    resolved_vault = VAULT_PATH.resolve()
    if resolved_path is not None:
        rel_vault_path = str(resolved_path.relative_to(resolved_vault)).replace("\\", "/")
        hitl_target_file = f"Vault/{rel_vault_path}"
    else:
        pending_tx = get_pending_for_file(file_path)
        if pending_tx is None:
            return err or f"Error: File '{file_path}' does not exist in the Vault."
        hitl_target_file = pending_tx["target_file"]

    # Phase 3: Lock target file and stage deletion
    with get_file_mutation_lock(hitl_target_file):
        pending_tx = get_pending_for_file(hitl_target_file)

        # If note was staged as a pending create but never committed to disk, discard it cleanly
        if pending_tx and pending_tx.get("action_type") == "create" and resolved_path is None:
            discard_pending_creation(
                int(pending_tx["id"]),
                caller_conversation_id=get_hitl_execution_context().get("conversation_id"),
            )
            return f"✅ Discarded pending staged note creation for `{hitl_target_file}` (Tx #{pending_tx['id']} cancelled)."

        if resolved_path is not None:
            try:
                disk_content: Optional[str] = resolved_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                disk_content = f"[Binary file ({resolved_path.stat().st_size} bytes)]"
            except Exception as e:
                return f"Error reading existing file '{file_path}': {e}"
        else:
            disk_content = pending_tx.get("original_content") if pending_tx else None

        baseline_original = (
            pending_tx.get("original_content")
            if (pending_tx and pending_tx.get("original_content") is not None)
            else disk_content
        )

        # Write-time instruction hydration gate: verify governing section/frontmatter rules before staging deletion.
        from nexus.core.instruction_guard import check_write_instruction_gate

        rel_del_for_gate = hitl_target_file[len("Vault/") :] if hitl_target_file.startswith("Vault/") else hitl_target_file
        del_working_base = None if str(baseline_original or "").startswith("[Binary file") else baseline_original
        gate_msg = check_write_instruction_gate(
            rel_del_for_gate,
            working_base=del_working_base,
            target_text=None,
            is_create=False,
            vault_path=VAULT_PATH,
        )
        if gate_msg is not None:
            return gate_msg

        tx_id = add_transaction(
            agent_name="nexus_agent",
            action_type="delete",
            target_file=hitl_target_file,
            proposed_content="",
            original_content=baseline_original,
            reasoning=reasoning,
        )
        return (
            f"✅ File deletion staged to HITL queue (Transaction #{tx_id} on `{hitl_target_file}`). "
            f"Awaiting human approval."
        )


# Signature breakdown for archive_vault_asset:
# - source_path: Path inside an allowlisted `logs/<subdir>/` staging folder (e.g. `logs/email_attachments/<id>/file.pdf`).
# - destination_path: Target Vault-relative path including matching file extension (e.g. `0. Inbox/Doc.pdf`).
# - reasoning: Concise justification displayed in the HITL review queue.
# - overwrite: Guard preventing accidental replacement of an existing Vault binary unless explicitly requested.
@tool
def archive_vault_asset(
    source_path: str,
    destination_path: str,
    reasoning: str,
    overwrite: bool = False,
) -> str:
    """Stage copying a binary file from allowlisted `logs/` staging dirs into `Vault/` via HITL with SHA-256 verification.

    Args:
        source_path: File inside `logs/{email_attachments,browser_media,pdf_outputs,media_audio,uploads,gdrive_staging}/`.
        destination_path: Target Vault-relative path with matching extension.
        reasoning: Concise justification for HITL review.
        overwrite: Set True only to replace an existing Vault file (default: False).
    """
    from nexus.core.hitl_queue import (
        ARCHIVE_ALLOWED_EXTENSIONS,
        HitlCommitError,
        add_transaction,
        compute_file_sha256,
        format_binary_asset_marker,
        get_file_mutation_lock,
        resolve_archive_source_path,
    )
    from nexus.core.instruction_guard import check_write_instruction_gate

    if not source_path or not source_path.strip():
        return "Error: `source_path` cannot be empty in `archive_vault_asset`."
    if not destination_path or not destination_path.strip():
        return "Error: `destination_path` cannot be empty in `archive_vault_asset`."
    if not reasoning or not reasoning.strip():
        return "Error: `reasoning` cannot be empty in `archive_vault_asset`. Provide context for HITL review."

    # Anchor source resolution to `VAULT_PATH.resolve().parent` so test suites monkeypatching `VAULT_PATH` stay isolated.
    resolved_vault = VAULT_PATH.resolve()
    project_root = resolved_vault.parent

    try:
        resolved_src, norm_src_rel = resolve_archive_source_path(source_path, root=project_root)
    except (HitlCommitError, FileNotFoundError) as exc:
        return f"Error: {exc}"

    clean_dst = destination_path.strip().replace("\\", "/").lstrip("/")
    if clean_dst.startswith("Vault/"):
        clean_dst = clean_dst[len("Vault/"):]
    if not clean_dst or clean_dst.endswith("/"):
        return f"Error: `destination_path` must include a filename with extension: '{destination_path}'"

    # Check symlink components along the destination path before `.resolve()` so symlinks cannot escape `Vault/`.
    raw_dst_candidate = resolved_vault / clean_dst
    walk_dst = resolved_vault
    for part in Path(os.path.normpath(clean_dst)).parts:
        if part in ("", "."):
            continue
        if part == "..":
            return f"Error: Refusing to archive file outside the Vault: '{destination_path}'"
        walk_dst = walk_dst / part
        if walk_dst.is_symlink():
            return f"Error: Refusing symlink target inside destination path: '{destination_path}'"

    dst_path = raw_dst_candidate.resolve()
    if not dst_path.is_relative_to(resolved_vault) or dst_path == resolved_vault:
        return f"Error: Refusing to archive file outside the Vault: '{destination_path}'"

    src_ext = resolved_src.suffix.lower()
    dst_ext = dst_path.suffix.lower()
    if not dst_ext:
        return f"Error: Destination path must include an explicit extension matching '{src_ext}': '{destination_path}'"
    if dst_ext not in ARCHIVE_ALLOWED_EXTENSIONS or dst_ext != src_ext:
        return (
            f"Error: Destination extension '{dst_ext}' must be allowed and match source extension '{src_ext}'."
        )

    norm_dst_rel = dst_path.relative_to(resolved_vault).as_posix()
    hitl_target_file = f"Vault/{norm_dst_rel}"

    with get_file_mutation_lock(hitl_target_file):
        if dst_path.exists() and not overwrite:
            return (
                f"Error: Destination file '{hitl_target_file}' already exists on disk. "
                f"Pass `overwrite=True` if you intentionally intend to replace it."
            )

        gate_msg = check_write_instruction_gate(
            norm_dst_rel,
            working_base=None,
            target_text=None,
            is_create=True,
            vault_path=VAULT_PATH,
        )
        if gate_msg is not None:
            return gate_msg

        src_sha256, src_size = compute_file_sha256(resolved_src)
        existing_marker = format_binary_asset_marker(dst_path)
        human_size = (
            f"{src_size / (1024 * 1024):.2f} MB"
            if src_size >= 1024 * 1024
            else (f"{src_size / 1024:.1f} KB" if src_size >= 1024 else f"{src_size} B")
        )
        manifest_md = (
            f"# Binary Asset Archival Manifest\n\n"
            f"| Field | Value |\n"
            f"| :--- | :--- |\n"
            f"| **Source** | `{norm_src_rel}` |\n"
            f"| **Destination** | `{hitl_target_file}` |\n"
            f"| **Size** | `{src_size:,}` bytes ({human_size}) |\n"
            f"| **Extension** | `{src_ext}` |\n"
            f"| **SHA-256** | `{src_sha256}` |\n"
            f"| **Overwrite Existing** | `{'Yes' if existing_marker is not None else 'No'}` |\n"
        )

        tx_id = add_transaction(
            agent_name="nexus_agent",
            action_type="archive_asset",
            target_file=hitl_target_file,
            proposed_content=manifest_md,
            original_content=existing_marker,
            reasoning=reasoning.strip(),
            source_file=norm_src_rel,
            source_sha256=src_sha256,
        )
        return (
            f"✅ Binary asset archival staged to HITL queue (Transaction #{tx_id}: `{norm_src_rel}` → "
            f"`{hitl_target_file}` | {src_size:,} B | SHA-256 `{src_sha256}`). Awaiting human approval."
        )


@tool
def get_hitl_outcomes(
    scope: str = "current",
    status: Optional[str] = None,
    only_undelivered: bool = False,
    limit: int = 20,
) -> str:
    """Inspect HITL review outcomes (approved, rejected, rolled_back, rebased, stale_base, rebase_conflict, or pending) for the current or all threads."""
    from nexus.core.hitl_queue import (
        get_hitl_execution_context,
        get_hitl_outcomes as fetch_hitl_outcomes,
        get_pending_transactions,
    )

    safe_limit = max(1, min(int(limit or 20), 50))
    scope_norm = (scope or "current").strip().lower()
    status_norm = (status or "").strip().lower() or None

    conv_filter: Optional[str] = None
    if scope_norm == "current":
        ctx = get_hitl_execution_context()
        raw_conv = (ctx.get("conversation_id") or ctx.get("thread_id") or "").strip()
        if raw_conv:
            conv_filter = raw_conv.split(":", 1)[0] or None

    def _matches_scope(tx_row: Dict[str, Any]) -> bool:
        if not conv_filter:
            return True
        contributors = tx_row.get("contributor_conversation_ids") or []
        if conv_filter in contributors:
            return True
        row_conv = (tx_row.get("conversation_id") or "").strip()
        if not row_conv:
            row_thread = (tx_row.get("thread_id") or "").strip()
            row_conv = row_thread.split(":", 1)[0] if row_thread else ""
        return row_conv == conv_filter

    pending_rows = [tx for tx in get_pending_transactions() if _matches_scope(tx)]

    if status_norm == "pending":
        if not pending_rows:
            return f"No pending HITL transactions found (scope={scope_norm})."
        lines = [f"Pending HITL transactions ({len(pending_rows)}, showing up to {safe_limit}):"]
        for tx in pending_rows[:safe_limit]:
            target = tx.get("target_file") or ""
            dest = tx.get("destination_file")
            path_label = f"`{target}` -> `{dest}`" if dest else f"`{target}`"
            who = tx.get("agent_role") or tx.get("agent_name") or "agent"
            co_convs = tx.get("contributor_conversation_ids") or []
            co_tag = f" [co-staged: {len(co_convs)} convs]" if len(co_convs) > 1 else ""
            reason_raw = (tx.get("reasoning") or "").strip().replace("\n", " ")
            if len(reason_raw) > 160:
                reason_raw = reason_raw[:157].rstrip() + "..."
            reason_suffix = f" — {reason_raw}" if reason_raw else ""
            lines.append(
                f"- Ticket #{tx['id']} [PENDING] ({tx.get('action_type')}) {path_label}{co_tag} | {who} | {tx.get('created_at')}{reason_suffix}"
            )
        return "\n".join(lines)

    outcomes = fetch_hitl_outcomes(
        conversation_id=conv_filter,
        status=status_norm,
        only_undelivered=bool(only_undelivered),
        limit=safe_limit,
    )
    if not outcomes:
        return (
            f"No HITL outcomes found (scope={scope_norm}, status={status_norm or 'any'}, "
            f"only_undelivered={bool(only_undelivered)}).\nPending HITL tickets in scope: {len(pending_rows)}."
        )

    lines = [f"HITL outcomes ({len(outcomes)} shown, scope={scope_norm}):"]
    for row in outcomes:
        tx_id = row.get("tx_id")
        outcome_label = str(row.get("outcome") or "unknown").upper()
        forced_tag = " (forced)" if row.get("forced") else ""
        action = str(row.get("action_type") or "modify")
        target = str(row.get("target_file") or "")
        dest = row.get("destination_file")
        path_label = f"`{target}` -> `{dest}`" if dest else f"`{target}`"
        detail = (row.get("detail") or "").strip()
        detail_suffix = f" — {detail}" if detail else ""
        tx_status = row.get("tx_status") or "unknown"
        delivery = "delivered" if row.get("delivered_at") else "undelivered"
        created_at = row.get("created_at") or ""
        lines.append(
            f"- Ticket #{tx_id} [{outcome_label}{forced_tag}] ({action}) {path_label}{detail_suffix} "
            f"(tx_status={tx_status}, {delivery}, {created_at})"
        )
    lines.append(f"Pending HITL tickets in scope: {len(pending_rows)}.")
    return "\n".join(lines)


# ── 4. External Communication & Schedule Tools (Gmail & Calendar) ────────────

# Cap each email body so a long newsletter cannot blow the context window
_BODY_CHAR_LIMIT = 4000


# Maximum full MIME bodies hydrated automatically when `include_body=True` is passed in sweep mode
_FETCH_EMAILS_AUTO_BODY_CAP = 20


# Signature breakdown for _hydrate_email_message_entry:
# - msg_id: Gmail message ID to fetch full MIME content for.
# - candidate_accounts: ordered account aliases/emails to attempt (`[msg_acc]` from summary, or all active accounts).
# - summary: optional lightweight metadata dict from `list_messages()` used for graceful error fallback.
# - service_cache: per-call cache mapping `account -> Gmail Resource` to avoid rebuilding Discovery clients.
# - gmail_engine_mod: imported `nexus.shared_tools.gmail_engine` module reference.
# - save_attachments: when True, stages policy-allowed attachments and raster photos under `logs/email_attachments/<id>/`.
# - save_attachments_filter: `"safe"` (default: jpeg/png/webp <= 5 MB + safe docs <= 25 MB) or `"images_only"` (jpeg/png/webp <= 5 MB only).
# - Returns: structured dict with full body (up to `_BODY_CHAR_LIMIT`), non-text metadata, and `cache://email/<id>` key.
def _hydrate_email_message_entry(
    msg_id: str,
    candidate_accounts: List[str],
    summary: Optional[Dict[str, Any]],
    service_cache: dict[str, object],
    gmail_engine_mod: Any,
    save_attachments: bool = False,
    save_attachments_filter: Literal["safe", "images_only"] = "safe",
) -> Dict[str, Any]:
    """Fetch, cache verbatim (`cache://email/<id>` + attachment text), and format one full email entry."""
    last_exc: Optional[Exception] = None
    msg: Optional[Dict[str, Any]] = None
    resolved_acc = candidate_accounts[0] if candidate_accounts else "default"

    for acc in candidate_accounts:
        try:
            if acc not in service_cache:
                service_cache[acc] = gmail_engine_mod.get_gmail_service(account=acc)
            # Only pass `save_attachments_dir` / `save_attachments_filter` when needed so legacy test stubs stay compatible
            if save_attachments:
                get_kwargs: Dict[str, Any] = {
                    "account": acc,
                    "service": service_cache[acc],
                    "save_attachments_dir": gmail_engine_mod.ATTACHMENT_CACHE_DIR,
                }
                if save_attachments_filter != "safe":
                    get_kwargs["save_attachments_filter"] = save_attachments_filter
                msg = gmail_engine_mod.get_message(msg_id, **get_kwargs)
            else:
                msg = gmail_engine_mod.get_message(msg_id, account=acc, service=service_cache[acc])
            resolved_acc = acc
            break
        except Exception as exc:
            last_exc = exc

    if msg is None:
        base_summary = summary or {}
        fallback_entry: Dict[str, Any] = {
            "id": msg_id,
            "account": base_summary.get("account") or resolved_acc,
            "thread_id": base_summary.get("thread_id", ""),
            "subject": base_summary.get("subject", ""),
            "sender": base_summary.get("sender", ""),
            "date": base_summary.get("date", ""),
            "labels": base_summary.get("labels", []),
            "snippet": base_summary.get("snippet", ""),
            "body_error": f"Failed to hydrate full body: {last_exc}",
        }
        # Preserve recipient headers from Phase-1 metadata when hydration fails so warm-intro/CC context survives.
        summary_to = str(base_summary.get("to") or "").strip()
        summary_cc = str(base_summary.get("cc") or "").strip()
        if summary_to:
            fallback_entry["to"] = summary_to
        if summary_cc:
            fallback_entry["cc"] = summary_cc
        return fallback_entry

    full_body = str(msg.get("body") or "")
    raw_attachments = msg.get("attachments") or []
    inline_media = msg.get("inline_media") or []
    non_text_notice = str(msg.get("non_text_notice") or "").strip()
    effective_acc = msg.get("account", resolved_acc)
    to_header = str(msg.get("to") or "").strip()
    cc_header = str(msg.get("cc") or "").strip()

    # Build sanitized attachment metadata list (replacing raw unbounded `extracted_text` with bounded preview + `cache://`)
    sanitized_attachments: List[Any] = []
    extracted_doc_sections: List[str] = []
    cache_key: Optional[str] = None
    try:
        from nexus.core.conversation_cache import get_active_conversation_id, put_capture

        convo_id = get_active_conversation_id()
    except Exception:
        convo_id = None
        put_capture = None  # type: ignore[assignment]

    for att_idx, att in enumerate(raw_attachments, start=1):
        if not isinstance(att, dict):
            sanitized_attachments.append(att)
            continue

        att_copy = {k: v for k, v in att.items() if k != "extracted_text"}
        extracted_text = str(att.get("extracted_text") or "").strip()
        if extracted_text:
            att_cache_key: Optional[str] = None
            if convo_id and put_capture is not None:
                try:
                    att_cache_key = put_capture(
                        conversation_id=convo_id,
                        source_type="email_attachment",
                        title=f"{att.get('filename', 'attachment')} ({msg.get('subject') or msg['id']})",
                        content=extracted_text,
                        source_url=att.get("saved_path"),
                        cache_key=f"cache://email/{msg['id']}/att/{att_idx}",
                    )
                except Exception:
                    att_cache_key = None

            att_copy["extracted_chars"] = len(extracted_text)
            att_copy["text_preview"] = extracted_text[:1500]
            if att_cache_key:
                att_copy["cache_key"] = att_cache_key
            if len(extracted_text) > 1500:
                att_copy["text_truncated"] = True
                if att_cache_key:
                    att_copy["read_full_hint"] = (
                        f"Preview truncated ({len(extracted_text):,} chars total); "
                        f"call read_file('{att_cache_key}') for full attachment text/tables."
                    )

            section_meta = []
            if att_cache_key:
                section_meta.append(f"cache: {att_cache_key}")
            if att.get("saved_path"):
                section_meta.append(f"saved: {att['saved_path']}")
            meta_suffix = f" ({', '.join(section_meta)})" if section_meta else ""
            doc_excerpt = extracted_text[:4000]
            if len(extracted_text) > 4000:
                hint_key = f' — call read_file("{att_cache_key}") for full attachment' if att_cache_key else ""
                doc_excerpt += f"\n\n[Truncated at 4,000 of {len(extracted_text):,} chars{hint_key}.]"
            extracted_doc_sections.append(
                f"## Attachment {att_idx}: {att.get('filename', '(unnamed)')}{meta_suffix}\n\n{doc_excerpt}"
            )
        sanitized_attachments.append(att_copy)

    if convo_id and put_capture is not None:
        try:
            recipient_lines = ""
            if to_header:
                recipient_lines += f"- **To:** {to_header}\n"
            if cc_header:
                recipient_lines += f"- **Cc:** {cc_header}\n"

            attachment_lines = ""
            if sanitized_attachments:
                att_summary = ", ".join(
                    (
                        f"{a['filename']} ({a['mime_type']}, {a['size']})"
                        + (f" [not saved: {a['skipped_reason']}]" if a.get("skipped_reason") else "")
                    )
                    if isinstance(a, dict)
                    else str(a)
                    for a in sanitized_attachments
                )
                attachment_lines += f"- **Attachments:** {att_summary}\n"
            if non_text_notice:
                attachment_lines += f"- **Non-Text Notice:** {non_text_notice}\n"

            extracted_append = ("\n\n" + "\n\n".join(extracted_doc_sections)) if extracted_doc_sections else ""
            email_doc = (
                f"# {msg.get('subject') or '(No Subject)'}\n"
                f"- **From:** {msg.get('sender') or ''}\n"
                f"{recipient_lines}"
                f"- **Date:** {msg.get('date') or ''}\n"
                f"- **Account:** {effective_acc}\n"
                f"- **Message ID:** {msg['id']}\n"
                f"- **Thread ID:** {msg.get('thread_id') or ''}\n"
                f"{attachment_lines}\n"
                f"{full_body}"
                f"{extracted_append}"
            )
            cache_key = put_capture(
                conversation_id=convo_id,
                source_type="email",
                title=str(msg.get("subject") or f"Email {msg['id']}"),
                content=email_doc,
                source_url=None,
                cache_key=f"cache://email/{msg['id']}",
            )
        except Exception:
            cache_key = None

    email_entry: Dict[str, Any] = {
        "id": msg["id"],
        "account": effective_acc,
        "thread_id": msg.get("thread_id", ""),
        "subject": msg.get("subject", ""),
        "sender": msg.get("sender", ""),
        "date": msg.get("date", ""),
        "labels": msg.get("labels", (summary or {}).get("labels", [])),
        "body": full_body[:_BODY_CHAR_LIMIT],
    }
    # Only include non-empty recipient headers and non-text metadata keys so simple emails stay lean
    if to_header:
        email_entry["to"] = to_header
    if cc_header:
        email_entry["cc"] = cc_header
    if sanitized_attachments:
        email_entry["attachments"] = sanitized_attachments
    if inline_media:
        email_entry["inline_media"] = inline_media
    if non_text_notice:
        email_entry["non_text_notice"] = non_text_notice
    if cache_key:
        email_entry["cache_key"] = cache_key
    return email_entry


# Signature breakdown for fetch_emails:
# - count: int = 10 limits the total number of emails to collect across accounts.
# - include_archived: bool = False sweeps `in:inbox` (all inbox emails regardless of labels) by default; True includes archived mail.
# - query: str = "" optional Gmail search filter (leave empty for a general inbox sweep).
# - account: str = "all" targets all configured Gmail accounts or a single concrete alias/email.
# - include_body: bool = False returns lightweight metadata + snippet by default (two-phase scan-then-hydrate); True hydrates up to 20 bodies immediately.
# - message_ids: Optional[List[str]] = None batch-hydrates full bodies (plus cache://email/<id> & non-text notices) for exact selected Gmail IDs.
# - save_attachments: bool = False saves policy-allowed attachments/raster photos to `logs/email_attachments/<id>/` when hydrating.
# - save_attachments_filter: Literal["safe", "images_only"] = "safe" restricts disk staging to safe docs+raster images or raster images (<= 5 MB) only.
@tool
def fetch_emails(
    count: int = 10,
    include_archived: bool = False,
    query: str = "",
    account: str = "all",
    include_body: bool = False,
    message_ids: Optional[List[str]] = None,
    save_attachments: bool = False,
    save_attachments_filter: Literal["safe", "images_only"] = "safe",
) -> str:
    """Two-phase Gmail scan & hydration (`cache://email/<id>`). Follow `[[Protocol - Email Triage]]` on sweeps.

    Args:
        count: Max scan emails (default 10).
        include_archived: Include non-inbox mail.
        query: Gmail search filter (`OR` terms).
        account: `'all'`, `'default'`, or alias/email.
        include_body: Hydrate up to 20 bodies immediately.
        message_ids: Exact IDs to batch-hydrate.
        save_attachments: Stage policy-allowed files in `logs/email_attachments/<id>/` (blocks scripts/HTML/SVG/macros/archives).
        save_attachments_filter: `'safe'` (default: jpeg/png/webp <= 5 MB + safe docs <= 25 MB) or `'images_only'` (jpeg/png/webp <= 5 MB only).
    """
    from nexus.shared_tools import gmail_engine

    try:
        # Cache one Discovery Resource per account across the loop so we don't rebuild clients N times
        service_cache: dict[str, object] = {}

        # Mode 1: Selective batch hydration by exact Gmail message IDs
        if message_ids:
            deduped_ids: List[str] = []
            seen_ids: set[str] = set()
            for raw_id in message_ids:
                cleaned_id = str(raw_id or "").strip()
                if cleaned_id and cleaned_id not in seen_ids:
                    seen_ids.add(cleaned_id)
                    deduped_ids.append(cleaned_id)

            if account.lower() == "all":
                candidate_accounts = [
                    acc for acc in gmail_engine.list_available_accounts()
                    if acc.lower() != "all"
                ] or ["default"]
            else:
                candidate_accounts = [account]

            hydrated = [
                _hydrate_email_message_entry(
                    msg_id=mid,
                    candidate_accounts=candidate_accounts,
                    summary=None,
                    service_cache=service_cache,
                    gmail_engine_mod=gmail_engine,
                    save_attachments=save_attachments,
                    save_attachments_filter=save_attachments_filter,
                )
                for mid in deduped_ids
            ]
            return json.dumps(hydrated, ensure_ascii=False)

        # Mode 2: Search / sweep (`list_messages` metadata+snippets first; optional immediate body hydration)
        summaries = gmail_engine.list_messages(
            query=query,
            max_results=count,
            account=account,
            include_archived=include_archived,
        )
        emails = []
        for idx, s in enumerate(summaries):
            msg_acc = s.get("account") or (account if account.lower() != "all" else "default")
            summary_to = str(s.get("to") or "").strip()
            summary_cc = str(s.get("cc") or "").strip()
            if not include_body:
                entry = {
                    "id": s.get("id"),
                    "account": msg_acc,
                    "thread_id": s.get("thread_id"),
                    "subject": s.get("subject"),
                    "sender": s.get("sender"),
                    "date": s.get("date"),
                    "labels": s.get("labels", []),
                    "snippet": s.get("snippet", ""),
                }
                if summary_to:
                    entry["to"] = summary_to
                if summary_cc:
                    entry["cc"] = summary_cc
                emails.append(entry)
                continue

            if idx >= _FETCH_EMAILS_AUTO_BODY_CAP:
                entry = {
                    "id": s.get("id"),
                    "account": msg_acc,
                    "thread_id": s.get("thread_id"),
                    "subject": s.get("subject"),
                    "sender": s.get("sender"),
                    "date": s.get("date"),
                    "labels": s.get("labels", []),
                    "snippet": s.get("snippet", ""),
                    "body_omitted_reason": (
                        f"Summary only beyond first {_FETCH_EMAILS_AUTO_BODY_CAP} full bodies; "
                        f"call fetch_emails(message_ids=['{s.get('id')}'], account='{msg_acc}') for full body."
                    ),
                }
                if summary_to:
                    entry["to"] = summary_to
                if summary_cc:
                    entry["cc"] = summary_cc
                emails.append(entry)
                continue

            emails.append(
                _hydrate_email_message_entry(
                    msg_id=s["id"],
                    candidate_accounts=[msg_acc],
                    summary=s,
                    service_cache=service_cache,
                    gmail_engine_mod=gmail_engine,
                    save_attachments=save_attachments,
                    save_attachments_filter=save_attachments_filter,
                )
            )
        return json.dumps(emails, ensure_ascii=False)
    except Exception as exc:
        return json.dumps([{"error": f"fetch_emails failed: {exc}"}])


# Shared multi-account Gmail resolution helper used by `fetch_emails`, `modify_emails`, and `trash_emails`.
def _resolve_gmail_candidate_accounts(account: str, gmail_engine_mod: Any) -> List[str]:
    """Return concrete Gmail account aliases to query, expanding `'all'` without triggering reserved alias loops."""
    if (account or "").strip().lower() == "all":
        return [
            acc for acc in gmail_engine_mod.list_available_accounts()
            if acc.lower() != "all"
        ] or ["default"]
    return [account or "default"]


# Executes a per-message Gmail write callable across concrete candidate accounts with client caching.
# - op_fn: Callable taking `(message_id, account, service)` and returning a JSON-serializable status value.
def _run_gmail_batch_action(
    message_ids: List[str],
    account: str,
    action_name: str,
    op_fn: Any,
) -> str:
    """Apply a Gmail mutation across deduplicated `message_ids` with multi-account fallback and JSON reporting."""
    from nexus.shared_tools import gmail_engine

    # Deduplicate non-empty message IDs while preserving caller order
    deduped_ids: List[str] = []
    seen: set[str] = set()
    for raw_id in message_ids or []:
        cleaned = str(raw_id or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            deduped_ids.append(cleaned)

    if not deduped_ids:
        return json.dumps({"error": f"`message_ids` cannot be empty in `{action_name}`."})

    try:
        candidates = _resolve_gmail_candidate_accounts(account, gmail_engine)
    except Exception as exc:
        return json.dumps({"error": f"{action_name} failed to resolve accounts: {exc}"})

    # Cache one Gmail Discovery client per account across all message IDs in the batch
    service_cache: dict[str, object] = {}
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []

    for mid in deduped_ids:
        last_exc: Optional[Exception] = None
        matched = False
        for acc in candidates:
            try:
                if acc not in service_cache:
                    service_cache[acc] = gmail_engine.get_gmail_service(account=acc)
                outcome = op_fn(mid, acc, service_cache[acc], gmail_engine)
                results.append({"id": mid, "account": acc, "result": outcome})
                matched = True
                break
            except Exception as exc:
                last_exc = exc
        if not matched:
            errors.append({"id": mid, "error": str(last_exc or "Unknown error")})

    return json.dumps({"results": results, "errors": errors}, ensure_ascii=False)


# Signature breakdown for modify_emails:
# - message_ids: List[str] of Gmail message IDs to mutate in one batch.
# - add_labels / remove_labels: Optional[List[str]] of human label names (e.g. "INBOX", "UNREAD", "Receipts").
# - account: str target mailbox alias or "all" to probe configured accounts for each ID.
@tool
def modify_emails(
    message_ids: List[str],
    add_labels: Optional[List[str]] = None,
    remove_labels: Optional[List[str]] = None,
    account: str = "default",
) -> str:
    """Add or remove Gmail labels on message IDs (e.g. `remove_labels=["INBOX"]` to archive).

    Confirm with the user before mutating mail per `[[Protocol - Email Triage]]`.

    Args:
        message_ids: Gmail message IDs to update.
        add_labels: Label names to add (e.g. `["Receipts"]`).
        remove_labels: Label names to remove (e.g. `["INBOX", "UNREAD"]`).
        account: Target account alias or `"all"`.
    """
    if not add_labels and not remove_labels:
        return json.dumps({"error": "Specify at least one label in `add_labels` or `remove_labels`."})

    return _run_gmail_batch_action(
        message_ids=message_ids,
        account=account,
        action_name="modify_emails",
        op_fn=lambda mid, acc, svc, gm: gm.modify_labels(
            message_id=mid,
            add=add_labels,
            remove=remove_labels,
            account=acc,
            service=svc,
        ),
    )


@tool
def trash_emails(
    message_ids: List[str],
    account: str = "default",
) -> str:
    """Move Gmail message IDs to Trash (recoverable for 30 days; confirm with user first).

    Args:
        message_ids: Gmail message IDs to move to Trash.
        account: Target account alias or `"all"`.
    """
    return _run_gmail_batch_action(
        message_ids=message_ids,
        account=account,
        action_name="trash_emails",
        op_fn=lambda mid, acc, svc, gm: gm.trash_message(message_id=mid, account=acc, service=svc),
    )


@tool
def create_email_draft(
    to: str,
    subject: str,
    body: str,
    reply_to_message_id: Optional[str] = None,
    account: str = "default",
    send_as: Optional[str] = None,
    attachments: Optional[List[str]] = None,
) -> str:
    """Create a Gmail draft without sending (user reviews and sends manually in Gmail).

    Args:
        to: Recipient email address(es), comma-separated.
        subject: Email subject line.
        body: Plain-text draft body.
        reply_to_message_id: Optional Gmail message ID to thread this draft as a reply.
        account: Concrete account alias (or `"all"` when `send_as` is provided).
        send_as: Optional verified Gmail `'Send mail as'` email for the `From` header.
        attachments: Optional local file paths to attach (<= 25 MB total).
    """
    from nexus.shared_tools import gmail_engine

    try:
        res = gmail_engine.create_draft(
            to=to,
            subject=subject,
            body=body,
            reply_to_message_id=reply_to_message_id,
            account=account,
            send_as=send_as,
            attachments=attachments,
        )
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": f"create_email_draft failed: {exc}"})


@tool
def send_self_email(
    subject: str,
    body: str,
    render_markdown: bool = True,
    account: str = "default",
) -> str:
    """Send a digest email strictly to Bill's primary self Gmail address (never third-party recipients).

    Args:
        subject: Email subject line.
        body: Markdown (or plain-text) email body; converted to styled HTML tables/links when `render_markdown=True`.
        render_markdown: Convert Markdown body to multipart HTML + plain text (default: True).
        account: Primary self mailbox alias (default: `"default"`; secondary accounts are rejected).
    """
    from nexus.shared_tools import gmail_engine

    try:
        res = gmail_engine.send_self_email(
            subject=subject,
            body=body,
            account=account,
            render_markdown=render_markdown,
        )
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": f"send_self_email failed: {exc}"})


@tool
def get_calendar_schedule(days_ahead: int = 1, days_back: int = 0) -> str:
    """Fetch Google Calendar events for today, past days (`days_back`), or upcoming days (`days_ahead`).

    Args:
        days_ahead: Days forward from today (default: 1; set 0 when querying only past days).
        days_back: Days backward from today (default: 0).
    """
    from datetime import datetime, time, timedelta
    from nexus.shared_tools.calendar_engine import format_events_as_markdown, list_events

    now_local = datetime.now().astimezone()
    safe_days_back = max(0, days_back)
    start_dt = datetime.combine(now_local.date() - timedelta(days=safe_days_back), time.min).astimezone()
    end_offset = max(-safe_days_back, days_ahead - 1)
    end_dt = datetime.combine(now_local.date() + timedelta(days=end_offset), time.max).astimezone()

    # Execute Google Calendar API query within defensive try/except wrapper
    try:
        events = list_events(start_iso=start_dt.isoformat(), end_iso=end_dt.isoformat())
        if start_dt.date() == end_dt.date():
            title = f"Schedule ({start_dt.strftime('%A, %b %d')})"
        else:
            title = f"Schedule ({start_dt.strftime('%a, %b %d')} – {end_dt.strftime('%a, %b %d')})"
        return format_events_as_markdown(events, title=title)
    except Exception as exc:
        return f"❌ Failed to query calendar schedule: {exc}"


@tool
def create_calendar_event(
    summary: str,
    start_iso: str,
    end_iso: str,
    description: str = "",
    location: str = "",
    label: str = "",
    reminders: Optional[List[str]] = None,
    recurrence: Optional[List[str]] = None,
    time_zone: str = "",
) -> str:
    """Create a Google Calendar event.

    Args:
        summary: Event title.
        start_iso: RFC3339 datetime or `'YYYY-MM-DD'` date.
        end_iso: RFC3339 datetime or `'YYYY-MM-DD'` date.
        description: Optional event description.
        location: Optional location or meeting link.
        label: Optional Google Calendar event label name (e.g., 'Priority', 'Work', 'Life-Ops', 'Fitness', 'Routine') or label UUID. Leave empty for default calendar color (social/leisure).
        reminders: Optional custom alerts overriding calendar defaults (max 5), e.g. ["10m", "email:1d"] (popup default; accepts m/h/d/w or "popup:N"/"email:N", [] or ["none"] to mute). Omit for calendar defaults.
        recurrence: Optional RFC 5545 rules (e.g. ["RRULE:FREQ=WEEKLY;BYDAY=SU"]; no DTSTART/DTEND).
        time_zone: Optional IANA time zone (auto-resolved for timed recurring events).
    """
    from nexus.shared_tools.calendar_engine import create_event, format_recurrence_summary, format_reminders_summary

    # Call calendar creation service with defensive error handling
    try:
        res = create_event(
            summary=summary,
            start_iso=start_iso,
            end_iso=end_iso,
            description=description,
            location=location,
            label=label,
            reminders=reminders,
            recurrence=recurrence,
            time_zone=time_zone or None,
        )
        if res.get("status") == "error":
            return f"❌ Failed to create calendar event '{summary}': {res.get('error')}"
        label_tag = f" [{res.get('label')}]" if res.get("label") else ""
        reminder_tag = ""
        if reminders is not None:
            reminder_summary = format_reminders_summary(res.get("reminders"), include_default=True)
            if reminder_summary:
                reminder_tag = f" [Reminders: {reminder_summary}]"
        recurrence_tag = ""
        if res.get("recurrence"):
            recurrence_summary = format_recurrence_summary(res.get("recurrence"))
            if recurrence_summary and recurrence_summary != "none":
                recurrence_tag = f" [Recurrence: {recurrence_summary}]"
        return f"✅ Event created:{label_tag} '{res.get('summary')}' (ID: {res.get('id')}) from {res.get('start')} to {res.get('end')}.{reminder_tag}{recurrence_tag}"
    except Exception as exc:
        return f"❌ Failed to create calendar event '{summary}': {exc}"


@tool
def update_calendar_event(
    event_id: str,
    summary: str = "",
    start_iso: str = "",
    end_iso: str = "",
    description: str = "",
    location: str = "",
    label: str = "",
    reminders: Optional[List[str]] = None,
    recurrence: Optional[List[str]] = None,
    time_zone: str = "",
) -> str:
    """Update an existing Google Calendar event by `event_id` (from `get_calendar_schedule`).

    Args:
        event_id: Google Calendar event ID.
        summary: Optional updated title.
        start_iso: Optional updated RFC3339 start time.
        end_iso: Optional updated RFC3339 end time.
        description: Optional updated description.
        location: Optional updated location.
        label: Optional Google Calendar event label name (e.g., 'Priority', 'Work', 'Life-Ops', 'Fitness', 'Routine') or label UUID. Leave empty to keep existing label.
        reminders: Optional custom alerts (max 5), e.g. ["15m", "email:1d"], [] or ["none"] to mute, ["default"] to restore defaults. Omit to keep existing.
        recurrence: Optional RFC 5545 rules, or [] to clear. Omit to keep existing.
        time_zone: Optional IANA time zone when updating timed start/end.
    """
    from nexus.shared_tools.calendar_engine import format_recurrence_summary, format_reminders_summary, update_event

    # Defensively intercept HttpError (e.g. 404 Not Found) so invalid event IDs emit actionable strings rather than crashing the turn
    try:
        res = update_event(
            event_id=event_id,
            summary=summary or None,
            start_iso=start_iso or None,
            end_iso=end_iso or None,
            description=description or None,
            location=location or None,
            label=label or None,
            reminders=reminders,
            recurrence=recurrence,
            time_zone=time_zone or None,
        )
        if res.get("status") == "error":
            return f"❌ Failed to update calendar event '{event_id}': {res.get('error')}. Verify event ID with get_calendar_schedule()."
        label_tag = f" [{res.get('label')}]" if res.get("label") else ""
        reminder_tag = ""
        if reminders is not None:
            reminder_summary = format_reminders_summary(res.get("reminders"), include_default=True)
            if reminder_summary:
                reminder_tag = f" [Reminders: {reminder_summary}]"
        recurrence_tag = ""
        if recurrence is not None:
            recurrence_summary = format_recurrence_summary(res.get("recurrence"))
            if recurrence_summary:
                recurrence_tag = f" [Recurrence: {recurrence_summary}]"
        return f"✅ Event updated:{label_tag} '{res.get('summary')}' (ID: {res.get('id')}).{reminder_tag}{recurrence_tag}"
    except Exception as exc:
        return f"❌ Failed to update calendar event '{event_id}': {exc}"


@tool
def delete_calendar_event(event_id: str) -> str:
    """Delete an event from Google Calendar by its unique ID.

    Args:
        event_id: The unique Google Calendar event ID (as returned by `get_calendar_schedule`).
    """
    from nexus.shared_tools.calendar_engine import delete_event

    # Delete calendar event defensively; returns clean status string back to LLM
    try:
        ok = delete_event(event_id=event_id)
        if ok:
            return f"✅ Event deleted: ID '{event_id}'."
        return f"❌ Failed to delete event '{event_id}': Event not found or deletion failed on Google Calendar."
    except Exception as exc:
        return f"❌ Failed to delete event '{event_id}': {exc}"


# ── 4b. Google Contacts (People API v1) Tools ────────────────────────────────

@tool
def search_contacts(
    query: str = "",
    resource_name: str = "",
    max_results: int = 20,
    include_other_contacts: bool = True,
) -> str:
    """Search, list, or fetch Google Contacts (My Contacts + optional Other Contacts).

    Args:
        query: Name, email, phone fragment, company, or notes search. Empty lists My Contacts.
        resource_name: Exact ID (`people/...` or `otherContacts/...`) to fetch one contact directly.
        max_results: Max results (default 20).
        include_other_contacts: Also search Gmail auto-saved Other Contacts (default True).
    """
    from nexus.shared_tools.contacts_engine import (
        format_contacts_as_markdown,
        get_contact,
        list_contacts,
        search_contacts as _search_contacts,
    )

    try:
        if resource_name.strip():
            res = get_contact(resource_name=resource_name)
            if res.get("status") == "error":
                return f"❌ Failed to fetch contact '{resource_name}': {res.get('error')}"
            return format_contacts_as_markdown([res], title=f"Contact: {res.get('display_name')}")

        if query.strip():
            res = _search_contacts(
                query=query,
                max_results=max_results,
                include_other_contacts=include_other_contacts,
            )
            if res.get("status") == "error":
                return f"❌ Failed to search contacts for '{query}': {res.get('error')}"
            return format_contacts_as_markdown(
                res.get("contacts") or [],
                title=f"Contacts matching '{query}'",
                warnings=res.get("warnings"),
            )

        res = list_contacts(max_results=max_results, include_other_contacts=False)
        if res.get("status") == "error":
            return f"❌ Failed to list contacts: {res.get('error')}"
        return format_contacts_as_markdown(
            res.get("contacts") or [],
            title="Google Contacts",
            warnings=res.get("warnings"),
        )
    except Exception as exc:
        return f"❌ Failed to query Google Contacts: {exc}"


@tool
def create_contact(
    given_name: str = "",
    family_name: str = "",
    emails: Optional[List[str]] = None,
    phones: Optional[List[str]] = None,
    company: str = "",
    job_title: str = "",
    addresses: Optional[List[str]] = None,
    birthday: str = "",
    notes: str = "",
    urls: Optional[List[str]] = None,
    nickname: str = "",
) -> str:
    """Create a saved Google Contact (My Contacts). Lists accept optional `label:value` strings (e.g. `work:a@b.com`).

    Args:
        given_name: First name.
        family_name: Last name.
        emails: Email list.
        phones: Phone list.
        company: Organization name.
        job_title: Job title.
        addresses: Postal address list.
        birthday: `YYYY-MM-DD`, `--MM-DD`, or `MM-DD`.
        notes: Plain-text notes.
        urls: URL list.
        nickname: Nickname.
    """
    from nexus.shared_tools.contacts_engine import create_contact as _create_contact

    try:
        res = _create_contact(
            given_name=given_name,
            family_name=family_name,
            emails=emails,
            phones=phones,
            company=company,
            job_title=job_title,
            addresses=addresses,
            birthday=birthday,
            notes=notes,
            urls=urls,
            nickname=nickname,
        )
        if res.get("status") == "error":
            return f"❌ Failed to create contact: {res.get('error')}"
        details: List[str] = []
        if res.get("phones"):
            details.append(f"Phone: {', '.join(p['value'] for p in res['phones'])}")
        if res.get("emails"):
            details.append(f"Email: {', '.join(e['value'] for e in res['emails'])}")
        suffix = f" ({'; '.join(details)})" if details else ""
        return f"✅ Contact created: {res.get('display_name')} (ID: `{res.get('resource_name')}`){suffix}."
    except Exception as exc:
        return f"❌ Failed to create contact: {exc}"


@tool
def update_contact(
    resource_name: str,
    given_name: Optional[str] = None,
    family_name: Optional[str] = None,
    emails: Optional[List[str]] = None,
    phones: Optional[List[str]] = None,
    company: Optional[str] = None,
    job_title: Optional[str] = None,
    addresses: Optional[List[str]] = None,
    birthday: Optional[str] = None,
    notes: Optional[str] = None,
    urls: Optional[List[str]] = None,
    nickname: Optional[str] = None,
    replace_lists: bool = False,
) -> str:
    """Update a My Contacts entry (`people/...`) via fetch-then-merge. Omit fields to keep them; pass `""` to clear text fields.

    Args:
        resource_name: Contact ID from `search_contacts`.
        given_name: New first name.
        family_name: New last name.
        emails: Emails to merge (or replace).
        phones: Phones to merge (or replace).
        company: New company.
        job_title: New job title.
        addresses: Addresses to merge (or replace).
        birthday: `YYYY-MM-DD`, `--MM-DD`, `MM-DD`, or `""`.
        notes: Notes or `""`.
        urls: URLs to merge (or replace).
        nickname: Nickname or `""`.
        replace_lists: If True, overwrite/clear list fields instead of merging (default False).
    """
    from nexus.shared_tools.contacts_engine import update_contact as _update_contact

    try:
        res = _update_contact(
            resource_name=resource_name,
            given_name=given_name,
            family_name=family_name,
            emails=emails,
            phones=phones,
            company=company,
            job_title=job_title,
            addresses=addresses,
            birthday=birthday,
            notes=notes,
            urls=urls,
            nickname=nickname,
            replace_lists=replace_lists,
        )
        if res.get("status") == "error":
            return f"❌ Failed to update contact '{resource_name}': {res.get('error')}"
        return f"✅ Contact updated: {res.get('display_name')} (ID: `{res.get('resource_name')}`)."
    except Exception as exc:
        return f"❌ Failed to update contact '{resource_name}': {exc}"


# ── 5. Live Web, Browser Bridge, YouTube & Domain Utilities ──────────────────

# Signature breakdown:
# - query: Search string sent to Tavily (avoid hardcoding stale year anchors unless looking for historical data)
# - max_results: Bounded result count (default 5)
# - search_depth: "basic" (fast lookup) or "advanced" (deep extraction for clinical/technical/company research)
# - topic: "general", "news", or "finance"
# - include_domains / exclude_domains: Optional domain filter lists (e.g. ["pubmed.ncbi.nlm.nih.gov"])
@tool
def search_web(
    query: str,
    max_results: int = 5,
    search_depth: str = "basic",
    topic: str = "general",
    include_domains: Optional[List[str]] = None,
    exclude_domains: Optional[List[str]] = None,
) -> str:
    """Search the live web via Tavily; returns a Markdown digest with exact source URLs.

    Args:
        query: Search query string.
        max_results: Max results (1–15, default: 5).
        search_depth: `"basic"` (default) or `"advanced"`.
        topic: `"general"` (default), `"news"`, or `"finance"`.
        include_domains: Optional domain allowlist.
        exclude_domains: Optional domain blocklist.
    """
    from nexus.shared_tools.web_search import execute_web_search, format_search_results_as_markdown

    data = execute_web_search(
        query=query,
        max_results=max_results,
        search_depth=search_depth,
        topic=topic,
        include_domains=include_domains,
        exclude_domains=exclude_domains,
    )
    return format_search_results_as_markdown(data)


# Signature breakdown for list_browser_tabs:
# - group_name: Optional case-insensitive Chrome Tab Group title filter (e.g. "Jobs")
# - query: Optional substring filter matching tab title, URL, or group name
# - active_only: When True, returns only the currently focused tab in each Chrome window
# - profile: Optional Chrome profile label or `profile_id` filter (when omitted, lists all connected profiles)
@tool
def list_browser_tabs(
    group_name: Optional[str] = None,
    query: Optional[str] = None,
    active_only: bool = False,
    profile: Optional[str] = None,
) -> str:
    """List open Chrome tabs and Chrome Tab Groups (`tab_id`, profile, title, URL, group) read-only.

    Args:
        group_name: Optional Chrome Tab Group title filter.
        query: Optional substring filter across title, URL, or group.
        active_only: Set True for only the focused tab (default: False).
        profile: Optional Chrome profile label or `profile_id` filter (lists all connected profiles when omitted).
    """
    from nexus.shared_tools.browser_bridge import format_tabs_as_markdown, list_tabs

    extra_kwargs: Dict[str, Any] = {}
    if isinstance(profile, str) and profile.strip():
        extra_kwargs["profile"] = profile.strip()
    result = list_tabs(group_name=group_name, query=query, active_only=active_only, **extra_kwargs)
    return format_tabs_as_markdown(result)


# Signature breakdown for read_browser_tabs:
# - tab_ids: Optional list of integer Chrome tab IDs (from `list_browser_tabs` / `open_browser_tabs`) to extract in parallel
# - group_name: Optional Chrome Tab Group title to extract all tabs from
# - query: Optional substring filter on tab title or URL
# - active_only: Set True to read only the currently focused Chrome tab
# - max_chars: Maximum Markdown character budget per tab (default 35,000)
# - include_refs: Set True to stamp `ref=f0_1` handles on form controls, SPA nav/sidebar/tab/pagination/expand controls, and safe `<form method="get">` filter submits
# - navigate_url: Optional HTTP(S) URL to navigate a single target tab to before reading
# - scroll_direction: Optional viewport/SPA container scroll direction (`up`, `down`, `top`, `bottom`)
# - scroll_passes: Number of scroll passes (0-10) before extraction
# - hover_ref: Optional `ref` handle from `include_refs=True` to hover (triggering JS flyout submenus/tooltips) before clicking/reading
# - click_ref: Optional non-destructive or safe `<form method="get">` filter `ref` handle from `include_refs=True` to click before reading
# - save_media: Set True to save visible thread/modal/primary images and read-only PDF/blob documents locally
# - capture_screenshot: Set True to capture a downscaled JPEG viewport screenshot (brief focus-and-restore)
# - annotate_refs: Set True alongside capture_screenshot + include_refs to overlay Set-of-Mark `[ref]` badges
# - selector: Optional CSS selector scoping DOM extraction to matching elements
# - text_filter: Optional case-insensitive Markdown heading or text slice filter applied before truncation
# - allow_save: Set True to allow gated Save/Update clicks
# - allow_user_tab_navigation: User-authorized only; permits `navigate_url` on pre-existing user tabs
# - profile: Optional Chrome profile label or `profile_id` filter (auto-routes by `tab_id` or fans out when omitted)
@tool
def read_browser_tabs(
    tab_ids: Optional[List[int]] = None,
    group_name: Optional[str] = None,
    query: Optional[str] = None,
    active_only: bool = False,
    max_chars: int = 35000,
    include_refs: bool = False,
    navigate_url: Optional[str] = None,
    scroll_direction: Optional[str] = None,
    scroll_passes: int = 0,
    hover_ref: Optional[str] = None,
    click_ref: Optional[str] = None,
    save_media: bool = False,
    capture_screenshot: bool = False,
    annotate_refs: bool = True,
    selector: Optional[str] = None,
    text_filter: Optional[str] = None,
    allow_save: bool = False,
    allow_user_tab_navigation: bool = False,
    profile: Optional[str] = None,
) -> str:
    """Read live Chrome tabs concurrently to `cache://tab/<slug>` with optional slicing, refs, nav, scroll, click, media, or screenshot.

    Args:
        tab_ids: Tab IDs to read in parallel.
        group_name: Tab Group filter.
        query: Title/URL filter.
        active_only: Focused tab only.
        max_chars: Max Markdown chars/tab (default 35000).
        include_refs: Stamp `[ref]` handles (blocks destructive actions).
        navigate_url: Navigate single tab first (agent-opened tabs only unless `allow_user_tab_navigation=True`).
        scroll_direction: `up|down|top|bottom`.
        scroll_passes: Passes (`0-10`).
        hover_ref: Hover `ref` for JS flyouts.
        click_ref: Click non-destructive/GET `ref`.
        save_media: Save images/PDFs to `logs/browser_media/`.
        capture_screenshot: Capture JPEG viewport screenshot.
        annotate_refs: Paint `[ref]` Set-of-Mark badges.
        selector: CSS scope selector.
        text_filter: Heading/text slice.
        allow_save: Allow gated Save/Update clicks.
        allow_user_tab_navigation: User-authorized only — set True only when the user explicitly asked to navigate a pre-existing tab.
        profile: Chrome profile label/ID.
    """
    import time
    from nexus.shared_tools.browser_audit import (
        build_read_tabs_audit,
        record_browser_audit_for_output,
    )
    from nexus.shared_tools.browser_bridge import format_tab_reads_as_markdown, read_tabs

    # Guard against navigating pre-existing user tabs (only tabs opened by `open_browser_tabs` are freely navigable).
    if isinstance(navigate_url, str) and navigate_url.strip() and not allow_user_tab_navigation:
        with _AGENT_OPENED_TAB_IDS_LOCK:
            unauthorized_ids = (
                [tid for tid in tab_ids if tid not in _AGENT_OPENED_TAB_IDS]
                if tab_ids
                else None
            )
        if not tab_ids or unauthorized_ids:
            ids_label = unauthorized_ids if unauthorized_ids else "unspecified"
            return (
                f"Refusing to navigate pre-existing user tab(s) {ids_label}: "
                "open your own tab with `open_browser_tabs(urls=[...], profile=...)` and read that instead. "
                "Set `allow_user_tab_navigation=True` only when the user explicitly asked you to navigate that tab."
            )

    t0 = time.perf_counter()
    extra_kwargs: Dict[str, Any] = {}
    if navigate_url is not None:
        extra_kwargs["navigate_url"] = navigate_url
    if scroll_direction is not None:
        extra_kwargs["scroll_direction"] = scroll_direction
    if scroll_passes:
        extra_kwargs["scroll_passes"] = scroll_passes
    if hover_ref is not None:
        extra_kwargs["hover_ref"] = hover_ref
    if click_ref is not None:
        extra_kwargs["click_ref"] = click_ref
    if save_media:
        extra_kwargs["save_media"] = True
    if capture_screenshot:
        extra_kwargs["capture_screenshot"] = True
        extra_kwargs["annotate_refs"] = bool(annotate_refs)
    if selector is not None:
        extra_kwargs["selector"] = selector
    if text_filter is not None:
        extra_kwargs["text_filter"] = text_filter
    if allow_save:
        extra_kwargs["allow_save"] = True
    if isinstance(profile, str) and profile.strip():
        extra_kwargs["profile"] = profile.strip()

    result = read_tabs(
        tab_ids=tab_ids,
        group_name=group_name,
        query=query,
        active_only=active_only,
        max_chars=max_chars,
        include_refs=include_refs,
        **extra_kwargs,
    )
    formatted = format_tab_reads_as_markdown(result)
    record_browser_audit_for_output(
        "read_browser_tabs",
        formatted,
        build_read_tabs_audit(
            result,
            source="direct_tool",
            request_args={
                "tab_ids": tab_ids,
                "click_ref": click_ref,
                "hover_ref": hover_ref,
                "scroll_direction": scroll_direction,
                "scroll_passes": scroll_passes,
                "navigate_url": navigate_url,
                "selector": selector,
                "text_filter": text_filter,
                "allow_save": bool(allow_save),
            },
            duration_ms=int((time.perf_counter() - t0) * 1000),
        ),
    )
    return formatted


# Signature breakdown for open_browser_tabs:
# - urls: List[str] of 1-10 HTTP(S) URLs to open into Chrome tabs
# - group_name: Optional Chrome Tab Group title (reuses existing group in window or creates a new one)
# - group_color: Chrome Tab Group color enum (default "blue")
# - activate_first: If True, focuses the first newly opened tab
# - profile: Optional Chrome profile label or `profile_id` to open tabs in
@tool
def open_browser_tabs(
    urls: List[str],
    group_name: Optional[str] = None,
    group_color: str = "blue",
    activate_first: bool = False,
    profile: Optional[str] = None,
) -> str:
    """Open 1–10 `http(s)` URLs in Chrome tabs (optionally grouped) for batch `read_browser_tabs`/`close_browser_tabs`.

    Args:
        urls: 1–10 `http(s)` URLs.
        group_name: Optional Tab Group title.
        group_color: `blue|grey|red|yellow|green|pink|purple|cyan|orange`.
        activate_first: Focus first opened tab.
        profile: Chrome profile label/ID.
    """
    import time
    from nexus.shared_tools.browser_audit import (
        build_open_tabs_audit,
        record_browser_audit_for_output,
    )
    from nexus.shared_tools.browser_bridge import format_open_tabs_as_markdown, open_tabs

    t0 = time.perf_counter()
    extra_kwargs: Dict[str, Any] = {}
    if isinstance(profile, str) and profile.strip():
        extra_kwargs["profile"] = profile.strip()
    result = open_tabs(
        urls=urls,
        group_name=group_name,
        group_color=group_color,
        activate_first=activate_first,
        **extra_kwargs,
    )
    # Record every successfully opened tab ID so `read_browser_tabs(navigate_url=...)` permits navigating agent tabs.
    if isinstance(result, dict) and result.get("ok"):
        opened_tabs = (result.get("data") or {}).get("tabs") or []
        new_ids = [
            int(t["tab_id"])
            for t in opened_tabs
            if isinstance(t, dict) and t.get("tab_id") is not None
        ]
        if new_ids:
            with _AGENT_OPENED_TAB_IDS_LOCK:
                _AGENT_OPENED_TAB_IDS.update(new_ids)
    formatted = format_open_tabs_as_markdown(result)
    record_browser_audit_for_output(
        "open_browser_tabs",
        formatted,
        build_open_tabs_audit(
            result,
            source="direct_tool",
            urls=urls,
            group_name=group_name,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        ),
    )
    return formatted


# Signature breakdown for close_browser_tabs:
# - tab_ids: List[int] of 1-20 explicit positive integer Chrome `tab_id` handles (from `list_browser_tabs` / `open_browser_tabs`)
# - allow_pinned: bool flag; when False (default), pinned Chrome tabs are protected and reported as skipped
# - profile: Optional Chrome profile label or `profile_id` filter (auto-routed by `tab_id` when omitted)
@tool
def close_browser_tabs(
    tab_ids: List[int],
    allow_pinned: bool = False,
    profile: Optional[str] = None,
) -> str:
    """Close 1–20 explicit Chrome tabs by `tab_id` (skips pinned unless `allow_pinned=True`).

    Args:
        tab_ids: 1–20 integer `tab_id` handles.
        allow_pinned: Also close pinned tabs.
        profile: Chrome profile label/ID.
    """
    import time
    from nexus.shared_tools.browser_audit import (
        build_close_tabs_audit,
        record_browser_audit_for_output,
    )
    from nexus.shared_tools.browser_bridge import close_tabs, format_close_tabs_as_markdown

    t0 = time.perf_counter()
    extra_kwargs: Dict[str, Any] = {}
    if isinstance(profile, str) and profile.strip():
        extra_kwargs["profile"] = profile.strip()
    result = close_tabs(tab_ids=tab_ids, allow_pinned=allow_pinned, **extra_kwargs)
    formatted = format_close_tabs_as_markdown(result)
    record_browser_audit_for_output(
        "close_browser_tabs",
        formatted,
        build_close_tabs_audit(
            result,
            source="direct_tool",
            tab_ids=tab_ids,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        ),
    )
    return formatted


# Signature breakdown for fill_browser_form:
# - tab_id: int Chrome tab ID returned by `list_browser_tabs` / `read_browser_tabs`
# - fields: Dict[str, Any] mapping transient form refs (`f0_1`, etc.) to draft field values
# - submit_search: Optional bool; when True, dispatches synthetic `Enter` ONLY on safe client-side search/filter inputs
# - profile: Optional Chrome profile label or `profile_id` filter (auto-routed by `tab_id` when omitted)
@tool
def fill_browser_form(
    tab_id: int,
    fields: Optional[Dict[str, Any]] = None,
    submit_search: bool = False,
    profile: Optional[str] = None,
    files: Optional[Dict[str, str]] = None,
) -> str:
    """Draft-fill form controls or attach allowlisted local files by `[ref]` (blocks passwords/payment/SSN).

    Args:
        tab_id: Target Chrome `tab_id`.
        fields: Optional `{ref: value}` map.
        submit_search: Safe Enter trigger for search/filter boxes only.
        profile: Chrome profile label/ID.
        files: Optional `{ref: local_path}` map.
    """
    import time
    from nexus.shared_tools.browser_audit import (
        build_fill_form_audit,
        record_browser_audit_for_output,
    )
    from nexus.shared_tools.browser_bridge import fill_form, format_fill_form_as_markdown

    t0 = time.perf_counter()
    extra_kwargs: Dict[str, Any] = {}
    if submit_search:
        extra_kwargs["submit_search"] = True
    if files:
        extra_kwargs["files"] = files
    if isinstance(profile, str) and profile.strip():
        extra_kwargs["profile"] = profile.strip()
    result = fill_form(tab_id=tab_id, fields=fields, **extra_kwargs)
    formatted = format_fill_form_as_markdown(result)
    record_browser_audit_for_output(
        "fill_browser_form",
        formatted,
        build_fill_form_audit(
            result,
            source="direct_tool",
            requested_fields=fields,
            requested_files=files,
            submit_search=bool(submit_search),
            duration_ms=int((time.perf_counter() - t0) * 1000),
        ),
    )
    return formatted


# Signature breakdown for run_browser_task:
# - goal: Self-contained browser objective for the sandboxed cheap-model relay worker.
# - tab_ids / start_urls / group_name / profile: Explicit sandbox scoping (never touches unrelated background tabs).
# - model_tier: Clamped strictly to `"low"` (default) or `"ultralow"`.
# - visual_mode: `"auto"` (SoM screenshot on first visit & ambiguity), `"always"`, or `"off"`.
# - max_relays / steps_per_relay: Bounded relay rotation caps (defaults 4 × 15).
@tool
def run_browser_task(
    goal: str,
    tab_ids: Optional[List[int]] = None,
    start_urls: Optional[List[str]] = None,
    group_name: Optional[str] = None,
    profile: Optional[str] = None,
    model_tier: Literal["low", "ultralow"] = "low",
    visual_mode: Literal["auto", "always", "off"] = "auto",
    max_relays: int = 4,
    steps_per_relay: int = 15,
    allow_save: bool = False,
) -> str:
    """Delegate multi-step browsing, layout exploration, or form drafting to a sandboxed cheap-model visual relay worker.

    Args:
        goal: Clear objective and data/fields to collect or draft.
        tab_ids: Scoped existing `tab_id`s.
        start_urls: Optional HTTP(S) URLs to open in a grouped sandbox.
        group_name: Tab Group filter/name.
        profile: Chrome profile label/ID.
        model_tier: `"low"` or `"ultralow"`.
        visual_mode: `"auto"`, `"always"`, or `"off"`.
        max_relays: Relay legs (`1-8`, default 4).
        steps_per_relay: Steps/leg (`2-30`, default 15).
        allow_save: Allow gated Save/Update clicks.
    """
    from nexus.agent.browser_worker import execute_browser_task

    return execute_browser_task(
        goal=goal,
        tab_ids=tab_ids,
        start_urls=start_urls,
        group_name=group_name,
        profile=profile,
        model_tier=model_tier,
        visual_mode=visual_mode,
        max_relays=max_relays,
        steps_per_relay=steps_per_relay,
        allow_save=allow_save,
    )


# Default inline ceilings for `@tool read_webpage` so full articles stay in `cache://web/<slug>`
# while keeping inline replies compact under both `NexusAgent` context budgets and the 10 KiB IDE MCP cliff.
_READ_WEBPAGE_MAX_INLINE_CHARS: int = 7_500
_READ_WEBPAGE_MAX_INLINE_LINES: int = 200


# Signature breakdown for read_webpage:
# - url: Target http(s) URL to extract (checks `conversation_cache` first before fetching live HTML).
# - output_format: Extraction format (`"markdown"`, `"txt"`, `"json"`, `"xml"`).
# - full_content: When False (default), oversized cached Markdown/text returns a line-numbered preview + outline.
@tool
def read_webpage(url: str, output_format: str = "markdown", full_content: bool = False) -> str:
    """Extract clean webpage content (`trafilatura` + JSON-LD/meta fallback) and cache under `cache://web/<slug>`.

    Args:
        url: Target `http://` or `https://` URL.
        output_format: Output format (`"markdown"`, `"txt"`, `"json"`, or `"xml"`, default: `"markdown"`).
        full_content: Return full inline body instead of capped preview (default: False).
    """
    from nexus.shared_tools.read_webpage import scrape_url_with_cache

    content, cache_key = scrape_url_with_cache(url, output_format=output_format)
    if not content:
        return f"Error: Could not extract content from '{url}'."

    if cache_key and output_format in ("markdown", "txt"):
        short_key = cache_key[len("cache://"):] if cache_key.startswith("cache://") else cache_key
        if not full_content and len(content) > _READ_WEBPAGE_MAX_INLINE_CHARS:
            from nexus.shared_tools.vault_reader import (
                compute_unbounded_read_end_idx,
                format_heading_outline,
            )

            lines = content.splitlines()
            e_idx, _ = compute_unbounded_read_end_idx(
                lines,
                0,
                max_lines=_READ_WEBPAGE_MAX_INLINE_LINES,
                max_chars=_READ_WEBPAGE_MAX_INLINE_CHARS,
            )
            sliced = "\n".join(f"{i + 1}: {lines[i]}" for i in range(e_idx))
            outline = format_heading_outline(content)
            outline_block = f"\n{outline}" if outline else ""
            return (
                f"- **Cache Key:** `{cache_key}` *(embed verbatim via `{{{{cache:{short_key}}}}}`)*\n\n"
                f"--- {cache_key} (Lines 1-{e_idx} of {len(lines)}) ---\n"
                f"{sliced}\n\n"
                f"[Truncated: showing lines 1–{e_idx} of {len(lines)} ({len(sliced):,} of {len(content):,} chars). "
                f"Use `read_file(\"{cache_key}\", start_line={e_idx + 1}, end_line=...)` to read specific sections, "
                f"splice via `{{{{cache:{short_key}}}}}`, or pass `full_content=True`.]"
                f"{outline_block}"
            )
        return (
            f"- **Cache Key:** `{cache_key}` *(embed verbatim via `{{{{cache:{short_key}}}}}`)*\n\n"
            f"{content}"
        )
    return content


# Signature breakdown for get_youtube_transcript:
# - url_or_id: YouTube watch/short URL or 11-char video ID.
# - save_to_inbox: bool = False writes `Vault/0. Inbox/YouTube - <title>.md` (or `output_note_path`) directly.
# - output_note_path: Optional[str] Vault-relative path override (validated inside `VAULT_PATH`).
# - full_transcript: When False (default), returns a preview + jump index while keeping full text in `cache://youtube/<id>`.
@tool
def get_youtube_transcript(
    url_or_id: str,
    save_to_inbox: bool = False,
    output_note_path: Optional[str] = None,
    full_transcript: bool = False,
) -> str:
    """Fetch a YouTube video's transcript, cache under `cache://youtube/<id>`, and optionally save to Inbox.

    Args:
        url_or_id: YouTube URL or video ID.
        save_to_inbox: Save a formatted capture note to `Vault/0. Inbox/` (default: False).
        output_note_path: Optional Vault-relative path to save the note.
        full_transcript: Return full inline text instead of preview (default: False).
    """
    from nexus.shared_tools.youtube_transcript import (
        DEFAULT_YOUTUBE_MAX_INLINE_CHARS,
        fetch_youtube_transcript,
    )

    return fetch_youtube_transcript(
        url_or_id=url_or_id,
        save_to_inbox=save_to_inbox,
        output_note_path=output_note_path,
        max_inline_chars=None if full_transcript else DEFAULT_YOUTUBE_MAX_INLINE_CHARS,
    )


# Signature breakdown for render_resume_documents:
# - file_paths: List[str] of resume/cover-letter paths in `3.1.3. Professional Portfolio & Evidence/` (or `["all"]`).
# - formats: Optional[List[str]] subset of `["pdf", "docx"]` (defaults to both).
@tool
def render_resume_documents(
    file_paths: List[str],
    formats: Optional[List[str]] = None,
) -> str:
    """Compile portfolio Markdown resumes/cover letters to PDF (Playwright) and DOCX with page-fill metrics.

    Output PDF/DOCX filenames honor optional YAML frontmatter `output_filename` (defaulting to the source Markdown stem).

    Args:
        file_paths: Paths inside `3.1.3. Professional Portfolio & Evidence/` (or `["all"]`).
        formats: Formats to render (`["pdf", "docx"]` default).
    """
    from nexus.shared_tools.resume_engine.service import render_documents

    try:
        res = render_documents(file_paths=file_paths, formats=formats)
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"success": False, "error": f"render_resume_documents failed: {exc}"})


# Signature breakdown for ingest_phone_chat:
# - screens: int = 1 number of phone screens to scroll/capture via Android ADB.
# - raw: bool = False emits plain `[Me]/[Them]` lines instead of formatted Markdown.
# - save_to_inbox: bool = True persists the captured conversation to `Vault/0. Inbox/`.
# - device: Optional[str] ADB device serial when multiple Android devices are attached.
@tool
def ingest_phone_chat(
    screens: int = 1,
    raw: bool = False,
    save_to_inbox: bool = True,
    device: Optional[str] = None,
) -> str:
    """Capture the visible Android messaging thread over USB/wireless ADB and optionally save to `0. Inbox/`.

    Args:
        screens: Number of screens to scroll up and capture (default: 1).
        raw: Return plain `[Me]`/`[Them]` lines instead of Markdown (default: False).
        save_to_inbox: Save capture note under `Vault/0. Inbox/` (default: True).
        device: Optional ADB device serial.
    """
    from datetime import datetime
    from nexus.shared_tools import ingest_phone

    try:
        # Redirect interactive print() progress banners from `ingest_phone` to stderr so MCP stdio stays valid
        with contextlib.redirect_stdout(sys.stderr):
            resolved_device = ingest_phone.check_device(device)
            messages, app_package, contact_name = ingest_phone.capture_conversation(
                resolved_device, max(1, int(screens or 1)), 1.5
            )
    except SystemExit as exc:
        return f"Error: Android ADB capture failed (exit {exc.code}). Ensure USB debugging and ADB device connection."
    except Exception as exc:
        return f"Error: Android ADB capture failed: {exc}"

    if not messages:
        return "Error: No messages extracted. Make sure a chat thread is open on the connected Android screen."

    output = (
        ingest_phone.format_raw(messages)
        if raw
        else ingest_phone.format_markdown(messages, app_package, contact_name, max(1, int(screens or 1)))
    )

    if save_to_inbox:
        app_name = ingest_phone.APP_NAMES.get(app_package, "Chat")
        safe_contact = re.sub(r"[^\w\s-]", "", contact_name or "Unknown").strip() or "Unknown"
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        out_path = (VAULT_PATH / "0. Inbox" / f"Capture - {app_name} - {safe_contact} - {timestamp}.md").resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
        rel_path = f"Vault/{str(out_path.relative_to(VAULT_PATH.resolve())).replace(chr(92), '/')}"
        return f"- **Saved Note:** `{rel_path}`\n\n{output}"

    return output


# ── 6. Mobile Push Notification Tool (Telegram Bridge) ───────────────────────

# `message: str` is the Markdown or plain-text notification body to push to the user's phone.
@tool
def send_telegram_notification(message: str) -> str:
    """Send a push notification to the user's phone via the Telegram Mobile Bridge.

    Args:
        message: Concise Markdown or plain-text message body.
    """
    from nexus.shared_tools.telegram_bridge import send_telegram_message

    try:
        sent_ids = send_telegram_message(text=message)
        return f"📱 Sent Telegram notification to phone (message_ids={sent_ids})."
    except Exception as exc:
        return f"Error sending Telegram notification: {exc}"


# ── 8. Media Conversion & Transcription Tools (FFmpeg + Gemini File API) ─────

# `file_path: str` media path, filename, or `"latest"` for newest OBS recording in `~/Videos`.
# `output_format: str` target format (`"ogg"` default speech Opus, `"mp3"`, `"m4a"`, `"wav"`, `"flac"`, `"copy"`).
# `max_size_mb: float` per-file MiB cap (default `19.0`, guaranteeing `<20 MB`; `<= 0` disables).
# `audio_tracks: str` OBS track selector (`"mix"` default, `"first"`, `"0"`, `"1"`, `"0,1"`).
# `-> str` returns compact Markdown listing probe details, recent OBS recordings, or extracted audio file(s).
@tool
def extract_media_audio(
    file_path: str = "latest",
    output_format: str = "ogg",
    max_size_mb: float = 19.0,
    audio_tracks: str = "mix",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    trim_silence: bool = False,
    output_path: Optional[str] = None,
    probe_only: bool = False,
    list_recent: bool = False,
) -> str:
    """List/probe OBS videos or extract `<20 MB` audio (`logs/media_audio/`).

    Args:
        file_path: Path or `'latest'` (`~/Videos`).
        output_format: `ogg`, `mp3`, `m4a`, `wav`, `flac`, `copy`.
        max_size_mb: Max MiB/file (default 19).
        audio_tracks: `mix`, `first`, `0`, `1`, `0,1`.
        start_time: Clip start (`MM:SS`/sec).
        end_time: Clip end (`MM:SS`/sec).
        trim_silence: Drop pauses >1.5s.
        output_path: Output path override.
        probe_only: Inspect streams only.
        list_recent: List `~/Videos` recordings.
    """
    from nexus.shared_tools.media_engine import (
        extract_audio,
        format_extract_result_markdown,
        format_probe_markdown,
        list_recent_recordings,
        probe_media,
    )

    try:
        if list_recent:
            rows = list_recent_recordings(limit=10)
            if not rows:
                return "No video recordings found in `~/Videos`."
            return "\n".join(
                f"- `{r['name']}` ({r['size_mb']} MB, {r['modified_at']}) — `{r['path']}`"
                for r in rows
            )
        if probe_only:
            return format_probe_markdown(probe_media(file_path))
        result = extract_audio(
            file_path=file_path,
            output_path=output_path,
            output_format=output_format,
            max_size_mb=max_size_mb,
            audio_tracks=audio_tracks,
            start_time=start_time,
            end_time=end_time,
            trim_silence=trim_silence,
        )
        return format_extract_result_markdown(result)
    except Exception as exc:
        return f"Error processing media '{file_path}': {exc}"


# `file_path: str` relative (to Vault/Project/`~/Videos`), absolute path, or `"latest"` OBS recording.
# `output_note_path: Optional[str]` optional relative path in Vault to save Markdown transcript note.
# `include_timestamps: bool` whether to format transcript with [MM:SS] timestamps at speaker turns.
# `save_to_vault: bool` whether to persist the formatted transcript note into the Obsidian Vault.
# `include_visuals: bool` upload a 1-FPS 720p visual proxy and annotate `[Screen: ...]` actions.
# `audio_tracks: str` OBS audio track selector (`"mix"` default, `"0"`, `"1"`, `"0,1"`).
# `start_time / end_time: Optional[str]` optional clip bounds (`MM:SS` or seconds).
# `full_transcript: bool` False (default) returns compact digest + `cache://media/<slug>` + line index when >6000 chars.
# `-> str` returns compact digest/index or full verbatim transcript.
@tool
def transcribe_media(
    file_path: str,
    output_note_path: Optional[str] = None,
    include_timestamps: bool = True,
    save_to_vault: bool = True,
    include_visuals: bool = False,
    audio_tracks: str = "mix",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    full_transcript: bool = False,
) -> str:
    """Transcribe media (or `'latest'` OBS) via Gemini; caches at `cache://media/<slug>`.

    Args:
        file_path: Path or `'latest'` (`~/Videos`).
        output_note_path: Vault path (default `0. Inbox/Transcripts/`).
        include_timestamps: `[MM:SS]` markers (default True).
        save_to_vault: Save Vault note (default True).
        include_visuals: 1-FPS proxy for `[Screen: ...]`.
        audio_tracks: `mix`, `first`, `0`, `1`, `0,1`.
        start_time: Clip start (`MM:SS`/sec).
        end_time: Clip end (`MM:SS`/sec).
        full_transcript: Inline >6000 chars.
    """
    from nexus.shared_tools.transcribe_media import transcribe_media_file

    try:
        return transcribe_media_file(
            file_path=file_path,
            output_note_path=output_note_path,
            include_timestamps=include_timestamps,
            save_to_vault=save_to_vault,
            include_visuals=include_visuals,
            audio_tracks=audio_tracks,
            start_time=start_time,
            end_time=end_time,
            include_digest=True,
            max_inline_chars=None if full_transcript else 6000,
        )
    except Exception as exc:
        return f"Error transcribing media file '{file_path}': {exc}"


# ── 9. Conversation Spawning & Context Handoff Tool ──────────────────────────

# `title: str` is the concise topic label displayed in the Chat Sidebar (auto-prefixed with `🌿 ` when nested).
# `context_brief: str` is the self-contained Markdown handoff seeded into the fresh conversation's context window.
# `nest_under_current: bool` nests the spawned conversation under the active thread by default (`True`), or creates a root thread (`False`).
# `target_section: Optional[str]` optional Vault folder path whose live directory snapshot is appended to the seeded brief.
# `cache_keys: Optional[List[str]]` optional explicit `cache://...` keys or URLs to attach (in addition to keys cited in `context_brief`).
# `-> str` returns a compact creation receipt containing the new conversation's title, UUID, and any path/cache verification warnings.
@tool
def spawn_conversation(
    title: str,
    context_brief: str,
    nest_under_current: bool = True,
    target_section: Optional[str] = None,
    cache_keys: Optional[List[str]] = None,
) -> str:
    """Seed a new isolated "seed & wait" thread without firing an LLM turn (attaches `cache_keys` / cited `cache://` keys).

    Stage already-known Vault edits in the current turn instead of deferring them into `context_brief`.

    Args:
        title: Concise thread title.
        context_brief: Self-contained Markdown handoff brief.
        nest_under_current: Nest under current thread (True) or root (False).
        target_section: Optional Vault folder snapshot to append.
        cache_keys: Optional `cache://...` keys or cached URLs to attach.
    """
    from nexus.core.chat_branching import spawn_seeded_conversation
    from nexus.core.conversation_cache import get_active_conversation_id
    from nexus.core.hitl_queue import get_hitl_execution_context

    # Read `conversation_id` from ContextVar-backed execution context (propagated into both Head Agent & subagent threads)
    exec_ctx = get_hitl_execution_context()
    raw_parent_id = exec_ctx.get("conversation_id")
    # Treat the synthetic `"nexus_primary"` CLI/eval default as having no persistent parent row in `chats.db`
    # while still inheriting any captures cached under that active conversation ID.
    parent_id = raw_parent_id if (raw_parent_id and raw_parent_id != "nexus_primary") else None
    cache_source_id = (raw_parent_id or "").strip() or get_active_conversation_id()

    try:
        result = spawn_seeded_conversation(
            title=title,
            context_brief=context_brief,
            parent_conversation_id=parent_id,
            nest_under_parent=nest_under_current,
            target_section=target_section,
            source_cache_conversation_id=cache_source_id,
            cache_keys=cache_keys,
        )
        new_id = result["conversation_id"]
        created_title = result["title"]
        linked_parent = result.get("parent_conversation_id")
        inherited_count = int(result.get("inherited_captures") or 0)
        scope_note = (
            f"nested branch under `{linked_parent}`"
            if linked_parent
            else "standalone root conversation"
        )
        cache_note = f", attached captures: {inherited_count}" if inherited_count > 0 else ""
        receipt = (
            f"💬 Spawned {scope_note}: **{created_title}** "
            f"(conversation_id: `{new_id}`, seeded brief: {len(context_brief.strip()):,} chars{cache_note}). "
            f"Ready and waiting in the sidebar."
        )
        if result.get("section_warning"):
            receipt += f"\n{result['section_warning']}"
        if result.get("cache_warning"):
            receipt += f"\n{result['cache_warning']}"
        if result.get("warning_block"):
            receipt += f"\n{result['warning_block']}"
        return receipt
    except Exception as exc:
        return f"Error spawning conversation '{title}': {exc}"


# Signature breakdown for inspect_pdf_form:
# - pdf_path: Local path to the source `.pdf` form.
# - pages: Optional 1-indexed page numbers to inspect (default all).
# - render_grid: When True, writes labeled coordinate-grid PNG(s) under `logs/pdf_work/`.
# - detect_lines: When True on flat pages, returns NumPy-detected underline coords `{x0, x1, y, width}`.
@tool
def inspect_pdf_form(
    pdf_path: str,
    pages: Optional[List[int]] = None,
    render_grid: bool = True,
    detect_lines: bool = True,
    grid_step: int = 50,
) -> str:
    """Inspect a PDF form (`acroform`, `flat`, or `hybrid`), returning widgets or flat-page lines + gridded PNG paths.

    Args:
        pdf_path: Local path to the source `.pdf`.
        pages: Optional 1-indexed pages to inspect.
        render_grid: Save coordinate-grid PNG(s) for vision placement (default: True).
        detect_lines: Detect horizontal underlines on flat pages (default: True).
        grid_step: Major grid interval in PDF points (default: 50).
    """
    from nexus.shared_tools import pdf_engine

    try:
        res = pdf_engine.inspect_pdf_form(
            pdf_path=pdf_path,
            pages=pages,
            render_grid=render_grid,
            detect_lines=detect_lines,
            grid_step=grid_step,
        )
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": f"inspect_pdf_form failed: {exc}"})


# Signature breakdown for fill_pdf_form:
# - field_values: Dict mapping AcroForm `field_name` -> value.
# - text_overlays: List of `{page, x, y, text, font_size?, font?, color?, max_width?, align?}`.
# - checkmarks: List of `{page, x, y, style? ("check"|"x"), size?, color?}`.
# - image_overlays: List of `{page, rect: [x0, y0, x1, y1], image_path? ("default_signature")}`.
@tool
def fill_pdf_form(
    pdf_path: str,
    output_path: Optional[str] = None,
    field_values: Optional[Dict[str, Any]] = None,
    text_overlays: Optional[List[Dict[str, Any]]] = None,
    checkmarks: Optional[List[Dict[str, Any]]] = None,
    image_overlays: Optional[List[Dict[str, Any]]] = None,
    flatten: bool = True,
    render_preview: bool = True,
) -> str:
    """Fill AcroForm fields and/or flat PDF overlays (text, checkmarks, signature image) into a new PDF with QA preview PNGs.

    Args:
        pdf_path: Source `.pdf` path (never overwritten in-place).
        output_path: Output path (defaults to `logs/pdf_outputs/<stem>_filled.pdf`).
        field_values: AcroForm `{field_name: value}` map.
        text_overlays: Flat text items `{page, x, y, text, font_size?, font?, color?, max_width?, align?}`.
        checkmarks: Vector marks `{page, x, y, style?, size?, color?}`.
        image_overlays: Image stamps `{page, rect:[x0,y0,x1,y1], image_path?}`.
        flatten: Bake AcroForm widgets into page graphics (default: True).
        render_preview: Save filled page PNG(s) for visual QA (default: True).
    """
    from nexus.shared_tools import pdf_engine

    try:
        res = pdf_engine.fill_pdf_form(
            pdf_path=pdf_path,
            output_path=output_path,
            field_values=field_values,
            text_overlays=text_overlays,
            checkmarks=checkmarks,
            image_overlays=image_overlays,
            flatten=flatten,
            render_preview=render_preview,
        )
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": f"fill_pdf_form failed: {exc}"})
