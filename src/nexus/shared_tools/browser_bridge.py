"""
browser_bridge.py — Chrome Browser, Tab Group & Assisted-Draft Form Bridge for the Nexus Engine.

Connects to the local unpacked Chrome Extension (`src/nexus/shared_tools/browser_extension/`)
to list open tabs, inspect/create Chrome Tab Groups (`chrome.tabGroups`), extract clean
Markdown (and optional transient form refs) from the live rendered DOM of authenticated tabs,
and draft-fill form fields without ever auto-submitting.
"""
# argparse: Standard library CLI argument parser for `python -m nexus.shared_tools.browser_bridge`
import argparse
# asyncio: Standard library async I/O runtime used for standalone WebSocket server fallback
import asyncio
import base64
import hashlib
import http
import io
import json
import re
import sys
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Coroutine, Dict, List, Optional, Set
from urllib.parse import urlsplit

# httpx: Modern HTTP client used to query the FastAPI `/api/browser` relay when `start.ps1` is running
import httpx
# websockets: Standards-compliant WebSocket library used for standalone CLI mode when FastAPI is offline
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from nexus.core.constants import PROJECT_ROOT
from nexus.shared_tools import browser_formatters
from nexus.shared_tools.browser_formatters import reset_version_drift_warnings

# Loopback URLs and ports for communicating with the Chrome Extension
FASTAPI_BASE_URL = "http://127.0.0.1:8000/api/browser"
CLI_WS_HOST = "127.0.0.1"
CLI_WS_PORT = 8765
API_WS_PORT = 8000
EXPECTED_BRIDGE_VERSION = "1.9.6"
# Default per-tab Markdown budget (35K chars captures full job-board feeds like HiringCafe in 1 pass without adding cost on short pages)
DEFAULT_MAX_TAB_CHARS = 35000
MAX_OPEN_TABS = 10
MAX_CLOSE_TABS = 20
MAX_FILL_FIELDS = 50
MAX_SCROLL_PASSES = 10
MAX_UPLOAD_FILES = 5
MAX_SINGLE_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_TOTAL_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_UPLOAD_EXTENSIONS = frozenset({".pdf", ".docx", ".doc", ".txt", ".rtf", ".csv", ".png", ".jpg", ".jpeg", ".webp"})
_UPLOAD_MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".txt": "text/plain",
    ".rtf": "application/rtf",
    ".csv": "text/csv",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_BLOCKED_UPLOAD_SUFFIXES = frozenset({".key", ".pem", ".pfx", ".p12", ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm"})
_ALLOWED_LOG_UPLOAD_SUBDIRS = ("pdf_outputs", "uploads", "browser_media", "email_attachments", "gdrive_staging")
VALID_SCROLL_DIRECTIONS = frozenset({"up", "down", "top", "bottom"})
VALID_GROUP_COLORS = frozenset({"grey", "blue", "red", "yellow", "green", "pink", "purple", "cyan", "orange"})
EXTENSION_DIR: Path = PROJECT_ROOT / "src" / "nexus" / "shared_tools" / "browser_extension"
BROWSER_MEDIA_DIR: Path = PROJECT_ROOT / "logs" / "browser_media"


# ── Allowlisted Local File Upload Resolver ───────────────────────────────────

# Validates local paths strictly inside Vault/, allowlisted logs/ staging subfolders, or ~/Downloads,
# blocks secret/database/dotfile paths, checks magic-byte signatures, and base64-encodes bytes for
# `DataTransfer` attachment inside Chrome without exposing arbitrary host files to the extension or LLM.
def resolve_and_encode_browser_upload_files(
    files: Dict[str, str],
) -> tuple[Optional[Dict[str, Dict[str, Any]]], Optional[str]]:
    """Validate and base64-encode `{ref: local_path}` entries for safe Browser Bridge file upload."""
    if not isinstance(files, dict) or not files:
        return None, "`files` must be a non-empty dictionary mapping element refs to local file paths."
    if len(files) > MAX_UPLOAD_FILES:
        return None, f"Cannot upload more than {MAX_UPLOAD_FILES} files per call (received {len(files)})."

    allowed_roots: List[Path] = [
        (PROJECT_ROOT / "Vault").resolve(),
        *((PROJECT_ROOT / "logs" / sub).resolve() for sub in _ALLOWED_LOG_UPLOAD_SUBDIRS),
        (Path.home() / "Downloads").resolve(),
    ]

    def _is_within_root(candidate: Path, root: Path) -> bool:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            return False

    def _matches_magic_bytes(ext: str, raw: bytes) -> bool:
        if ext == ".pdf":
            return raw.startswith(b"%PDF-")
        if ext == ".png":
            return raw.startswith(b"\x89PNG\r\n\x1a\n")
        if ext in (".jpg", ".jpeg"):
            return raw.startswith(b"\xff\xd8\xff")
        if ext == ".webp":
            return len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        if ext == ".docx":
            return raw.startswith(b"PK\x03\x04")
        return True

    encoded_map: Dict[str, Dict[str, Any]] = {}
    total_bytes = 0

    for ref_key, raw_path in files.items():
        clean_ref = str(ref_key or "").strip()
        if not clean_ref:
            return None, "File upload ref keys cannot be empty."
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None, f"File path for ref '{clean_ref}' must be a non-empty string."

        try:
            resolved = Path(raw_path.strip()).expanduser().resolve(strict=True)
        except OSError as exc:
            return None, f"File for ref '{clean_ref}' does not exist or cannot be accessed: {exc}"

        if not resolved.is_file():
            return None, f"Path for ref '{clean_ref}' is not a regular file: {resolved.name}"

        # Reject dotfiles, secrets, vault metadata directories, keys, and SQLite databases anywhere in the path
        lower_parts = [p.lower() for p in resolved.parts]
        lower_name = resolved.name.lower()
        if (
            any(p in (".git", ".obsidian", ".trash", ".secrets") for p in lower_parts)
            or lower_name.startswith(".env")
            or lower_name.startswith(".")
            or any(lower_name.endswith(sfx) for sfx in _BLOCKED_UPLOAD_SUFFIXES)
        ):
            return None, f"Blocked sensitive or hidden file path for ref '{clean_ref}': {resolved.name}"

        if not any(_is_within_root(resolved, root) for root in allowed_roots):
            return None, (
                f"Blocked file path outside allowlisted upload roots (Vault/, logs/ staging, Downloads/) "
                f"for ref '{clean_ref}': {resolved.name}"
            )

        ext = resolved.suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            allowed_list = ", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))
            return None, f"Disallowed upload extension '{ext or '(none)'}' for '{resolved.name}'. Allowed: {allowed_list}"

        try:
            raw_bytes = resolved.read_bytes()
        except OSError as exc:
            return None, f"Failed to read upload file '{resolved.name}': {exc}"

        size_bytes = len(raw_bytes)
        if size_bytes == 0:
            return None, f"Upload file '{resolved.name}' is empty (0 bytes)."
        if size_bytes > MAX_SINGLE_UPLOAD_BYTES:
            return None, f"Upload file '{resolved.name}' ({size_bytes:,} B) exceeds 15 MB single-file limit."
        total_bytes += size_bytes
        if total_bytes > MAX_TOTAL_UPLOAD_BYTES:
            return None, f"Total upload size ({total_bytes:,} B) exceeds 20 MB per-call limit."

        if not _matches_magic_bytes(ext, raw_bytes):
            return None, f"File '{resolved.name}' failed binary header verification for extension '{ext}'."

        encoded_map[clean_ref] = {
            "filename": resolved.name,
            "mime_type": _UPLOAD_MIME_BY_EXT.get(ext, "application/octet-stream"),
            "data_base64": base64.b64encode(raw_bytes).decode("ascii"),
            "size_bytes": size_bytes,
        }

    return encoded_map, None


# ── Event Loop Execution Helper ──────────────────────────────────────────────

# Runs an async coroutine (`Coroutine[Any, Any, dict[str, Any]]`) synchronously whether or not
# the calling thread already has an active asyncio event loop.
def _run_coro_sync(coro: Coroutine[Any, Any, Dict[str, Any]]) -> Dict[str, Any]:
    """Executes `coro` synchronously, isolating in a worker thread if an event loop is already running."""
    try:
        asyncio.get_running_loop()
        loop_running = True
    except RuntimeError:
        loop_running = False

    if not loop_running:
        return asyncio.run(coro)

    # If called from inside an active async event loop, run `asyncio.run(coro)` in a dedicated thread
    result_box: Dict[str, Any] = {}
    error_box: List[BaseException] = []

    def _runner() -> None:
        try:
            result_box["value"] = asyncio.run(coro)
        except BaseException as exc:
            error_box.append(exc)

    worker = threading.Thread(target=_runner, daemon=True)
    worker.start()
    worker.join()
    if error_box:
        raise error_box[0]
    return result_box.get("value", {})


# ── Standalone Ephemeral WebSocket RPC Relay ─────────────────────────────────

_PREFERRED_DEFAULT_PROFILE_LABELS = frozenset({"default", "main", "primary"})


@dataclass
class _EphemeralSession:
    """Tracks one Chrome Extension connection during standalone CLI ephemeral WebSocket execution."""

    conn_id: str
    websocket: ServerConnection
    profile_id: str
    profile_label: str
    bridge_version: str = ""
    mode: str = "assisted_draft"
    user_agent: str = ""
    tab_count: int = 0
    group_count: int = 0
    hello_received: bool = False
    connected_at: float = field(default_factory=time.monotonic)
    pending_futures: Dict[str, asyncio.Future[Dict[str, Any]]] = field(default_factory=dict)


def _match_ephemeral_profile(
    sessions: List[_EphemeralSession],
    profile: str,
) -> tuple[Optional[_EphemeralSession], Optional[str]]:
    """Matches `profile` case-insensitively (exact first, then substring) across standalone sessions."""
    needle = profile.strip().lower()
    exact = [
        s for s in sessions
        if s.profile_id.lower() == needle or s.profile_label.lower() == needle
    ]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        labels = ", ".join(f"'{s.profile_label}' ({s.profile_id[:8]})" for s in exact)
        return None, f"Ambiguous Chrome profile '{profile}' matched multiple profiles: {labels}."

    sub = [
        s for s in sessions
        if needle in s.profile_label.lower() or needle in s.profile_id.lower()
    ]
    if len(sub) == 1:
        return sub[0], None
    if len(sub) > 1:
        labels = ", ".join(f"'{s.profile_label}' ({s.profile_id[:8]})" for s in sub)
        return None, f"Ambiguous Chrome profile '{profile}' matched multiple profiles: {labels}. Pass an exact label or profile_id."
    return None, None


# Spins up a short-lived loopback WebSocket server on `127.0.0.1:8765` (and `8000` if free)
# when the main FastAPI server (`start.ps1`) is not running, collects one or more Chrome profile
# extensions over their 2-second keepalive heartbeat, executes the command, and closes cleanly.
async def _execute_via_ephemeral_ws(
    action: str,
    params: Dict[str, Any],
    connect_timeout: float = 5.0,
    response_timeout: float = 20.0,
    profile: Optional[str] = None,
    multi_profile_wait: float = 2.1,
) -> Dict[str, Any]:
    """Executes a browser command by hosting an ephemeral multi-profile loopback WebSocket server."""
    loop = asyncio.get_running_loop()
    sessions: Dict[str, _EphemeralSession] = {}
    first_ready_event = asyncio.Event()
    profile_matched_event = asyncio.Event()
    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None

    def _apply_hello(sess: _EphemeralSession, msg: Dict[str, Any]) -> None:
        incoming_pid = str(msg.get("profile_id") or "").strip()
        incoming_label = str(msg.get("profile_label") or "").strip()
        if incoming_pid and incoming_pid != sess.profile_id:
            old_id = sess.profile_id
            if sessions.get(old_id) is sess:
                sessions.pop(old_id, None)
            sess.profile_id = incoming_pid
            sessions[incoming_pid] = sess
        if incoming_label:
            sess.profile_label = incoming_label
        elif incoming_pid and sess.profile_label.startswith("Profile legacy-"):
            sess.profile_label = f"Profile {incoming_pid[:8]}"
        if isinstance(msg.get("bridge_version"), str) and msg["bridge_version"]:
            sess.bridge_version = msg["bridge_version"]
        if isinstance(msg.get("mode"), str) and msg["mode"]:
            sess.mode = msg["mode"]
        if isinstance(msg.get("user_agent"), str):
            sess.user_agent = msg["user_agent"]
        if isinstance(msg.get("tab_count"), int):
            sess.tab_count = msg["tab_count"]
        if isinstance(msg.get("group_count"), int):
            sess.group_count = msg["group_count"]
        sess.hello_received = True

    async def _send_rpc(
        sess: _EphemeralSession,
        cmd_action: str,
        cmd_params: Dict[str, Any],
        timeout: float,
    ) -> Dict[str, Any]:
        req_id = str(uuid.uuid4())
        fut: asyncio.Future[Dict[str, Any]] = loop.create_future()
        sess.pending_futures[req_id] = fut
        try:
            await sess.websocket.send(
                json.dumps(
                    {
                        "request_id": req_id,
                        "action": cmd_action,
                        "params": cmd_params,
                    }
                )
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            sess.pending_futures.pop(req_id, None)

    # Handler invoked by `websockets.serve` when a Chrome Extension connects to `/api/browser/ws`
    async def _ws_handler(websocket: ServerConnection) -> None:
        conn_id = f"legacy-{uuid.uuid4().hex[:8]}"
        sess = _EphemeralSession(
            conn_id=conn_id,
            websocket=websocket,
            profile_id=conn_id,
            profile_label=f"Profile {conn_id[-8:]}",
        )
        sessions[conn_id] = sess

        try:
            # Peek briefly for an initial `hello` frame (v1.5+ extensions emit `hello` immediately on `onopen`,
            # while bare legacy test mocks skip `hello` and block waiting for the RPC command).
            peek_timeout = 1.5 if clean_profile else 0.08
            try:
                first_raw = await asyncio.wait_for(websocket.recv(), timeout=peek_timeout)
                try:
                    first_msg = json.loads(first_raw)
                except Exception:
                    first_msg = None
                if isinstance(first_msg, dict):
                    if first_msg.get("type") == "hello":
                        _apply_hello(sess, first_msg)
                    elif first_msg.get("type") == "response":
                        req_id = first_msg.get("request_id")
                        if isinstance(req_id, str) and req_id in sess.pending_futures:
                            fut = sess.pending_futures.pop(req_id)
                            if not fut.done():
                                fut.set_result(first_msg)
            except asyncio.TimeoutError:
                pass

            first_ready_event.set()
            if clean_profile and sess.hello_received:
                matched, _ = _match_ephemeral_profile([sess], clean_profile)
                if matched is not None:
                    profile_matched_event.set()

            # Read incoming frames (`hello`, `heartbeat`, `response`) until socket closes
            async for raw_frame in websocket:
                try:
                    msg = json.loads(raw_frame)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "hello":
                    _apply_hello(sess, msg)
                    first_ready_event.set()
                    if clean_profile:
                        matched, _ = _match_ephemeral_profile([sess], clean_profile)
                        if matched is not None:
                            profile_matched_event.set()
                elif msg_type == "response":
                    req_id = msg.get("request_id")
                    if isinstance(req_id, str) and req_id in sess.pending_futures:
                        fut = sess.pending_futures.pop(req_id)
                        if not fut.done():
                            fut.set_result(msg)
        except Exception as exc:
            for fut in list(sess.pending_futures.values()):
                if not fut.done():
                    fut.set_exception(exc)
        finally:
            if sessions.get(sess.profile_id) is sess:
                sessions.pop(sess.profile_id, None)
            for fut in list(sess.pending_futures.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError(f"Chrome profile '{sess.profile_label}' disconnected."))
            sess.pending_futures.clear()

    # Answers the Chrome Extension's lightweight HTTP status probe (`GET /api/browser/status`)
    # with `200 OK` so `background.js` only initiates `new WebSocket(...)` when a listener is live,
    # preventing Chromium's C++ WebSocket layer from logging `ERR_CONNECTION_REFUSED` in `chrome://extensions`.
    async def _process_request(connection: ServerConnection, request: Request) -> Optional[Response]:
        if request.headers.get("Upgrade", "").lower() != "websocket":
            resp = connection.respond(http.HTTPStatus.OK, '{"ok": true, "mode": "ephemeral_cli"}\n')
            resp.headers["Content-Type"] = "application/json"
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        return None

    servers = []
    # Bind port 8000 (if FastAPI is completely offline) and port 8765 (dedicated CLI bridge port)
    for port in (API_WS_PORT, CLI_WS_PORT):
        try:
            srv = await serve(_ws_handler, CLI_WS_HOST, port, process_request=_process_request)
            servers.append(srv)
        except OSError:
            # Port is already bound by another process (e.g. FastAPI on 8000); skip cleanly
            continue

    if not servers:
        return {
            "ok": False,
            "error": (
                f"Could not bind local WebSocket bridge ports ({CLI_WS_PORT}, {API_WS_PORT}) "
                f"and FastAPI `/api/browser` was unreachable."
            ),
        }

    def _tag_session_payload(data: Any, sess: _EphemeralSession) -> Dict[str, Any]:
        tagged = dict(data) if isinstance(data, dict) else {}
        if sess.hello_received:
            tagged.setdefault("profile_id", sess.profile_id)
            tagged.setdefault("profile_label", sess.profile_label)
            if isinstance(tagged.get("tabs"), list):
                tagged["tabs"] = [
                    {**t, "profile_id": t.get("profile_id") or sess.profile_id, "profile_label": t.get("profile_label") or sess.profile_label}
                    if isinstance(t, dict)
                    else t
                    for t in tagged["tabs"]
                ]
            if isinstance(tagged.get("groups"), list):
                tagged["groups"] = [
                    {**g, "profile_id": g.get("profile_id") or sess.profile_id, "profile_label": g.get("profile_label") or sess.profile_label}
                    if isinstance(g, dict)
                    else g
                    for g in tagged["groups"]
                ]
        return tagged

    try:
        deadline = time.monotonic() + connect_timeout
        if clean_profile:
            wait_s = max(0.0, deadline - time.monotonic())
            try:
                await asyncio.wait_for(profile_matched_event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                if sessions:
                    avail = ", ".join(f"'{s.profile_label}' ({s.profile_id[:8]})" for s in sessions.values())
                    return {
                        "ok": False,
                        "error": f"No connected Chrome profile matched '{clean_profile}'. Available profiles: {avail}",
                    }
                raise
            # Allow tiny window for any simultaneous duplicate profile to register hello before ambiguity check
            await asyncio.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            target_sess, match_err = _match_ephemeral_profile(list(sessions.values()), clean_profile)
            if match_err:
                return {"ok": False, "error": match_err}
            if target_sess is None:
                avail = ", ".join(f"'{s.profile_label}' ({s.profile_id[:8]})" for s in sessions.values())
                return {"ok": False, "error": f"No connected Chrome profile matched '{clean_profile}'. Available profiles: {avail}"}
            raw_resp = await _send_rpc(target_sess, action, params, timeout=response_timeout)
            if not raw_resp.get("ok", False):
                return {"ok": False, "error": raw_resp.get("error") or f"Chrome Extension reported error for '{action}'."}
            data = _tag_session_payload(raw_resp.get("data") or {}, target_sess)
            loaded_version = data.get("bridge_version") or target_sess.bridge_version
            out: Dict[str, Any] = {"ok": True, "transport": f"ephemeral_ws:{CLI_WS_PORT}", "data": data}
            if loaded_version:
                out["bridge_version"] = loaded_version
            return out

        # Wait for at least one client socket to become ready
        await asyncio.wait_for(first_ready_event.wait(), timeout=max(0.1, deadline - time.monotonic()))
        active_list = list(sessions.values())

        # Legacy/bare single-client fast path (no `hello` sent): execute immediately with zero extra wait
        if active_list and not any(s.hello_received for s in active_list):
            target_sess = active_list[0]
            raw_resp = await _send_rpc(target_sess, action, params, timeout=response_timeout)
            if not raw_resp.get("ok", False):
                return {"ok": False, "error": raw_resp.get("error") or f"Chrome Extension reported error for '{action}'."}
            data = raw_resp.get("data") or {}
            loaded_version = (data.get("bridge_version") if isinstance(data, dict) else None) or target_sess.bridge_version
            out = {"ok": True, "transport": f"ephemeral_ws:{CLI_WS_PORT}", "data": data}
            if loaded_version:
                out["bridge_version"] = loaded_version
            return out

        # Real extension(s) connected with `hello`: give sibling Chrome profiles a brief grace window to join
        grace_s = min(multi_profile_wait, max(0.0, deadline - time.monotonic()))
        if grace_s > 0:
            await asyncio.sleep(grace_s)

        active_list = list(sessions.values())
        if not active_list:
            raise asyncio.TimeoutError()

        if len(active_list) == 1:
            target_sess = active_list[0]
            raw_resp = await _send_rpc(target_sess, action, params, timeout=response_timeout)
            if not raw_resp.get("ok", False):
                return {"ok": False, "error": raw_resp.get("error") or f"Chrome Extension reported error for '{action}'."}
            data = _tag_session_payload(raw_resp.get("data") or {}, target_sess)
            loaded_version = data.get("bridge_version") or target_sess.bridge_version
            out = {"ok": True, "transport": f"ephemeral_ws:{CLI_WS_PORT}", "data": data}
            if loaded_version:
                out["bridge_version"] = loaded_version
            return out

        # Multi-profile standalone execution across 2+ collected Chrome sessions
        if action == "ping":
            ping_replies = await asyncio.gather(
                *(_send_rpc(s, "ping", {}, timeout=response_timeout) for s in active_list),
                return_exceptions=True,
            )
            sess_rows: List[Dict[str, Any]] = []
            for s, rep in zip(active_list, ping_replies):
                ok_rep = isinstance(rep, dict) and rep.get("ok")
                rep_data = rep.get("data") if ok_rep and isinstance(rep.get("data"), dict) else {}
                sess_rows.append(
                    {
                        "profile_id": s.profile_id,
                        "profile_label": rep_data.get("profile_label") or s.profile_label,
                        "bridge_version": rep_data.get("bridge_version") or s.bridge_version,
                        "mode": rep_data.get("mode") or s.mode,
                        "tab_count": rep_data.get("tab_count", s.tab_count),
                        "group_count": rep_data.get("group_count", s.group_count),
                        "responsive": bool(ok_rep),
                    }
                )
            return {
                "ok": True,
                "transport": f"ephemeral_ws:{CLI_WS_PORT}",
                "data": {
                    "connected": True,
                    "session_count": len(sess_rows),
                    "sessions": sess_rows,
                    "metadata": sess_rows[0] if sess_rows else {},
                },
                "bridge_version": sess_rows[0].get("bridge_version") if sess_rows else None,
            }

        if action == "list_tabs":
            replies = await asyncio.gather(
                *(_send_rpc(s, "list_tabs", params, timeout=response_timeout) for s in active_list),
                return_exceptions=True,
            )
            merged_tabs: List[Dict[str, Any]] = []
            merged_groups: List[Dict[str, Any]] = []
            profiles_summary: List[Dict[str, Any]] = []
            total_open = 0
            matched_total = 0
            versions: List[str] = []
            for s, rep in zip(active_list, replies):
                if isinstance(rep, BaseException) or not isinstance(rep, dict) or not rep.get("ok"):
                    err_txt = str(rep) if isinstance(rep, BaseException) else (rep or {}).get("error", "Failed")
                    profiles_summary.append({"profile_id": s.profile_id, "profile_label": s.profile_label, "bridge_version": s.bridge_version, "ok": False, "error": err_txt})
                    continue
                d = _tag_session_payload(rep.get("data") or {}, s)
                ver = str(d.get("bridge_version") or s.bridge_version or "")
                if ver:
                    versions.append(ver)
                merged_groups.extend(d.get("groups") or [])
                merged_tabs.extend(d.get("tabs") or [])
                total_open += int(d.get("total_open_tabs") or 0)
                matched_total += int(d.get("matched_tabs") or len(d.get("tabs") or []))
                profiles_summary.append(
                    {
                        "profile_id": s.profile_id,
                        "profile_label": s.profile_label,
                        "bridge_version": ver or s.bridge_version,
                        "total_open_tabs": int(d.get("total_open_tabs") or 0),
                        "matched_tabs": int(d.get("matched_tabs") or len(d.get("tabs") or [])),
                        "group_count": len(d.get("groups") or []),
                        "ok": True,
                    }
                )
            agg_ver = min(set(versions)) if versions else None
            return {
                "ok": True,
                "transport": f"ephemeral_ws:{CLI_WS_PORT}",
                "bridge_version": agg_ver,
                "data": {
                    **({"bridge_version": agg_ver} if agg_ver else {}),
                    "groups": merged_groups,
                    "tabs": merged_tabs,
                    "total_open_tabs": total_open,
                    "matched_tabs": matched_total,
                    "profiles": profiles_summary,
                },
            }

        if action == "open_tabs":
            preferred = [s for s in active_list if s.profile_label.strip().lower() in _PREFERRED_DEFAULT_PROFILE_LABELS]
            target_sess = preferred[-1] if preferred else active_list[-1]
            raw_resp = await _send_rpc(target_sess, "open_tabs", params, timeout=response_timeout)
            if not raw_resp.get("ok", False):
                return {"ok": False, "error": raw_resp.get("error") or "Chrome Extension reported error for 'open_tabs'."}
            data = _tag_session_payload(raw_resp.get("data") or {}, target_sess)
            data["defaulted_profile"] = True
            return {
                "ok": True,
                "transport": f"ephemeral_ws:{CLI_WS_PORT}",
                "bridge_version": data.get("bridge_version") or target_sess.bridge_version,
                "data": data,
            }

        # Multi-profile `read_tabs` / `close_tabs` / `fill_form` without explicit `profile`:
        # When `tab_ids`/`tab_id` are present, probe `list_tabs` to route cleanly or detect collisions.
        if action in ("read_tabs", "close_tabs", "fill_form"):
            req_ids: List[int] = []
            if action == "fill_form" and isinstance(params.get("tab_id"), int):
                req_ids = [int(params["tab_id"])]
            elif isinstance(params.get("tab_ids"), list):
                req_ids = [int(tid) for tid in params["tab_ids"] if isinstance(tid, int)]

            if req_ids:
                list_replies = await asyncio.gather(
                    *(_send_rpc(s, "list_tabs", {}, timeout=8.0) for s in active_list),
                    return_exceptions=True,
                )
                tid_owners: Dict[int, List[_EphemeralSession]] = {}
                for s, rep in zip(active_list, list_replies):
                    if isinstance(rep, dict) and rep.get("ok"):
                        for t in ((rep.get("data") or {}).get("tabs") or []):
                            if isinstance(t, dict) and isinstance(t.get("tab_id"), int):
                                tid_owners.setdefault(int(t["tab_id"]), []).append(s)

                buckets: Dict[str, tuple[_EphemeralSession, List[int]]] = {}
                for tid in req_ids:
                    owners = tid_owners.get(tid) or []
                    if len(owners) > 1:
                        labels = ", ".join(f"'{o.profile_label}' ({o.profile_id[:8]})" for o in owners)
                        return {
                            "ok": False,
                            "error": f"tab_id {tid} exists in multiple connected Chrome profiles ({labels}). Pass `profile` to disambiguate.",
                        }
                    if owners:
                        own = owners[0]
                        buckets.setdefault(own.profile_id, (own, []))[1].append(tid)

                if not buckets:
                    avail = ", ".join(f"'{s.profile_label}' ({s.profile_id[:8]})" for s in active_list)
                    return {"ok": False, "error": f"tab_id(s) {req_ids} not found in any connected Chrome profile ({avail})."}

                if action == "fill_form":
                    own = next(iter(buckets.values()))[0]
                    raw_resp = await _send_rpc(own, "fill_form", params, timeout=response_timeout)
                    if not raw_resp.get("ok", False):
                        return {"ok": False, "error": raw_resp.get("error") or "Chrome Extension reported error for 'fill_form'."}
                    data = _tag_session_payload(raw_resp.get("data") or {}, own)
                    return {"ok": True, "transport": f"ephemeral_ws:{CLI_WS_PORT}", "bridge_version": data.get("bridge_version") or own.bridge_version, "data": data}

                b_items = list(buckets.values())
                replies = await asyncio.gather(
                    *(_send_rpc(own, action, {**params, "tab_ids": tids}, timeout=response_timeout) for own, tids in b_items),
                    return_exceptions=True,
                )
                merged_tabs = []
                profiles_summary = []
                versions = []
                for (own, _tids), rep in zip(b_items, replies):
                    if isinstance(rep, dict) and rep.get("ok"):
                        d = _tag_session_payload(rep.get("data") or {}, own)
                        if d.get("bridge_version"):
                            versions.append(d["bridge_version"])
                        merged_tabs.extend(d.get("tabs") or [])
                        profiles_summary.append({"profile_id": own.profile_id, "profile_label": own.profile_label, "bridge_version": d.get("bridge_version") or own.bridge_version, "ok": True})
                agg_ver = min(set(versions)) if versions else None
                data_out: Dict[str, Any] = {"tabs": merged_tabs, "profiles": profiles_summary}
                if action == "read_tabs":
                    data_out["requested_count"] = len(merged_tabs)
                    data_out["succeeded_count"] = sum(1 for t in merged_tabs if t.get("ok"))
                else:
                    data_out["requested_count"] = len(merged_tabs)
                    data_out["closed_count"] = sum(1 for t in merged_tabs if t.get("status") == "closed")
                    data_out["skipped_count"] = sum(1 for t in merged_tabs if t.get("status") == "skipped")
                    data_out["not_found_count"] = sum(1 for t in merged_tabs if t.get("status") == "not_found")
                    data_out["error_count"] = sum(1 for t in merged_tabs if t.get("status") == "error")
                if agg_ver:
                    data_out["bridge_version"] = agg_ver
                return {"ok": True, "transport": f"ephemeral_ws:{CLI_WS_PORT}", "bridge_version": agg_ver, "data": data_out}

            # `read_tabs` filter-based fan-out across all collected profiles
            if params.get("navigate_url") or params.get("hover_ref") or params.get("click_ref"):
                return {"ok": False, "error": "`navigate_url`, `hover_ref`, and `click_ref` require `tab_ids` or `profile` when multiple profiles are connected."}
            replies = await asyncio.gather(
                *(_send_rpc(s, "read_tabs", params, timeout=response_timeout) for s in active_list),
                return_exceptions=True,
            )
            merged_tabs = []
            profiles_summary = []
            versions = []
            for s, rep in zip(active_list, replies):
                if isinstance(rep, dict) and rep.get("ok"):
                    d = _tag_session_payload(rep.get("data") or {}, s)
                    if d.get("bridge_version"):
                        versions.append(d["bridge_version"])
                    merged_tabs.extend(d.get("tabs") or [])
                    profiles_summary.append({"profile_id": s.profile_id, "profile_label": s.profile_label, "bridge_version": d.get("bridge_version") or s.bridge_version, "ok": True})
            agg_ver = min(set(versions)) if versions else None
            return {
                "ok": True,
                "transport": f"ephemeral_ws:{CLI_WS_PORT}",
                "bridge_version": agg_ver,
                "data": {
                    **({"bridge_version": agg_ver} if agg_ver else {}),
                    "requested_count": len(merged_tabs),
                    "succeeded_count": sum(1 for t in merged_tabs if t.get("ok")),
                    "tabs": merged_tabs,
                    "profiles": profiles_summary,
                },
            }

        return {"ok": False, "error": f"Unsupported standalone action: {action}"}
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "error": (
                "Timed out waiting for the Nexus Browser Bridge Chrome Extension to connect.\n"
                "Setup Instructions (one-time, takes 15 seconds):\n"
                "  1. Open Chrome and navigate to: chrome://extensions\n"
                "  2. Toggle 'Developer mode' ON (top-right corner)\n"
                "  3. Click 'Load unpacked' (top-left) and select this folder:\n"
                f"     {EXTENSION_DIR}"
            ),
        }
    except Exception as exc:
        return {"ok": False, "error": f"Standalone WebSocket bridge error: {exc}"}
    finally:
        for srv in servers:
            srv.close()
            await srv.wait_closed()


# ── Dual-Mode Transport Dispatcher (FastAPI Relay -> Ephemeral WS Fallback) ──

# Generic sentinel conversation IDs that must not claim exclusive co-operative tab leases.
_NON_LEASING_CALLER_IDS = frozenset({"", "nexus_primary", "mcp_session"})


def _resolve_browser_caller_id() -> Optional[str]:
    """Resolves the active conversation/agent caller ID for co-operative FastAPI tab leasing."""
    try:
        from nexus.core.conversation_cache import get_active_conversation_id

        resolved = str(get_active_conversation_id() or "").strip()
        if resolved and resolved not in _NON_LEASING_CALLER_IDS:
            return resolved
    except Exception:
        pass
    return None


def _dispatch_browser_command(
    action: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Dispatches a browser bridge command via FastAPI (`localhost:8000`) if connected, else standalone WS (`8765`).

    Args:
        action: One of `"ping"`, `"list_tabs"`, `"read_tabs"`, `"open_tabs"`, `"close_tabs"`, or `"fill_form"`.
        params: Optional filter, extraction, tab-opening, tab-closing, or form-fill parameters dictionary.
        timeout: Maximum timeout in seconds for the command.
        profile: Optional Chrome profile label or `profile_id` filter.

    Returns:
        Dictionary with `{"ok": bool, "data": ..., "error": ...}`.
    """
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}
    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    if clean_profile is not None:
        clean_params["profile"] = clean_profile
    if action in ("read_tabs", "fill_form", "close_tabs") and "caller_id" not in clean_params:
        caller_id = _resolve_browser_caller_id()
        if caller_id is not None:
            clean_params["caller_id"] = caller_id

    # Phase 1a: Probe FastAPI `/api/browser/status` to detect whether `start.ps1` has a live socket.
    # Separated from the RPC call below so a connected-FastAPI timeout never gets masked as
    # "extension disconnected" by falling through to standalone ephemeral WebSocket (`:8765`).
    status_json: Optional[Dict[str, Any]] = None
    auth_headers: Dict[str, str] = {}
    try:
        from nexus.api.security import get_or_create_api_token

        auth_headers = {"X-Nexus-Token": get_or_create_api_token()}
        probe_url = f"{FASTAPI_BASE_URL}/status" if action == "ping" else f"{FASTAPI_BASE_URL}/status?ping=false"
        probe_timeout = 3.5 if action == "ping" else 0.8
        with httpx.Client(timeout=probe_timeout, headers=auth_headers) as probe_client:
            status_resp = probe_client.get(probe_url)
            if status_resp.status_code == 200:
                candidate = status_resp.json()
                if isinstance(candidate, dict) and candidate.get("connected"):
                    status_json = candidate
    except Exception:
        # FastAPI is not running or not reachable; fall through seamlessly to Phase 2
        status_json = None

    # Phase 1b: FastAPI has one or more active Chrome Extension sockets! Route through REST API
    # and report timeouts / HTTP failures directly instead of masking them with Phase 2.
    if status_json is not None:
        loaded_version = (status_json.get("metadata") or {}).get("bridge_version")
        try:
            with httpx.Client(timeout=timeout, headers=auth_headers) as api_client:
                if action == "ping":
                    ping_out: Dict[str, Any] = {
                        "ok": True,
                        "transport": "fastapi:8000",
                        "data": status_json,
                    }
                    if loaded_version:
                        ping_out["bridge_version"] = loaded_version
                    return ping_out
                elif action == "list_tabs":
                    r = api_client.get(f"{FASTAPI_BASE_URL}/tabs", params=clean_params)
                elif action == "read_tabs":
                    r = api_client.post(f"{FASTAPI_BASE_URL}/read", json=clean_params)
                elif action == "open_tabs":
                    r = api_client.post(f"{FASTAPI_BASE_URL}/open", json=clean_params)
                elif action == "close_tabs":
                    r = api_client.post(f"{FASTAPI_BASE_URL}/close", json=clean_params)
                elif action == "fill_form":
                    r = api_client.post(f"{FASTAPI_BASE_URL}/fill", json=clean_params)
                else:
                    return {"ok": False, "error": f"Unknown action: {action}"}
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            return {
                "ok": False,
                "error": f"FastAPI browser bridge request failed/timed out ({timeout}s) for '{action}': {exc}",
            }

        if r.status_code == 200:
            resp_data = r.json()
            eff_version = (
                resp_data.get("bridge_version") if isinstance(resp_data, dict) else None
            ) or loaded_version
            out: Dict[str, Any] = {
                "ok": True,
                "transport": "fastapi:8000",
                "data": resp_data,
            }
            if eff_version:
                out["bridge_version"] = eff_version
            return out
        detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
        return {"ok": False, "error": f"FastAPI browser bridge error ({r.status_code}): {detail}"}

    # Phase 2: Spin up ephemeral loopback WebSocket listener so CLI works standalone without `start.ps1`
    return _run_coro_sync(
        _execute_via_ephemeral_ws(
            action=action,
            params={k: v for k, v in clean_params.items() if k not in ("profile", "caller_id")},
            connect_timeout=4.5,
            response_timeout=timeout,
            profile=clean_profile,
        )
    )


# ── Pure-Python Validation Helpers ───────────────────────────────────────────

# Validates and normalizes target URLs before dispatching `open_tabs` so non-HTTP schemes never hit Chrome.
def validate_http_urls(urls: List[str]) -> tuple[List[str], Optional[str]]:
    """Validates a bounded list of `http://` or `https://` URLs for `open_tabs()`.

    Returns:
        Tuple `(cleaned_urls, error_message)`. `error_message` is None when valid.
    """
    if not isinstance(urls, list) or not urls:
        return [], "Provide at least 1 URL to open."
    if len(urls) > MAX_OPEN_TABS:
        return [], f"Cannot open more than {MAX_OPEN_TABS} tabs per call (received {len(urls)})."

    cleaned: List[str] = []
    for raw in urls:
        u = str(raw or "").strip()
        if not u:
            return [], "Empty URL string in `urls` list."
        parsed = urlsplit(u)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return [], f"Rejected unsafe or invalid URL '{u}'. Only http:// and https:// URLs are permitted."
        cleaned.append(u)
    return cleaned, None


# Validates and deduplicates explicit integer Chrome `tab_id` handles before dispatching `close_tabs`.
# - tab_ids: List[int] of target tab IDs (rejects `bool`, because `isinstance(True, int)` is True in Python).
# - Returns tuple[List[int], Optional[str]]: `(deduped_ids, error_message)` preserving caller order.
def validate_tab_ids(tab_ids: List[int]) -> tuple[List[int], Optional[str]]:
    """Validates and deduplicates a bounded list of positive integer Chrome `tab_id` handles for `close_tabs()`."""
    if not isinstance(tab_ids, list) or not tab_ids:
        return [], "Provide at least 1 integer `tab_id` to close."

    deduped: List[int] = []
    seen: set[int] = set()
    for raw in tab_ids:
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            return [], f"Invalid tab_id '{raw!r}'. Each `tab_id` must be a positive integer."
        if raw not in seen:
            seen.add(raw)
            deduped.append(raw)

    if len(deduped) > MAX_CLOSE_TABS:
        return [], f"Cannot close more than {MAX_CLOSE_TABS} tabs per call (received {len(deduped)})."

    return deduped, None


# ── Public Pure-Python API ───────────────────────────────────────────────────

def get_bridge_status(profile: Optional[str] = None) -> Dict[str, Any]:
    """Checks connection status of all connected Chrome Extension bridge profile sessions."""
    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    dispatch_kwargs: Dict[str, Any] = {"timeout": 5.0}
    if clean_profile is not None:
        dispatch_kwargs["profile"] = clean_profile
    res = _dispatch_browser_command("ping", **dispatch_kwargs)
    if not res.get("ok"):
        return {
            "connected": False,
            "session_count": 0,
            "sessions": [],
            "mode": "assisted_draft",
            "expected_bridge_version": EXPECTED_BRIDGE_VERSION,
            "extension_dir": str(EXTENSION_DIR),
            "error": res.get("error"),
        }

    raw_data = res.get("data", {}) or {}
    sessions = raw_data.get("sessions") if isinstance(raw_data.get("sessions"), list) else []
    if clean_profile and sessions:
        needle = clean_profile.lower()
        exact = [
            s for s in sessions
            if isinstance(s, dict)
            and (str(s.get("profile_id") or "").lower() == needle or str(s.get("profile_label") or "").lower() == needle)
        ]
        matched = exact if exact else [
            s for s in sessions
            if isinstance(s, dict)
            and (needle in str(s.get("profile_label") or "").lower() or needle in str(s.get("profile_id") or "").lower())
        ]
        if not matched:
            avail = ", ".join(f"'{s.get('profile_label')}' ({str(s.get('profile_id') or '')[:8]})" for s in sessions)
            return {
                "connected": False,
                "session_count": len(sessions),
                "sessions": sessions,
                "mode": raw_data.get("mode") or "assisted_draft",
                "expected_bridge_version": EXPECTED_BRIDGE_VERSION,
                "extension_dir": str(EXTENSION_DIR),
                "error": f"No connected Chrome profile matched '{clean_profile}'. Available profiles: {avail}",
            }
        sessions = matched

    primary_meta = (
        raw_data.get("metadata")
        if isinstance(raw_data.get("metadata"), dict) and raw_data.get("metadata")
        else (sessions[0] if sessions else raw_data)
    )
    loaded_version = (
        (primary_meta.get("bridge_version") if isinstance(primary_meta, dict) else None)
        or (raw_data.get("bridge_version") if isinstance(raw_data, dict) else None)
        or res.get("bridge_version")
    )
    stale_sessions = [
        s for s in sessions
        if isinstance(s, dict)
        and isinstance(s.get("bridge_version"), str)
        and s["bridge_version"]
        and s["bridge_version"] != EXPECTED_BRIDGE_VERSION
    ]
    if sessions:
        update_required = bool(stale_sessions)
    else:
        update_required = bool(
            isinstance(loaded_version, str) and loaded_version and loaded_version != EXPECTED_BRIDGE_VERSION
        )
    mode = (primary_meta.get("mode") if isinstance(primary_meta, dict) else None) or raw_data.get("mode") or "assisted_draft"
    return {
        "connected": True,
        "session_count": len(sessions) if sessions else 1,
        "sessions": sessions,
        "stale_sessions": stale_sessions,
        "mode": mode,
        "transport": res.get("transport"),
        "expected_bridge_version": EXPECTED_BRIDGE_VERSION,
        "loaded_bridge_version": loaded_version,
        "update_required": update_required,
        "extension_dir": str(EXTENSION_DIR),
        "metadata": primary_meta,
    }


def list_tabs(
    group_name: Optional[str] = None,
    query: Optional[str] = None,
    active_only: bool = False,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Lists open Chrome tabs and native Chrome Tab Groups (`chrome.tabGroups`) across connected profiles.

    Args:
        group_name: Optional case-insensitive Chrome Tab Group name filter (e.g. "Jobs").
        query: Optional case-insensitive substring filter matching tab title, URL, or group name.
        active_only: If True, returns only the currently focused tab in each window.
        profile: Optional Chrome profile label or `profile_id` filter (exact or substring match).
    """
    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    dispatch_kwargs: Dict[str, Any] = {
        "action": "list_tabs",
        "params": {
            "group_name": group_name,
            "query": query,
            "active_only": active_only,
        },
        "timeout": 10.0,
    }
    if clean_profile is not None:
        dispatch_kwargs["profile"] = clean_profile
    return _dispatch_browser_command(**dispatch_kwargs)


# ── Media Staging & Per-Conversation Tab Capture Cache Hook ──────────────────

_MIME_EXT_MAP = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/webm": ".webm",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "application/pdf": ".pdf",
}
_MAX_MEDIA_BYTES = 15 * 1024 * 1024
_MAX_SCREENSHOT_EDGE = 1440
_SCREENSHOT_JPEG_QUALITY = 72


# Decodes a viewport JPEG screenshot from the Chrome extension, downscales proportionally with Pillow
# to keep vision token cost predictable, writes it under `BROWSER_MEDIA_DIR`, and strips raw base64 so
# huge image payloads never enter `conversation_cache` or Markdown tool outputs.
def _save_tab_screenshot(tab: Dict[str, Any]) -> None:
    """Persist base64 `screenshot_base64` as a downscaled JPEG under `BROWSER_MEDIA_DIR` and strip raw base64."""
    raw_b64 = tab.pop("screenshot_base64", None)
    tab.pop("screenshot_mime", None)
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        return

    try:
        clean_b64 = re.sub(r"^data:image/[a-z0-9.+-]+;base64,", "", raw_b64.strip(), flags=re.IGNORECASE)
        raw_bytes = base64.b64decode(clean_b64, validate=True)
    except Exception:
        tab["screenshot_error"] = tab.get("screenshot_error") or "Invalid base64 screenshot payload."
        return
    if not raw_bytes or len(raw_bytes) > _MAX_MEDIA_BYTES:
        tab["screenshot_error"] = tab.get("screenshot_error") or "Screenshot byte size outside allowed bounds."
        return

    media_root = BROWSER_MEDIA_DIR.resolve()
    title_seed = re.sub(r"[^a-z0-9]+", "-", str(tab.get("title") or "tab").lower()).strip("-")[:36] or "tab"
    tab_id_part = re.sub(r"[^a-zA-Z0-9_-]+", "", str(tab.get("tab_id") or "0")) or "0"
    target_dir = (media_root / f"{title_seed}_{tab_id_part}").resolve()
    if not target_dir.is_relative_to(media_root):
        return
    target_dir.mkdir(parents=True, exist_ok=True)

    # Re-encode through Pillow so oversized Retina/4K captures shrink cleanly to <= 1440px max edge
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            if max(rgb.width, rgb.height) > _MAX_SCREENSHOT_EDGE:
                rgb.thumbnail((_MAX_SCREENSHOT_EDGE, _MAX_SCREENSHOT_EDGE), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            rgb.save(out_buf, format="JPEG", quality=_SCREENSHOT_JPEG_QUALITY, optimize=True)
            out_bytes = out_buf.getvalue()
            width, height = rgb.size
    except Exception as exc:
        tab["screenshot_error"] = tab.get("screenshot_error") or f"Failed to decode screenshot image: {exc}"
        return

    out_path = (target_dir / f"som_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.jpg").resolve()
    if not out_path.is_relative_to(target_dir):
        return
    out_path.write_bytes(out_bytes)
    layout_info = tab.get("layout_info") if isinstance(tab.get("layout_info"), dict) else {}
    tab["screenshot"] = {
        "path": str(out_path).replace("\\", "/"),
        "width": int(width),
        "height": int(height),
        "bytes": len(out_bytes),
        "mime_type": "image/jpeg",
        "annotated_count": int(layout_info.get("annotated_count") or 0),
    }


# Decodes base64 media payloads extracted from a Chrome tab into gitignored `logs/browser_media/`
# and appends a local-path inventory to `tab["markdown"]` before `conversation_cache` persistence.
def _save_tab_media_items(tab: Dict[str, Any]) -> None:
    """Stages base64 `media_items` onto local disk under `BROWSER_MEDIA_DIR` and strips raw base64 blobs."""
    raw_items = tab.pop("media_items", None)
    if not isinstance(raw_items, list) or not raw_items:
        return

    media_root = BROWSER_MEDIA_DIR.resolve()
    title_seed = re.sub(r"[^a-z0-9]+", "-", str(tab.get("title") or "tab").lower()).strip("-")[:36] or "tab"
    tab_id_part = re.sub(r"[^a-zA-Z0-9_-]+", "", str(tab.get("tab_id") or "0")) or "0"
    target_dir = (media_root / f"{title_seed}_{tab_id_part}").resolve()
    if not target_dir.is_relative_to(media_root):
        return
    target_dir.mkdir(parents=True, exist_ok=True)

    staged: List[Dict[str, Any]] = []
    md_lines: List[str] = []

    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        b64 = item.get("base64_data")
        if not isinstance(b64, str) or not b64:
            continue
        try:
            raw_bytes = base64.b64decode(b64, validate=True)
        except Exception:
            continue
        if not raw_bytes or len(raw_bytes) > _MAX_MEDIA_BYTES:
            continue

        mime = str(item.get("mime_type") or "application/octet-stream").split(";")[0].strip().lower()
        ext = _MIME_EXT_MAP.get(mime, ".bin")
        safe_mid = re.sub(r"[^a-zA-Z0-9_-]+", "", str(item.get("media_id") or f"media_{idx}")) or f"media_{idx}"
        out_path = (target_dir / f"{idx:02d}_{safe_mid}{ext}").resolve()
        if not out_path.is_relative_to(target_dir):
            continue

        out_path.write_bytes(raw_bytes)
        rel_or_abs = str(out_path).replace("\\", "/")
        alt_txt = str(item.get("alt") or "").strip()
        alt_note = f' — "{alt_txt}"' if alt_txt else ""
        staged.append(
            {
                "media_id": safe_mid,
                "kind": str(item.get("kind") or "image"),
                "mime_type": mime,
                "bytes": len(raw_bytes),
                "path": rel_or_abs,
                "alt": alt_txt,
            }
        )
        md_lines.append(
            f"- `{safe_mid}` ({mime}, {len(raw_bytes):,} bytes){alt_note}: `{rel_or_abs}`"
        )

    if staged:
        tab["saved_media"] = staged
        existing_md = str(tab.get("markdown") or "").rstrip()
        media_section = "### Saved Media Attachments\n" + "\n".join(md_lines)
        tab["markdown"] = f"{existing_md}\n\n{media_section}".strip() if existing_md else media_section


# Bounded per-(conversation_id, tab_id) full-page content hashes so `text_filter`/`selector`
# slices never reset a tab's full-page diff baseline and SPA `pushState` URL changes report
# `changed`/`unchanged` instead of falsely resetting to `initial`.
_MAX_TAB_FULL_BASELINES = 256
_TAB_FULL_BASELINE_LOCK = threading.Lock()
_TAB_FULL_BASELINE_HASHES: "OrderedDict[tuple[str, int], str]" = OrderedDict()


def reset_tab_full_baselines(conversation_id: Optional[str] = None) -> None:
    """Clear stored full-page tab delta baselines globally (`None`) or for a specific `conversation_id`."""
    with _TAB_FULL_BASELINE_LOCK:
        if conversation_id is None:
            _TAB_FULL_BASELINE_HASHES.clear()
            return
        prefix = conversation_id.strip()
        if not prefix:
            return
        stale_keys = [k for k in _TAB_FULL_BASELINE_HASHES if k[0] == prefix or k[0].startswith(f"{prefix}:")]
        for k in stale_keys:
            _TAB_FULL_BASELINE_HASHES.pop(k, None)


# Extracts valid DOM reads from `read_tabs()` output, compares against prior captures for state-delta
# flagging (`initial` / `unchanged` / `changed` / `sliced`), stores in SQLite WAL (`conversation_cache`),
# and attaches each tab's assigned `cache://tab/<slug>` handle.
# Sliced reads (`selector` or `text_filter`) cache under a dedicated slice key (`source_url=None`)
# and NEVER overwrite the per-tab full-page baseline hash used by subsequent full-page reads.
def _store_read_tabs_in_conversation_cache(
    result: Dict[str, Any],
    conversation_id: Optional[str] = None,
    selector: Optional[str] = None,
    text_filter: Optional[str] = None,
) -> None:
    """Stores successful `read_tabs()` extractions in `conversation_cache` for the active conversation."""
    try:
        from nexus.core.conversation_cache import (
            get_active_conversation_id,
            get_capture,
            make_capture_slug,
            put_capture,
        )

        data = result.get("data") or {}
        tabs = data.get("tabs") or []
        convo_id = (conversation_id or "").strip() or get_active_conversation_id()

        # Detect duplicate URLs across multiple profiles in the same batch so profile A never overwrites profile B
        url_profile_sets: Dict[str, Set[str]] = {}
        for tab in tabs:
            if isinstance(tab, dict) and tab.get("ok"):
                u = str(tab.get("url") or "").strip()
                pid = str(tab.get("profile_id") or "").strip()
                if u and pid:
                    url_profile_sets.setdefault(u, set()).add(pid)

        for tab in tabs:
            if not isinstance(tab, dict) or not tab.get("ok"):
                continue
            md_text = str(tab.get("markdown") or "")
            if not md_text.strip():
                continue
            raw_url = str(tab.get("url") or "").strip() or None
            title = str(tab.get("title") or "").strip() or (raw_url or "Chrome Tab")
            prof_label = str(tab.get("profile_label") or "").strip()
            prof_id = str(tab.get("profile_id") or "").strip()
            has_multi_profile_url_collision = bool(raw_url and len(url_profile_sets.get(raw_url, set())) > 1)

            slice_meta = tab.get("slice_filter") if isinstance(tab.get("slice_filter"), dict) else {}
            eff_selector = (selector or slice_meta.get("selector") or "").strip()
            eff_text_filter = (text_filter or slice_meta.get("text_filter") or "").strip()
            is_sliced = bool(eff_selector or eff_text_filter)

            if is_sliced:
                prof_seed = f"|{prof_id}" if has_multi_profile_url_collision else ""
                slice_seed = f"{raw_url or ''}|{eff_selector}|{eff_text_filter}{prof_seed}"
                slice_hash = hashlib.sha256(slice_seed.encode("utf-8")).hexdigest()[:6]
                base_slug = make_capture_slug(title, raw_url, max_len=40)
                explicit_key = f"cache://tab/{base_slug}-{slice_hash}"
                lookup_ref = explicit_key
                store_url = None
                slice_parts = [p for p in (eff_selector, eff_text_filter) if p]
                store_title = f"{title} ({' | '.join(slice_parts)})"
            elif has_multi_profile_url_collision:
                base_slug = make_capture_slug(title, raw_url, max_len=36)
                prof_tag = prof_id[:6] or "prof"
                explicit_key = f"cache://tab/{base_slug}-{prof_tag}"
                lookup_ref = explicit_key
                store_url = None
                store_title = f"{title} [Profile: {prof_label or prof_tag}]"
            else:
                explicit_key = None
                lookup_ref = raw_url
                store_url = raw_url
                store_title = f"{title} [Profile: {prof_label}]" if prof_label else title

            # Compute deterministic content delta against any earlier capture of the same URL/slice
            # or the tab's last full-page baseline hash (preserving continuity across slices & SPA URL changes).
            curr_hash = hashlib.sha256(
                md_text.replace("\r\n", "\n").strip().encode("utf-8")
            ).hexdigest()
            raw_tid = tab.get("tab_id")
            has_valid_tid = isinstance(raw_tid, int) and not isinstance(raw_tid, bool)
            baseline_key = (convo_id, int(raw_tid)) if has_valid_tid else None

            with _TAB_FULL_BASELINE_LOCK:
                tab_baseline_hash = _TAB_FULL_BASELINE_HASHES.get(baseline_key) if baseline_key is not None else None

            delta_status = "initial"
            prior = get_capture(convo_id, lookup_ref) if lookup_ref else None
            if is_sliced:
                if prior is not None:
                    prior_hash = hashlib.sha256(
                        str(prior.get("content") or "").replace("\r\n", "\n").strip().encode("utf-8")
                    ).hexdigest()
                    delta_status = "unchanged" if prior_hash == curr_hash else "changed"
                elif tab_baseline_hash is not None:
                    delta_status = "sliced"
                else:
                    delta_status = "initial"
            else:
                if prior is not None:
                    prior_hash = hashlib.sha256(
                        str(prior.get("content") or "").replace("\r\n", "\n").strip().encode("utf-8")
                    ).hexdigest()
                    delta_status = "unchanged" if prior_hash == curr_hash else "changed"
                elif tab_baseline_hash is not None:
                    delta_status = "unchanged" if tab_baseline_hash == curr_hash else "changed"
                else:
                    delta_status = "initial"

                if baseline_key is not None:
                    with _TAB_FULL_BASELINE_LOCK:
                        _TAB_FULL_BASELINE_HASHES[baseline_key] = curr_hash
                        _TAB_FULL_BASELINE_HASHES.move_to_end(baseline_key)
                        while len(_TAB_FULL_BASELINE_HASHES) > _MAX_TAB_FULL_BASELINES:
                            _TAB_FULL_BASELINE_HASHES.popitem(last=False)

            tab["cache_delta"] = delta_status

            cache_key = put_capture(
                conversation_id=convo_id,
                source_type="tab",
                title=store_title,
                content=md_text,
                source_url=store_url,
                cache_key=explicit_key,
            )
            tab["cache_key"] = cache_key
    except Exception:
        # Defensive guard: cache I/O failures must never break live `read_tabs()` responses
        return


def read_tabs(
    tab_ids: Optional[List[int]] = None,
    group_name: Optional[str] = None,
    query: Optional[str] = None,
    active_only: bool = False,
    max_chars: int = DEFAULT_MAX_TAB_CHARS,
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
    allow_remove_item: bool = False,
    focus_tab: bool = False,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Extracts clean Markdown from the live rendered DOM of matching Chrome tabs concurrently (`Promise.all`).

    Prefer passing multiple `tab_ids` (from `open_tabs` or `list_tabs`) in one call rather than sequential
    `navigate_url` hops, and pair with `selector` or `text_filter` to slice dense calendars/tables.

    Args:
        tab_ids: Optional list of integer Chrome `tab_id` values to read in parallel.
        group_name: Optional Chrome Tab Group title to read all tabs from (case-insensitive).
        query: Optional substring filter matching tab title or URL.
        active_only: If True, reads only the currently active tab.
        max_chars: Maximum characters of Markdown to return per tab (default: 35,000).
        include_refs: If True, stamps transient `data-nexus-ref` IDs onto visible form controls, SPA nav/sidebar/tab/pagination/expand/icon controls, and safe read-only GET filter submits (hard-blocking Save/Submit/Publish/Delete/Relist/Appeal/Payment).
        navigate_url: Optional HTTP(S) URL to navigate a single target tab to before reading.
        scroll_direction: Optional viewport/container scroll direction (`up`, `down`, `top`, `bottom`).
        scroll_passes: Number of scroll passes (`0-10`) before extraction.
        hover_ref: Optional `ref` handle from `include_refs=True` to hover (triggering JS flyout submenus/tooltips) before clicking/reading.
        click_ref: Optional non-destructive or safe `<form method="get">` filter `ref` handle from `include_refs=True` to click before reading.
        save_media: If True, saves visible thread/modal/primary images and read-only PDF/blob documents to `logs/browser_media/`.
        capture_screenshot: If True, captures a downscaled JPEG viewport screenshot (brief focus-and-restore; max 3 tabs/batch).
        annotate_refs: If True alongside `capture_screenshot` + `include_refs`, paints Set-of-Mark `[ref]` badges onto the screenshot.
        selector: Optional CSS selector scoping extraction to matching DOM elements.
        text_filter: Optional case-insensitive heading/text slice filter applied before truncation.
        profile: Optional Chrome profile label or `profile_id` filter (exact or substring match).
    """
    clean_nav: Optional[str] = None
    if isinstance(navigate_url, str) and navigate_url.strip():
        cleaned_urls, err = validate_http_urls([navigate_url.strip()])
        if err:
            return {"ok": False, "error": err}
        clean_nav = cleaned_urls[0]

    if isinstance(scroll_passes, bool) or not isinstance(scroll_passes, int) or scroll_passes < 0 or scroll_passes > MAX_SCROLL_PASSES:
        return {
            "ok": False,
            "error": f"`scroll_passes` must be an integer between 0 and {MAX_SCROLL_PASSES}.",
        }

    clean_scroll_dir: Optional[str] = None
    if isinstance(scroll_direction, str) and scroll_direction.strip():
        clean_scroll_dir = scroll_direction.strip().lower()
        if clean_scroll_dir not in VALID_SCROLL_DIRECTIONS:
            return {
                "ok": False,
                "error": f"Invalid `scroll_direction` '{scroll_direction}'. Allowed: up, down, top, bottom.",
            }

    clean_hover_ref = hover_ref.strip() if isinstance(hover_ref, str) and hover_ref.strip() else None
    clean_click_ref = click_ref.strip() if isinstance(click_ref, str) and click_ref.strip() else None
    clean_selector = selector.strip() if isinstance(selector, str) and selector.strip() else None
    clean_text_filter = text_filter.strip() if isinstance(text_filter, str) and text_filter.strip() else None

    params: Dict[str, Any] = {
        "tab_ids": tab_ids,
        "group_name": group_name,
        "query": query,
        "active_only": active_only,
        "max_chars": max_chars,
        "include_refs": include_refs,
    }
    if clean_nav is not None:
        params["navigate_url"] = clean_nav
    if clean_scroll_dir is not None:
        params["scroll_direction"] = clean_scroll_dir
    if scroll_passes > 0:
        params["scroll_passes"] = scroll_passes
    if clean_hover_ref is not None:
        params["hover_ref"] = clean_hover_ref
    if clean_click_ref is not None:
        params["click_ref"] = clean_click_ref
    if save_media:
        params["save_media"] = True
    if capture_screenshot:
        params["capture_screenshot"] = True
        params["annotate_refs"] = bool(annotate_refs)
    if clean_selector is not None:
        params["selector"] = clean_selector
    if clean_text_filter is not None:
        params["text_filter"] = clean_text_filter
    if allow_save:
        params["allow_save"] = True
    if allow_remove_item:
        params["allow_remove_item"] = True
    if focus_tab:
        params["focus_tab"] = True

    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    needs_extended_timeout = bool(
        clean_nav or clean_hover_ref or clean_click_ref or clean_scroll_dir or scroll_passes > 0 or save_media or capture_screenshot or focus_tab
    )
    dispatch_kwargs: Dict[str, Any] = {
        "action": "read_tabs",
        "params": params,
        "timeout": 40.0 if needs_extended_timeout else 25.0,
    }
    if clean_profile is not None:
        dispatch_kwargs["profile"] = clean_profile
    res = _dispatch_browser_command(**dispatch_kwargs)
    if res.get("ok"):
        tabs = (res.get("data") or {}).get("tabs") or []
        for tab in tabs:
            if isinstance(tab, dict):
                if save_media and tab.get("ok"):
                    _save_tab_media_items(tab)
                else:
                    tab.pop("media_items", None)
                if capture_screenshot and tab.get("ok"):
                    _save_tab_screenshot(tab)
                else:
                    tab.pop("screenshot_base64", None)
                    tab.pop("screenshot_mime", None)
        _store_read_tabs_in_conversation_cache(
            res,
            selector=clean_selector,
            text_filter=clean_text_filter,
        )
    return res


def open_tabs(
    urls: List[str],
    group_name: Optional[str] = None,
    group_color: str = "blue",
    activate_first: bool = False,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Opens 1-10 `http(s)` URLs in Chrome tabs and optionally groups them into a Chrome Tab Group.

    Batch sibling URLs in one call and pass all returned `tab_id` handles together to a single
    `read_tabs(tab_ids=[...])` + `close_tabs(tab_ids=[...])` fan-out instead of sequential navigation hops.

    Args:
        urls: List of 1-10 `http://` or `https://` URLs to open.
        group_name: Optional Chrome Tab Group title (reuses existing group in window if matched).
        group_color: Tab Group color (`grey`, `blue`, `red`, `yellow`, `green`, `pink`, `purple`, `cyan`, `orange`).
        activate_first: If True, focuses the first newly opened tab.
        profile: Optional Chrome profile label or `profile_id` to open tabs in (defaults to primary/active profile).
    """
    cleaned_urls, err = validate_http_urls(urls)
    if err:
        return {"ok": False, "error": err}

    norm_color = (group_color or "blue").strip().lower()
    if norm_color not in VALID_GROUP_COLORS:
        norm_color = "blue"

    clean_group = group_name.strip() if isinstance(group_name, str) and group_name.strip() else None
    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    dispatch_kwargs: Dict[str, Any] = {
        "action": "open_tabs",
        "params": {
            "urls": cleaned_urls,
            "group_name": clean_group,
            "group_color": norm_color,
            "activate_first": bool(activate_first),
        },
        "timeout": 20.0,
    }
    if clean_profile is not None:
        dispatch_kwargs["profile"] = clean_profile
    return _dispatch_browser_command(**dispatch_kwargs)


# Closes 1-20 explicit Chrome tabs by integer `tab_id`, protecting pinned tabs unless `allow_pinned=True`.
# - tab_ids: List[int] of explicit Chrome tab IDs (from `list_tabs` / `open_tabs`); wildcard closing is disallowed.
# - allow_pinned: bool flag; when False (default), pinned tabs are reported as `skipped` instead of closed.
# - profile: Optional[str] target Chrome profile label/ID filter (auto-routed by `tab_id` when omitted).
def close_tabs(
    tab_ids: List[int],
    allow_pinned: bool = False,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Closes 1-20 explicit Chrome tabs by `tab_id` in one batch (skipping pinned tabs unless `allow_pinned=True`).

    Args:
        tab_ids: List of 1-20 positive integer Chrome `tab_id` handles to close (clean up multi-tab fan-out batches together).
        allow_pinned: If True, also closes pinned tabs; if False (default), pinned tabs are skipped safely.
        profile: Optional Chrome profile label or `profile_id` filter (auto-routes by `tab_id` when omitted).
    """
    cleaned_ids, err = validate_tab_ids(tab_ids)
    if err:
        return {"ok": False, "error": err}

    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    dispatch_kwargs: Dict[str, Any] = {
        "action": "close_tabs",
        "params": {
            "tab_ids": cleaned_ids,
            "allow_pinned": bool(allow_pinned),
        },
        "timeout": 15.0,
    }
    if clean_profile is not None:
        dispatch_kwargs["profile"] = clean_profile
    return _dispatch_browser_command(**dispatch_kwargs)


def fill_form(
    tab_id: int,
    fields: Optional[Dict[str, Any]] = None,
    submit_search: bool = False,
    profile: Optional[str] = None,
    files: Optional[Dict[str, str]] = None,
    blur_after_fill: Optional[bool] = None,
) -> Dict[str, Any]:
    """Draft-fills form controls and attaches allowlisted local files inside an open Chrome tab using transient `ref` IDs.

    Args:
        tab_id: Integer Chrome `tab_id` previously inspected with `read_tabs(..., include_refs=True)`.
        fields: Optional dictionary mapping `ref` IDs (e.g. `{"f0_1": "Jane Doe"}`) to draft values.
        submit_search: If True, dispatches synthetic `Enter` ONLY on safe client-side search/filter inputs (never POST/un-methoded forms).
        profile: Optional Chrome profile label or `profile_id` filter (auto-routes by `tab_id` when omitted).
        files: Optional dictionary mapping `ref` IDs to allowlisted local file paths (Vault/, logs/ staging, Downloads/).
    """
    if isinstance(tab_id, bool) or not isinstance(tab_id, int):
        return {"ok": False, "error": "`tab_id` must be an integer Chrome tab ID."}
    clean_fields = fields if isinstance(fields, dict) else {}
    if fields is not None and not isinstance(fields, dict):
        return {"ok": False, "error": "`fields` must be a dictionary mapping element refs to values."}
    if files is not None and not isinstance(files, dict):
        return {"ok": False, "error": "`files` must be a dictionary mapping element refs to local file paths."}
    clean_files_req = files if isinstance(files, dict) else {}
    if not clean_fields and not clean_files_req:
        return {"ok": False, "error": "Provide at least one entry in `fields` or `files`."}
    if len(clean_fields) + len(clean_files_req) > MAX_FILL_FIELDS:
        return {
            "ok": False,
            "error": f"Cannot fill more than {MAX_FILL_FIELDS} fields/files per call (received {len(clean_fields) + len(clean_files_req)}).",
        }

    encoded_files: Optional[Dict[str, Dict[str, Any]]] = None
    if clean_files_req:
        encoded_files, file_err = resolve_and_encode_browser_upload_files(clean_files_req)
        if file_err:
            return {"ok": False, "error": file_err}

    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    fill_params: Dict[str, Any] = {
        "tab_id": tab_id,
        "fields": clean_fields,
    }
    if submit_search:
        fill_params["submit_search"] = True
    if blur_after_fill is not None:
        fill_params["blur_after_fill"] = bool(blur_after_fill)
    if encoded_files:
        fill_params["files"] = encoded_files
    dispatch_kwargs: Dict[str, Any] = {
        "action": "fill_form",
        "params": fill_params,
        "timeout": 30.0 if encoded_files else 20.0,
    }
    if clean_profile is not None:
        dispatch_kwargs["profile"] = clean_profile
    return _dispatch_browser_command(**dispatch_kwargs)


def reload_extension(profile: Optional[str] = None) -> Dict[str, Any]:
    """Requests a soft `chrome.runtime.reload()` on connected v1.9.0+ Chrome Extension session(s)."""
    clean_profile = profile.strip() if isinstance(profile, str) and profile.strip() else None
    try:
        token_headers: Dict[str, str] = {}
        try:
            from nexus.api.security import get_or_create_api_token
            token = get_or_create_api_token()
            if token:
                token_headers["Authorization"] = f"Bearer {token}"
        except Exception:
            pass
        params = {"profile": clean_profile} if clean_profile else None
        resp = httpx.post(f"{FASTAPI_BASE_URL}/reload", params=params, headers=token_headers, timeout=8.0)
        if resp.status_code == 200:
            return {"ok": True, "transport": "fastapi", "data": resp.json()}
        return {"ok": False, "error": f"FastAPI HTTP {resp.status_code}: {resp.text}"}
    except Exception:
        dispatch_kwargs: Dict[str, Any] = {"action": "reload_extension", "params": {}, "timeout": 8.0}
        if clean_profile is not None:
            dispatch_kwargs["profile"] = clean_profile
        return _dispatch_browser_command(**dispatch_kwargs)


# ── Markdown Formatters (Delegated to `browser_formatters.py`) ───────────────

# Delegates to `browser_formatters.version_drift_callout` while forwarding `EXPECTED_BRIDGE_VERSION` dynamically.
def _version_drift_callout(
    data: Dict[str, Any],
    result: Dict[str, Any],
    conversation_id: Optional[str] = None,
) -> Optional[str]:
    """Returns a one-time-per-conversation Markdown warning if extension version != `EXPECTED_BRIDGE_VERSION`."""
    return browser_formatters.version_drift_callout(
        data,
        result,
        expected_version=EXPECTED_BRIDGE_VERSION,
        conversation_id=conversation_id,
    )


def format_tabs_as_markdown(result: Dict[str, Any], conversation_id: Optional[str] = None) -> str:
    """Formats the output of `list_tabs()` into a clean, token-efficient Markdown report."""
    return browser_formatters.format_tabs_as_markdown(
        result,
        expected_version=EXPECTED_BRIDGE_VERSION,
        conversation_id=conversation_id,
    )


def format_tab_reads_as_markdown(result: Dict[str, Any], conversation_id: Optional[str] = None) -> str:
    """Formats the output of `read_tabs()` into structured Markdown blocks per tab."""
    return browser_formatters.format_tab_reads_as_markdown(
        result,
        expected_version=EXPECTED_BRIDGE_VERSION,
        conversation_id=conversation_id,
    )


def format_open_tabs_as_markdown(result: Dict[str, Any], conversation_id: Optional[str] = None) -> str:
    """Formats the output of `open_tabs()` into a structured Markdown summary with `tab_id` handles."""
    return browser_formatters.format_open_tabs_as_markdown(
        result,
        expected_version=EXPECTED_BRIDGE_VERSION,
        conversation_id=conversation_id,
    )


def format_close_tabs_as_markdown(result: Dict[str, Any], conversation_id: Optional[str] = None) -> str:
    """Formats the output of `close_tabs()` into a structured Markdown report per `tab_id`."""
    return browser_formatters.format_close_tabs_as_markdown(
        result,
        expected_version=EXPECTED_BRIDGE_VERSION,
        conversation_id=conversation_id,
    )


def format_fill_form_as_markdown(result: Dict[str, Any], conversation_id: Optional[str] = None) -> str:
    """Formats the output of `fill_form()` into a clear audit report for human review."""
    return browser_formatters.format_fill_form_as_markdown(
        result,
        expected_version=EXPECTED_BRIDGE_VERSION,
        conversation_id=conversation_id,
    )


# ── CLI Entrypoint (`python -m nexus.shared_tools.browser_bridge`) ───────────

def main() -> None:
    """CLI entrypoint for inspecting/opening Chrome Tab Groups, extracting DOM Markdown, and draft-filling forms."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Chrome Browser, Tab Group & Assisted-Draft Form Bridge for the Nexus Engine."
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Check whether the Chrome Extension is connected.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List open Chrome tabs and Chrome Tab Groups (default action if --read/--open/--close/--fill are not passed).",
    )
    parser.add_argument(
        "--read",
        action="store_true",
        help="Extract clean rendered DOM Markdown from matching tabs.",
    )
    parser.add_argument(
        "--refs",
        action="store_true",
        help="Stamp transient `ref` handles onto visible form controls and non-submit buttons when using --read.",
    )
    parser.add_argument(
        "--navigate",
        type=str,
        default=None,
        metavar="URL",
        help="Navigate a single --tab-id to an HTTP(S) URL before reading.",
    )
    parser.add_argument(
        "--scroll",
        type=str,
        choices=["up", "down", "top", "bottom"],
        default=None,
        help="Scroll active container/viewport before reading (`up`, `down`, `top`, `bottom`).",
    )
    parser.add_argument(
        "--scroll-passes",
        type=int,
        default=0,
        help=f"Number of viewport scroll passes (0-{MAX_SCROLL_PASSES}) before reading.",
    )
    parser.add_argument(
        "--hover-ref",
        type=str,
        default=None,
        metavar="REF",
        help="Hover a single element `ref` handle before clicking/reading to reveal JS flyout submenus or tooltips.",
    )
    parser.add_argument(
        "--click-ref",
        type=str,
        default=None,
        metavar="REF",
        help="Click a single non-destructive element `ref` handle before reading.",
    )
    parser.add_argument(
        "--save-media",
        action="store_true",
        help="Save visible thread/modal/primary images and read-only PDF/blob documents into logs/browser_media/.",
    )
    parser.add_argument(
        "--screenshot",
        action="store_true",
        help="Capture a downscaled JPEG viewport screenshot (with Set-of-Mark [ref] badges when paired with --refs).",
    )
    parser.add_argument(
        "--no-annotate",
        action="store_true",
        help="Disable Set-of-Mark [ref] overlay badges when using --screenshot.",
    )
    parser.add_argument(
        "--selector",
        type=str,
        default=None,
        help="Optional CSS selector scoping DOM extraction (e.g. '#calendar' or 'table.availability').",
    )
    parser.add_argument(
        "--text-filter",
        type=str,
        default=None,
        help="Optional case-insensitive Markdown heading or text slice filter applied before truncation.",
    )
    parser.add_argument(
        "--open",
        nargs="+",
        metavar="URL",
        default=None,
        help="Open 1-10 HTTP(S) URLs in Chrome tabs (optionally grouped via --group/--color).",
    )
    parser.add_argument(
        "--color",
        type=str,
        default="blue",
        help="Chrome Tab Group color for --open (grey, blue, red, yellow, green, pink, purple, cyan, orange).",
    )
    parser.add_argument(
        "--activate",
        action="store_true",
        help="Focus the first newly opened tab when using --open.",
    )
    parser.add_argument(
        "--close",
        action="store_true",
        help="Close 1-20 Chrome tabs specified via --tab-id (pinned tabs are skipped unless --allow-pinned is passed).",
    )
    parser.add_argument(
        "--allow-pinned",
        action="store_true",
        help="Allow --close to close pinned Chrome tabs.",
    )
    parser.add_argument(
        "--fill",
        action="store_true",
        help="Draft-fill form fields in a single --tab-id using --fields-json (never submits).",
    )
    parser.add_argument(
        "--fields-json",
        type=str,
        default=None,
        help='JSON object mapping element refs to draft values (e.g. \'{"f0_1": "Jane Doe"}\').',
    )
    parser.add_argument(
        "--allow-save",
        action="store_true",
        help="Opt-in gate allowing Save/Update/Done/Confirm/Continue/Next modal clicks (send/apply/pay/delete-account stay hard-blocked).",
    )
    parser.add_argument(
        "--allow-remove-item",
        action="store_true",
        help="Internal-only gate allowing scoped card/row Remove/Delete cleanup (never account/profile/inbox/all).",
    )
    parser.add_argument(
        "--focus-tab",
        action="store_true",
        help="Briefly focus an unfocused unpinned tab during extraction so CSS fade-in modals paint (`opacity: 1`).",
    )
    parser.add_argument(
        "--blur-after-fill",
        dest="blur_after_fill",
        action="store_true",
        default=None,
        help="Force blur/focusout after filling text controls (e.g. inline auto-save editors).",
    )
    parser.add_argument(
        "--no-blur",
        dest="blur_after_fill",
        action="store_false",
        help="Suppress blur/focusout after filling text controls (keeps non-ARIA autocomplete popups open).",
    )
    parser.add_argument(
        "--files-json",
        type=str,
        default=None,
        help='JSON object mapping element refs to allowlisted local file paths (e.g. \'{"f0_4": "C:/.../resume.pdf"}\').',
    )
    parser.add_argument(
        "--reload-ext",
        action="store_true",
        help="Trigger soft chrome.runtime.reload() on connected v1.9.0+ Chrome Extension session(s).",
    )
    parser.add_argument(
        "--submit-search",
        action="store_true",
        help="Opt-in safe Enter trigger on client-side search/filter inputs only (hard-blocks POST/un-methoded forms).",
    )
    parser.add_argument(
        "-g",
        "--group",
        type=str,
        default=None,
        help="Filter or assign Chrome Tab Group name (case-insensitive, e.g. 'Jobs').",
    )
    parser.add_argument(
        "-q",
        "--query",
        type=str,
        default=None,
        help="Filter tabs by title, URL, or group name substring.",
    )
    parser.add_argument(
        "-t",
        "--tab-id",
        type=int,
        nargs="+",
        default=None,
        help="One or more specific Chrome tab_id integers to read or close (or single tab_id for --fill).",
    )
    parser.add_argument(
        "--active",
        action="store_true",
        help="Target only the currently active/focused Chrome tab.",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_TAB_CHARS,
        help=f"Maximum characters of Markdown to extract per tab (default: {DEFAULT_MAX_TAB_CHARS}).",
    )
    parser.add_argument(
        "-p",
        "--profile",
        type=str,
        default=None,
        help="Target Chrome profile label or profile_id (case-insensitive exact or substring match).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON instead of formatted Markdown.",
    )

    args = parser.parse_args()

    if args.status:
        status = get_bridge_status(profile=args.profile)
        if args.json:
            print(json.dumps(status, indent=2, ensure_ascii=False))
        elif status.get("connected"):
            meta = status.get("metadata") or {}
            loaded_ver = status.get("loaded_bridge_version") or "?"
            sessions = status.get("sessions") or []
            print(
                f"✅ Nexus Browser Bridge Connected ({status.get('transport')}, "
                f"{status.get('session_count', 1)} profile(s))\n"
                f"   Mode: {status.get('mode')} | Expected: v{status.get('expected_bridge_version')}"
            )
            if sessions:
                for sess in sessions:
                    s_lbl = sess.get("profile_label") or "Profile"
                    s_pid = str(sess.get("profile_id") or "")[:8]
                    s_ver = sess.get("bridge_version") or "?"
                    s_tabs = sess.get("tab_count", "?")
                    s_grps = sess.get("group_count", "?")
                    resp_note = "" if sess.get("responsive", True) else " [UNRESPONSIVE]"
                    print(
                        f"   - {s_lbl} (`{s_pid}`): v{s_ver} | {s_tabs} tabs, {s_grps} groups{resp_note}"
                    )
            else:
                print(
                    f"   Version: v{loaded_ver} | Open Tabs: {meta.get('tab_count', '?')} | Tab Groups: {meta.get('group_count', '?')}"
                )
            if status.get("update_required"):
                stale_list = status.get("stale_sessions") or []
                if stale_list:
                    stale_names = ", ".join(
                        f"{s.get('profile_label')} (v{s.get('bridge_version')})" for s in stale_list
                    )
                    print(
                        f"⚠️  Stale Chrome Extension detected on: {stale_names} "
                        f"(expected v{status.get('expected_bridge_version')}).\n"
                        "   Open chrome://extensions and click Reload on 'Nexus Browser Bridge'."
                    )
                else:
                    print(
                        f"⚠️  Stale Chrome Extension detected: Chrome is running v{loaded_ver} "
                        f"(expected v{status.get('expected_bridge_version')}).\n"
                        "   Open chrome://extensions and click Reload on 'Nexus Browser Bridge'."
                    )
        else:
            print(f"❌ Nexus Browser Bridge Disconnected\n{status.get('error')}")
            sys.exit(1)
        return

    if args.open:
        res = open_tabs(
            urls=args.open,
            group_name=args.group,
            group_color=args.color,
            activate_first=args.activate,
            profile=args.profile,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(format_open_tabs_as_markdown(res))
        if not res.get("ok"):
            sys.exit(1)
        return

    if args.close:
        if not args.tab_id:
            print("❌ Error: --close requires one or more --tab-id values.", file=sys.stderr)
            sys.exit(1)
        res = close_tabs(
            tab_ids=args.tab_id,
            allow_pinned=args.allow_pinned,
            profile=args.profile,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(format_close_tabs_as_markdown(res))
        if not res.get("ok"):
            sys.exit(1)
        return

    if args.reload_ext:
        res = reload_extension(profile=args.profile)
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else (
            f"✅ Reload signal sent: {res.get('data')}" if res.get("ok") else f"❌ Reload failed: {res.get('error')}"
        ))
        if not res.get("ok"):
            sys.exit(1)
        return

    if args.fill:
        if not args.tab_id or len(args.tab_id) != 1:
            print("❌ Error: --fill requires exactly one --tab-id.", file=sys.stderr)
            sys.exit(1)
        if not args.fields_json and not args.files_json:
            print("❌ Error: --fill requires --fields-json and/or --files-json.", file=sys.stderr)
            sys.exit(1)
        parsed_fields: Optional[Dict[str, Any]] = None
        if args.fields_json:
            try:
                parsed_fields = json.loads(args.fields_json)
            except Exception as exc:
                print(f"❌ Error parsing --fields-json: {exc}", file=sys.stderr)
                sys.exit(1)
            if not isinstance(parsed_fields, dict):
                print("❌ Error: --fields-json must decode to a JSON object.", file=sys.stderr)
                sys.exit(1)
        parsed_files: Optional[Dict[str, str]] = None
        if args.files_json:
            try:
                parsed_files = json.loads(args.files_json)
            except Exception as exc:
                print(f"❌ Error parsing --files-json: {exc}", file=sys.stderr)
                sys.exit(1)
            if not isinstance(parsed_files, dict):
                print("❌ Error: --files-json must decode to a JSON object.", file=sys.stderr)
                sys.exit(1)

        res = fill_form(
            tab_id=args.tab_id[0],
            fields=parsed_fields,
            files=parsed_files,
            submit_search=bool(args.submit_search),
            blur_after_fill=args.blur_after_fill,
            profile=args.profile,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(format_fill_form_as_markdown(res))
        if not res.get("ok"):
            sys.exit(1)
        return

    # If `--read`, `--tab-id`, `--selector`, or `--text-filter` was passed, extract tab DOM Markdown
    if args.read or args.tab_id or args.selector or args.text_filter:
        res = read_tabs(
            tab_ids=args.tab_id,
            group_name=args.group,
            query=args.query,
            active_only=args.active,
            max_chars=args.max_chars,
            include_refs=args.refs,
            navigate_url=args.navigate,
            scroll_direction=args.scroll,
            scroll_passes=args.scroll_passes,
            hover_ref=args.hover_ref,
            click_ref=args.click_ref,
            save_media=args.save_media,
            capture_screenshot=args.screenshot,
            annotate_refs=not args.no_annotate,
            selector=args.selector,
            text_filter=args.text_filter,
            allow_save=bool(args.allow_save),
            allow_remove_item=bool(args.allow_remove_item),
            focus_tab=bool(args.focus_tab),
            profile=args.profile,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(format_tab_reads_as_markdown(res))
        if not res.get("ok"):
            sys.exit(1)
        return

    # Default action: list open tabs and Chrome Tab Groups
    res = list_tabs(
        group_name=args.group,
        query=args.query,
        active_only=args.active,
        profile=args.profile,
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(format_tabs_as_markdown(res))
    if not res.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
