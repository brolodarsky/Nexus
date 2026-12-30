"""
browser.py — FastAPI Router & Multi-Profile Loopback WebSocket Relay for the Nexus Browser Bridge (`/api/browser`).

Provides the loopback WebSocket endpoint (`/api/browser/ws`) that one or more unpacked Chrome Extension
instances (`src/nexus/shared_tools/browser_extension/`, each representing a distinct Chrome profile) connect
to simultaneously, alongside REST endpoints (`/status`, `/tabs`, `/read`, `/open`, `/close`, `/fill`) so
both local CLI tools (`browser_bridge.py`) and Nexus agents can inspect Chrome Tab Groups, extract DOM
Markdown (with optional form refs), open/group/close tabs, and draft-fill form fields without auto-submitting.

Security Boundary:
  Because `start.ps1` binds Uvicorn to `0.0.0.0:8000` for LAN/Tailscale mobile access, all
  `/api/browser/*` HTTP and WebSocket routes enforce strict peer-IP loopback validation
  (`127.0.0.1`, `::1`) so remote network peers can never inspect or control local Chrome.
"""
# asyncio: Standard Python asynchronous I/O library used for Future-based request/response correlation & fan-out
import asyncio
# asynccontextmanager: Builds async `with` blocks for ordered multi-tab lock acquisition/release
from contextlib import asynccontextmanager
# dataclass / field: Concise structured state container for per-profile WebSocket sessions
from dataclasses import dataclass, field
import time
import uuid
# Typing primitives:
# - Any: Dynamic JSON payload values returned by Chrome extension APIs
# - Dict / List / Optional / Set: Explicit collection and nullable type annotations
from typing import Any, Dict, List, Optional, Set, Tuple

# FastAPI primitives:
# - APIRouter: Modular route group mounted at `/api/browser` in `main.py`
# - Depends: Declarative dependency injection running loopback guard before handlers execute
# - HTTPException: Raises structured HTTP error responses (e.g. 403 non-loopback, 404/409 profile/tab, 503 disconnected)
# - Request: Exposes the underlying TCP peer address (`request.client.host`)
# - WebSocket / WebSocketDisconnect: Bi-directional persistent socket protocol and disconnect exception
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
# BaseModel / Field: Pydantic schema validation for incoming REST POST bodies
from pydantic import BaseModel, Field

from nexus.api.security import (
    verify_api_token,
    verify_browser_probe_or_token,
    verify_browser_ws_auth,
)
from nexus.core.constants import PROJECT_ROOT
from nexus.core.logger import logger

router = APIRouter()

# Path to the unpacked Chrome Extension folder for user-facing diagnostic hints
EXTENSION_DIR_PATH = str(PROJECT_ROOT / "src" / "nexus" / "shared_tools" / "browser_extension")

# Strict peer IP set permitted to call `/api/browser/*` (includes Starlette `TestClient` host `"testclient"`)
LOOPBACK_CLIENT_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1", "testclient"})

# Preferred friendly labels used when picking a default profile for `POST /api/browser/open` if omitted
_PREFERRED_DEFAULT_PROFILE_LABELS = frozenset({"default", "main", "primary"})


# Validates that a raw TCP peer host string belongs to local loopback (ignores spoofable HTTP headers).
def is_loopback_host(host: Optional[str]) -> bool:
    """Returns True only when `host` is a local loopback address (or Starlette TestClient)."""
    if not host:
        return False
    return host.strip().lower() in LOOPBACK_CLIENT_HOSTS


# FastAPI route dependency blocking LAN/Tailscale peers from hitting local Chrome automation routes.
def require_loopback_client(request: Request) -> None:
    """Raises HTTP 403 if the direct TCP peer is not local loopback."""
    client_host = request.client.host if request.client else None
    if not is_loopback_host(client_host):
        logger.warning(f"Blocked non-loopback /api/browser request from peer '{client_host}'.")
        raise HTTPException(
            status_code=403,
            detail="Browser bridge endpoints are restricted to local loopback (127.0.0.1 / ::1).",
        )


# ── Pydantic Request Schemas ─────────────────────────────────────────────────

# Schema describing the JSON payload accepted by `POST /api/browser/read`
class BrowserReadRequest(BaseModel):
    """Request parameters for extracting rendered DOM Markdown from one or more Chrome tabs."""
    # Optional list of integer Chrome tab IDs (e.g. [142, 145])
    tab_ids: Optional[List[int]] = Field(default=None, description="Specific Chrome tab IDs to read.")
    # Optional Chrome Tab Group title filter (case-insensitive substring or exact match)
    group_name: Optional[str] = Field(default=None, description="Chrome Tab Group title to read (e.g. 'Jobs').")
    # Optional keyword filter matching tab title, URL, or group name
    query: Optional[str] = Field(default=None, description="Substring filter matching tab title or URL.")
    # When True, restricts extraction to the currently focused tab in each window
    active_only: bool = Field(default=False, description="Read only the currently active tab(s).")
    # Per-tab character budget preventing a single massive webpage from exhausting context tokens (aligned to 35K across bridge + @tool)
    max_chars: int = Field(default=35000, ge=500, le=200000, description="Max Markdown characters per tab.")
    # When True, stamps transient `data-nexus-ref` attributes onto visible form controls & non-submit buttons
    include_refs: bool = Field(default=False, description="Stamp transient element refs onto visible form controls and non-submit buttons.")
    # Optional single-tab HTTP(S) navigation target (same-origin enforced on pinned tabs) before extraction
    navigate_url: Optional[str] = Field(default=None, description="Optional HTTP(S) URL to navigate a single target tab to before reading.")
    # Opt-in two-tier save gate permitting local modal/profile Save/Update/Done/Confirm/Continue/Next clicks
    allow_save: bool = Field(default=False, description="Opt-in flag stamping and allowing gated profile/modal Save/Continue clicks while keeping send/apply/pay/delete-account hard-blocked.")
    # Internal-only scoped item removal gate (never exposed on LLM @tool schemas)
    allow_remove_item: bool = Field(default=False, description="Internal-only flag allowing scoped form/card item Remove/Delete cleanup (never account/profile/inbox/all).")
    # Briefly focuses an unfocused unpinned tab during DOM extraction so CSS modal fade-in transitions paint
    focus_tab: bool = Field(default=False, description="Briefly activate an unfocused unpinned tab during extraction so CSS fade-in modals transition to opacity: 1.")
    # Optional SPA/page container scroll direction ('up', 'down', 'top', 'bottom') before extraction
    scroll_direction: Optional[str] = Field(default=None, description="Optional viewport scroll direction ('up', 'down', 'top', 'bottom').")
    # Number of viewport scroll passes (0-10) with virtual-DOM settle delay before extraction
    scroll_passes: int = Field(default=0, ge=0, le=10, description="Number of viewport scroll passes (0-10) before extraction.")
    # Optional transient ref (`f0_...`) from `include_refs=True` to hover (opening JS flyouts/tooltips) before clicking/reading
    hover_ref: Optional[str] = Field(default=None, description="Optional element ref from include_refs=True to hover before reading (reveals JS flyout submenus/tooltips).")
    # Optional non-destructive transient ref (`f0_...`) from `include_refs=True` to click before reading
    click_ref: Optional[str] = Field(default=None, description="Optional non-destructive element ref from include_refs=True to click before reading.")
    # When True, fetches stamped image/video/audio `blob:`/`http:` payloads inside the page origin
    save_media: bool = Field(default=False, description="Save visible thread image/video/audio attachments to logs/browser_media/.")
    # When True, captures a viewport JPEG screenshot (with optional Set-of-Mark [ref] badges)
    capture_screenshot: bool = Field(default=False, description="Capture viewport JPEG screenshot (with optional Set-of-Mark [ref] overlay badges).")
    # When True alongside capture_screenshot and include_refs, overlays [ref] badges onto interactive controls
    annotate_refs: bool = Field(default=True, description="Overlay [ref] badges onto viewport screenshot when include_refs=True.")
    # Optional CSS selector scoping DOM extraction before Markdown serialization
    selector: Optional[str] = Field(default=None, description="Optional CSS selector scoping DOM extraction.")
    # Optional case-insensitive heading or text slice filter applied before truncation
    text_filter: Optional[str] = Field(default=None, description="Optional case-insensitive Markdown heading or text slice filter.")
    # Optional Chrome profile filter (case-insensitive exact or substring match on `profile_label` or `profile_id`)
    profile: Optional[str] = Field(default=None, description="Optional Chrome profile label or profile_id filter.")
    # Optional conversation/agent caller ID enabling short co-operative tab leases across concurrent agents
    caller_id: Optional[str] = Field(default=None, description="Optional conversation/agent caller ID for co-operative tab leasing.")


# Schema describing the JSON payload accepted by `POST /api/browser/open`
class BrowserOpenRequest(BaseModel):
    """Request parameters for opening HTTP(S) URLs in Chrome tabs and optionally grouping them."""
    urls: List[str] = Field(..., min_length=1, max_length=10, description="List of 1-10 HTTP(S) URLs to open.")
    group_name: Optional[str] = Field(default=None, description="Optional Chrome Tab Group title to assign.")
    group_color: str = Field(default="blue", description="Chrome Tab Group color (grey, blue, red, yellow, green, pink, purple, cyan, orange).")
    activate_first: bool = Field(default=False, description="Focus the first newly opened tab.")
    profile: Optional[str] = Field(default=None, description="Optional Chrome profile label or profile_id to open tabs in.")


# Schema describing the JSON payload accepted by `POST /api/browser/close`
# - BaseModel: Pydantic runtime validator rejecting missing/wrong-typed JSON request fields with HTTP 422
# - Field(..., min_length=1, max_length=20): Requires an explicit bounded list of 1-20 Chrome tab IDs (no wildcard closing)
class BrowserCloseRequest(BaseModel):
    """Request parameters for closing specific Chrome tabs by integer `tab_id`."""
    tab_ids: List[int] = Field(..., min_length=1, max_length=20, description="List of 1-20 positive integer Chrome tab IDs to close.")
    # Guard flag protecting pinned tabs unless the caller explicitly opts in
    allow_pinned: bool = Field(default=False, description="Allow closing pinned Chrome tabs (default: False skips pinned tabs).")
    profile: Optional[str] = Field(default=None, description="Optional Chrome profile label or profile_id filter.")
    caller_id: Optional[str] = Field(default=None, description="Optional conversation/agent caller ID for co-operative tab leasing.")


# Schema describing the JSON payload accepted by `POST /api/browser/fill`
class BrowserFillRequest(BaseModel):
    """Request parameters for draft-filling form fields and attaching allowlisted local files inside an open Chrome tab."""
    tab_id: int = Field(..., description="Target Chrome tab ID obtained from `list_tabs` / `read_tabs`.")
    fields: Dict[str, Any] = Field(default_factory=dict, description="Mapping of element ref IDs (e.g. 'f0_1') to draft values.")
    files: Optional[Dict[str, Dict[str, Any]]] = Field(default=None, description="Optional mapping of ref IDs to pre-validated encoded file payloads ({filename, mime_type, data_base64, size_bytes}).")
    submit_search: bool = Field(default=False, description="Opt-in safe client-side Enter trigger for idempotent search/filter inputs only (hard-blocks POST/un-methoded forms).")
    blur_after_fill: Optional[bool] = Field(default=None, description="Optional override controlling post-fill blur/focusout (True forces blur; False keeps autocomplete popups open).")
    profile: Optional[str] = Field(default=None, description="Optional Chrome profile label or profile_id filter.")
    caller_id: Optional[str] = Field(default=None, description="Optional conversation/agent caller ID for co-operative tab leasing.")


# ── Per-Profile Session & Multi-Session WebSocket RPC Manager ────────────────

# Models one live Chrome profile WebSocket connection with isolated pending RPC futures.
@dataclass
class BrowserSession:
    """State and isolated RPC correlation table for a single connected Chrome profile."""

    profile_id: str
    profile_label: str
    websocket: WebSocket
    bridge_version: str = "1.0.0"
    mode: str = "assisted_draft"
    user_agent: str = ""
    connected_at: float = field(default_factory=time.time)
    last_seen_at: float = field(default_factory=time.time)
    tab_count: int = 0
    group_count: int = 0
    # Dictionary mapping in-flight `request_id` UUID strings -> `asyncio.Future` objects scoped to THIS profile only
    pending_requests: Dict[str, asyncio.Future[Dict[str, Any]]] = field(default_factory=dict)

    def to_metadata_dict(self) -> Dict[str, Any]:
        """Returns backwards-compatible metadata dict representing this profile session."""
        return {
            "profile_id": self.profile_id,
            "profile_label": self.profile_label,
            "bridge_version": self.bridge_version,
            "mode": self.mode,
            "user_agent": self.user_agent,
            "tab_count": self.tab_count,
            "group_count": self.group_count,
        }

    def to_status_dict(self, *, responsive: Optional[bool] = None) -> Dict[str, Any]:
        """Returns structured session diagnostics for `GET /api/browser/status`."""
        out: Dict[str, Any] = {
            **self.to_metadata_dict(),
            "connected_at": self.connected_at,
            "last_seen_at": self.last_seen_at,
        }
        if responsive is not None:
            out["responsive"] = responsive
        return out


# Default TTL (seconds) for a co-operative tab lease acquired after `read_tabs(..., include_refs=True)`.
_DEFAULT_TAB_LEASE_TTL = 8.0
_NON_LEASING_CALLER_IDS = frozenset({"", "nexus_primary", "mcp_session"})


@dataclass
class _TabLease:
    """Short-lived co-operative ownership lease preventing sibling conversations from hijacking an active draft fill."""

    owner_id: str
    expires_at: float
    # Event signalled immediately when the owner releases (e.g. finishes `fill_form`) or the lease is evicted
    released: asyncio.Event = field(default_factory=asyncio.Event)


# Manages multiple simultaneous loopback WebSocket connections from distinct Chrome profile workers
# and routes RPC calls by explicit `profile`, cached/refreshed `tab_id` ownership, or concurrent fan-out.
class BrowserBridgeManager:
    """Coordinates multi-profile async request-response RPC calls over Chrome Extension WebSockets."""

    def __init__(self) -> None:
        # Registry mapping `profile_id -> BrowserSession` for all currently open Chrome Extension sockets
        self._sessions: Dict[str, BrowserSession] = {}
        # Routing cache mapping Chrome `tab_id -> set[profile_id]` (a set detects duplicate IDs across profiles)
        self._tab_profile_map: Dict[int, Set[str]] = {}
        # Per-(profile_id, tab_id) asyncio locks serializing in-flight RPCs on the same tab
        self._tab_locks: Dict[Tuple[str, int], asyncio.Lock] = {}
        # Per-(profile_id, tab_id) co-operative caller leases spanning `read(include_refs)` -> `fill`
        self._tab_leases: Dict[Tuple[str, int], _TabLease] = {}
        self._lease_ttl: float = _DEFAULT_TAB_LEASE_TTL

    @staticmethod
    def _normalize_caller_id(raw: Any) -> Optional[str]:
        """Normalizes a caller ID, returning None for blank or generic non-leasing sentinel values."""
        if not isinstance(raw, str):
            return None
        cleaned = raw.strip()
        if not cleaned or cleaned in _NON_LEASING_CALLER_IDS:
            return None
        return cleaned

    @staticmethod
    def _is_interfering_read(params: Dict[str, Any]) -> bool:
        """Returns True when a `read_tabs` call mutates refs/media tags, scrolls, navigates, or clicks."""
        return bool(
            params.get("include_refs")
            or params.get("click_ref")
            or params.get("hover_ref")
            or params.get("navigate_url")
            or params.get("scroll_direction")
            or int(params.get("scroll_passes") or 0) > 0
            or params.get("save_media")
        )

    def _clear_tab_concurrency_state(self, profile_id: str, tab_id: int) -> None:
        """Releases any lease and prunes idle unlocked `asyncio.Lock` for `(profile_id, tab_id)`."""
        key = (profile_id, tab_id)
        lease = self._tab_leases.pop(key, None)
        if lease is not None:
            lease.released.set()
        lock = self._tab_locks.get(key)
        if lock is not None and not lock.locked():
            self._tab_locks.pop(key, None)

    async def _await_foreign_lease(self, profile_id: str, tab_id: int, caller_id: Optional[str]) -> None:
        """Waits until any active lease on `(profile_id, tab_id)` owned by a different caller releases or expires."""
        key = (profile_id, tab_id)
        while True:
            lease = self._tab_leases.get(key)
            if lease is None:
                return
            if caller_id is not None and lease.owner_id == caller_id:
                return
            remaining = lease.expires_at - time.monotonic()
            if remaining <= 0:
                if self._tab_leases.get(key) is lease:
                    self._tab_leases.pop(key, None)
                lease.released.set()
                return
            try:
                await asyncio.wait_for(lease.released.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                if self._tab_leases.get(key) is lease:
                    self._tab_leases.pop(key, None)
                lease.released.set()
                return

    async def _await_profile_foreign_leases(self, profile_id: str, caller_id: Optional[str]) -> None:
        """Waits for any active foreign leases across `profile_id` when an interfering read omits explicit `tab_ids`."""
        foreign_tids = sorted(
            tid
            for (pid, tid), lease in list(self._tab_leases.items())
            if pid == profile_id and (caller_id is None or lease.owner_id != caller_id)
        )
        for tid in foreign_tids:
            await self._await_foreign_lease(profile_id, tid, caller_id)

    def _acquire_tab_lease(self, profile_id: str, tab_id: int, caller_id: Optional[str]) -> None:
        """Acquires or refreshes a short co-operative lease on `(profile_id, tab_id)` for `caller_id`."""
        if not caller_id or self._lease_ttl <= 0:
            return
        key = (profile_id, tab_id)
        prior = self._tab_leases.pop(key, None)
        if prior is not None and (prior.owner_id != caller_id or prior.expires_at <= time.monotonic()):
            prior.released.set()
        self._tab_leases[key] = _TabLease(
            owner_id=caller_id,
            expires_at=time.monotonic() + self._lease_ttl,
        )

    def _release_tab_lease(self, profile_id: str, tab_id: int, caller_id: Optional[str] = None) -> None:
        """Releases the lease on `(profile_id, tab_id)` (when owned by `caller_id` or forced), waking waiters immediately."""
        key = (profile_id, tab_id)
        lease = self._tab_leases.get(key)
        if lease is None:
            return
        if caller_id is None or lease.owner_id == caller_id:
            self._tab_leases.pop(key, None)
            lease.released.set()

    @asynccontextmanager
    async def _acquire_sorted_tab_locks(self, profile_id: str, tab_ids: List[int]):
        """Acquires per-tab `asyncio.Lock` instances in ascending `tab_id` order (deadlock-free) and releases in reverse."""
        ordered_ids = sorted({int(tid) for tid in tab_ids if isinstance(tid, int) and not isinstance(tid, bool) and tid > 0})
        acquired: List[asyncio.Lock] = []
        try:
            for tid in ordered_ids:
                lock = self._tab_locks.setdefault((profile_id, tid), asyncio.Lock())
                await lock.acquire()
                acquired.append(lock)
            yield
        finally:
            for lock in reversed(acquired):
                lock.release()

    @property
    def is_connected(self) -> bool:
        """Returns True if at least one Chrome profile WebSocket is currently open."""
        return bool(self._sessions)

    @property
    def session_count(self) -> int:
        """Returns the number of currently connected Chrome profile sessions."""
        return len(self._sessions)

    def _select_primary_session(self) -> Optional[BrowserSession]:
        """Selects the deterministic default session (preferring `default`/`main`/`primary`, else most recently active)."""
        if not self._sessions:
            return None
        preferred = [
            s for s in self._sessions.values()
            if s.profile_label.strip().lower() in _PREFERRED_DEFAULT_PROFILE_LABELS
        ]
        if preferred:
            return max(preferred, key=lambda s: (s.last_seen_at, s.connected_at))
        return max(self._sessions.values(), key=lambda s: (s.last_seen_at, s.connected_at))

    @staticmethod
    def _format_session_list(sessions: List[BrowserSession]) -> str:
        """Formats profile labels with short IDs for clear diagnostic and disambiguation messages."""
        return ", ".join(f"'{s.profile_label}' ({s.profile_id[:8]})" for s in sessions)

    def _require_connected(self) -> None:
        """Raises HTTP 503 with load-unpacked setup instructions when zero Chrome profiles are connected."""
        if not self._sessions:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Nexus Browser Bridge Chrome Extension is not connected. "
                    f"Open chrome://extensions, enable Developer Mode, click 'Load unpacked', "
                    f"and select: {EXTENSION_DIR_PATH}"
                ),
            )

    def _match_sessions(
        self,
        profile: Optional[str] = None,
        *,
        require_single: bool = False,
    ) -> List[BrowserSession]:
        """Resolves matching Chrome profile session(s) via exact or case-insensitive substring matching."""
        self._require_connected()
        cleaned = (profile or "").strip()
        if not cleaned:
            if require_single:
                if len(self._sessions) == 1:
                    return [next(iter(self._sessions.values()))]
                primary = self._select_primary_session()
                return [primary] if primary is not None else []
            return list(self._sessions.values())

        needle = cleaned.lower()
        sessions = list(self._sessions.values())
        exact = [
            s for s in sessions
            if s.profile_id.lower() == needle or s.profile_label.lower() == needle
        ]
        if len(exact) == 1:
            return exact
        if len(exact) > 1:
            if require_single:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Ambiguous Chrome profile '{cleaned}' matched multiple connected profiles: "
                        f"{self._format_session_list(exact)}. Pass a specific `profile_id`."
                    ),
                )
            return exact

        substring = [
            s for s in sessions
            if needle in s.profile_label.lower() or needle in s.profile_id.lower()
        ]
        if not substring:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"No connected Chrome profile matched '{cleaned}'. "
                    f"Available profiles: {self._format_session_list(sessions)}"
                ),
            )
        if len(substring) > 1 and require_single:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Ambiguous Chrome profile '{cleaned}' matched multiple connected profiles: "
                    f"{self._format_session_list(substring)}. Pass an exact label or `profile_id`."
                ),
            )
        return substring

    def _remove_profile_from_tab_map(self, profile_id: str) -> None:
        """Removes a disconnected or superseded `profile_id` from all cached `tab_id` ownership sets and concurrency state."""
        empty_tids: List[int] = []
        for tid, owners in self._tab_profile_map.items():
            owners.discard(profile_id)
            if not owners:
                empty_tids.append(tid)
        for tid in empty_tids:
            self._tab_profile_map.pop(tid, None)
        stale_keys = [
            key
            for key in (set(self._tab_leases.keys()) | set(self._tab_locks.keys()))
            if key[0] == profile_id
        ]
        for pid, tid in stale_keys:
            self._clear_tab_concurrency_state(pid, tid)

    def _update_tab_map(
        self,
        profile_id: str,
        action: str,
        params: Dict[str, Any],
        data: Dict[str, Any],
    ) -> None:
        """Synchronizes `tab_id -> set[profile_id]` routing entries from extension RPC responses."""
        if not isinstance(data, dict):
            return

        if action == "list_tabs":
            is_unfiltered = not (params.get("group_name") or params.get("query") or params.get("active_only"))
            returned_tids = {
                int(t["tab_id"])
                for t in (data.get("tabs") or [])
                if isinstance(t, dict) and isinstance(t.get("tab_id"), int) and not isinstance(t.get("tab_id"), bool)
            }
            if is_unfiltered:
                # Full snapshot for this profile: prune closed tabs so stale IDs never linger in `_tab_profile_map`
                empty_tids: List[int] = []
                for tid, owners in self._tab_profile_map.items():
                    if tid not in returned_tids:
                        owners.discard(profile_id)
                        self._clear_tab_concurrency_state(profile_id, tid)
                        if not owners:
                            empty_tids.append(tid)
                for tid in empty_tids:
                    self._tab_profile_map.pop(tid, None)
            for tid in returned_tids:
                self._tab_profile_map.setdefault(tid, set()).add(profile_id)
        elif action in ("open_tabs", "read_tabs"):
            for t in (data.get("tabs") or []):
                if isinstance(t, dict) and isinstance(t.get("tab_id"), int) and not isinstance(t.get("tab_id"), bool):
                    self._tab_profile_map.setdefault(int(t["tab_id"]), set()).add(profile_id)
        elif action == "close_tabs":
            for t in (data.get("tabs") or []):
                if (
                    isinstance(t, dict)
                    and isinstance(t.get("tab_id"), int)
                    and not isinstance(t.get("tab_id"), bool)
                    and t.get("status") in ("closed", "not_found")
                ):
                    tid = int(t["tab_id"])
                    self._clear_tab_concurrency_state(profile_id, tid)
                    owners = self._tab_profile_map.get(tid)
                    if owners is not None:
                        owners.discard(profile_id)
                        if not owners:
                            self._tab_profile_map.pop(tid, None)

    def get_status(self, responsiveness: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
        """Returns a structured diagnostic snapshot of all connected Chrome profile sessions."""
        sessions_list = [
            s.to_status_dict(
                responsive=responsiveness.get(s.profile_id) if responsiveness is not None else None
            )
            for s in self._sessions.values()
        ]
        primary = self._select_primary_session()
        last_seen = max((s.last_seen_at for s in self._sessions.values()), default=None)
        return {
            "connected": self.is_connected,
            "session_count": len(sessions_list),
            "sessions": sessions_list,
            "mode": primary.mode if primary else "assisted_draft",
            "connected_at": primary.connected_at if primary else None,
            "last_seen_at": last_seen,
            "extension_dir": EXTENSION_DIR_PATH,
            "metadata": primary.to_metadata_dict() if primary else {},
        }

    async def refresh_status_via_ping(self, timeout: float = 2.5) -> Dict[str, Any]:
        """Concurrently pings every connected Chrome profile session and returns refreshed status."""
        if not self._sessions:
            return self.get_status()

        sessions = list(self._sessions.values())
        ping_results = await asyncio.gather(
            *(self._send_command_to_session(s, "ping", timeout=timeout) for s in sessions),
            return_exceptions=True,
        )
        responsiveness: Dict[str, bool] = {}
        for session, result in zip(sessions, ping_results):
            if isinstance(result, BaseException) or not isinstance(result, dict):
                responsiveness[session.profile_id] = False
                continue
            responsiveness[session.profile_id] = True
            if isinstance(result.get("bridge_version"), str) and result["bridge_version"]:
                session.bridge_version = result["bridge_version"]
            if isinstance(result.get("profile_label"), str) and result["profile_label"].strip():
                session.profile_label = result["profile_label"].strip()
            if isinstance(result.get("mode"), str) and result["mode"]:
                session.mode = result["mode"]
            if isinstance(result.get("tab_count"), int):
                session.tab_count = result["tab_count"]
            if isinstance(result.get("group_count"), int):
                session.group_count = result["group_count"]

        return self.get_status(responsiveness=responsiveness)

    # async def defines a coroutine that pauses on `await` without blocking the main FastAPI event loop
    async def accept_connection(self, websocket: WebSocket) -> None:
        """Accepts a Chrome Extension WebSocket connection and manages its profile lifecycle until disconnect."""
        await websocket.accept()
        now = time.time()
        # Start with a provisional ID so legacy v1.4.3 extensions (or test mocks omitting `hello`) work immediately
        provisional_id = f"legacy-{uuid.uuid4().hex[:8]}"
        session = BrowserSession(
            profile_id=provisional_id,
            profile_label=f"Profile {provisional_id[-8:]}",
            websocket=websocket,
            connected_at=now,
            last_seen_at=now,
        )
        self._sessions[provisional_id] = session
        logger.info(f"Chrome Extension connected to /api/browser/ws (provisional_id={provisional_id}).")

        try:
            while True:
                # Pause coroutine until the next JSON message frame arrives from Chrome
                raw_msg: Dict[str, Any] = await websocket.receive_json()
                session.last_seen_at = time.time()
                msg_type = raw_msg.get("type")

                if msg_type == "hello":
                    incoming_pid = str(raw_msg.get("profile_id") or "").strip()
                    incoming_label = str(raw_msg.get("profile_label") or "").strip()
                    incoming_ver = str(raw_msg.get("bridge_version") or session.bridge_version or "1.0.0")
                    incoming_mode = str(raw_msg.get("mode") or session.mode or "assisted_draft")
                    incoming_ua = str(raw_msg.get("user_agent") or session.user_agent or "")

                    # Promote provisional session to its persistent Chrome `profile_id` (or replace stale reconnect)
                    if incoming_pid and incoming_pid != session.profile_id:
                        old_pid = session.profile_id
                        if self._sessions.get(old_pid) is session:
                            self._sessions.pop(old_pid, None)
                            self._remove_profile_from_tab_map(old_pid)

                        superseded = self._sessions.get(incoming_pid)
                        if superseded is not None and superseded is not session:
                            for fut in list(superseded.pending_requests.values()):
                                if not fut.done():
                                    fut.set_exception(
                                        RuntimeError(f"Chrome profile '{superseded.profile_label}' reconnected on a new socket.")
                                    )
                            superseded.pending_requests.clear()
                            try:
                                await superseded.websocket.close()
                            except Exception:
                                pass

                        session.profile_id = incoming_pid
                        self._sessions[incoming_pid] = session

                    session.bridge_version = incoming_ver
                    session.mode = incoming_mode
                    session.user_agent = incoming_ua
                    if isinstance(raw_msg.get("tab_count"), int):
                        session.tab_count = raw_msg["tab_count"]
                    if isinstance(raw_msg.get("group_count"), int):
                        session.group_count = raw_msg["group_count"]

                    if incoming_label:
                        session.profile_label = incoming_label
                    elif session.profile_label.startswith("Profile legacy-") and incoming_pid:
                        session.profile_label = f"Profile {incoming_pid[:8]}"

                    logger.info(
                        f"Chrome Extension hello: profile='{session.profile_label}' ({session.profile_id[:8]}), "
                        f"v{session.bridge_version}, tabs={session.tab_count}"
                    )
                elif msg_type == "heartbeat":
                    # Update profile label/version if carried on periodic MV3 keepalive frames
                    hb_label = raw_msg.get("profile_label")
                    if isinstance(hb_label, str) and hb_label.strip():
                        session.profile_label = hb_label.strip()
                    hb_ver = raw_msg.get("bridge_version")
                    if isinstance(hb_ver, str) and hb_ver:
                        session.bridge_version = hb_ver
                elif msg_type == "response":
                    # Match the response's `request_id` against THIS session's isolated futures map
                    req_id = raw_msg.get("request_id")
                    if isinstance(req_id, str) and req_id in session.pending_requests:
                        future = session.pending_requests.pop(req_id)
                        if not future.done():
                            future.set_result(raw_msg)
        except WebSocketDisconnect:
            logger.info(
                f"Chrome Extension WebSocket disconnected: '{session.profile_label}' ({session.profile_id[:8]})."
            )
        except Exception as exc:
            logger.warning(
                f"Chrome Extension WebSocket closed with error for '{session.profile_label}' ({session.profile_id[:8]}): {exc}"
            )
        finally:
            # Remove only if this exact BrowserSession object is still the active entry for `profile_id`
            # (guards against rapid reconnect races so a closing old socket never evicts its replacement).
            if self._sessions.get(session.profile_id) is session:
                self._sessions.pop(session.profile_id, None)
                self._remove_profile_from_tab_map(session.profile_id)
            # Fail only THIS disconnected session's in-flight futures; sibling profiles continue uninterrupted
            for fut in list(session.pending_requests.values()):
                if not fut.done():
                    fut.set_exception(
                        RuntimeError(
                            f"Chrome profile '{session.profile_label}' disconnected while command was in flight."
                        )
                    )
            session.pending_requests.clear()

    async def _send_command_to_session(
        self,
        session: BrowserSession,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        """Dispatches a single JSON-RPC command over one specific `BrowserSession` WebSocket."""
        request_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        # Create an unresolved Future bound to the active event loop
        future: asyncio.Future[Dict[str, Any]] = loop.create_future()
        session.pending_requests[request_id] = future

        clean_params = dict(params or {})
        # Strip server-only co-operative lease provenance before emitting JSON RPC over Chrome WebSocket
        clean_params.pop("caller_id", None)
        payload = {
            "request_id": request_id,
            "action": action,
            "params": clean_params,
        }

        try:
            await session.websocket.send_json(payload)
            # asyncio.wait_for suspends until `future` resolves or `timeout` seconds elapse
            response = await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            session.pending_requests.pop(request_id, None)
            raise HTTPException(
                status_code=504,
                detail=(
                    f"Timed out after {timeout}s waiting for Chrome profile "
                    f"'{session.profile_label}' response to '{action}'."
                ),
            )
        except HTTPException:
            raise
        except Exception as exc:
            session.pending_requests.pop(request_id, None)
            raise HTTPException(
                status_code=502,
                detail=f"Failed communicating with Chrome profile '{session.profile_label}': {exc}",
            )

        if not response.get("ok", False):
            err_msg = response.get("error") or f"Chrome Extension reported failure for '{action}'."
            raise HTTPException(status_code=500, detail=err_msg)

        data = response.get("data") or {}
        if isinstance(data, dict):
            if isinstance(data.get("bridge_version"), str) and data["bridge_version"]:
                session.bridge_version = data["bridge_version"]
            if isinstance(data.get("profile_label"), str) and data["profile_label"].strip():
                session.profile_label = data["profile_label"].strip()
            self._update_tab_map(session.profile_id, action, clean_params, data)
        return data

    async def _refresh_tab_map(self, timeout: float = 8.0) -> None:
        """Concurrently refreshes `tab_id -> set[profile_id]` across all connected Chrome sessions."""
        sessions = list(self._sessions.values())
        if not sessions:
            return
        await asyncio.gather(
            *(self._send_command_to_session(s, "list_tabs", {}, timeout=timeout) for s in sessions),
            return_exceptions=True,
        )

    async def _resolve_sessions_for_tab_ids(
        self,
        tab_ids: List[int],
    ) -> Dict[int, Optional[BrowserSession]]:
        """Maps each requested `tab_id` to its owning `BrowserSession` (refreshing once on cache misses and raising 409 on collisions)."""
        self._require_connected()

        # Check cache for any uncached `tab_id`; if missing when >1 profiles are connected, refresh via `list_tabs`
        def _active_owners(tid: int) -> List[BrowserSession]:
            pid_set = self._tab_profile_map.get(tid) or set()
            return [self._sessions[pid] for pid in pid_set if pid in self._sessions]

        if any(not _active_owners(tid) for tid in tab_ids):
            await self._refresh_tab_map()

        resolved: Dict[int, Optional[BrowserSession]] = {}
        for tid in tab_ids:
            owners = _active_owners(tid)
            if len(owners) > 1:
                owner_labels = self._format_session_list(owners)
                first_label = owners[0].profile_label
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"tab_id {tid} exists in multiple connected Chrome profiles ({owner_labels}). "
                        f"Pass `profile` (e.g. profile='{first_label}') to disambiguate."
                    ),
                )
            resolved[tid] = owners[0] if owners else None
        return resolved

    async def _group_tab_ids_by_owner(
        self,
        tab_ids: List[int],
    ) -> Tuple[List[Tuple[BrowserSession, List[int]]], Set[int]]:
        """Resolves owning sessions for `tab_ids`, grouping IDs per profile while preserving order."""
        owners_map = await self._resolve_sessions_for_tab_ids(tab_ids)
        buckets: Dict[str, Tuple[BrowserSession, List[int]]] = {}
        missing_ids: Set[int] = set()
        for tid in tab_ids:
            owner = owners_map.get(tid)
            if owner is None:
                missing_ids.add(tid)
                continue
            if owner.profile_id not in buckets:
                buckets[owner.profile_id] = (owner, [])
            if tid not in buckets[owner.profile_id][1]:
                buckets[owner.profile_id][1].append(tid)

        if not buckets:
            sessions = list(self._sessions.values())
            raise HTTPException(
                status_code=404,
                detail=(
                    f"tab_id(s) {tab_ids} were not found in any connected Chrome profile. "
                    f"Available profiles: {self._format_session_list(sessions)}"
                ),
            )
        return list(buckets.values()), missing_ids

    @staticmethod
    def _stamp_profile_on_dict(entry: Dict[str, Any], session: BrowserSession) -> Dict[str, Any]:
        """Returns a shallow copy of `entry` tagged with `profile_id` and `profile_label`."""
        tagged = dict(entry)
        tagged["profile_id"] = session.profile_id
        tagged["profile_label"] = session.profile_label
        return tagged

    @staticmethod
    def _aggregate_bridge_version(versions: List[str]) -> Optional[str]:
        """Returns a uniform `bridge_version` or the earliest/stale version when connected profiles differ."""
        clean = [v for v in versions if isinstance(v, str) and v]
        if not clean:
            return None
        unique = set(clean)
        if len(unique) == 1:
            return clean[0]
        # Surface lowest semantic version when profiles are mixed so version-drift checks flag the stale one
        return min(unique)

    async def _dispatch_list_tabs(
        self,
        sessions: List[BrowserSession],
        params: Dict[str, Any],
        timeout: float,
    ) -> Dict[str, Any]:
        """Concurrently fans out `list_tabs` across `sessions` and merges tabs, groups, and profile summaries."""
        results = await asyncio.gather(
            *(self._send_command_to_session(s, "list_tabs", params, timeout=timeout) for s in sessions),
            return_exceptions=True,
        )

        merged_groups: List[Dict[str, Any]] = []
        merged_tabs: List[Dict[str, Any]] = []
        profiles_summary: List[Dict[str, Any]] = []
        total_open = 0
        matched_total = 0
        versions: List[str] = []
        first_exc: Optional[BaseException] = None
        success_count = 0

        for session, outcome in zip(sessions, results):
            if isinstance(outcome, BaseException):
                if first_exc is None:
                    first_exc = outcome
                err_detail = getattr(outcome, "detail", None) or str(outcome)
                profiles_summary.append(
                    {
                        "profile_id": session.profile_id,
                        "profile_label": session.profile_label,
                        "bridge_version": session.bridge_version,
                        "ok": False,
                        "error": err_detail,
                    }
                )
                continue

            success_count += 1
            ver = str(outcome.get("bridge_version") or session.bridge_version or "")
            if ver:
                versions.append(ver)
            s_total = int(outcome.get("total_open_tabs") or 0)
            s_matched = int(outcome.get("matched_tabs") or len(outcome.get("tabs") or []))
            s_groups = [self._stamp_profile_on_dict(g, session) for g in (outcome.get("groups") or [])]
            s_tabs = [self._stamp_profile_on_dict(t, session) for t in (outcome.get("tabs") or [])]

            session.tab_count = s_total
            session.group_count = len(s_groups)
            total_open += s_total
            matched_total += s_matched
            merged_groups.extend(s_groups)
            merged_tabs.extend(s_tabs)
            profiles_summary.append(
                {
                    "profile_id": session.profile_id,
                    "profile_label": session.profile_label,
                    "bridge_version": ver or session.bridge_version,
                    "total_open_tabs": s_total,
                    "matched_tabs": s_matched,
                    "group_count": len(s_groups),
                    "ok": True,
                }
            )

        if success_count == 0 and first_exc is not None:
            if isinstance(first_exc, HTTPException):
                raise first_exc
            raise HTTPException(status_code=502, detail=str(first_exc))

        out: Dict[str, Any] = {
            "groups": merged_groups,
            "tabs": merged_tabs,
            "total_open_tabs": total_open,
            "matched_tabs": matched_total,
            "profiles": profiles_summary,
        }
        agg_ver = self._aggregate_bridge_version(versions)
        if agg_ver:
            out["bridge_version"] = agg_ver
        if len(sessions) == 1 and success_count == 1:
            out["profile_id"] = sessions[0].profile_id
            out["profile_label"] = sessions[0].profile_label
        return out

    async def _dispatch_read_tabs(
        self,
        params: Dict[str, Any],
        timeout: float,
        profile: Optional[str],
    ) -> Dict[str, Any]:
        """Routes `read_tabs` by explicit `profile`, per-`tab_id` ownership, or multi-profile filter fan-out."""
        raw_tab_ids = params.get("tab_ids")
        has_tab_ids = isinstance(raw_tab_ids, list) and len(raw_tab_ids) > 0
        caller_id = self._normalize_caller_id(params.get("caller_id"))
        interfering = self._is_interfering_read(params)

        async def _read_on_session(sess: BrowserSession, sess_params: Dict[str, Any]) -> Dict[str, Any]:
            tids = [
                int(x)
                for x in (sess_params.get("tab_ids") or [])
                if isinstance(x, int) and not isinstance(x, bool)
            ]
            if interfering:
                if tids:
                    await asyncio.gather(
                        *(self._await_foreign_lease(sess.profile_id, tid, caller_id) for tid in sorted(set(tids)))
                    )
                else:
                    await self._await_profile_foreign_leases(sess.profile_id, caller_id)

            if tids:
                async with self._acquire_sorted_tab_locks(sess.profile_id, tids):
                    data = await self._send_command_to_session(sess, "read_tabs", sess_params, timeout=timeout)
            else:
                data = await self._send_command_to_session(sess, "read_tabs", sess_params, timeout=timeout)

            if sess_params.get("include_refs") and caller_id and isinstance(data, dict):
                for tab in (data.get("tabs") or []):
                    if (
                        isinstance(tab, dict)
                        and tab.get("ok")
                        and isinstance(tab.get("tab_id"), int)
                        and not isinstance(tab.get("tab_id"), bool)
                    ):
                        self._acquire_tab_lease(sess.profile_id, int(tab["tab_id"]), caller_id)
            return data

        if profile and profile.strip():
            session = self._match_sessions(profile, require_single=True)[0]
            data = await _read_on_session(session, params)
            tagged_tabs = [self._stamp_profile_on_dict(t, session) for t in (data.get("tabs") or [])]
            out = dict(data)
            out["tabs"] = tagged_tabs
            out["profile_id"] = session.profile_id
            out["profile_label"] = session.profile_label
            out["profiles"] = [
                {
                    "profile_id": session.profile_id,
                    "profile_label": session.profile_label,
                    "bridge_version": out.get("bridge_version") or session.bridge_version,
                    "requested_count": out.get("requested_count", len(tagged_tabs)),
                    "succeeded_count": out.get("succeeded_count", 0),
                    "ok": True,
                }
            ]
            return out

        self._require_connected()
        # Fast path: single connected profile skips extra `list_tabs` lookup
        if len(self._sessions) == 1:
            session = next(iter(self._sessions.values()))
            data = await _read_on_session(session, params)
            tagged_tabs = [self._stamp_profile_on_dict(t, session) for t in (data.get("tabs") or [])]
            out = dict(data)
            out["tabs"] = tagged_tabs
            out["profile_id"] = session.profile_id
            out["profile_label"] = session.profile_label
            out["profiles"] = [
                {
                    "profile_id": session.profile_id,
                    "profile_label": session.profile_label,
                    "bridge_version": out.get("bridge_version") or session.bridge_version,
                    "requested_count": out.get("requested_count", len(tagged_tabs)),
                    "succeeded_count": out.get("succeeded_count", 0),
                    "ok": True,
                }
            ]
            return out

        # Multi-profile routing with explicit `tab_ids`: group by owning session and fan out concurrently
        if has_tab_ids:
            req_ids = [int(tid) for tid in raw_tab_ids]
            bucket_items, missing_ids = await self._group_tab_ids_by_owner(req_ids)
            coros = [
                _read_on_session(sess, {**params, "tab_ids": tids})
                for sess, tids in bucket_items
            ]
            outcomes = await asyncio.gather(*coros, return_exceptions=True)

            by_tid: Dict[int, Dict[str, Any]] = {}
            profiles_summary: List[Dict[str, Any]] = []
            versions: List[str] = []
            first_exc: Optional[BaseException] = None
            success_count = 0

            for (sess, tids), outcome in zip(bucket_items, outcomes):
                if isinstance(outcome, BaseException):
                    if first_exc is None:
                        first_exc = outcome
                    err_msg = getattr(outcome, "detail", None) or str(outcome)
                    profiles_summary.append(
                        {
                            "profile_id": sess.profile_id,
                            "profile_label": sess.profile_label,
                            "bridge_version": sess.bridge_version,
                            "ok": False,
                            "error": err_msg,
                        }
                    )
                    for tid in tids:
                        by_tid[tid] = {
                            "tab_id": tid,
                            "title": "(Unavailable)",
                            "url": "",
                            "ok": False,
                            "error": err_msg,
                            "markdown": "",
                            "char_count": 0,
                            "truncated": False,
                            "profile_id": sess.profile_id,
                            "profile_label": sess.profile_label,
                        }
                    continue

                success_count += 1
                ver = str(outcome.get("bridge_version") or sess.bridge_version or "")
                if ver:
                    versions.append(ver)
                for tab in (outcome.get("tabs") or []):
                    tagged = self._stamp_profile_on_dict(tab, sess)
                    if isinstance(tagged.get("tab_id"), int):
                        by_tid[int(tagged["tab_id"])] = tagged
                profiles_summary.append(
                    {
                        "profile_id": sess.profile_id,
                        "profile_label": sess.profile_label,
                        "bridge_version": ver or sess.bridge_version,
                        "requested_count": outcome.get("requested_count", len(tids)),
                        "succeeded_count": outcome.get("succeeded_count", 0),
                        "ok": True,
                    }
                )

            if success_count == 0 and first_exc is not None:
                if isinstance(first_exc, HTTPException):
                    raise first_exc
                raise HTTPException(status_code=502, detail=str(first_exc))

            merged_tabs: List[Dict[str, Any]] = []
            seen_out: Set[int] = set()
            for tid in req_ids:
                if tid in seen_out:
                    continue
                seen_out.add(tid)
                if tid in by_tid:
                    merged_tabs.append(by_tid[tid])
                elif tid in missing_ids:
                    merged_tabs.append(
                        {
                            "tab_id": tid,
                            "title": "(Not Found)",
                            "url": "",
                            "ok": False,
                            "error": f"tab_id {tid} was not found in any connected Chrome profile.",
                            "markdown": "",
                            "char_count": 0,
                            "truncated": False,
                        }
                    )

            out = {
                "requested_count": len(merged_tabs),
                "succeeded_count": sum(1 for t in merged_tabs if t.get("ok")),
                "tabs": merged_tabs,
                "profiles": profiles_summary,
            }
            agg_ver = self._aggregate_bridge_version(versions)
            if agg_ver:
                out["bridge_version"] = agg_ver
            return out

        # Multi-profile filter-based `read_tabs` (`group_name` / `query` / `active_only` / active default)
        if params.get("navigate_url") or params.get("hover_ref") or params.get("click_ref"):
            sessions = list(self._sessions.values())
            raise HTTPException(
                status_code=400,
                detail=(
                    "`navigate_url`, `hover_ref`, and `click_ref` require `tab_ids=[...]` or `profile=...` when multiple "
                    f"Chrome profiles are connected ({self._format_session_list(sessions)})."
                ),
            )

        sessions = list(self._sessions.values())
        outcomes = await asyncio.gather(
            *(_read_on_session(s, params) for s in sessions),
            return_exceptions=True,
        )
        merged_tabs = []
        profiles_summary = []
        versions = []
        req_total = 0
        ok_total = 0
        first_exc = None
        success_count = 0

        for sess, outcome in zip(sessions, outcomes):
            if isinstance(outcome, BaseException):
                if first_exc is None:
                    first_exc = outcome
                profiles_summary.append(
                    {
                        "profile_id": sess.profile_id,
                        "profile_label": sess.profile_label,
                        "bridge_version": sess.bridge_version,
                        "ok": False,
                        "error": getattr(outcome, "detail", None) or str(outcome),
                    }
                )
                continue

            success_count += 1
            ver = str(outcome.get("bridge_version") or sess.bridge_version or "")
            if ver:
                versions.append(ver)
            s_tabs = [self._stamp_profile_on_dict(t, sess) for t in (outcome.get("tabs") or [])]
            s_req = int(outcome.get("requested_count") or len(s_tabs))
            s_ok = int(outcome.get("succeeded_count") or sum(1 for t in s_tabs if t.get("ok")))
            req_total += s_req
            ok_total += s_ok
            merged_tabs.extend(s_tabs)
            profiles_summary.append(
                {
                    "profile_id": sess.profile_id,
                    "profile_label": sess.profile_label,
                    "bridge_version": ver or sess.bridge_version,
                    "requested_count": s_req,
                    "succeeded_count": s_ok,
                    "ok": True,
                }
            )

        if success_count == 0 and first_exc is not None:
            if isinstance(first_exc, HTTPException):
                raise first_exc
            raise HTTPException(status_code=502, detail=str(first_exc))

        out = {
            "requested_count": req_total,
            "succeeded_count": ok_total,
            "tabs": merged_tabs,
            "profiles": profiles_summary,
        }
        agg_ver = self._aggregate_bridge_version(versions)
        if agg_ver:
            out["bridge_version"] = agg_ver
        return out

    async def _dispatch_close_tabs(
        self,
        params: Dict[str, Any],
        timeout: float,
        profile: Optional[str],
    ) -> Dict[str, Any]:
        """Routes `close_tabs` strictly by `profile` or by per-`tab_id` ownership across profiles."""
        caller_id = self._normalize_caller_id(params.get("caller_id"))

        async def _close_on_session(sess: BrowserSession, sess_params: Dict[str, Any]) -> Dict[str, Any]:
            tids = sorted(
                {
                    int(tid)
                    for tid in (sess_params.get("tab_ids") or [])
                    if isinstance(tid, int) and not isinstance(tid, bool)
                }
            )
            if tids:
                await asyncio.gather(
                    *(self._await_foreign_lease(sess.profile_id, tid, caller_id) for tid in tids)
                )
                async with self._acquire_sorted_tab_locks(sess.profile_id, tids):
                    data = await self._send_command_to_session(sess, "close_tabs", sess_params, timeout=timeout)
            else:
                data = await self._send_command_to_session(sess, "close_tabs", sess_params, timeout=timeout)
            for item in (data.get("tabs") or []):
                if isinstance(item, dict) and item.get("status") == "closed" and isinstance(item.get("tab_id"), int):
                    self._release_tab_lease(sess.profile_id, int(item["tab_id"]))
            return data

        if profile and profile.strip():
            session = self._match_sessions(profile, require_single=True)[0]
            data = await _close_on_session(session, params)
            tagged = [self._stamp_profile_on_dict(t, session) for t in (data.get("tabs") or [])]
            out = dict(data)
            out["tabs"] = tagged
            out["profile_id"] = session.profile_id
            out["profile_label"] = session.profile_label
            return out

        self._require_connected()
        if len(self._sessions) == 1:
            session = next(iter(self._sessions.values()))
            data = await _close_on_session(session, params)
            tagged = [self._stamp_profile_on_dict(t, session) for t in (data.get("tabs") or [])]
            out = dict(data)
            out["tabs"] = tagged
            out["profile_id"] = session.profile_id
            out["profile_label"] = session.profile_label
            return out

        req_ids = [int(tid) for tid in (params.get("tab_ids") or [])]
        bucket_items, missing_ids = await self._group_tab_ids_by_owner(req_ids)
        outcomes = await asyncio.gather(
            *(
                _close_on_session(sess, {**params, "tab_ids": tids})
                for sess, tids in bucket_items
            ),
            return_exceptions=True,
        )

        by_tid: Dict[int, Dict[str, Any]] = {}
        profiles_summary: List[Dict[str, Any]] = []
        versions: List[str] = []
        first_exc: Optional[BaseException] = None
        success_count = 0

        for (sess, tids), outcome in zip(bucket_items, outcomes):
            if isinstance(outcome, BaseException):
                if first_exc is None:
                    first_exc = outcome
                err_msg = getattr(outcome, "detail", None) or str(outcome)
                profiles_summary.append(
                    {
                        "profile_id": sess.profile_id,
                        "profile_label": sess.profile_label,
                        "bridge_version": sess.bridge_version,
                        "ok": False,
                        "error": err_msg,
                    }
                )
                for tid in tids:
                    by_tid[tid] = {
                        "tab_id": tid,
                        "status": "error",
                        "title": "",
                        "url": "",
                        "pinned": False,
                        "error": err_msg,
                        "profile_id": sess.profile_id,
                        "profile_label": sess.profile_label,
                    }
                continue

            success_count += 1
            ver = str(outcome.get("bridge_version") or sess.bridge_version or "")
            if ver:
                versions.append(ver)
            for item in (outcome.get("tabs") or []):
                tagged = self._stamp_profile_on_dict(item, sess)
                if isinstance(tagged.get("tab_id"), int):
                    by_tid[int(tagged["tab_id"])] = tagged
            profiles_summary.append(
                {
                    "profile_id": sess.profile_id,
                    "profile_label": sess.profile_label,
                    "bridge_version": ver or sess.bridge_version,
                    "ok": True,
                }
            )

        if success_count == 0 and first_exc is not None:
            if isinstance(first_exc, HTTPException):
                raise first_exc
            raise HTTPException(status_code=502, detail=str(first_exc))

        merged_entries: List[Dict[str, Any]] = []
        seen_out: Set[int] = set()
        for tid in req_ids:
            if tid in seen_out:
                continue
            seen_out.add(tid)
            if tid in by_tid:
                merged_entries.append(by_tid[tid])
            elif tid in missing_ids:
                merged_entries.append(
                    {
                        "tab_id": tid,
                        "status": "not_found",
                        "title": "",
                        "url": "",
                        "pinned": False,
                        "error": "Tab not found in any connected Chrome profile.",
                    }
                )

        out = {
            "requested_count": len(merged_entries),
            "closed_count": sum(1 for item in merged_entries if item.get("status") == "closed"),
            "skipped_count": sum(1 for item in merged_entries if item.get("status") == "skipped"),
            "not_found_count": sum(1 for item in merged_entries if item.get("status") == "not_found"),
            "error_count": sum(1 for item in merged_entries if item.get("status") == "error"),
            "tabs": merged_entries,
            "profiles": profiles_summary,
        }
        agg_ver = self._aggregate_bridge_version(versions)
        if agg_ver:
            out["bridge_version"] = agg_ver
        return out

    async def send_command(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 15.0,
        profile: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Sends a JSON-RPC command across one or more connected Chrome profile WebSocket sessions.

        Args:
            action: Command name (`"ping"`, `"list_tabs"`, `"read_tabs"`, `"open_tabs"`, `"close_tabs"`, or `"fill_form"`).
            params: Optional dictionary of filter, extraction, tab-opening, tab-closing, or form-fill arguments.
            timeout: Maximum seconds to wait for Chrome to respond before raising HTTP 504.
            profile: Optional profile label/ID filter (case-insensitive exact or substring match).
        """
        clean_params = dict(params or {})

        if action == "list_tabs":
            sessions = self._match_sessions(profile, require_single=False)
            return await self._dispatch_list_tabs(sessions, clean_params, timeout=timeout)

        if action == "read_tabs":
            return await self._dispatch_read_tabs(clean_params, timeout=timeout, profile=profile)

        if action == "close_tabs":
            return await self._dispatch_close_tabs(clean_params, timeout=timeout, profile=profile)

        if action == "open_tabs":
            was_defaulted = (not profile or not str(profile).strip()) and len(self._sessions) > 1
            session = self._match_sessions(profile, require_single=True)[0]
            data = await self._send_command_to_session(session, "open_tabs", clean_params, timeout=timeout)
            out = dict(data)
            out["profile_id"] = session.profile_id
            out["profile_label"] = session.profile_label
            if was_defaulted:
                out["defaulted_profile"] = True
            out["tabs"] = [self._stamp_profile_on_dict(t, session) for t in (out.get("tabs") or [])]
            return out

        if action == "fill_form":
            caller_id = self._normalize_caller_id(clean_params.get("caller_id"))
            raw_tid = clean_params.get("tab_id")
            if profile and profile.strip():
                session = self._match_sessions(profile, require_single=True)[0]
            else:
                self._require_connected()
                if len(self._sessions) == 1:
                    session = next(iter(self._sessions.values()))
                else:
                    if raw_tid is None or isinstance(raw_tid, bool) or not isinstance(raw_tid, int):
                        raise HTTPException(status_code=400, detail="`tab_id` must be an integer.")
                    owners = await self._resolve_sessions_for_tab_ids([raw_tid])
                    owner = owners.get(raw_tid)
                    if owner is None:
                        sessions = list(self._sessions.values())
                        raise HTTPException(
                            status_code=404,
                            detail=(
                                f"tab_id {raw_tid} was not found in any connected Chrome profile. "
                                f"Available profiles: {self._format_session_list(sessions)}"
                            ),
                        )
                    session = owner
            if isinstance(raw_tid, int) and not isinstance(raw_tid, bool):
                await self._await_foreign_lease(session.profile_id, raw_tid, caller_id)
                try:
                    async with self._acquire_sorted_tab_locks(session.profile_id, [raw_tid]):
                        data = await self._send_command_to_session(session, "fill_form", clean_params, timeout=timeout)
                finally:
                    # Immediately wake any sibling conversation waiting on this caller's draft-fill lease
                    self._release_tab_lease(session.profile_id, raw_tid, caller_id)
            else:
                data = await self._send_command_to_session(session, "fill_form", clean_params, timeout=timeout)
            out = dict(data)
            out["profile_id"] = session.profile_id
            out["profile_label"] = session.profile_label
            return out

        # Default (e.g. `ping`)
        session = self._match_sessions(profile, require_single=True)[0]
        return await self._send_command_to_session(session, action, clean_params, timeout=timeout)


# Singleton manager shared across all `/api/browser` endpoints
bridge_manager = BrowserBridgeManager()


# ── WebSocket & REST Route Handlers ──────────────────────────────────────────

@router.websocket("/ws")
async def browser_bridge_websocket(websocket: WebSocket) -> None:
    """Loopback WebSocket endpoint that Chrome Extension service workers connect to."""
    client_host = websocket.client.host if websocket.client else None
    if not is_loopback_host(client_host) or not verify_browser_ws_auth(websocket):
        logger.warning(f"Rejected unauthorized/non-loopback /api/browser/ws connection from '{client_host}'.")
        await websocket.close(code=1008)
        return
    await bridge_manager.accept_connection(websocket)


@router.get("/status", dependencies=[Depends(require_loopback_client), Depends(verify_browser_probe_or_token)])
async def get_browser_bridge_status(ping: bool = True) -> Dict[str, Any]:
    """Check whether one or more Nexus Browser Bridge Chrome Extensions are connected and responsive."""
    if ping and bridge_manager.is_connected:
        return await bridge_manager.refresh_status_via_ping(timeout=2.5)
    return bridge_manager.get_status()


@router.get("/tabs", dependencies=[Depends(require_loopback_client), Depends(verify_api_token)])
async def list_browser_tabs_endpoint(
    group_name: Optional[str] = None,
    query: Optional[str] = None,
    active_only: bool = False,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """List open Chrome tabs and Chrome Tab Groups across connected profiles (or a matched `profile`)."""
    return await bridge_manager.send_command(
        action="list_tabs",
        params={
            "group_name": group_name,
            "query": query,
            "active_only": active_only,
        },
        profile=profile,
    )


@router.post("/read", dependencies=[Depends(require_loopback_client), Depends(verify_api_token)])
async def read_browser_tabs_endpoint(req: BrowserReadRequest) -> Dict[str, Any]:
    """Extract clean Markdown from the live rendered DOM of matching Chrome tabs across connected profiles."""
    needs_extended_timeout = bool(
        req.navigate_url
        or req.hover_ref
        or req.click_ref
        or req.scroll_direction
        or req.scroll_passes > 0
        or req.save_media
        or req.capture_screenshot
        or req.focus_tab
    )
    return await bridge_manager.send_command(
        action="read_tabs",
        params={
            "tab_ids": req.tab_ids,
            "group_name": req.group_name,
            "query": req.query,
            "active_only": req.active_only,
            "max_chars": req.max_chars,
            "include_refs": req.include_refs,
            "allow_save": req.allow_save,
            "allow_remove_item": req.allow_remove_item,
            "focus_tab": req.focus_tab,
            "navigate_url": req.navigate_url,
            "scroll_direction": req.scroll_direction,
            "scroll_passes": req.scroll_passes,
            "hover_ref": req.hover_ref,
            "click_ref": req.click_ref,
            "save_media": req.save_media,
            "capture_screenshot": req.capture_screenshot,
            "annotate_refs": req.annotate_refs,
            "selector": req.selector,
            "text_filter": req.text_filter,
            "caller_id": req.caller_id,
        },
        timeout=40.0 if needs_extended_timeout else 25.0,
        profile=req.profile,
    )


@router.post("/open", dependencies=[Depends(require_loopback_client), Depends(verify_api_token)])
async def open_browser_tabs_endpoint(req: BrowserOpenRequest) -> Dict[str, Any]:
    """Open 1-10 HTTP(S) URLs in Chrome tabs and optionally group them into a Chrome Tab Group."""
    return await bridge_manager.send_command(
        action="open_tabs",
        params={
            "urls": req.urls,
            "group_name": req.group_name,
            "group_color": req.group_color,
            "activate_first": req.activate_first,
        },
        timeout=20.0,
        profile=req.profile,
    )


# Loopback-only + Bearer-authenticated POST endpoint closing 1-20 explicit Chrome tabs
@router.post("/close", dependencies=[Depends(require_loopback_client), Depends(verify_api_token)])
async def close_browser_tabs_endpoint(req: BrowserCloseRequest) -> Dict[str, Any]:
    """Close 1-20 explicit Chrome tabs by `tab_id` (protecting pinned tabs unless `allow_pinned=True`)."""
    return await bridge_manager.send_command(
        action="close_tabs",
        params={
            "tab_ids": req.tab_ids,
            "allow_pinned": req.allow_pinned,
            "caller_id": req.caller_id,
        },
        timeout=15.0,
        profile=req.profile,
    )


@router.post("/fill", dependencies=[Depends(require_loopback_client), Depends(verify_api_token)])
async def fill_browser_form_endpoint(req: BrowserFillRequest) -> Dict[str, Any]:
    """Draft-fill form fields and attach allowlisted local files in an open Chrome tab using element refs."""
    total_items = len(req.fields or {}) + len(req.files or {})
    if total_items == 0:
        raise HTTPException(status_code=422, detail="Provide at least one entry in `fields` or `files`.")
    if total_items > 50:
        raise HTTPException(status_code=422, detail=f"Cannot fill more than 50 fields/files per call (received {total_items}).")
    if req.files:
        if len(req.files) > 5:
            raise HTTPException(status_code=422, detail=f"Cannot upload more than 5 files per call (received {len(req.files)}).")
        for ref_key, spec in req.files.items():
            if not isinstance(spec, dict) or not spec.get("filename") or not spec.get("data_base64"):
                raise HTTPException(status_code=422, detail=f"Invalid file payload for ref '{ref_key}'.")
            if len(str(spec.get("data_base64"))) > 21_000_000:
                raise HTTPException(status_code=413, detail=f"Encoded file payload for ref '{ref_key}' exceeds 15 MB binary limit.")
    params: Dict[str, Any] = {
        "tab_id": req.tab_id,
        "fields": req.fields or {},
        "submit_search": req.submit_search,
    }
    if req.caller_id:
        params["caller_id"] = req.caller_id
    if req.blur_after_fill is not None:
        params["blur_after_fill"] = bool(req.blur_after_fill)
    if req.files:
        params["files"] = req.files
    return await bridge_manager.send_command(
        action="fill_form",
        params=params,
        timeout=30.0 if req.files else 20.0,
        profile=req.profile,
    )


@router.post("/reload", dependencies=[Depends(require_loopback_client), Depends(verify_api_token)])
async def reload_browser_extension_endpoint(profile: Optional[str] = None) -> Dict[str, Any]:
    """Schedule a soft `chrome.runtime.reload()` on connected v1.9.0+ Chrome Extension session(s)."""
    sessions = bridge_manager._match_sessions(profile, require_single=bool(profile and profile.strip()))
    outcomes = await asyncio.gather(
        *(bridge_manager._send_command_to_session(s, "reload_extension", {}, timeout=5.0) for s in sessions),
        return_exceptions=True,
    )
    results = []
    for sess, out in zip(sessions, outcomes):
        if isinstance(out, BaseException):
            results.append(
                {
                    "profile_id": sess.profile_id,
                    "profile_label": sess.profile_label,
                    "ok": False,
                    "error": getattr(out, "detail", None) or str(out),
                }
            )
        else:
            results.append(
                {
                    "profile_id": sess.profile_id,
                    "profile_label": sess.profile_label,
                    "ok": True,
                    **out,
                }
            )
    return {
        "requested_count": len(results),
        "reloaded_count": sum(1 for r in results if r.get("ok")),
        "profiles": results,
    }
