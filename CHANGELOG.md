# Changelog

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/).

## [3.6.0] - 2026-12-30

### Added
- Added `close_browser_tabs` (`browser_bridge.close_tabs()`, `POST /api/browser/close`, `--close --tab-id <id...> [--allow-pinned]` CLI, and `"close_tabs"` Chrome Extension WebSocket handler) to close 1–20 explicit Chrome tabs by integer `tab_id` while protecting pinned tabs by default (`allow_pinned=False`), bound strictly to `CORE_TOOLS` / `FastMCP` (Orchestrator-only; excluded from subagents).
- Added `src/nexus/shared_tools/contacts_engine.py` — Google Contacts (People API v1) integration supporting search (with local phone-digit/substring fallback and optional auto-saved Other Contacts), list, get, create, and fetch-then-merge `etag` update (read + create + update only, no delete), with isolated `.secrets/token_contacts.json` OAuth token, 30s `AuthorizedHttp` timeouts, and CLI entrypoint.
- Registered 3 unified `@tool` wrappers (`search_contacts`, `create_contact`, `update_contact`) in `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` (`src/nexus/agent/runtime.py`), exposed 1:1 over `FastMCP` (`src/nexus/mcp/server.py`); added `search_contacts` (read-only) to `SUBAGENT_TOOLS_READONLY` while keeping contact mutators Orchestrator-only.
- Added unit and registry integration suite in `tests/test_contacts_engine.py`.
- Asynchronous `hitl_outcomes` ledger in `src/nexus/core/hitl_queue.py` recording `approved`, `rejected`, `rolled_back`, `rebased`, `stale_base`, and `rebase_conflict` lifecycle transitions (plus `transactions.rejection_reason` and `transactions.resolved_at`), routing subagent tickets back to their parent conversation.
- KV-cache-safe turn-start `[HITL Outcomes Since Last Turn]` injection in `src/nexus/agent/api.py` (`prepend_hitl_outcomes_to_prompt`) that marks notices delivered only after `chats.db` persistence and reopens them on `revert_last_turn()`.
- Unified `@tool get_hitl_outcomes` in `src/nexus/shared_tools/shared.py` (`CORE_TOOLS` + `FastMCP` 1:1 parity) and `GET /api/hitl/outcomes` in `src/nexus/api/routers/hitl.py`.
- Optional inline rejection-reason input in `gui/src/app/hitl/page.tsx` wired to `POST /api/hitl/{tx_id}/reject` and `gui/src/lib/api/hitl.ts`.
- HITL outcome directive in `Vault/Master Instructions.md` §3.1 and regression suite `tests/test_hitl_outcomes.py`.
- **API Bearer Token Auth & Host Validation (`src/nexus/api/security.py`, `main.py`, `start.ps1`, `gui/src/lib/api/`):** Added `.secrets/api_token` auto-generation (`get_or_create_api_token`), constant-time `verify_api_token` across `/api/*` routers (keeping `/api/health` public, scoping `?token=` strictly to GET/HEAD media/upload routes, and validating loopback `chrome-extension://` probes/WS for `/api/browser`), pure-ASGI `HostValidationMiddleware` with `NEXUS_LOCALHOST_ONLY` lockdown support, automatic `start.ps1` sync into `gui/.env.local`, and auth header injection across frontend API/SSE/upload clients and `browser_bridge.py`.
- **Single-Turn Strong Boost (`1× Boost`) Auto-Revert (`gui/src/app/chat/page.tsx`, `ChatInputBar.tsx`, `chats_db.py`, `routers/agents.py`):** Added `⚡ 1× Boost` single-turn escalation auto-revert (with clickable `📌 Sticky Strong` override pill) and `persist_conversation_model` support so boosted turns log true model telemetry without overwriting the thread's baseline model.
- **LangSmith Startup Privacy Guard (`src/nexus/core/config.py`, `agent/api.py`, `api/main.py`):** Added `is_langsmith_tracing_enabled()` and one-time `warn_if_langsmith_enabled()` startup warnings.
- Added governed binary Vault archival tool `archive_vault_asset` (`src/nexus/shared_tools/shared.py`, `src/nexus/core/hitl_queue.py`, `CORE_TOOLS` / `SUBAGENT_TOOLS_DRAFTER` / `FastMCP`) to stage copying durable files from allowlisted `logs/` staging dirs (`email_attachments`, `browser_media`, `pdf_outputs`, `media_audio`, `uploads`, `gdrive_staging`) into `Vault/` via `hitl.db` (`action_type="archive_asset"`) with SHA-256 verification, extension allowlists, symlink/traversal guards, 100 MiB cap, `instruction_guard` gating, atomic temp-swap commits, and safe rollback for newly created assets.
- Added `source_file` and `source_sha256` columns to `transactions` in `hitl.db` and exposed them on `TransactionResponse` (`src/nexus/api/routers/hitl.py`).
- Added `archive_asset` badge/creation rendering support in `gui/src/app/hitl/page.tsx`.
- Added unit test suite `tests/test_archive_vault_asset.py` and updated `tests/test_unified_mcp_and_tools.py` for `39` core / `40` total tool parity.
- Added `gui/src/components/audit/ExpandablePromptText.tsx` providing overflow-aware `Show full prompt` / `Show less` expansion, a scrollable selectable full-text container, and a copy button without bubbling clicks/keys to parent run-header banners.
- **Storyline-First Audit Cockpit & Thinking Panel (`gui/src/lib/auditStoryline.ts`, `gui/src/components/audit/AuditStoryTimeline.tsx`, `AuditRunSidebar.tsx`, `InfoHelpTip.tsx`, `gui/src/app/audit/page.tsx`, `AgentTraceVisualizer.tsx`):** Coalesces 4:1 wire telemetry into clean 1-line merged actions grouped into collapsible surface phases (`Discovery`, `Comms`, `Browser · <host>`, `Vault & HITL Staging`), nests sequential `run_browser_task` / `spawn_subagent` relay legs inline behind a horizontal baton strip (deduplicating the shared goal and spotlighting post-timeout detached worker steps), adds an opt-in `Telemetry: Off | On` toggle, reorganizes `/audit` into 4 distinct tabs (`Timeline`, `Browser Replay`, `Prompts & Outputs`, `Wire Trace & Topology`), displays all runs of the selected conversation chronologically (`Run 1 of N`) with sticky `Prev/Next Run` (`[`/`]`) and `Prev/Next Action` (`k`/`j`) jumpers, adds portal-rendered `?` hover/click documentation tooltips (`InfoHelpTip.tsx`), and defaults `/chat`'s `ThinkingPanel` to `Timeline`.
- **Paginated Lazy-Loaded Audit Conversations API (`src/nexus/core/chats_db.py`, `run_logger.py`, `api/routers/agents.py`, `gui/src/lib/api/agents.ts`):** Added single-pass window-CTE `GET /api/agents/audit/conversations` (`limit`/`offset`/`q`/`hide_empty`, removing the old fixed run cap so all 600+ threads lazy-load via `IntersectionObserver` infinite scroll) and batched `GET /api/agents/audit/conversations/{thread_key}/runs` (`ASC` order), plus `resolve_run_thread_key()`.
- **Bidirectional `/chat` ↔ `/audit` Deep-Links & Conversation Title Joins (`chats_db.py`, `run_logger.py`, `api/routers/agents.py`, `gui/src/lib/api/agents.ts`, `ChatHeader.tsx`, `ChatMessageItem.tsx`):** Joined `conversations.title` onto run records, added `conversation_id` filtering on `GET /api/agents/runs`, added `Open in Audit Log ↗` (`?conv=`) and `Inspect in Audit Log ↗` (`?run=`) menu links in `/chat`, and added `Open in Chat ↗` in `/audit`.
- **Dedicated `run_browser_task` Timeout Budget (`src/nexus/core/config.py`, `src/nexus/agent/graph.py`, `src/nexus/agent/browser_worker.py`):** Added `nexus_browser_task_timeout: int = 360` (`NEXUS_BROWSER_TASK_TIMEOUT`) so multi-relay browser workers no longer prematurely hit the 120s single-tool ceiling, paired with an internal wall-clock deadline inside `execute_browser_task`.
- **Regression Suites (`tests/test_audit_storyline.js`, `tests/test_browser_worker.py`, `tests/test_chats_db_telemetry.py`):** Added Node.js coverage for 4:1 coalescing, nested relay chains, detached post-timeout flags, truthful statuses, and `distinctRelayLegCount`, plus Python tests for cooperative timeout cancellation, browser-task timeout budgets, and conversation-title joins.
- Created pure bidirectional tool-call pairing and signature formatting utilities in `gui/src/lib/traceToolPairing.ts` (`buildToolCallPairMap`, `formatShortCallId`, `formatCallDuration`, `extractLegacyToolArgs`).
- Added clickable tool-call signatures and bidirectional jump badges (`↳ Result #N` / `↳ Error #N` / `↰ Call #N` with short `call_id` tags and elapsed duration pills) plus expanded-footer jump links in `gui/src/components/AgentTraceVisualizer.tsx`, powering both the `/audit` view and in-chat `ThinkingPanel`.
- Jumping between paired tool ends smoothly scrolls the counterpart step card into view, auto-expands its payload, and flashes a temporary highlight ring.
- Added Node.js regression test suite `tests/test_trace_tool_pairing.js` covering out-of-order `call_id` correlation, `tool_error` pairing, legacy FIFO fallback, pending/orphan events, collision-resistant short IDs, and duration formatting.
- **Visual Browser Replay & Action Sequence Cockpit (`/audit`):** Added `gui/src/components/BrowserAuditReplay.tsx` and `gui/src/lib/browserAudit.ts` powering a dedicated `🌐 Browser Replay (N)` tab in `/audit` (plus a jump banner on the DAG tab and `browser_summary` badges on left-sidebar run cards) featuring a KPI metrics strip, horizontal thumbnail filmstrip with `←`/`→`/Play-Pause DVR controls and filters, synchronized Set-of-Mark screenshot viewer with fullscreen zoomable lightbox, 2D spatial layout wireframe minimaps for text-only steps, fold distribution bars, paired `llm_thinking` rationale cards, form-fill field diff tables, findings, relay baton dividers, and DOM state delta pills (`Changed`, `No-Op`, `Blocked`, `Stuck`).
- **Inline Browser Screenshot Previews (`AgentTraceVisualizer.tsx`):** Added compact collapsed browser pills (`tab:#ID`, `📸 SoM`, `🟢 Changed` / `⚪ No-Op`, `⛔ Blocked`) and expanded inline Set-of-Mark screenshot previews with click-to-zoom lightbox directly inside `TraceStepCard` for both `/audit` and live `/chat` Thinking Panels.
- **Structured `browser_audit` Telemetry (`src/nexus/shared_tools/browser_audit.py`):** Added privacy-safe structured telemetry builders (strictly redacting blocked form field inputs to `[REDACTED — BLOCKED FIELD]`), allowlisted media URL mapping, thread-safe output correlation (`record`/`pop`), and run-level `browser_summary` aggregation wired across `browser_worker.py`, `shared.py`, `graph.py`, `subagent.py`, `run_logger.py`, and `AgentTracer.tool_result(..., metadata=...)`.
- **Authenticated Browser Media Serving (`GET /api/agents/browser-media/{folder}/{filename}`):** Added a strictly path-traversal-guarded, symlink-rejecting, extension-allowlisted image serving route in `src/nexus/api/routers/agents.py` and registered `"/api/agents/browser-media/"` in `QUERY_TOKEN_PREFIXES` (`src/nexus/api/security.py`) so `/audit` `<img>` tags authenticate seamlessly over localhost, LAN Wi-Fi, and Tailscale PWA.
- Added render-time unfenced code auto-detection (`autoFenceUnfencedCode`, `inferCodeLanguage`) for user chat messages in `gui/src/components/MarkdownMessage.tsx` and enabled it via `autoDetectCodeBlocks={true}` in `gui/src/components/chat/ChatMessageItem.tsx`, wrapping pasted code (including leading `#` comment headers) in language-tagged fenced blocks without altering stored DB payloads.
- Added syntax highlighting via `rehype-highlight` (`lowlight`) with custom Nexus dark-theme `.hljs-*` token styles in `gui/src/app/globals.css`, plus a `<CodeBlock>` header bar featuring a language badge and one-click `Copy` button (excluded from drag-select plain-text copy).
- Added a `</>` insert-code toolbar button and `Ctrl+Alt+C` shortcut in `gui/src/components/chat/ChatInputBar.tsx` (backed by `insertCodeFenceAtSelection`) to insert an empty fenced code block or wrap the active selection with auto-detected language tagging.
- Added Node.js regression suite `tests/test_markdown_user_code.js` and updated `tests/test_markdown_math.js` and `tests/test_markdown_list_copy.js`.
- Added pure HITL queue reconciliation helpers (`gui/src/lib/hitlQueueSync.ts`) and a manual **Refresh Review Queue** button in the `/hitl` queue header (`gui/src/app/hitl/page.tsx`), backed by regression coverage in `tests/test_hitl_queue_sync.js`.
- **Two-Layer Automated Private Vault Sync (`src/nexus/core/vault_sync.py`):** Added cross-process `FileLock`-guarded `Vault/.git` sync engine (`git -C` with zero `os.chdir()`, headless `GIT_TERMINAL_PROMPT=0` / `GCM_INTERACTIVE=never`, auto-untracking of newly gitignored index files, human-readable commit summaries, zero-LLM-cost `hitl.db` commit-body provenance trailers via `last_synced_outcome_id` cursor including `+ manual` drift and `[manual]` / `[untracked-ignored]` tags, zero-network idle fast path, and safe `pull --rebase --autostash` with immediate `rebase --abort` on conflict).
- **FastAPI Background Worker & Debounced HITL Hook:** Wired `start_vault_sync_worker()` / `stop_vault_sync_worker()` into FastAPI `lifespan` (`15s` startup check, `30m` periodic sweep, shutdown flush), hooked `60s` debounced `schedule_vault_sync()` onto HITL approve/rollback endpoints, added authenticated `GET /api/vault/sync/status` & `POST /api/vault/sync`, and surfaced privacy-redacted `vault_sync` status in `/api/health` and `start.ps1`.
- **OS-Level Fallback (`scripts/sync_vault.py`):** Rewrote CLI wrapper with `--dry-run`, `--no-push`, `--quiet`, `--status`, `--install-schedule`, and `--uninstall-schedule` managing the windowless hourly + `AtLogOn` Windows Scheduled Task `Nexus-VaultAutoSync`.
- **Chrome Browser Bridge `v1.4.2` (`browser_extension/`, `browser_bridge.py`, `browser_formatters.py`, `api/routers/browser.py`, `shared.py`):**
  - Exempted idempotent read-only `<form method="get">` search/filter submit controls (e.g. Drupal Views `Apply` buttons) from blanket `type="submit"` blocking in `isBlockedClickElement`, `<input>` Markdown ref serialization, and `clickElementByRefInFrame`, while keeping `POST`, un-methoded forms, `formmethod="post"`, `reset`, password/file/payment/SSN forms, `BLOCKED_CLICK_RE` verbs, and `fill_browser_form` strictly blocked.
  - Added optional CSS `selector` scoping and pre-truncation heading/text `text_filter` slicing to `read_browser_tabs`, `POST /api/browser/read`, `browser_bridge.read_tabs()`, and `--selector` / `--text-filter` CLI flags, storing sliced captures under isolated `cache://tab/<slug>-<hash6>` keys without overwriting full-page URL captures.
  - Deduplicated the stale MV3 Chrome extension reload banner (`version_drift_callout`) to once per conversation across all five Browser Bridge Markdown formatters, with clean reset on version match and `chats_db.delete_conversation()`.
- **Chrome Browser Bridge `v1.4.3` Open Shadow DOM Support (`browser_extension/`, `browser_bridge.py`):**
  - Added shadow-host label resolution (`el.getRootNode().host` via `label`, `aria-label`, `aria-labelledby`, slotted light-DOM text, and outer `<label>` fallback, scoped to single-control shadow hosts) in `dom_extractor.js`, `form_filler.js`, and `tab_actions.js` so custom web component controls such as Amazon Katana `<kat-checkbox>`, Shopify Polaris, and Lit components render inline labels instead of blank `[ ] [ref=...]`.
  - Added self-contained `querySelectorAllDeep` recursive open-Shadow-DOM traversal across `dom_extractor.js` (stale `[data-nexus-ref]` / `[data-nexus-media-id]` cleanup, `getVisibleFormControls`, CSS `selector` scoping, active modal/form detection, and safe GET form inspection), `form_filler.js`, and `tab_actions.js` (`clickElementByRefInFrame` and `extractStampedMediaBlobsInFrame`).
  - Updated `form_filler.js` and `tab_actions.js` to dispatch `bubbles: true, composed: true` `input`/`change` events across shadow boundaries and synchronize single-control shadow host `.checked` / `checked` / `aria-checked` state alongside safety guards (disabled/readonly, sensitive payment/SSN heuristics, and `BLOCKED_CLICK_RE`).
  - Added Node.js DOM unit tests (Test 25 in `tests/test_browser_extension_dom.js`) covering `<kat-checkbox>` / `<kat-input>` / `<kat-radio>` / `<kat-button>` / `[role="switch"]` extraction, nested shadow roots, stale-ref cleanup, `fillFormFieldsInFrame` toggling, composed event propagation, `clickElementByRefInFrame`, and isolated `.toString()` `executeScript` serialization; bumped extension version to `1.4.3`.
- **Chrome Browser Bridge `v1.4.1` (`browser_extension/`, `browser_bridge.py`, `api/routers/browser.py`, `shared.py`):**
  - Added Google Messages for Web (`messages.google.com/web`) inbox sidebar extraction (`<nav>` `mws-conversations-list` with unread badges, normalized weekday timestamps, sidebar pagination placement, and resolved thread URLs), structured speaker/timestamp thread extraction (3-tier `aria-label` / outgoing attribute / bounding-box attribution, deduplicated nested link-preview content, and media attachment markers `data-nexus-media-id`).
  - Added single-tab `navigate_url` (with same-origin enforcement on pinned tabs) and SPA hydration polling (`waitForTabAndSpaReady`), ancestor-first custom-element & `column-reverse` thread container `scroll_direction` (`up`/`down`/`top`/`bottom`) + `scroll_passes` (`0-10`), form-scoped untyped `<button>` ref stamping + guarded `click_ref` (hard-blocking `Send`, `Submit`, checkout, form-owned submits, and delete controls), `save_media` attachment staging into `logs/browser_media/`, `checkVisibility()` hidden-modal input filtering, hover-hidden external `<a href>` preservation, and `[State | Viewport]` orientation headers (`cache_delta`, `page_status`, `form_stats`, `scroll_percent`).
  - Added matching `--navigate`, `--scroll`, `--scroll-passes`, `--click-ref`, and `--save-media` CLI flags on `python -m nexus.shared_tools.browser_bridge` while preserving `31` `CORE_TOOLS` / `32` `TOOLS` `FastMCP` parity.
- **Multi-Profile Chrome Extension Identity & Popup Editor (`src/nexus/shared_tools/browser_extension/` `v1.5.0`):** Added `"storage"` permission (`manifest.json`), persistent UUID `profile_id` + editable friendly `profile_label` (`chrome.storage.local`) sent in `hello`/`ping`/`heartbeat` and command payloads (`background.js`), live `NEXUS_SET_PROFILE_LABEL` re-handshake over open sockets, and a dark-themed Profile Label input + Save button (`popup.html`, `popup.js`).
- **Multi-Session FastAPI Relay & Tab-ID Auto-Routing (`src/nexus/api/routers/browser.py`):** Replaced `_active_ws` with `BrowserSession` registry (`Dict[str, BrowserSession]` keyed by `profile_id` with legacy fallback IDs and reconnect-race guards), per-session `pending_requests` disconnect isolation, `tab_id -> set[profile_id]` routing cache with `list_tabs` cache refresh and `409` duplicate `tab_id` disambiguation, `session_count`/`sessions` in `/status`, concurrent `list_tabs` & filter-based `read_tabs` fan-out, deterministic `open` profile defaulting, and optional `profile` filtering across all `/api/browser/*` routes.
- **Standalone Multi-Profile Support, Formatters & Tool Plumbing (`browser_bridge.py`, `browser_formatters.py`, `shared.py`):** Bumped `EXPECTED_BRIDGE_VERSION` to `"1.5.0"`, added multi-profile `hello` collection/fan-out/`tab_id` routing in `_execute_via_ephemeral_ws`, plumbed `profile: Optional[str] = None` across all Python helpers, `--profile` CLI flag, and all 5 `@tool` / `FastMCP` wrappers (`list_browser_tabs`, `read_browser_tabs`, `open_browser_tabs`, `close_browser_tabs`, `fill_browser_form`), rendered `Chrome Profiles` / `[Profile: <label>]` badges and per-profile version-drift warnings, and isolated same-URL multi-profile captures in `conversation_cache`.
- **Multi-Profile Regression Coverage (`tests/test_browser_bridge.py`, `tests/test_browser_extension_dom.js`):** Added Node Test 26 (`chrome.storage.local` UUID stability, `NEXUS_SET_PROFILE_LABEL` live `hello`, `NEXUS_GET_POPUP_STATUS`) and Python tests covering multi-profile registration, live renames, legacy fallback, reconnect race isolation, disconnect isolation, concurrent `list_tabs`/filter `read_tabs` fan-out, `tab_id` auto-routing, `409` collisions, `400` ambiguity, `404` unmatched errors, standalone multi-profile WS, formatters, cache isolation, CLI `--profile`, and `@tool` forwarding.
- **Custom SPA Navigation, Sidebar, Tab, Pagination & Expand Ref Discovery (`v1.6.0`):** Extended `dom_extractor.js` (`classifyInteractiveElement`, `extractControlLabel`, `extractNavigationChromeMarkdown`, `hasPointerCursor`, `inspectNavContext`) to stamp non-destructive `data-nexus-ref` handles on ARIA interactive roles (`button`, `tab`, `menuitem`, `menuitemcheckbox`, `menuitemradio`, `treeitem`, `option`, `link`), native `<summary>` accordions, `aria-expanded` / `aria-haspopup` toggles, nav/sidebar/tab/pagination `<a>` links, and compact `cursor: pointer` / `tabindex` / `onclick` `<div>`/`<span>`/`<li>` controls (including clickable `<li>` pagination/menu items, `Expand` toggles, and collapsed rail icons), while surfacing sidebar/chrome controls outside `<main>` under `## Navigation & Sidebar Controls` when `include_refs=True`.
- **Hover-Flyout Portal Extraction (`## Active Menus & Popovers`):** Extended `extractActiveOverlaysMarkdown` to capture visible `position: absolute` / `fixed` or ARIA `[role="menu"]` / `[role="listbox"]` / `[role="tooltip"]` flyouts, popovers, submenus, and dropdown portals mounted outside `<main>`.
- **Guarded `hover_ref` Support End-to-End:** Added self-contained `hoverElementByRefInFrame` (`tab_actions.js`, dispatching `pointerenter`, `pointerover`, `mouseenter`, `mouseover`, and `mousemove` with center coordinates while blocking disabled and sensitive inputs), Phase B1 handling + 450ms flyout settle wait (`background.js`), `hover_ref` / `--hover-ref` forwarding (`browser_bridge.py`, `api/routers/browser.py`, `shared.py`), `Hover Action` Markdown formatting (`browser_formatters.py`), and multi-profile filter-fanout 400 guards.
- **Verification Suites:** Added Node DOM Test 27 (`tests/test_browser_extension_dom.js`) and `test_hover_ref_forwarding_formatting_and_multi_profile_guard` (`tests/test_browser_bridge.py`).
- **Non-ARIA Expandable Table Group Row Refs (`dom_extractor.js` `v1.7.0`):** Added `resolveTableRowToggle` during `TABLE` extraction to stamp safe, non-destructive `data-nexus-ref` handles on Kendo `k-grouping-row`, `aria-expanded`, `[class*="expand"]`/`[class*="group"]`, chevron/caret, and `cursor: pointer` toggle `<tr>`/`<td>` rows (rendering inline `[Toggle: <label>, collapsed|expanded, ref=...]` handles) while strictly enforcing `isControlDisabled` and `BLOCKED_CLICK_RE` / `BLOCKED_ATTR_RE` on both the target handle and enclosing row.
- **General Modal / Lightbox & Primary Content Media Capture (`dom_extractor.js`, `tab_actions.js`, `background.js`):** Replaced messaging-only media stamping with a shared `stampMediaElement` helper that stamps visible images inside active `[role="dialog"]`/lightbox overlays (prioritized via `data-nexus-media-priority="modal"`, including image-only modals previously dropped by the `<20`-char filter) and primary content images meeting `>= 120x80` thresholds (excluding `<header>`/`<nav>`/`<footer>`, avatars, icons, and `mws-link-preview`), added `data:image/` & `data:application/pdf` decoding + `includeErrors` diagnostics in `extractStampedMediaBlobsInFrame`, and surfaced `media_errors` in `browser_formatters.py`.
- **Embedded Document / Blob Viewer & Read-Only PDF Surfacing (`dom_extractor.js`, `background.js`, `browser_bridge.py`):** Removed silent dropping of `<iframe>`, `<embed>`, and `<object>` tags in `nodeToMarkdown` (excluding tracker/CAPTCHA/`javascript:`/1×1 pixels), detected top-level `application/pdf` viewers, preserved download/PDF links inside table cells under `## Embedded Documents & Viewers`, added a bounded (max 3 PDFs, 15 MiB each, HTTP(S) only) service-worker `credentials: "include"` fallback when `save_media=True` for uncaptured PDF viewer routes, and added `"application/pdf": ".pdf"` + 15 MiB size caps to `_save_tab_media_items`.
- **Opt-In Safe Client-Side Search Trigger (`form_filler.js`, `background.js`, `api/routers/browser.py`, `browser_bridge.py`, `browser_formatters.py`, `shared.py`):** Added `submit_search: bool = False` (CLI `--submit-search`) enabling synthetic `Enter` (`keydown`/`keypress`/`keyup` + `search` for `type="search"`) strictly on idempotent client-side search/filter inputs (`type="search"`, `role="searchbox"`, or search/filter label/placeholder) that are formless or inside an explicit `<form method="get">` with no sensitive fields or mutating inline handlers; hard-blocks `POST`, un-methoded `<form>`, mutating/payment contexts, and non-search inputs.
- **Browser Bridge `v1.9.0` Allowlisted `DataTransfer` File Uploads (`src/nexus/shared_tools/browser_extension/`, `browser_bridge.py`, `api/routers/browser.py`, `shared.py`, `browser_worker.py`):** Hidden `<input type="file">` controls inside visible wrappers (or linked to visible `<label for="...">`) are now stamped with `[Input (file): ref=..., accept="..."]` and anchor-badged in Set-of-Mark overlays. Added `resolve_and_encode_browser_upload_files()` enforcing strict root containment (`Vault/`, allowlisted `logs/` staging subfolders, `~/Downloads`), dotfile/secret/DB/key blocking, extension allowlist, size caps (`15 MB` single / `20 MB` total / `5` files), and magic-byte header verification, attaching bytes via `File` + `DataTransfer` (with `dropzone_dragevent` fallback) while redacting base64 payloads from Markdown and `/audit`.
- **Two-Tier `allow_save` Modal Persistence Gate:** Added opt-in `allow_save=False` on `read_browser_tabs`, `run_browser_task`, `POST /api/browser/read`, and `--allow-save` CLI flag. When `allow_save=True`, non-sensitive local modal/profile `Save`/`Update`/`Done`/`Confirm` controls expose `(save-gated)` refs and allow clicking (including file-upload forms), while `send`, `apply`, `pay`, `checkout`, `delete`, `remove`, `publish`, `sign out`, and forms containing `password`/payment/SSN inputs remain permanently hard-blocked.
- **Extension Soft Reload RPC:** Added `reload_extension` RPC action (`POST /api/browser/reload`, `--reload-ext` CLI flag) for `v1.9.0+` sessions.
- **Browser Bridge `v1.9.4` Epoch-Pinned `[ref]` CAS:** Stamped DOM references now encode a monotonic per-document epoch and short URL hash tag (`f0_e<epoch><urlTag>_<N>`) alongside `data-nexus-ref-url` pinning across `dom_extractor.js`, `form_filler.js`, `tab_actions.js`, and `browser_worker.py` regexes. Legacy `f0_<N>` fixtures remain supported.
- **Per-Tab Execution Mutex & Co-Operative Caller Tab Leases:** Added `withTabExecutionLock` in `background.js` (strict `tabExecutionLock -> windowFocusLock` lock ordering) plus per-`(profile_id, tab_id)` `asyncio.Lock` and short co-operative `caller_id` leases (`8.0s` TTL, released immediately on `fill_form` / `close_tabs`) in `src/nexus/api/routers/browser.py` and `src/nexus/shared_tools/browser_bridge.py`.
- **Multi-Relay Cheap-Model Visual Browser Worker (`src/nexus/agent/browser_worker.py`, `@tool run_browser_task`):** Delegates multi-step browsing, unfamiliar layout exploration, and assisted form drafting to short-lived `low` / `ultralow` vision-capable model legs bound strictly to 4 compact tools (`browser_step`, `browser_fill`, `record_finding`, `complete_or_handoff`), with tab/origin/IP/query-length sandboxing, single-frame ephemeral Set-of-Mark screenshot injection, hybrid append-only `cache://browser_task/<slug>` relay ledgers, and a 3-strike stuck-loop circuit breaker.
- **Set-of-Mark (`[ref]`) Viewport Screenshots & 2D Spatial Layout Landmarks (`browser_extension/` `v1.8.0`, `browser_bridge.py`, `api/routers/browser.py`, `browser_formatters.py`):** Added zero-permission `capture_screenshot` / `--screenshot` + `annotate_refs` / `--no-annotate` capturing Pillow-downscaled (`<=1440px`) JPEG screenshots overlaid with high-contrast `[ref]` badges (light + open Shadow DOM, unconditional cleanup & focus restore in `finally`), plus `layout_archetype`, landmark `regions`, and above/in/below-fold ref counts.
- **Weird-Field DOM Extraction (`dom_extractor.js` `v1.8.0`):** Added bounded (`30`/frame) unlabeled icon-only control label rescue (`data-testid`, `data-icon`, `<svg aria-label>`, `<use href>`, icon classes) with strict safety blocklist enforcement, `<dl><dt><dd>` and ARIA `term`/`definition` key-value Markdown pairing, and `form_stats.collapsed_disclosures` (`aria-expanded="false"` + closed `<details>`).
- Deferred two-phase macrotask `Enter` search triggering (`triggerDeferredSearchEnterInFrame`, 65ms settle) and expanded safe combobox eligibility (`SEARCH_SIGNAL_RE` + `hasAdjacentSearchButton`) for React 18 / Next.js controlled search inputs while preserving POST/mutating/sensitive hard blocks.
- Z-index occlusion hit-testing (`elementFromPoint` piercing open shadow roots) in `renderSetOfMarkOverlayInFrame` (`occluded_refs`) so open popovers/modals prevent background controls from painting overlapping Set-of-Mark badges.
- MAIN-world `window.open()` popup interception (`installClickPopupTrackerInMainWorld` / `drainClickPopupTrackerInMainWorld` with 1800ms failsafe restore) and child-tab detection (`openerTabId`) during `click_ref`, surfacing `opened_tab_id`/`opened_url` and `popup_blocked_url` in Markdown formatters and `browser_audit` telemetry.
- Safe ATS popup origin admission (`_KNOWN_SAFE_ATS_DOMAINS`, SSRF & query-length guarded), post-fill `## Post-Fill Live UI & Updated Refs` digests, and priority popover/search-button ordering in `browser_worker.py` `## Live Tab Snapshot`.
- Standalone primary-body card/action `<a href>` `[ref]` stamping in `dom_extractor.js` (`MAX_BODY_LINK_REFS = 80`), giving links such as `Job Posting` clickable Set-of-Mark badges while keeping inline mid-sentence prose `<p>`/`<blockquote>` links and `opacity: 0` hover-hidden links unstamped.
- Zero-step-cost bookkeeping in `browser_worker.py` (`_BOOKKEEPING_TOOLS`: `record_finding`, `complete_or_handoff`), and 1-step in-tab auto-follow for admitted `popup_blocked_url` targets (`same-domain` or `_KNOWN_SAFE_ATS_DOMAINS`).
- Added native Google Calendar `eventLabelId` resolution (`get_event_labels`, `resolve_event_label_id`, and `eventLabelVersion=1` request URI injection) plus `label` parameters on `create_event`, `update_event`, and `--create --label` in `src/nexus/shared_tools/calendar_engine.py`, alongside `[Label]` prefix display in `format_events_as_markdown`.
- Exposed optional `label` parameters on `@tool create_calendar_event` and `@tool update_calendar_event` in `src/nexus/shared_tools/shared.py` (`FastMCP`-mirrored) supporting named labels (`Priority`, `Work`, `Life-Ops`, `Fitness`, `Routine`) and UUIDs.
- Added unit tests in `tests/test_calendar_engine.py` covering label resolution, `eventLabelVersion=1` URI injection, Markdown label rendering, and LangChain tool wrapper forwarding/errors.
- Added RFC 5545 recurring event support (`recurrence`) and IANA `time_zone` resolution in `src/nexus/shared_tools/calendar_engine.py` (`normalize_event_recurrence`, `format_recurrence_summary`, `get_calendar_timezone`, `create_event`, `update_event`, and `--recurrence` / `--timezone` CLI flags) supporting `RRULE`/`EXDATE`/`RDATE` rules (with bare `FREQ=...` auto-prefixing), automatic calendar `timeZone` attachment on timed recurring events, and clearing recurrence via `[]` on updates.
- Exposed `recurrence: Optional[List[str]]` and `time_zone: str` on `create_calendar_event` and `update_calendar_event` in `src/nexus/shared_tools/shared.py` with automatic 1:1 `FastMCP` parity.
- Added unit tests for recurrence validation, timezone plumbing, and `@tool` invocation in `tests/test_calendar_engine.py`.
- Added native Google Calendar event notification overrides (`reminders`) in `src/nexus/shared_tools/calendar_engine.py` (`normalize_event_reminders`, `format_reminders_summary`, `create_event`, `update_event`, `list_events`, `format_events_as_markdown`, and `--reminder` CLI flag) supporting up to 5 `popup`/`email` alerts (`10m`, `2h`, `email:1d`, etc.), muting (`[]` / `none`), and restoring calendar defaults (`default`, including explicit empty `overrides` for `events.patch` JSON Merge Patch).
- Exposed `reminders: Optional[List[str]]` on `create_calendar_event` and `update_calendar_event` in `src/nexus/shared_tools/shared.py` with automatic 1:1 `FastMCP` parity.
- Added unit tests for reminder normalization, API serialization, Markdown rendering, and `@tool` invocation in `tests/test_calendar_engine.py`.
- Added `nexus_mcp_max_inline_bytes: int = 9_500` (`NEXUS_MCP_MAX_INLINE_BYTES`, `<= 0` disables) in `src/nexus/core/config.py` and `_cap_mcp_inline_output()` in `src/nexus/mcp/server.py` to keep `FastMCP` responses under the `10 KiB` IDE offload cliff, pretty-formatting 1-line JSON overflow under `cache://mcp/<tool>-<hash>` and surfacing omitted tail `cache://` keys and Markdown headings for lossless `read_file` slicing (leaving `/audit` traces 100% untruncated).
- Added `_build_transcript_line_index()` and optional `max_inline_chars` preview mode (`DEFAULT_YOUTUBE_MAX_INLINE_CHARS = 6_500`) to `src/nexus/shared_tools/youtube_transcript.py`, plus `full_transcript: bool = False` on `@tool get_youtube_transcript` and `full_content: bool = False` (`7,500` chars / `200` lines default) on `@tool read_webpage` in `src/nexus/shared_tools/shared.py`.
- **Verbatim Chat-Draft Block Cache (`cache://chat`):** Added CommonMark-aware fenced block extraction (`extract_fenced_blocks`, `list_chat_blocks`, `get_chat_block`, `format_chat_blocks_manifest`) in `src/nexus/core/conversation_cache.py`, integrated with `read_file("cache://chat")` / `read_file("cache://")`, `hydrate_subagent_context_files`, and `{{cache:chat/m<id>-b<n>}}` verbatim splicing in `create_file` / `modify_file` (with zero new bound tools, preserving 30/30 `FastMCP` parity).
- Enabled visible thinking/reasoning summaries for Google Gemini (`include_thoughts=True`) and Anthropic Claude 4.6+/5.x adaptive models (`thinking={"type": "adaptive", "display": "summarized"}`, `max_tokens` floor `16384` without conflicting `temperature`) in `src/nexus/core/constants.py` and `src/nexus/core/config.py` (`ai_include_thoughts`, `anthropic_thinking_max_tokens`), while opting background chat titling (`src/nexus/core/chat_titles.py`) out via `include_thoughts=False`.
- Added `AgentTracer.llm_thinking()` in `src/nexus/core/trace.py`, read-only `extract_message_thinking()` and reactive `thinking`-parameter self-healing in `src/nexus/agent/graph.py`, and per-step `llm_thinking` emission plus `reasoning_tokens` telemetry (logged without double-counting output token costs) across `call_model()`, `spawn_subagent()`, and `src/nexus/core/run_logger.py`.
- Added `llm_thinking` rendering in `gui/src/lib/api/stream.ts`, `gui/src/components/AgentTraceVisualizer.tsx` (`🧠` step icon + expandable `Model Reasoning` panel), and `gui/src/app/audit/page.tsx` (`Subagent Reasoning` section in the Subagent Swarm tab).
- Added unit tests in `tests/test_model_config_and_resilience.py` and `tests/test_agent_tracking_and_graph.py`.
- **Universal External Agent Adapter (`src/nexus/adapters/`):** Added pure-stdlib `bridge.py` and `hook_cli.py` (`nexus-adapter-hook`) providing a `Vault/` write guard, HITL pending read overlays, `external_adapter_sessions` provenance cursor, `external_seen_rules` hydration sync, and one-shot `hitl_outcomes` delivery for external IDE and CLI harnesses.
- **Containerized Nexus Plugin Hooks (`.agents/plugins/nexus/hooks.json`, `README.md`):** Wired `PreToolUse`, `PostToolUse`, and `PreInvocation` lifecycle hooks into the workspace `nexus` plugin for Antigravity and documented universal multi-harness integration (`--harness <name>`).
- **HITL GUI `"External Agent"` Badge (`gui/src/lib/hitlLabels.ts`, `gui/src/app/hitl/page.tsx`):** Added `isExternalHitlAgent()` detection and cyan `"External Agent"` badges across the HITL queue sidebar and detail header while suppressing internal `/chat?conv=` deep links on external session IDs.
- **Test Coverage (`tests/test_external_agent_adapter.py`, `tests/test_hitl_id_labels.js`):** Added end-to-end adapter, `instruction_guard` sync, MCP provenance, outcome debouncing, Windows `cmd /c` subprocess, and GUI badge unit/source tests.
- Symmetric 4-tier cross-provider model ladder (`ultra`, `strong`, `medium`, `low`, preserving `ultralow` as an internal subagent alias) across `src/nexus/core/config.py`, `src/nexus/core/constants.py`, `src/nexus/core/cost.py`, and `gui/src/components/chat/types.ts`:
  - **Ultra:** `gemini-4-carbon` (`$4.00 / $0.20 / $20.00` flat 1M), `claude-fable-5-2` (`$8.00 / $0.20 / $40.00` flat 1M), and `gpt-6-astra` (`$10.00 / $1.00 / $50.00` ≤272K; `$20.00 / $2.00 / $75.00` >272K).
  - **Low:** `gemini-3.5-flash-lite` (`$0.30 / $0.03 / $2.50` flat 1M) and `gpt-6-luna` (`$0.10 / $0.01 / $0.50`).
- `/ultra`, `/carbon`, `/fable`, `/astra`, and `/sol` tier override commands in `src/nexus/shared_tools/telegram_bridge.py`.
- `ultra`-tier `1× Boost` auto-revert, `Sticky Ultra` toggle, and rose badge styling across `gui/src/app/chat/page.tsx`, `gui/src/components/chat/ChatInputBar.tsx`, and `gui/src/components/chat/ChatMessageItem.tsx`.
- Pure-stdlib full-stack error diagnostic engine (`src/nexus/core/frontend_diagnostics.py`) aggregating live Next.js 16 `/_next/mcp` (`get_errors` / `get_page_metadata`), `gui/.next/dev/logs/next-development.log`, teed `logs/nextjs.log`, and FastAPI `logs/uvicorn_err.log` / `logs/engine.log` into a deduplicated `<8.5 KB` report.
- Standalone CLI `scripts/audit_frontend_health.py` (`--port`, `--tail`, `--include-info`, `--json`, `--fail-on-error`) and read-only FastMCP resource `nexus://diagnostics/frontend` in `src/nexus/mcp/server.py` (preserving exact `40`-tool `TOOLS` parity).
- ANSI-stripped `logs/nextjs.log` teeing (`ReadWrite` shared stream) in `start.ps1` while preserving colored interactive console output.
- Unit tests in `tests/test_frontend_diagnostics.py` and resource/regression coverage across `tests/test_unified_mcp_and_tools.py`, `tests/test_audit_storyline.js`, and `tests/test_markdown_math.js`.
- In-memory document extraction in `src/nexus/shared_tools/gmail_engine.py` (`_extract_pdf_bytes_to_markdown`, `_extract_docx_bytes_to_markdown`, `_extract_xlsx_bytes_to_markdown`, and UTF-8 `.csv`/`.txt`/`.json` parsing) wired into `_inspect_non_text_parts()`, `get_message()`, `get_thread()`, and `message_to_markdown()`.
- Opt-in traversal-safe attachment and non-pixel inline-photo staging (`--save-attachments`, `save_message_attachments()`, and `fetch_emails(..., save_attachments=True)`) saving payloads into gitignored `logs/email_attachments/<message_id>/`, plus per-attachment `cache://email/<id>/att/<idx>` captures in `src/nexus/shared_tools/shared.py`.
- Non-plain-text content and attachment awareness across `gmail_engine.py` and `fetch_emails` (`shared.py`): structured attachment/inline-media metadata (`filename`, `mime_type`, `size_bytes`, `size`, `disposition`, `content_id`), unnamed non-text MIME part discovery (e.g., `text/calendar` invites, `message/rfc822`), inline `cid:`/external/embedded HTML image & media placeholders with 1x1/hidden tracking-pixel filtering, and explicit `non_text_notice` summaries in `get_message()`, `message_to_markdown()`, `fetch_emails` JSON output, and `cache://email/<id>` captures.
- Gmail "Send mail as" alias discovery (`list_send_as_aliases()`, `--list-send-as`) and verified `From:` selection (`create_draft(..., send_as=...)`, CLI `--send-as` / `--from`), including automatic owning-mailbox resolution when paired with `--account all`.
- Added `render_markdown_email_html` and self-only `send_self_email` (plus `--send-self` / `--no-html` CLI flags) in `src/nexus/shared_tools/gmail_engine.py`, locked strictly to the primary `"default"` mailbox so third-party and secondary accounts remain draft-only.
- Exposed `@tool send_self_email` in `src/nexus/shared_tools/shared.py` and registered it in `CORE_TOOLS` (`src/nexus/agent/runtime.py`) and `FastMCP` (`src/nexus/mcp/server.py`), keeping it excluded from all `SUBAGENT_TOOLS_*` profiles.
- Added unit tests in `tests/test_gmail_engine.py`, `tests/test_unified_mcp_and_tools.py`, and `tests/test_unified_telemetry_and_context.py` covering GFM table/XSS HTML rendering, multipart MIME self-only delivery, primary-account locking, and tool registry parity.
- **Multi-Account Email Deduplication (`src/nexus/shared_tools/gmail_engine.py`):** Added message-ID deduplication in `list_messages(account="all")` (preferring verified email addresses over fallback aliases such as `"default"`) so aliased OAuth tokens never return duplicate payloads or halve `max_results` depth.
- **Selective Batch Hydration in `fetch_emails` (`src/nexus/shared_tools/shared.py`):** Added `message_ids: Optional[List[str]] = None` (supported by `_hydrate_email_message_entry()`) so agents can batch-hydrate full Markdown bodies (up to 4,000 chars inline + full `cache://email/<id>` captures and non-text notices) strictly for chosen message IDs after scanning.
- **Multi-Keyword Vault Search (`src/nexus/shared_tools/vault_reader.py`, `src/nexus/shared_tools/shared.py`):** Added `keywords: Optional[List[str]] = None` to `search_within()` and `@tool search_vault` (plus multi-arg `vault_reader.py --search kw1 kw2 ...`), performing a single Vault walk and ranking matches by distinct matched term count while keeping single-keyword output formatting backward-compatible.
- Added pure-Python OpenAI Cloud Text-to-Speech engine (`src/nexus/core/tts.py`) featuring deterministic Markdown/Obsidian speech normalization, fast-start paragraph/sentence chunking, SHA-256 disk caching (`logs/tts_audio/`), persistent chunk manifests, and per-chunk `asyncio.Lock` synthesis coalescing.
- Added FastAPI TTS routes (`src/nexus/api/routers/tts.py`, mounted at `/api/tts`): `GET /config`, `POST /prepare` (raw text or strictly contained `note_path`), `POST /prefetch/{chunk_id}`, and `GET|HEAD /audio/{chunk_id}` (with HTTP `Range` support for scrubbing).
- Added persistent GUI read-aloud state provider (`TtsPlayerProvider`), global floating mini-player (`TtsMiniPlayer`, cleared above the mobile `h-16` bottom nav), and reusable `SpeakButton` controls under `gui/src/components/tts/`, wired into `app/layout.tsx`, Brain Explorer (`/vault`), Home Pinned Notes reader/cards, and assistant Chat message bubbles.
- Added unit and regression tests in `tests/test_tts.py`, `tests/test_tts_player.js`, and extended `tests/test_api_security.py` and `tests/test_chat_revert_confirm.js`.
- Added `save_attachments_filter` (`"safe"` default or `"images_only"`) to `gmail_engine.py` (`get_message`, `get_thread`, `save_message_attachments`, CLI `--save-attachments-filter`) and `@tool fetch_emails` in `src/nexus/shared_tools/shared.py`.
- Added pytest unit coverage in `tests/test_gmail_engine.py` (blocked extensions/MIME spoofing, `safe` vs. `images_only` filters, exact `5 MB` image cap and document cap, invalid filter rejection, `fetch_emails` forwarding, CLI forwarding) and `tests/test_agent_tracking_and_graph.py` (standalone `ToolNode` runtime injection outside `StateGraph`).
- `nexus_hitl_retention_days: int = 90` in `src/nexus/core/config.py` and `prune_hitl_history()` + CLI entrypoint (`python -m nexus.core.hitl_queue --prune [--days N] [--dry-run]`) in `src/nexus/core/hitl_queue.py` to prune expired resolved `hitl_outcomes`, `revisions`, and `transactions` while preserving all `'pending'` cards.
- `cleanup_hitl_for_conversation()` in `src/nexus/core/hitl_queue.py`, wired into `chats_db.delete_conversation()`, to cancel pending cards (including `:subagent-*` child threads) and delete undelivered `hitl_outcomes` when a conversation is deleted.
- Automatic non-fatal `prune_hitl_history()` run on FastAPI startup in `src/nexus/api/main.py`.
- Automatic startup reconciliation (`reconcile_interrupted_runs` in `src/nexus/core/run_logger.py`, invoked during FastAPI `lifespan` in `src/nexus/api/main.py`) that finalizes orphaned `status='running'` runs as `interrupted` with computed token/cost/latency metrics and recovers stranded chat turns (including completed subagent/LLM partial outputs and full `ThinkingPanel` trace) into `messages`.
- `run_id` and `run_status` propagation in `get_chat_history()`, SSE `done` frames, and frontend chat message models (`gui/src/lib/api/agents.ts`, `gui/src/components/chat/types.ts`, `gui/src/app/chat/page.tsx`), plus amber `⚠ Interrupted` status pills in both Chat and Audit GUIs.
- Click-to-copy `Run ID: #<run_id>` in the per-message `⋮` menu (`ChatMessageItem.tsx`) and clickable `Run ID` / `Conv ID` header badges in `gui/src/app/audit/page.tsx`.
- Regression tests in `tests/test_chats_db_telemetry.py` covering stranded-turn recovery, non-stranded run status finalization, idempotency, and `revert_last_turn()` cleanup.
- Added pure-stdlib zero-drop `stdio` hot-reload supervisor (`src/nexus/mcp/supervisor.py`) that proxies JSON-RPC frames to `nexus.mcp.server --worker`, monitors `.py`/`.js`/`.json` mtimes under `src/nexus/`, performs transactional candidate `initialize` handshakes while idle with rollback on boot failure, upgrades `listChanged: true`, emits `notifications/tools/list_changed` and `notifications/resources/list_changed`, and recovers cleanly from unexpected worker exits with `-32603` error replies.
- Split the monolithic boot prompt into composable `Vault/Master Instructions.md`, `Vault/Orchestrator Instructions.md`, and `Vault/Subagent Instructions.md`, with `inject_master_instructions()`, `load_orchestrator_instructions()`, `load_subagent_instructions()`, and `inject_subagent_instructions()` (plus `--role orchestrator|subagent|master` CLI flags) in `src/nexus/core/engine_constitution.py`.
- Added `capability_profile: Literal["readonly", "drafter"] = "readonly"` to `spawn_subagent` (`src/nexus/agent/subagent.py`) backed by `SUBAGENT_TOOLS_READONLY` (12 inspection tools + `spawn_conversation`) and `SUBAGENT_TOOLS_DRAFTER` (adds HITL-staged `modify_file`, `create_file`, `move_file`, `delete_file`) in `src/nexus/agent/runtime.py`.
- Split `src/nexus/agent/graph.py` into a strictly acyclic four-module package layout:
  - `src/nexus/agent/sanitization.py`: pure leaf message extractors (`extract_message_text`, `extract_message_thinking`) and cross-provider history/signature sanitizers (`_sanitize_messages`, `_sanitize_messages_for_provider`).
  - `src/nexus/agent/runtime.py`: shared execution runtime (`CORE_TOOLS`, `nexus_tracer`, thread-scoped subagent serial/provider tracking, Stop & Revert cancellation registry, `_build_system_message`, `_log_token_usage`, `_invoke_llm_with_resilience`, `_invoke_tool_node_resilient`).
  - `src/nexus/agent/subagent.py`: isolated dynamic subagent worker (`spawn_subagent`) and budget synthesis helpers (`_build_budget_refusal_tool_messages`, `_build_tool_free_synthesis_messages`).
- Native `.xlsx` and `.docx` extraction in `src/nexus/shared_tools/vault_reader.py` (`read_note_content`, `extract_xlsx_bytes_to_markdown`, `extract_docx_bytes_to_markdown`) with sheet inventory headers, Excel 1900/1904 serial-date formatting, uncached formula display, reading-order DOCX headings/lists/`w:tbl`/`w:gridSpan`/`w:sdt` parsing (`w:del` suppressed), `start_line`/`end_line` slicing, and `EngineSettings` unbounded truncation banners with `[Section Outline]`.
- Read-only allowlisted `logs/email_attachments/` access in `read_file` (`_resolve_allowlisted_email_attachment_path` in `src/nexus/shared_tools/shared.py`) enforcing symlink-free containment and document-extension allowlisting so staged Gmail attachments (PDF/XLSX/DOCX/CSV/TXT) can be audited directly.
- Unit test suite `tests/test_vault_office_reader.py` covering multi-sheet `.xlsx`, `.docx` reading order, slicing/truncation, ZIP-bomb & XXE guards, and Gmail `DRAFT` PDF attachment auditing end-to-end.
- Added `imageio-ffmpeg` (`uv add imageio-ffmpeg`) bundling a static FFmpeg binary inside `.venv` with `libopus`, `libmp3lame`, `aac`, `libx264`, `pcm_s16le`, and `flac` encoders.
- Added `src/nexus/shared_tools/media_engine.py` (library + CLI) with `list_recent_recordings`, `resolve_media_file("latest")` OBS discovery across `~/Videos`, zero-`ffprobe` `probe_media`, multi-track `amix` mixing, dynamic `<19 MB` bitrate solving and auto-segmentation (`extract_audio`), silence trimming, clip bounds, and 1-FPS 720p visual proxy building (`build_visual_proxy`).
- Added `@tool extract_media_audio` to `CORE_TOOLS` (`37 -> 38`) / `TOOLS` (`38 -> 39`) and `FastMCP` with 1:1 parity while keeping all 39 tool descriptions under the `<20,000`-char budget.
- Added `"media_audio"` to `MANAGED_CACHE_SUBDIRS` in `src/nexus/core/cache_gc.py` for automatic 14-day TTL pruning.
- Pillar 4 deterministic once-per-scope on-read `Section Instructions.md` auto-injection (`collect_on_read_section_instructions` + `AUTO_HYDRATED_SECTION_MARKER`) in `src/nexus/core/instruction_guard.py`, wired into `read_vault_file_with_hitl_overlay` (`src/nexus/shared_tools/shared.py`) for Markdown/text, HITL-staged, and PDF reads inside governed Vault sections.
- Pure-stdlib external adapter parity (`external_section_injections` table, `_find_ancestor_section_instructions_stdlib`, and `consume_undelivered_section_injections`) in `src/nexus/adapters/bridge.py`, drained on any `PreInvocation` in `src/nexus/adapters/hook_cli.py` so native IDE reads automatically surface unread governing `Section Instructions.md` files before the next model call.
- Unit tests covering nested outermost-to-innermost injection, parallel-batch deduplication and write gating, disk/HITL hash invalidation, binary/PDF and HITL-staged read triggers, parallel-batch suppression, combined `PreInvocation` delivery, and AST-verified pure-stdlib isolation across `tests/test_instruction_guard.py` and `tests/test_external_agent_adapter.py`.
- Dual-mode PDF form engine (`src/nexus/shared_tools/pdf_engine.py`) powered by existing `pymupdf`, `pillow`, and `numpy` (zero new dependencies, zero `find_tables()` SEH risk): inspects AcroForm widgets or flat/scanned PDFs (rendering labeled coordinate-grid PNGs to `logs/pdf_work/` + NumPy horizontal-underline coordinates), fills widgets with optional `doc.bake()` flattening and/or flat-page text overlays (`max_width` auto-shrink, alignment, script/signature font resolution), vector checkmarks (`check`/`x`), and image stamps (`.secrets/signature.png`), defaulting outputs to gitignored `logs/pdf_outputs/` with post-fill QA preview PNGs.
- Registered unified `@tool` wrappers `inspect_pdf_form` and `fill_pdf_form` in `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` (`src/nexus/agent/runtime.py`), expanding the unified `NexusAgent` + `FastMCP` registry to `37` core / `38` total tools with 1:1 parity.
- Ephemeral staging cache TTL garbage collector (`src/nexus/core/cache_gc.py`) and `nexus_ephemeral_cache_retention_days: int = 14` (`EngineSettings` in `src/nexus/core/config.py`, `<= 0` disables) strictly scoped to `logs/email_attachments/`, `logs/browser_media/`, `logs/pdf_work/`, and `logs/pdf_outputs/` (never touching `logs/uploads/`, DBs, or `.log` files). Wired automatically into FastAPI lifespan (`src/nexus/api/main.py`) and MCP server startup (`src/nexus/mcp/server.py`).
- Unit tests in `tests/test_pdf_engine.py` and `tests/test_cache_gc.py`, plus attachment and PDF wrapper coverage in `tests/test_gmail_engine.py` and `tests/test_unified_mcp_and_tools.py`.
- Deterministic `[New captures cached in this conversation: ...]` receipt footer on `spawn_subagent` (`src/nexus/agent/subagent.py`) for both normal and budget-cap synthesis returns whenever new or updated `cache://` captures are created during a subagent run.
- Unit tests covering `spawn_subagent` capture-footer emission and `fetch_emails` `To`/`Cc` header propagation across scan, hydration, and `cache://email/<id>` captures (`tests/test_workflow_cost_optimizations.py`, `tests/test_gmail_engine.py`).
- Persisted `last_model_tier` and `last_model_name` on `conversations` in `src/nexus/core/chats_db.py` with automatic schema migration, `idx_messages_conv_id` indexing, and one-time backfill from existing attributed messages.
- Propagated per-conversation remembered model metadata across conversation creation (`POST /api/agents/ask/conversations`), sync/streaming turns (`src/nexus/api/routers/agents.py`), `revert_last_turn` rollbacks, and child branches/nested spawns (`src/nexus/core/chat_branching.py`) while preventing metadata-less synthetic messages (`branch_context`, `branch_merge`) and error logs from clobbering remembered models.
- Added centralized `RETIRED_MODEL_REPLACEMENTS`, `resolveConversationModelSelection`, and `extractLastUsedModelFromHistory` helpers in `gui/src/components/chat/types.ts` (`gui/src/lib/api/agents.ts`) and wired `gui/src/app/chat/page.tsx` to automatically switch the shared model selector (`ChatSidebar` + `ChatInputBar`) to each conversation's last-used model on load, thread switch, and deletion fallback without overriding manual selections or polluting global `localStorage` defaults.
- Added backend and frontend regression coverage in `tests/test_chats_db_telemetry.py`, `tests/test_chat_branching.py`, and `tests/test_chat_model_memory.js`.
- Installed `mermaid@^12.4.1` in `gui/` and built a lazy-loaded, deep-space-themed `<MermaidBlock />` client-side vector renderer inside `gui/src/components/MarkdownMessage.tsx` (with companion SVG stage styling in `gui/src/app/globals.css`), rendering fenced ` ```mermaid ` and ` ```mmd ` diagrams across `/vault`, `/chat`, `/hitl`, Home pinned readers, and `ConversationCacheModal`.
- Added interactive `Diagram | Code` view switching, inline `50%–250%` zoom controls with readable minimum stage widths for wide horizontal `flowchart LR` / `sequenceDiagram` / `gantt` blueprints, a full-viewport `⤢ Expand` lightbox modal, one-click raw Markdown copy, bounded `120`-entry LRU SVG caching (`MERMAID_SVG_CACHE`), serialized `mermaid.render()` mutex queuing, `\n` -> `<br/>` label-break normalization + fallback flowchart quote healing (`normalizeMermaidSource`, `healMermaidFlowchartQuotes`), fenced-source drag-copy serialization, and `tests/test_markdown_mermaid.js` (validating all Vault Mermaid blocks).
- Added declarative YAML frontmatter `output_filename` support across the Resume Engine (`service.resolve_output_stem()`, `render.js`, `render_docx.py`, `/api/tools/resume/*` schemas, and Resume Studio GUI) so Vault `.md` filenames and Obsidian `[[Wiki-Links]]` stay intact while compiled PDF/DOCX artifacts and `~/Downloads` copies export with clean candidate-branded filenames.
- Added unit and FastAPI integration tests in `tests/test_resume_engine_api.py` covering frontmatter parsing, extension stripping, path-traversal/illegal-character fallbacks, `render_docx()`/`render.js` artifact paths, source-stem `metrics_cache.json` preservation, and `Content-Disposition` download headers.
- `extract_cache_keys_from_text()` and `format_attached_captures_summary()` in `src/nexus/core/conversation_cache.py`, plus optional `cache_keys` parameter on `@tool spawn_conversation` (`src/nexus/shared_tools/shared.py`) and `spawn_seeded_conversation()` (`src/nexus/core/chat_branching.py`).
- Built a zero-dependency Markdown block, YAML frontmatter, and inline word Myers diff engine (`gui/src/lib/markdownDiff.ts`), Rehype HAST inline word-diff plugin (`gui/src/lib/rehypeInlineDiff.ts`), and `<RenderedMarkdownDiff />` viewer (`gui/src/components/RenderedMarkdownDiff.tsx`) that renders unified diff hunks directly through `<MarkdownMessage />` and `<NoteFrontmatter />`—merging modified bullets/paragraphs into a single inline-diffed block (zero duplicated paragraphs), diffing YAML array properties (`instructions:`, `tags:`, `aliases:`) item-by-item with untouched rules hidden by default, folding distant unchanged context behind expandable dividers, and painting a live Monaco-style **Scrollbar Diff Overview Ruler** (`DiffOverviewRuler`) with emerald/rose/dual-lane ticks, click-to-jump, drag scrubbing, and a zero-re-render `requestAnimationFrame` viewport slider.
- Registered a custom `nexus-unified-dark` Monaco editor theme in `gui/src/app/hitl/page.tsx` matching the Nexus `#06080f` deep-space palette (including vibrant emerald/rose `diffEditorOverview` scrollbar ruler tokens) and added a `Rendered / Raw` mode switcher to the 3-way stale-base conflict inspector.
- Added Node.js regression suite `tests/test_markdown_diff.js` verifying Markdown block segmentation, DP block similarity pairing, HAST inline `<del>`/`<ins>` splicing, item-by-item YAML list diffing, context folding, and single-window unified diff invariants.
- Added cache-preserving hard-cap synthesis (`_build_budget_refusal_tool_messages()`) in `src/nexus/agent/graph.py` that appends synthetic refusal `ToolMessage` stubs and invokes bound `sub_llm` first (preserving ~85–90% KV prompt-cache hits instead of dropping to 0%), keeping `_build_tool_free_synthesis_messages()` + `sub_base_llm` as a stubborn-model fallback.
- Added a one-shot soft-landing warning on the brand-new tail `ToolMessage` at `max_turns - 2` or 80% uncached token budget without mutating earlier prefix messages.
- Emitted structured `event_kind` telemetry (`subagent_soft_warning`, `subagent_budget_cap`, `subagent_budget_cap_fallback`) plus `cumulative_uncached_input_tokens` and `peak_context_tokens` metadata in `spawn_subagent()`.
- Created `scripts/audit_agent_health.py` (with unit tests in `tests/test_audit_agent_health.py`) for deterministic auditing of subagent breaker rates, cache integrity, truncation/rework signals, and percentile distributions (`--days`, `--since`, `--compare-since`, `--json`).
- Added universal drag-resizable side columns with `localStorage` browser cache persistence (`gui/src/components/ColumnResizeHandle.tsx`: `useResizableColumn` + `<ColumnResizeHandle />` with pointer capture, double-click default reset, keyboard `ArrowLeft`/`ArrowRight`/`Home`/`End`/`Enter` support, and responsive `--panel-width` CSS variables) across all 7 Control Panel side panels: Global `Sidebar.tsx` (`nexus_sidebar_width`), HITL Review Queue (`nexus_hitl_queue_width`), Chat Conversations (`nexus_chat_sidebar_width`), Brain Explorer (`nexus_vault_sidebar_width`), Audit Log Run List (`nexus_audit_sidebar_width`), Tools Portfolio Explorer (`nexus_tools_sidebar_width`), and Home `PinnedNotesReader.tsx` (`nexus_home_reader_width`).
- Added a unified sticky sub-toolbar and imperative hunk jumper (`↑ 1/N ↓`, `RenderedMarkdownDiffHandle`) in `gui/src/app/hitl/page.tsx` and `gui/src/components/RenderedMarkdownDiff.tsx`, alongside input-guarded keyboard triage shortcuts (`J`/`K` or `↓`/`↑` tickets, `N`/`P` hunks, `A` approve, `R` reject, `V` view cycle, `E` reasoning toggle, `[` queue rail toggle).
- Added safe non-delete batch approval (`Approve All (N)`) in `gui/src/app/hitl/page.tsx` that commits eligible pending edits sequentially in ascending ticket ID order, excludes destructive `delete` tickets for explicit review, and pauses automatically into the 3-way conflict view on HTTP 409 disk drift.
- Added compound copy + deep-link provenance pills in `gui/src/app/hitl/page.tsx` with URL query-param hydration in `gui/src/app/vault/page.tsx` (`?note=` with `Vault/` prefix normalization and parent folder sync), `gui/src/app/chat/page.tsx` (`?conv=`), and `gui/src/app/audit/page.tsx` (`?run=`).
- Added a live pending HITL count badge across expanded desktop, collapsed rail, and mobile bottom navigation in `gui/src/components/Sidebar.tsx`, synchronized in 0ms via `HITL_QUEUE_UPDATED_EVENT` (`gui/src/lib/api/hitl.ts`).
- Built a stdio-safe unified `FastMCP` server (`src/nexus/mcp/server.py`, registered as `nexus-mcp` in `pyproject.toml`) exposing the exact canonical `nexus.agent.graph.TOOLS` registry (`30` tools + `nexus://instructions/master` resource), with automatic `mcp_session` HITL/cache execution context, `stdout -> stderr` redirection on tool execution, and `NEXUS_STDIO_MCP=1` stderr Loguru routing (`src/nexus/core/logger.py`).
- Added Antigravity workspace plugin bundle `.agents/plugins/nexus/{plugin.json,mcp_config.json}` for zero-config local MCP registration.
- Promoted standalone capabilities into first-class typed `@tool` definitions in `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` (`src/nexus/agent/runtime.py`): `read_webpage`, `get_youtube_transcript` (auto-caching under `cache://youtube/<id>` via `fetch_youtube_transcript()`), `modify_emails`, `trash_emails`, `create_email_draft`, `render_resume_documents`, `ingest_phone_chat`, and `export_agent_conversation`.
- Added `tests/test_unified_mcp_and_tools.py` verifying 1:1 `TOOLS` vs. `FastMCP` parity, slimmed schema+description token footprint, `stdout` JSON-RPC safety, and all newly promoted tools.
- Pre-hash API key / Bearer token scrubber (`scrub_secrets`, `scrub_structure`) and deterministic `approx_token_count` (`ceil(chars / 4)`) helper in `src/nexus/core/secret_scrubber.py`.
- Content-addressed SHA-256 context manifest builders (`src/nexus/core/context_telemetry.py`) capturing full injected context across Head Agent `agent_start`, Subagent `agent_start` (post-hydration `# Pre-Hydrated Disk Context` + auto-discovered `Section Instructions.md`), and every wire-level `llm_call` turn.
- Unified SQLite tables in `src/nexus/core/chats_db.py` (`trace_blobs`, `runs`, `trace_events`, `run_blob_refs`, `upload_refs`, `thread_messages`, `schema_migrations`, `PRAGMA foreign_keys = ON`) plus deterministic reference-counted GC (`gc_unreferenced_telemetry`) and one-time legacy importer (`migrate_legacy_telemetry_if_needed`).
- FastAPI lazy blob endpoints `GET /api/agents/trace-blobs/{blob_hash}` and `POST /api/agents/trace-blobs/batch` in `src/nexus/api/routers/agents.py`.
- Folded, lazy-loaded `ContextManifestInspector` (with `Summon Full Context` + `Copy Full Context` and `X chars · ~Y tok` estimates across all character-count displays) in `gui/src/components/AgentTraceVisualizer.tsx`, `gui/src/lib/api/agents.ts`, and `gui/src/app/audit/page.tsx`.
- Global `tests/conftest.py` SQLite isolation and `tests/test_unified_telemetry_and_context.py` regression suite.
- Wired `run_id` end-to-end into HITL provenance (`transactions`, `hitl_outcomes`, and `get_recent_revisions()` in `src/nexus/core/hitl_queue.py`, `set_hitl_execution_context()` in `src/nexus/agent/api.py` and `src/nexus/agent/graph.py`, `/api/hitl` schemas in `src/nexus/api/routers/hitl.py`, `gui/src/lib/api/hitl.ts`, and `gui/src/app/hitl/page.tsx`) so HITL tickets link directly to their exact turn (`Run ID: #<run_id>`).
- Stamped a shared `llm_call_id` (`llm_<8-hex>`) across each LLM round-trip (`llm_call` -> token `info` -> `llm_thinking` -> `llm_response`) in `src/nexus/agent/graph.py`, `src/nexus/agent/subagent.py`, and `src/nexus/agent/runtime.py`, and surfaced compact click-to-copy `llm:<id>` and `evt:<id>` chips in `gui/src/components/AgentTraceVisualizer.tsx` (and Subagent Swarm thinking cards in `gui/src/app/audit/page.tsx`).
- Extracted `copyTextToClipboard` to `gui/src/lib/clipboard.ts` (re-exported from `gui/src/components/chat/types.ts`) so trace and chat components share it without circular imports.
- Added Node.js regression suite `tests/test_hitl_id_labels.js` plus pytest coverage in `tests/test_hitl_commit.py` (`test_run_id_propagation_across_hitl_transactions_revisions_and_outcomes`) and `tests/test_agent_tracking_and_graph.py` (`test_log_token_usage_and_call_nexus_llm_share_llm_call_id`).
- Added provider-independent `"ultralow"` capability tier (`NEXUS_MODEL_ULTRALOW`, defaulting to `claude-haiku-5-5` with automatic API-key fallback across Anthropic, OpenAI, and Gemini) in `src/nexus/core/config.py`, `constants.py`, `cost.py`, and `src/nexus/agent/subagent.py` so the Orchestrator can opt into ~$0.10/$0.50 workers for high-volume email, webpage, and tab summarization while keeping `"low"` as the safe subagent default.
- Extended `@tool modify_file` (`src/nexus/shared_tools/shared.py`, `vault_reader.py`) with atomic multi-hunk `edits=[{"target", "replacement"}, ...]`, disambiguated hierarchical `section_heading="# Parent > ## Child"` (`section_mode="append" | "replace"`), and deterministic `[[Wiki-Link]]` verification warnings on staged writes (`modify_file` & `create_file`).
- Added `:1-60`, `:head:N`, and `:tail:N` (including combined `:1-60,tail:40`) line-slice syntax to `spawn_subagent(context_files=[...])`, SHA-256 short-circuiting for redundant full-file `read_file` calls on already pre-hydrated notes, single-file `L<n>` line-grep support in `search_vault` / `vault_reader.search_within`, and lean Vault-only subagent capability profiles (`vault_readonly` with 4 tools, `vault_drafter` with 8 tools).
- Completed Roadmap `C5` unbounded `read_file` protection (`nexus_read_file_default_max_lines = 250`, `nexus_read_file_default_max_chars = 14_000` across both disk and HITL-staged overlays), surfacing YAML frontmatter `[Description: ...]` on unbounded reads and appending a compact line-numbered `[Section Outline]` footer whenever truncated.

### Changed
- Bumped Nexus Browser Bridge extension (`manifest.json`, `background.js`, `popup.html`) and `EXPECTED_BRIDGE_VERSION` (`browser_bridge.py`) from `1.2.0` to `1.3.0`.
- Updated `tests/test_unified_mcp_and_tools.py` (`35` core / `36` total tools), `tests/test_unified_telemetry_and_context.py`, `src/nexus/mcp/server.py` instructions, `README.md`, and `AGENTS.md` to reflect Google Contacts support.
- **Symmetric Medium-Tier Routing, Per-Tier Timeouts, Subagent Clamp & Dec 1 Argon Cutover (`config.py`, `constants.py`, `cost.py`, `subagent.py`, `graph.py`, `scripts/audit_run_costs.py`, `gui/src/components/chat/types.ts`):** Set `gemini_model_medium = "gemini-4-hydrogen"` and `nexus_primary_tier = "medium"`, split per-tier timeouts (`ai_timeout_strong = 180` / `1` retry vs. `ai_timeout_default = 60` / `2` retries), clamped `spawn_subagent` `"strong"` requests to `"low"` unless `NEXUS_ALLOW_STRONG_SUBAGENTS=true`, defaulted `LANGCHAIN_TRACING_V2=false`, and added date-aware `2026-12-01` Gemini 4 Argon rate cutover (`$4/$0.20/$20`) while preserving historical pre-Dec-1 audit pricing.
- **Documentation & Tests:** Synced `README.md` and added `tests/test_api_security.py` plus coverage in `tests/test_model_config_and_resilience.py`, `tests/test_cost_tracking.py`, and `tests/test_chat_model_memory.js`.
- Updated `src/nexus/mcp/server.py`, `src/nexus/adapters/bridge.py`, `AGENTS.md`, and `README.md` to include `archive_vault_asset` as the governed Vault binary archival surface.
- Updated `TraceStepCard` so `tool_result` and `tool_error` step headers display the full argument signature inherited from their paired `tool_call` instead of empty parentheses.
- Added compact `#shortCallId` badges to tool execution cards in the Subagent Swarm tab of `gui/src/app/audit/page.tsx`.
- **Proactive Milestone Commit & Push Policy (`AGENTS.md`, `.agents/skills/conventional_commits/SKILL.md`):** Added an explicit standing mandate requiring Builder agents to stage only their own explicit file paths (`git add <paths>`—never `git add -A` / `git add .` on a shared tree), commit atomically, and `git push` automatically once a milestone is verified (tests green, docs/changeset synced, any live check confirmed).
- **Nexus Plugin Metadata & Hooks (`.agents/plugins/nexus/plugin.json`, `hooks.json`):** Added `displayName`/`description` metadata and switched Antigravity hook commands to absolute `.venv\Scripts\python.exe` paths.
- **Root Git Hygiene & Governance:** Removed stray root `=` file, re-ignored `Vault/.obsidian/`, `Vault/.trash/`, and `Vault/**/Staging_Exports/` in root `.gitignore` so nested `!.gitignore` rules cannot leak into root Git, updated `AGENTS.md` / `conventional_commits` / `maintain_project_docs` / `README.md`, and suppressed boilerplate untouched-working-tree disclaimers when files do not conflict.
- **Modularization & Agent Routing (`browser_extension/`, `browser_formatters.py`, `shared.py`, `AGENTS.md`):**
  - Split `background.js` into modular extension scripts (`dom_extractor.js`, `tab_actions.js`, `form_filler.js`) loaded via `importScripts`, and extracted Python Markdown formatters and drift tracking into `src/nexus/shared_tools/browser_formatters.py`.
  - Documented parallel `Promise.all` multi-tab fan-out (`open_browser_tabs` + batch `read_browser_tabs` + `close_browser_tabs`) in `@tool` and Python docstrings.
  - Clarified in `AGENTS.md` to prefer `nexus` MCP Browser Bridge tools first over Antigravity's built-in `browser` subagent (which requires `DevToolsActivePort` remote debugging).
- **External Agent Adapter Parity (`src/nexus/core/trace.py`, `src/nexus/agent/subagent.py`, `src/nexus/core/conversation_cache.py`):**
  - Routed `AgentTracer._print()` directly to `sys.stderr` when `NEXUS_STDIO_MCP=1` so concurrent MCP tool/subagent calls never write trace output onto `stdio` JSON-RPC `stdout`.
  - Propagated `"External Agent"` / `"external:<harness>:<subagent-id>"` provenance into `spawn_subagent` contexts invoked under an External Agent MCP session.
  - Updated `conversation_cache.get_active_conversation_id()` to check `resolve_active_external_session()` before falling back to `"nexus_primary"`, unifying standalone CLI `browser_bridge` captures with the active External Agent `cache://tab/...` scope.
- Preserved backwards-compatible top-level `/api/browser/status` keys (`mode`, `metadata`, `extension_dir`), single-profile fast paths, loopback-only TCP guards, Bearer/WS auth, and no-submit/sensitive-field blocks while upgrading Nexus Browser Bridge from `v1.4.3` to `v1.5.0`.
- Bumped Nexus Browser Bridge extension and expected protocol version from `1.5.0` to `1.6.0` across `manifest.json`, `background.js`, and `browser_bridge.py`.
- Bumped Nexus Browser Bridge extension (`manifest.json`, `background.js`) and `EXPECTED_BRIDGE_VERSION` (`browser_bridge.py`) to `1.7.0` (no new Chrome permissions requested).
- Updated `tests/test_browser_extension_dom.js` (Test 28 covering all 4 upgrades + negative safety guards + isolated VM serialization + SW PDF fallback) and `tests/test_browser_bridge.py` (`test_v17_pdf_staging_embedded_docs_and_submit_search_forwarding`).
- **Rich `contenteditable` Editing Pipeline (`form_filler.js` `v1.7.1` → `v1.7.2`):** Upgraded Fill Path E to match `contenteditable="true"`, `""`, and `"plaintext-only"`, focusing the control first (emitting composed `focusin` if focus didn't attach on backgrounded tabs), selecting all contents via `Range`/`Selection`, and using `document.execCommand("insertText" | "delete")` (falling back to `beforeinput` + `textContent` when unavailable). Always dispatches bubbling, shadow-crossing `InputEvent("input")`, benign non-Enter `KeyboardEvent("keyup", { key: "Unidentified" })`, and composed `Event("change")` with zero `Enter`/`keydown` keystrokes so editor frameworks (e.g. Angular / Google Messages for Web) sync internal draft models cleanly.
- **Focus-Transfer Blur on SPA Clicks (`tab_actions.js` `v1.7.1` → `v1.7.2`):** Before `target.click()`, blurs a currently focused editable field (`INPUT`, `TEXTAREA`, or `contenteditable`) when clicking outside it (skipping `role="option"`/`role="menuitem"` so autocomplete popovers remain open), replicating native mouse `mousedown` focus transfer so SPAs flush unsent drafts before tearing down compose components.
- **Formatter Diagnostics (`browser_formatters.py`):** Surfaced `*(via \`<fill_method>\`)*` on filled outcomes when `fill_method` is reported.
- Bumped Nexus Browser Bridge extension (`manifest.json`, `background.js`) and `EXPECTED_BRIDGE_VERSION` (`browser_bridge.py`) to `1.7.2`.
- Added Node Test 29 in `tests/test_browser_extension_dom.js` covering `execCommand` insert/delete, `focusin`/`InputEvent`/`keyup`/`change` sync, `InputEvent` fallback, focus-transfer `blur` ordering, `role="option"` skip, and isolated VM serialization; updated version checks and `fill_method` formatter test in `tests/test_browser_bridge.py` and `README.md`.
- **ARIA Grid / Table & Row GFM Serialization (`dom_extractor.js`):** Serialized non-native ARIA `role="table"|"grid"|"treegrid"` containers (and standalone `role="row"` elements outside grids) into aligned GFM Markdown tables so `text_filter` table slicing preserves headers.
- **Google Messages Sidebar Cap (`dom_extractor.js`, `manifest.json`, `background.js`, `browser_bridge.py`):** Raised `extractConversationSidebarMarkdown` cap from `50` to `200` conversations and reported total visible count when capped (`(200 of N visible; capped at 200)`), bumping extension/bridge version to `1.7.3`.
- **LinkedIn SDUI Loader & Scroll Hardening (`tab_actions.js`):** Added `linkedin_hydrating` skeleton/loader detection in `checkSpaDomReadyInFrame()` and skipped narrow chrome/overlay scrollers in `scrollTabViewportInFrame()` with automatic pass-1 fallback to `document.scrollingElement`.
- Preserved exact 40-tool parity (`CORE_TOOLS == 39`, `TOOLS == 40`) and `< 20,000`-char description budget by extending existing `read_browser_tabs`, `fill_browser_form`, and `run_browser_task` schemas.
- Added `<slot>` projection support (`assignedNodes({ flatten: true })`) to `extractControlLabel`, Shadow DOM piercing to `resolveTableRowToggle`, and custom-element fallback with composed anti-wrapper checks to `classifyInteractiveElement`.
- Raised the non-`http(s)` SPA anchor label cap from `80` to `120` chars, added `#`/`javascript:` and shadow-host pointer action signals, and bounded non-chrome SPA body anchor refs under `MAX_BODY_LINK_REFS` (`80`/frame).
- Bumped Nexus Browser Bridge to `v1.9.3` across `manifest.json`, `background.js`, `browser_bridge.py`, `README.md`, and test suites.
- Bumped Chrome Extension `BRIDGE_VERSION`, `manifest.json`, and `EXPECTED_BRIDGE_VERSION` to `1.8.0`.
- Slimmed browser & `spawn_conversation` `@tool` docstrings so all `41` unified `TOOLS` (`40` `CORE_TOOLS` + `spawn_subagent`, 1:1 `FastMCP` parity) remain under `<20,000` description chars (`18,802` chars).
- Raised `run_browser_task` / `execute_browser_task` relay budgets from `3 × 6` (`28,000` input tokens) to `4 × 15` (clamps `1-8` relays, `2-30` steps/relay, `65,000` input tokens) so standard browser workflows complete within Leg 1 without mid-flow context wipes.
- Bumped Chrome Browser Bridge version to `1.8.2` across `manifest.json`, `background.js`, and `browser_bridge.py`.
- Enforced `EngineSettings` default unbounded-read line/char ceilings (`250` lines / `14,000` chars + `[Section Outline]`) on `_format_cached_capture_for_read()` for `read_file("cache://...")` while preserving `apply_default_cap=False` full pre-hydration in `hydrate_subagent_context_files`.
- Clean up assistant message header pills in `gui/src/components/chat/ChatMessageItem.tsx`: hide the redundant default `"Head Agent"` badge and legacy `confidence` (`100%`) percentage on regular chat turns (while preserving synthetic `branch_context` / `branch_merge` badges), and replace the emoji-prefixed slug model pill with a clean uppercase, no-emoji badge powered by `formatModelBadgeLabel` in `gui/src/components/chat/types.ts`.
- Add lean soft-archive conversation segregation across `chats.db`, FastAPI `/api/agents/ask/conversations`, and the Chat UI (`Active` / `Archived` sidebar tabs, Archive/Unarchive menus, archived indicator banner, and automatic unarchiving when sending a new user message).
- **Cross-Process Instruction & MCP Provenance Sync (`src/nexus/core/instruction_guard.py`, `src/nexus/mcp/server.py`, `AGENTS.md`, `tests/conftest.py`):** Synced external `Vault/` reads into `instruction_guard`, updated `FastMCP` session resolution to honor active external session cursors with `"External Agent"` default role, isolated `hitl.db` in pytest fixtures, and updated `AGENTS.md` for native reads + MCP-staged `Vault/` writes.
- Fix broken list rendering in user chat message bubbles caused by `className="whitespace-pre-wrap"` in `gui/src/components/chat/ChatMessageItem.tsx` (replacing CSS `pre-wrap` with AST-level `remarkSoftBreaks` via `preserveLineBreaks={true}` in `gui/src/components/MarkdownMessage.tsx`), and polish `<ul>`/`<ol>`/`<li>` typography (normal list body weight with tabular-num markers, `start` forwarding, nested marker hierarchy, `first:mt-0`/`last:mb-0`, `[&>p+p]:mt-2`, and `<br />` copy-serialization cleanup).
- Documented explicit RTSS + recommended next-step task queueing and `<10 KB` MCP/shell inline output ceilings (`read_browser_tabs`, `fetch_emails`, `read_file("cache://...")`) in `AGENTS.md`.
- Fix live status model label (`Routing query with ...`) mislabeling Anthropic turns (`Claude Haiku 5.5` shown as `Gemini 3.8 Flash`, `Claude Opus 5.5` shown as `Gemini 4 Argon`) due to single-pass `m.id === activeRunModel.tier` collisions in `gui/src/app/chat/page.tsx`. Added name-first `resolveModelOption` and `resolveLiveModelLabel` helpers in `gui/src/components/chat/types.ts` and wired them across `liveStatusModelLabel`, `onDone`, and `onError` in `ChatPage`.
- Fix KaTeX inline-math `\$` truncation (e.g. `$\ge\$160\text{k}$`) by rewriting inner escaped dollars to `{\char36}` and skipping inline-code spans during math/prose preprocessing, and fix GFM task-list items (`li.task-list-item`) splitting inline text, code badges, and wiki-links into side-by-side flex columns by using `relative` list items with `absolute` gutter checkboxes in `gui/src/components/MarkdownMessage.tsx` (plus `min-w-0` on `PinnedNotesReader.tsx`).
- Defaulted non-root subfolder scans in `@tool get_directory_structure` (`src/nexus/shared_tools/shared.py`) to `max_depth=2` (with an optional `max_depth` parameter so callers can still request `max_depth=3+` when needed), collapsing deep `Archive/` subtrees inline to reduce directory-listing context bloat.
- Strengthened `Vault/Orchestrator Instructions.md` and `spawn_subagent` (`src/nexus/agent/subagent.py`) guidance to pass sliced `context_files` (`:1-90` or `:1-60,tail:40`) for large living trackers and chronological logs.
- Fix inconsistent YAML frontmatter display across Vault notes by serving raw untruncated note text (without LLM `--- File: ... ---` / `[Description: ...]` wrappers or 250-line truncation, with UTF-8 BOM stripped) from `GET /api/vault/note` in `src/nexus/api/routers/vault.py`, and centralizing BOM/wrapper/frontmatter extraction (`splitNoteFrontmatter`) plus 0-indent YAML list support in `gui/src/components/NoteFrontmatter.tsx` across `PinnedNotesReader.tsx`, `PinnedNoteCard.tsx`, `PinnedCardGrid.tsx`, and `gui/src/app/vault/page.tsx`.
- Extended `180s` / `1`-retry reasoning timeout budgets (`constants.py`), `C3` subagent tier clamping (`subagent.py`), and cross-provider message provider inference (`sanitization.py`) to cover `"ultra"` models (`gemini-4-carbon`, `claude-fable-5-2`, `gpt-6-astra`, `gpt-6-luna`).
- Switched `transcribe_media.py` default fallback model to `gemini-3.5-flash-lite` and updated `scripts/audit_run_costs.py` model inference for the 4-tier catalog.
- **Two-Phase Default for `fetch_emails` (`src/nexus/shared_tools/shared.py`):** Changed `fetch_emails` to default `include_body: bool = False`, returning lightweight metadata and snippets (`id`, `account`, `thread_id`, `subject`, `sender`, `date`, `labels`, `snippet`) on search/sweep calls unless `include_body=True` or `message_ids=[...]` is passed.
- **Subagent Batching & Email Hygiene Protocol (`src/nexus/agent/graph.py`, `Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md`):** Updated `sub_sys_content` (preserving static KV-cache prefix) and Email Triage protocol to direct parallel tool batching, multi-keyword `search_vault(keywords=[...])`, file slicing, and two-phase `fetch_emails` scanning.
- Added `nexus_tts_model` (`gpt-4o-mini-tts`) and `nexus_tts_voice` (`coral`) to `EngineSettings` in `src/nexus/core/config.py`.
- Registered `tts_audio` in `MANAGED_CACHE_SUBDIRS` (`src/nexus/core/cache_gc.py`) for automatic 14-day TTL pruning.
- Added `"/api/tts/audio/"` to `QUERY_TOKEN_PREFIXES` (`src/nexus/api/security.py`) so native `<audio>` elements authenticate via `?token=` while `/api/tts/config`, `/prepare`, and `/prefetch` keep strict header auth.
- Preserve list markers, task checkboxes, and nested indentation when copying rendered markdown lists in `MarkdownMessage.tsx` (with unit tests in `tests/test_markdown_list_copy.js`), add floating Prev/Next turn navigation pills in `ChatMessageThread.tsx`, and add a floating "Top" scroll button in `audit/page.tsx` alongside color-coded trace event type badges in `AgentTraceVisualizer.tsx`.
- Converted `get_db_connection()` in `src/nexus/core/hitl_queue.py` to a `@contextmanager` (`with get_db_connection() as conn:`) and refactored all callers (`hitl_queue.py`, `telegram_bridge.py`, `tests/test_stop_and_revert.py`) to close SQLite handles deterministically on exceptions.
- Fixed double-quoted SQL literal `WHERE status = "pending"` in `get_pending_transactions()`.
- Standardized ID labels across Chat and Audit UIs: relabeled `Thread ID: #<msg_id>` to `Message ID: #<msg_id>` in `ChatMessageItem.tsx`, unified branched sidebar items under `Conv ID:` / `Parent Conv ID:` in `ChatSidebar.tsx`, and replaced `Thread ID:` with `Conv ID:` (plus `conversation_id` search support) in `gui/src/app/audit/page.tsx`.
- Updated `src/nexus/mcp/server.py` (`--worker` / `--no-reload` flags, automatic supervisor delegation on top-level `stdio` launches), `.agents/plugins/nexus/mcp_config.json` (launch `python -m nexus.mcp.supervisor`), `.agents/plugins/nexus/README.md`, and `README.md`.
- Stripped all 13 external side-effect and direct-disk/upload mutator tools (`create_calendar_event`, `update_calendar_event`, `delete_calendar_event`, `modify_emails`, `trash_emails`, `create_email_draft`, `send_telegram_notification`, `open_browser_tabs`, `fill_browser_form`, `transcribe_media`, `render_resume_documents`, `ingest_phone_chat`, `export_agent_conversation`) from subagent tool bindings.
- Updated `context_telemetry.py` and `README.md` to reflect modular `Master + Orchestrator` / `Master + Subagent` context manifests and capability-attenuated subagent bindings.
- Slimmed `src/nexus/agent/graph.py` to LangGraph `StateGraph` topology, `TOOLS` binding, `call_model`, `traced_tool_node`, and `route_after_agent`.
- Updated all production callers (`nexus/agent/__init__.py`, `nexus/agent/api.py`, `nexus/api/routers/agents.py`, `nexus/core/chat_branching.py`, `nexus/core/chat_titles.py`, `nexus/shared_tools/telegram_bridge.py`, `nexus/core/config.py`) and test imports/monkeypatches directly with no re-export shims.
- Added Roadmap `#45` `S5` OOXML decompression-bomb and XML/XXE defenses (`_validate_office_zip_archive`, `_read_zip_member_safe`, `_parse_xml_safe` using `defusedxml` with explicit `forbid_dtd`/`forbid_entities`/`forbid_external` plus pure-stdlib DTD/ENTITY fallback) across both Vault reads and Gmail attachment parsing.
- Generalized `.pdf`-only binary guards (`BINARY_DOCUMENT_EXTENSIONS`) across `vault_reader.py` and `shared.py` (including `search_within`, `read_vault_file_with_hitl_overlay`, `hydrate_subagent_context_files`, and pre-hydrated read deduplication).
- Surfaced explicit `text_truncated` / `read_full_hint` metadata on `fetch_emails` attachment previews exceeding `1,500` chars and explicit `[Truncated at 4,000 of ... chars]` markers in `cache://email/<id>` pointing to full `cache://email/<id>/att/<idx>` captures.
- Upgraded `src/nexus/shared_tools/transcribe_media.py` and `@tool transcribe_media` with local FFmpeg Ogg Opus audio pre-extraction, automatic 1-FPS visual proxy fallback for silent screen recordings, optional `include_visuals` `[Screen: ...]` annotations, multi-segment timestamp offset shifting, single-pass executive digest + verbatim split, `conversation_cache` (`cache://media/<slug>`) storage, YAML `description:` frontmatter, strict `VAULT_PATH` traversal rejection, and context-window-saving compact digest + timestamped line index returns (`full_transcript=False` default).
- Updated `read_file` tool docstring (`src/nexus/shared_tools/shared.py`) and `README.md` to document Pillar 4 on-read `Section Instructions.md` auto-injection across both in-process `NexusAgent` and external IDE/CLI harnesses.
- Upgraded `gmail_engine.create_draft()` (and CLI `--attach`) plus `@tool create_email_draft` with optional `attachments: list[str]` MIME attachment support enforcing file existence checks and Gmail's 25 MB cumulative raw size ceiling while preserving Nexus's draft-only external mail HITL boundary.
- Updated `README.md` tool counts (`36` → `38` total, `35` → `37` `CORE_TOOLS`) and added `pdf_engine.py` and `cache_gc.py` entries.
- Calibrate `resume_engine` print margins (`0.45in 0.5in`), line-height (`1.24` PDF / `1.15` DOCX), semantic Markdown selectors, bold `**Back to:**` header stripping, and `GOOD FIT` (`85–95%`) page-budget thresholds across `style.css`, `render.js`, and `render_docx.py` while pruning unused legacy CSS classes and broken `Resume - Master.md` defaults.
- Tightened `spawn_conversation` docstring (`src/nexus/shared_tools/shared.py`), `Vault/Orchestrator Instructions.md`, and `Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md` to sync already-known Vault state before seed-and-wait spawning, serialize dependent dashboard writes after subagent completion, and preserve introduced/CC'd contact details.
- Updated `AGENTS.md` and `.agents/skills/maintain_project_docs/SKILL.md` (alongside `Vault/6. Engineering/Section Instructions.md`) to instruct Builder agents to update existing `Vault/6. Engineering/6.2. Library & Learning/` concept notes—or initialize and cross-link a new `Concept - <Topic>.md` note—when engineering changes warrant documentation.
- Added flush-right alignment for trailing pipe-delimited dates on `<h3>` and `<h4>` headings in `src/nexus/shared_tools/resume_engine/` (`render.js` + `style.css` CSS flexbox split headers for PDF, and `render_docx.py` right-aligned tab stops at 7.5 in for DOCX) with unit and render tests in `tests/test_resume_engine_api.py`.
- Removed standing Socratic walkthrough and session transcript archival triggers from `AGENTS.md` and `README.md` (passive educational code commenting in `.agents/rules/code_commenting_standards.md` remains active).
- Reversed the HITL review queue order to oldest-first (FIFO) in `get_pending_transactions()` (`ORDER BY created_at ASC, id ASC`), `/api/hitl/pending`, and the HITL GUI Review Queue so reviewers process pending edits chronologically with deterministic same-second tie-breaking.
- Added structural row-by-row and cell-by-cell GFM table diffing (`splitGfmTableRow`, `parseGfmTable`, `computeTableRowSimilarity`, `diffGfmTables`, `foldUnchangedTableRows`, and `hasFoldableDiffContext`) to `gui/src/lib/markdownDiff.ts`.
- Added `InlineModifiedTableBlock` and `TableCellMarkdown` to `gui/src/components/RenderedMarkdownDiff.tsx`, rendering removed/added rows as isolated rose/emerald table rows, confining inline word diffing strictly within individual modified cells, tagging changed `<tr>` elements for accurate `DiffOverviewRuler` ticks, and folding long runs of unchanged table rows (integrated with the unified sticky toolbar's `Full context` toggle in `gui/src/app/hitl/page.tsx`).
- Extended `tests/test_markdown_diff.js` with regression coverage for GFM table row/cell parsing, `#2223` Citi row deletion and Justin Rebollo row edit isolation, same-date replacement non-collision, 2-column key/value pairing, large-table row folding, header/column changes, and component wiring invariants.
- Scoped `inherit_captures()` (`src/nexus/core/conversation_cache.py`) with optional `cache_keys` filtering so `spawn_conversation` inherits zero captures by default unless explicitly passed in `cache_keys` or referenced via `cache://...` / `{{cache:...}}` in `context_brief` (while `fork_conversation` retains full silent capture inheritance).
- Replaced the verbose `format_captures_manifest()` tutorial dump on `spawn_seeded_conversation()` briefs with a lean `### 📦 Attached Captures (N)` summary emitted only when captures are attached, and warned only on missing explicit `cache_keys`.
- Synced `Vault/Master Instructions.md`, `Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md`, `README.md`, engineering governance logs, and `tests/test_conversation_cache.py`.
- Locked the HITL review surface (`gui/src/app/hitl/page.tsx`) unconditionally to single-window unified diff mode (`renderSideBySide: false`) across all desktop and mobile viewports—eliminating side-by-side split panes—with `✨ Rendered Diff` as the default review tab alongside `📝 Raw Unified Diff` and `👁️ Preview Result` (now rendering frontmatter via `<NoteFrontmatter />`).
- Raised `subagent_max_turns` from `12` to `25` and replaced `subagent_max_input_tokens = 400_000` with `subagent_max_uncached_input_tokens = 450_000` in `src/nexus/core/config.py` (`EngineSettings`, overridable via `.env`), gating subagent token budgets on uncached prompt tokens (`input_tokens - cached_tokens`) rather than penalizing KV-cached turns and `context_files` pre-hydration.
- Updated `tests/test_agent_tracking_and_graph.py` to cover uncached token budgeting, soft-landing prefix stability, cache-preserving synthesis, stubborn-model fallback, and `run_logger.log_run()` compatibility.
- Overhauled vertical and horizontal layout density in `gui/src/app/hitl/page.tsx` and `gui/src/components/RenderedMarkdownDiff.tsx`: compacted the detail header, converted Agent Reasoning into a single-row inline summary banner (`line-clamp-1` expanding on click), hid unchanged YAML frontmatter in `Rendered Diff` by default behind an on-demand `🏷️ FM` toggle, tightened default folded context to `1` block around edits, compacted Review Queue cards to 3 lines (`defaultWidth: 288px`) with `localStorage` collapse persistence, and tightened viewport/article padding.
- Consolidated `ChatSidebar.tsx`'s bespoke 79-line inline pointer-resize implementation onto the shared `ColumnResizeHandle` component while preserving existing `CHAT_SIDEBAR_WIDTH_KEY` (`nexus_chat_sidebar_width`) storage values.
- Clarified IDE vs. `nexus` FastMCP tool-routing boundaries in `AGENTS.md` and `FastMCP("nexus", instructions=...)` (`src/nexus/mcp/server.py`) across both Resident and Builder IDE sessions: native IDE file tools handle local `Vault/` and codebase read/edit/write operations (avoiding MCP ~4 KB inline truncation spills, `hitl.db`-vs-disk split-brain, and duplicate `instruction_guard` retries), while `nexus` MCP handles `search_vault`, `get_recent_modifications`, `cache://` handles, and external Nexus integrations.
- Added `NEXUS_CONVERSATION_ID` session scoping fallback (defaulting to `"mcp_session"`) in `src/nexus/mcp/server.py`.
- Capped `spawn_seeded_conversation()` (`src/nexus/core/chat_branching.py`) `target_section` directory snapshots to `max_depth=2` and `max_files_per_dir=15` via an opt-in tail-preserving file cap in `get_directory_tree()` (`src/nexus/shared_tools/vault_reader.py`), preventing 10K+ char historical `Archive/` and `Saved Job Listings/` dumps in seeded `branch_context` messages.
- Unified `read_browser_tabs` / `read_tabs` / `BrowserReadRequest` default `max_chars` to `35000` across `src/nexus/shared_tools/shared.py`, `src/nexus/shared_tools/browser_bridge.py`, and `src/nexus/api/routers/browser.py` so 30K-char job feeds capture in one pass without truncation retry turns.
- Slimmed `@tool` docstrings across `src/nexus/shared_tools/shared.py` and `src/nexus/agent/subagent.py` (while preserving all `#` educational comments), reducing schema+description size across all 30 unified tools below the legacy 23-tool prompt budget.
- Updated `AGENTS.md`, `Vault/Master Instructions.md`, `README.md`, `Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md`, `Vault/2. Health/Section Instructions.md`, `Vault/3. Operations/3.1. Career Strategy & Revenue/Section Instructions.md`, and Engineering documentation to reflect the single unified tool surface and native IDE vs. `nexus` MCP split.
- Updated `gui/src/app/chat/page.tsx` mid-turn capture badge refresh triggers to watch `get_youtube_transcript` in place of `run_shared_tool_cli`.
- Replaced LangGraph's `memory.sqlite` (`SqliteSaver`) and per-turn `logs/runs/*.json` dumps with canonical lossless `thread_messages` persistence and live incremental `trace_events` streaming in `src/nexus/agent/graph.py`, `src/nexus/agent/api.py`, `src/nexus/core/chat_branching.py`, `src/nexus/core/trace.py`, and `src/nexus/core/run_logger.py`.
- Updated `scripts/audit_agent_health.py` and `scripts/audit_run_costs.py` to query SQLite `chats.db` by default (preserving optional `--runs-dir` override for external JSON directories).
- Unified conversation, thread, and agent provenance labels across `/hitl`, `/chat`, and `/audit`:
  - Extended shared `formatShortId` in `gui/src/components/chat/types.ts` to preserve `:<suffix>` segments and removed the duplicate local `formatShortId` from `gui/src/app/hitl/page.tsx`.
  - Added `gui/src/lib/hitlLabels.ts` (`resolveHitlProvenance`, `formatHitlAgentRole`) to suppress redundant `Thread ID` pills when `thread_id === conversation_id` or `<conversation_id>:<agent_id>`, normalize legacy `"Commander"` / `"nexus_agent"` labels to `"Head Agent"`, replace the redundant `Agent ID:` pill on `/hitl` with a role hover tooltip, and standardize clickable `Conv ID:`, `Run ID:`, and distinct-only `Thread ID:` header pills.
  - Updated Audit sidebar cards (`gui/src/app/audit/page.tsx`) to `Conv ID: <shortId>`, replaced remaining `"thread"` UI strings in `ChatSidebar.tsx`, `BranchLineageBar.tsx`, `ChatInputBar.tsx`, and `MessageBranchTrigger.tsx`, and updated backend `"Commander"` defaults in `graph.py`, `api.py`, and `hitl_queue.py` to `"Head Agent"`.
- **Gemini Medium Tier Upgrade (`gemini-4-hydrogen` → `gemini-helium`):** Switched `gemini_model_medium`, `TIER_FALLBACK_PRICING["medium"]`, the active Next.js Chat UI catalog (`FALLBACK_MODELS`, `ModelOption`, `ChatPage`, `ChatInputBar`), and `get_available_models()` to Google's `gemini-helium` (`$1.50` input / `$0.075` cached [95% implicit discount] / `$7.50` output per 1M tokens, flat across the 1M unified context window, >40% fewer output tokens per task).
- **Backward Compatibility & Legacy Audit Integrity:** Added `gemini-helium` / `gemini-4-helium` / `helium` routing and pricing resolution across `constants.py`, `cost.py`, `sanitization.py`, `scripts/audit_run_costs.py`, and `gui/src/components/chat/types.ts` (including flat >128k step-up exemption) while retaining `gemini-4-hydrogen` pricing, audit inference, explicit override routing, and `LEGACY_MODEL_LABELS` formatting for historical records.
- **Test & Docs Sync:** Updated `tests/test_model_config_and_resilience.py`, `tests/test_cost_tracking.py`, `tests/test_chat_model_memory.js`, `README.md`, and engine/GUI comments (`graph.py`, `runtime.py`, `subagent.py`, `api/routers/agents.py`, `telegram_bridge.py`).
- Upgraded Nexus's Gemini `strong` tier (`EngineSettings.gemini_model_strong`, `1× Boost` escalation, Telegram `/strong` / `/neon` routing, and Chat UI `FALLBACK_MODELS`) from `gemini-4-argon` to `gemini-4-neon` (`$3.00` input / `$0.15` cached / `$15.00` output per 1M tokens, flat across its 1M unified context window).
- Added `gemini-4-neon` pricing, fuzzy family resolution, and `>128k` step-up exemption in `src/nexus/core/cost.py`, narrowed the `2026-12-01` Argon promotional pricing cutover strictly to `gemini-4-argon` so generic `tier="strong"` lookups resolve to Neon, and added `gemini-4-neon` provider/model resolution across `src/nexus/core/constants.py`, `src/nexus/agent/sanitization.py`, and `scripts/audit_run_costs.py`.
- Updated `gui/src/components/chat/types.ts` to replace the Strong fallback option with `Gemini 4 Neon`, migrate retired `"gemini-4-argon"` selections to `"strong"`, preserve `"GEMINI 4 ARGON"` badge formatting via `LEGACY_MODEL_LABELS`, and restrict legacy Argon rate fallback calculations to explicit `argon` traces.
- Preserved `gemini-4-argon` pricing tables, date-aware `as_of` cutover tests, and legacy badge labels for retrospective cost audits and historical chat threads.
- Replaced the hair-trigger `>2` file-read and `>1` file-mutation subagent triggers in `Vault/Orchestrator Instructions.md` (and removed the vestigial `>2-file` directive from `read_file`'s docstring) so focused few-note Vault workflows stay inside the Orchestrator's warm KV-cached context window while complex multi-note/external sweeps use single-wave subagents.
- Scoped automatic `Section Instructions.md` discovery in `spawn_subagent` strictly to drafter profiles (`drafter`, `vault_drafter`) so read-only lookup and extraction workers avoid unneeded governance prompt bloat.

### Fixed
- Renamed `tier_Wait_labels` typo to `tier_labels` in `src/nexus/core/constants.py`.
- Wired `ExpandablePromptText` into `/audit` Run Header Banners (`gui/src/app/audit/page.tsx`) and delegated relay/subagent goal cards (`gui/src/components/audit/AuditStoryTimeline.tsx`), and added text-selection / keyboard-target guards on the collapsible run banner.
- Added hover `title` tooltips for truncated conversation headers in `/audit` (`gui/src/app/audit/page.tsx`) and sidebar thread titles (`gui/src/components/audit/AuditRunSidebar.tsx`).
- **Cooperative Tool-Batch Timeout Cancellation (`src/nexus/agent/runtime.py`, `src/nexus/agent/subagent.py`, `src/nexus/agent/browser_worker.py`):** Added `_current_tool_batch_cancel_event` (`ContextVar[Optional[threading.Event]]`) and `is_tool_batch_cancelled()` so timed-out `_invoke_tool_node_resilient` worker threads abort immediately instead of spawning zombie relay legs against closed tabs.
- **Misleading Relay Leg Counts & Agent Outcome Badges (`gui/src/lib/browserAudit.ts`, `BrowserAuditReplay.tsx`, `AgentTraceVisualizer.tsx`, `auditStoryline.ts`):** Added `distinctRelayLegCount` (unique `(task_id, leg)` count immune to interleaved direct Head Agent tab reads) and replaced binary `DONE`/`ERROR` badges with truthful `recovered` (`Recovered (1 timeout)`), `handoff`, `blocked`, `timeout`, and `interrupted` states.
- **Occluded-Window Set-of-Mark Screenshot Hang (`browser_extension/tab_actions.js`, `background.js`):** Replaced the `requestAnimationFrame` settle inside `renderSetOfMarkOverlayInFrame` (which Chromium suspends indefinitely when Chrome is behind another window or minimized) with a synchronous `getBoundingClientRect()` layout flush + pure `setTimeout(45)` settle, and wrapped `captureTabScreenshotWithSoM` extension calls in bounded timeouts (`4s` overlay, `5s` capture, `2s` cleanup).
- **Connected FastAPI Timeout Masking (`src/nexus/shared_tools/browser_bridge.py`):** Separated the Phase 1 `/api/browser/status` probe from active RPC calls in `_dispatch_browser_command` so FastAPI timeouts and HTTP errors surface directly instead of falling through to standalone ephemeral WebSocket (`:8765`).
- Automatically keep the `/hitl` Review Queue, queue count badge, selected ticket state, and Recently Applied undo ledger in sync via 5-second visible-tab polling plus `visibilitychange`, `focus`, and `online` recovery without loading flicker or resetting the reviewer's active ticket.
- Coordinated `gui/src/components/Sidebar.tsx` to skip redundant background polling while `/hitl` is active and rely on 0ms `nexus:hitl-updated` broadcasts from `/hitl` (adding `visibilitychange` and `online` recovery off `/hitl`).
- Fixed `<li>` early return in `dom_extractor.js` `nodeToMarkdown` that prevented clickable pagination and menu `<li>` elements from receiving `data-nexus-ref` handles.
- Fixed nested ref corruption by using plain-text `extractControlLabel` instead of recursive `renderChildren()` inside interactive control and `<a>` label extraction.
- **Browser Bridge `v1.7.3` (`dom_extractor.js`):** Stopped `checkVisibility()` from pruning `display: contents` wrapper subtrees (such as Google Contacts `<c-wiz>` rows, CSS Grid/Subgrid wrappers, and SPA fragments) while keeping `hidden`, `aria-hidden="true"`, `display: none`, `visibility: hidden`, and `opacity: 0` elements filtered out.
- **Nexus Browser Bridge `v1.7.4` — SPA Background-Tab Hydration Recovery (`tab_actions.js`, `background.js`, `manifest.json`, `browser_bridge.py`):**
  - Expanded self-contained `checkSpaDomReadyInFrame()` to detect HiringCafe (`hiringcafe.com` / `hiring.cafe` loading shells, `"Loading your feed..."`/`…`, and sparse nav-only shells), Ashby `/application` (`jobs.ashbyhq.com/*/application` `"Fetching application form"`), active `[aria-busy="true"]` containers (skipping hidden nodes and tiny nested widgets on long hydrated pages), and generic short loading-shell placeholders.
  - Updated `handleReadTabs()` to wait for SPA hydration on `hiringcafe.com` and `jobs.ashbyhq.com/*/application` even when Chrome reports `status === "complete"`, and to perform a bounded settle retry whenever an initial read returns a short loading-shell placeholder (skipping selector misses).
  - Added per-window serialized (`withWindowFocusLock`) brief focus-and-restore hydration (`hydrateTabWithBriefFocus`) for throttled, unfocused, unpinned background SPA tabs: captures the window's prior active tab, activates the stuck tab with a bounded batch wall-clock budget (`18s`), and unconditionally restores focus in `finally` without disrupting pinned tabs, changing windows, or triggering clicks/submissions.
  - Bumped `BRIDGE_VERSION`, `EXPECTED_BRIDGE_VERSION`, and `manifest.json` version to `1.7.4`, with `hydration_outcome` diagnostics and unit tests across `tests/test_browser_extension_dom.js` (Test 31) and `tests/test_browser_bridge.py`.
- **Browser Bridge `v1.9.1` Closed Shadow DOM, Custom Hidden Checkboxes, `<body aria-hidden>` & Wizard Save Gating:**
  - Added `getOpenOrClosedShadowRoot()` (`chrome.dom.openOrClosedShadowRoot` with open-shadow fallback) across `dom_extractor.js`, `tab_actions.js`, and `form_filler.js`.
  - Expanded hidden-control rescue (`isAttachedHiddenInputControl`) to enabled visually hidden `checkbox`/`radio` inputs with label/wrapper fallbacks, fixed the Shadow DOM mutual-recursion loop by using a non-recursive disabled check and invoking rescue only when self-visibility fails, and exempted `HTML`/`BODY` from `aria-hidden="true"` blackouts.
  - Extended `allow_save` gating to `Continue`/`Next` wizard buttons while keeping OAuth `Continue with ...` / `Sign in` / `Log in` permanently hard-blocked (exempting safe `<form method="get">` filter submits).
  - Added internal-only `allow_remove_item` (`browser_bridge.read_tabs`, `--allow-remove-item`, `POST /api/browser/read`; not exposed on LLM `@tool` schemas) for scoped card/row cleanup while blocking account/profile/repo/inbox/all deletions.
  - Added React `_valueTracker` reset + `blur`/`focusout` dispatch on non-combobox text/textarea fills and fixed the pre-existing `config=None` lambda signature in `tests/test_browser_worker.py`.
  - Verified live auto-reload (`v1.9.0` → `v1.9.1` via `--reload-ext`), Node DOM tests (36 groups green), and `56/56` pytest tests.
- **Browser Bridge `v1.9.2` — Background-Tab Modal Unfreeze (`focus_tab`):** Added `extractTabWithBriefFocus()` in `src/nexus/shared_tools/browser_extension/background.js` plus optional `focus_tab` / `--focus-tab` on `read_tabs` and `POST /api/browser/read` so unfocused, unpinned background tabs briefly activate during extraction (letting Chromium paint CSS modal fade-in transitions from `opacity: 0 -> 1`) and always restore the prior active tab in `finally`.
- **Browser Bridge `v1.9.2` — Autocomplete-Safe Blur & MAIN-World React `_valueTracker` Sync:** Updated `form_filler.js` to skip eager `blur()`/`focusout` on typeahead/autocomplete `<input>` controls (preventing premature popup closure), added explicit `blur_after_fill` (`--blur-after-fill` / `--no-blur`) overrides, and added a self-contained `world: "MAIN"` `syncFilledTextControlsInMainWorld()` pass so controlled React inputs see `_valueTracker` deltas.
- **Browser Bridge `v1.9.2` — Trash-Icon Scoped `Remove` Ref Parity (`allow_remove_item`):** Updated `dom_extractor.js` and `tab_actions.js` so internal-only `allow_remove_item=True` unlocks scoped form/card `Remove`/`Delete` buttons carrying decorative trash icons (`fa-trash`, `data-icon="trash"`) while expanding `HARD_BLOCKED_REMOVE_SCOPE_RE` to block `email`, `mail`, and `message` deletions alongside `account`/`profile`/`inbox`/`conversation`/`thread`/`all`.
- **Tests:** Added JS Test Group 37 (`37a`–`37d`) in `tests/test_browser_extension_dom.js` and `test_v192_focus_tab_and_blur_after_fill_forwarding` in `tests/test_browser_bridge.py`.
- Guarded `TABLE_CHEVRON_GLYPH_RE` in `dom_extractor.js` so signed currency/numeric cells (e.g., `−$350.00`, `-$100.00`, `+$50.00`, `-42.5`) no longer false-positive as expandable table row toggles, while keeping `▸`, `+ Expand`, and `− Section` working.
- Updated native `<table>` serialization in `dom_extractor.js` to isolate nested tables/rows across Shadow DOM and render `<td>` cells via `nodeToMarkdown` (keeping `<th>` and nested-table cells plain), preserving clickable `[ref=...]` handles on light-DOM anchors, SPA `javascript:`/`#` links, buttons, icon controls, and Shadow DOM widgets while keeping safety blocks active.
- Added `withdrawal` alongside `withdraw` in `BLOCKED_CLICK_RE`, `HARD_BLOCKED_CLICK_RE`, and `HARD_BLOCKED_NON_REMOVE_RE` across `dom_extractor.js` and `tab_actions.js` so bank withdrawal links stay hard-blocked.
- **Multi-Agent Tab Collision Handling:** Eliminated silent cross-agent target drift when two conversations operate on the same live SPA tab (e.g., Google Messages). Out-of-date or URL-mismatched refs fail closed with `status: "stale_ref"` before scrolling, blurring, clicking, hovering, filling, or uploading.
- **Audit & Formatter Alignment:** `browser_formatters.py`, `browser_audit.py`, and `browser_worker.py` now surface `stale_count` and mark `stale_ref` outcomes as `effective_ok=False` with `action_status="stale_ref"`.
- Preserved rendered Markdown and stamped `[ref=...]` handles on compact (`<200`-char) interactive pages in `dom_extractor.js` instead of overwriting them with raw `innerText`.
- SSR header-control hydration race in `checkSpaDomReadyInFrame` / `isLikelyLoadingShellResult` (`hiringcafe_hydrating_controls`) so unfocused HiringCafe search tabs wait for `<input>`/`[role="combobox"]` controls to mount before stamping pre-hydration refs.
- Hidden `search_trigger=BLOCKED` outcomes in `browser_worker.py` `state.draft_fills` and `state.action_log` (now surfaced explicitly alongside `search_blocked_count` in `browser_audit.py`).
- Bumped Chrome Browser Bridge version to `1.8.1` across `manifest.json`, `background.js`, and `browser_bridge.py`.
- Tightened `checkSpaDomReadyInFrame()` HiringCafe SSR header-control check from `input:not([type="hidden"])` to text/search/combobox inputs so saved-search `<input type="checkbox">` switches cannot falsely signal header hydration.
- Guarded `state.tab_snapshots` in `browser_worker.py` so `selector` / `text_filter` sliced reads do not overwrite full-page tab control snapshots.
- **Root Directory Tree Token Bomb (`get_directory_structure`):** Bounded root aliases (`""`, `"."`, `"/"`, `"Vault"`, `"Vault/"`) to depth 1 (`max_depth=1`) in `src/nexus/shared_tools/shared.py` so inspecting root notes no longer dumps every nested file across the Vault.
- **Literal `{{cache:...}}` Documentation Immunity (`_resolve_cache_placeholders`):** Ignored inline-backticked syntax examples (`` `{{cache:...}}` ``) and metasyntax placeholders (`...`, `<...>`, `*`) in `src/nexus/shared_tools/shared.py` while keeping strict fail-fast validation for missing active splice keys.
- **Fenced Code-Block False Hydration (`discover_section_instructions_for_subagent`):** Added `_strip_fenced_code_blocks()` in `src/nexus/core/instruction_guard.py` so pasted draft text inside `spawn_subagent(task_prompt=...)` no longer triggers spurious `Section Instructions.md` pre-hydration.
- **Subagent Batching & Photocopy Relay Guard (`subagent.py`, `Vault/Master Instructions.md`):** Updated `subagent_protocol` to batch independent `create_file`/`modify_file` calls in parallel and instructed the Commander not to relay already-drafted files through `spawn_subagent` when parallel `create_file` + `{{cache:chat/...}}` works directly.
- **Browser Worker Sandbox Redirects & URL Parsing (`src/nexus/agent/browser_worker.py`):** Stripped trailing prose punctuation (`.,;:!?`) from regex-extracted `goal` URLs, enforced `_VALID_HOSTNAME_RE` validation in `_extract_host_and_domain()`, and added `BrowserTaskSandbox.admit_redirect_origin()` so server-side HTTP redirects from `start_urls` or allowed `navigate_url` calls (e.g. `hiring.cafe` → `hiringcafe.com`) are admitted safely while keeping localhost/private-IP SSRF and untrusted click-only origins blocked.
- **Browser Worker Diagnostics, Pre-Hydration, Live Tab Snapshots & Batons (`src/nexus/agent/browser_worker.py`, `src/nexus/shared_tools/browser_audit.py`):** Computed `effective_ok` (`False` when `filled == 0` with blocked/not-found/skipped controls), surfaced exact per-ref block reasons and `submit_search` status (redacting blocked input values), skipped redundant post-fill verification screenshots when `filled == 0`, logged labeled `click`/`hover` controls and URLs, fixed an `UnboundLocalError` on explicit `complete_or_handoff(status="handoff")`, pre-hydrated the first opened `start_urls` tab into Leg 1, added `## Live Tab Snapshot` (URL + top inputs/links/buttons) for Legs `2..N`, added structured `PROGRESS:` / `NEXT:` baton deduplication plus an ephemeral final-step `record_finding` nudge, and tightened the worker system prompt.
- **Full-Page `cache_delta` Baseline Preservation (`src/nexus/shared_tools/browser_bridge.py`, `browser_formatters.py`, `gui/`):** Added bounded per-`(conversation_id, tab_id)` full-page baseline hashes (`_TAB_FULL_BASELINE_HASHES` / `reset_tab_full_baselines`) so `selector`/`text_filter` slices emit `"sliced"` (`Sliced view` / `✂️ Sliced` badge) without clobbering the tab's baseline, and SPA `pushState` URL changes emit `"changed"`/`"unchanged"` instead of resetting to `"initial"`.
- **Standalone MCP Run Persistence for `/audit` (`src/nexus/mcp/server.py`, `src/nexus/core/trace.py`):** Added `quiet: bool = False` to `AgentTracer` and wrapped `_AUDITED_MCP_TOOLS` (`run_browser_task`, `spawn_subagent`, `read_browser_tabs`, `fill_browser_form`, `open_browser_tabs`, `close_browser_tabs`) so standalone MCP calls record full `source="mcp"` run snapshots and `browser_summary` metrics in `logs/chats.db` with zero `stdout` output.
- **Calendar Multi-Day Date Delimiters (`src/nexus/shared_tools/calendar_engine.py`, `src/nexus/shared_tools/shared.py`):** Updated `format_events_as_markdown()` to group events by calendar date under explicit `#### Weekday, Mon DD (YYYY-MM-DD)` headings, sort all-day events above timed events per day without duplicate headers when Google API ordering interleaves them, annotate multi-day all-day spans (`All Day (through ...)`), annotate cross-midnight timed events, emit range titles in the `calendar_engine.py` CLI for `--days > 1`, and clamp negative `days_back` consistently in `get_calendar_schedule()`.
- Replaced `python -m nexus.core.engine_constitution` shell-stdout IDE boot loading in `AGENTS.md` (and synced `README.md`) with parallel native `read_file` reads of `Vault/Master Instructions.md` and `Vault/Orchestrator Instructions.md` so `<10 KB` IDE `run_command` middle-truncation no longer clips `Master` §§3–6 and `Orchestrator` §§1–2 (`Real-Time State Sync`).
- Fixed `build_subagent_summaries_from_events()` in `src/nexus/core/run_logger.py` aggregating multi-turn token counts before calling `calculate_token_cost()` / `calculate_cache_savings()`, which falsely triggered per-call context-window step-up multipliers (such as Claude Haiku 5.5's `>100k` 5x step-up across multi-turn subagents) and could misprice mid-run fallback models. Costs and cache savings now accumulate per LLM API call (using wire-time `cost_usd` when present or pricing each call's token counts individually).
- Isolated `tests/test_pdf_support.py` from live `Vault/` PDFs and live `hitl.db` using synthetic `tmp_path` fixtures (`tmp_path / "Vault"` for HITL commit/rollback) and removed the unused `resolve_vault_note_path` import.
- Aligned `vault_mutators` in `tests/test_unified_telemetry_and_context.py::test_modular_instructions_and_subagent_capability_profiles` with `SUBAGENT_TOOLS_DRAFTER` by including `archive_vault_asset`.
- Replaced the deprecated Pydantic V1 inner `class Config:` on `EngineSettings` (`src/nexus/core/config.py`) with `model_config = SettingsConfigDict(env_file=str(env_path), extra="ignore")`.
- Eliminated duplicate React key errors (`agent-nexus`, `leg-3-...`) in `/audit` `BrowserAuditReplay` by adding `groupKey` (for contiguous merging) and unique segment `id` suffixes (`--seg-N`) in `gui/src/lib/browserAudit.ts`.
- Suppressed unconditional KaTeX `No character metrics for ...` console warning spam for Unicode/emoji text via `rehypeKatexQuiet` in `gui/src/components/MarkdownMessage.tsx` and `gui/src/lib/rehypeInlineDiff.ts` while forwarding all other warnings untouched.
- Guarded the completed-turn `Revert turn` pill in `gui/src/components/chat/ChatMessageItem.tsx` with a 2-step inline `Confirm revert?` confirmation (4s auto-disarm, outside-click/Escape cancel) to prevent accidental single-click turn deletion while keeping active-stream `Stop & Revert` instant.
- Hard-reject mutually exclusive parameter combinations in `modify_file` (`section_heading` combined with `target` or `edits`, `edits` combined with top-level `target`/`replacement`, and `section_mode` without `section_heading`) and clarified the tool docstring so `section_mode="replace"` cannot silently overwrite an entire section when an agent also supplies `target`.
- Fixed `spawn_subagent` failing with `ValueError: Missing required config key 'N/A' for 'tools'.` when invoked directly over MCP outside a LangGraph `StateGraph` by injecting a default `langgraph.runtime.Runtime()` in `_ensure_tool_node_runtime_config()` inside `src/nexus/agent/runtime.py` whenever `__pregel_runtime` is absent.
- **Multi-Contributor HITL Provenance & Outcome Fan-Out (`src/nexus/core/hitl_queue.py`, `src/nexus/shared_tools/shared.py`, `src/nexus/api/routers/hitl.py`, `gui/`):** Added `contributors_json` tracking across cumulative stacked edits so every contributing conversation retains lineage, sees shared pending cards in `get_hitl_outcomes(scope="current", status="pending")`, displays a compact `+{N} conv` pill in `/hitl`, and receives its own `hitl_outcomes` notice on approve, reject, rebase, stale-base, conflict, and rollback (resolving ticket `#3269` where only the last editor was notified). Resolved rows compact away duplicate text snapshots while preserving contributor metadata for rollback fan-out.
- **Surgical Shared-Card Unstacking & Stacked Action Preservation (`src/nexus/core/hitl_queue.py`, `src/nexus/shared_tools/shared.py`):** `cancel_pending_transactions_for_conversation()` now unwinds trailing contributor edits directly or subtracts earlier non-overlapping edits via 3-way diff3 merge instead of wiping sibling conversations' staged edits (cancelling and notifying survivors only on overlaps/non-unstackable actions). Stacking `modify_file` onto a pending `move_file` preserves `action_type="move"`, stacking `delete_file` clears stale `destination_file`, `modify_file` refuses edits on pending deletions, and `discard_pending_creation()` marks uncommitted creates `'cancelled'` with `resolved_at` and sibling notices.
- **Concurrent External MCP Provenance Correlation (`src/nexus/adapters/bridge.py`, `src/nexus/adapters/hook_cli.py`, `src/nexus/mcp/server.py`):** Added pure-stdlib FIFO `external_mcp_call_claims` matching `PreToolUse` `(tool_name, args_sha256)` claims to shared stdio `FastMCP` invocations, and split `active` vs. `active_mcp` cursors so read-only `PreInvocation` hooks in other tabs cannot hijack in-flight MCP provenance.
- **Byte-Aware & Slice-Accurate External Read Tracking (`src/nexus/adapters/bridge.py`, `src/nexus/adapters/hook_cli.py`, `src/nexus/core/instruction_guard.py`):** Replaced unconditional `prehydrated=True` hydration with `prior_turn=True, has_context_banner=False`, added UTF-8 `46,080`-byte line-coverage calculation + `ByteOffset` pagination on staged overlays, and checked `build_pending_read_overlay()` before dropping host `error` payloads so native reads of pending `create_file` / `move_file` destination notes return staged overlays.
- **Governed `move_file` / `delete_file` Instruction Gating (`src/nexus/shared_tools/shared.py`):** Wired `check_write_instruction_gate()` into `move_file` (source note + destination ancestor rules) and `delete_file`.
- **External Adapter Ledger Retention (`src/nexus/core/hitl_queue.py`):** Extended `prune_hitl_history()` to prune expired rows from `external_seen_rules`, `external_section_injections`, and `external_mcp_call_claims` (reporting `deleted_adapter_rows`).
- Preserved `To` and `Cc` headers in `gmail_engine._summarize()`, `gmail_engine.list_messages()` (`metadataHeaders`), `_hydrate_email_message_entry()` (`cache://email/<id>` + JSON), and `fetch_emails()` (`src/nexus/shared_tools/gmail_engine.py`, `src/nexus/shared_tools/shared.py`).
- Render attribute-free HTML `<br>` / `<br/>` / `<br />` tags (including uppercase `<BR>`, consecutive `<br><br>`, and standalone block breaks) as native `{ type: "break" }` line breaks via a safe AST-level `remarkHtmlBreaks` plugin in `gui/src/components/MarkdownMessage.tsx` without enabling `rehype-raw`. Code spans, fenced code blocks, escaped `\<br>`, attribute-bearing `<br ...>`, and all other raw HTML tags remain inert.
- Sync `gui/src/lib/rehypeInlineDiff.ts` with `remarkHtmlBreaks` and skip synthetic formatting `"\n"` text nodes emitted immediately after `<br>` by `mdast-util-to-hast` so editing or appending `<br>`-separated table cells or paragraphs never wraps a lone newline in `<ins>`/`<del>`.
- Add regression tests in `tests/test_markdown_math.js` (table-cell screenshot case, variants, code/escape preservation, raw-HTML security guards) and `tests/test_markdown_diff.js` (`rehypeInlineDiff` parity for inline `<br>` edits and appends).
- Fixed cross-row and cross-cell token bleed in `RenderedMarkdownDiff` when deleting or editing rows inside multi-row GFM Markdown tables (e.g., ticket `#2223` on `Outbound Log.md`), where flat whole-table `rehypeInlineDiff` matched shared prefix cells across adjacent rows and injected deleted row text into neighboring rows.
- Stripped trailing `\` from table-escaped Obsidian wiki-links (`[[Target\|Alias]]`) in `convertObsidianNoteLinks` (`gui/src/components/MarkdownMessage.tsx`) so `#wikilink:` URLs never inherit a stray `%5C`.
- Aligned the `src/nexus/evals/dataset.json` tree comment in `README.md` with the current grounded Q&A evaluation dataset.
- Fixed the 64px dead bottom strip on desktop in `gui/src/app/hitl/page.tsx` by switching from `md:h-[calc(100vh-4rem)]` to `md:h-screen md:overflow-hidden`.
- Removed all 23 undefined `background-light` and `background-dark` Tailwind v4 classes in `gui/src/app/hitl/page.tsx` that caused harsh white `currentColor` fallback borders and transparent card surfaces, replacing them with canonical `border-border-subtle`, `bg-bg-secondary`, and `bg-bg-surface` tokens.
- **Canonical Vault Note Path Resolution (`src/nexus/api/routers/vault.py`):** Updated `GET /api/vault/note` (`get_note`) to return the resolved Vault-relative POSIX path (`resolved_path.relative_to(resolved_vault).as_posix()`) in `NoteContentResponse.path` instead of echoing back bare wikilink names or `Vault/`-prefixed inputs.
- **Brain Explorer Sidebar, Breadcrumb & History Sync (`gui/src/app/vault/page.tsx`):** Updated `handleSelectNote` to normalize the returned canonical path (`parseCanonicalNotePath`), synchronize `selectedNote` and the left Brain Explorer directory (`currentPath`), and update `?note=` via `replaceState` (on initial bare-wikilink load) or `pushState` (on in-app note/wikilink clicks) with `popstate` support; added monotonic request-ID guards (`listRequestIdRef`, `selectRequestIdRef`) to prevent initial mount listing races and made document header folder breadcrumbs clickable to jump straight to any ancestor folder.
- **Regression Coverage (`tests/test_path_safety.py`):** Added `test_http_get_note_returns_canonical_relative_path` covering bare wikilinks, `Vault/`-prefixed Windows paths, and root-level notes.
- Fixed `_apply_surgical_replacement` in `src/nexus/shared_tools/shared.py` silently duplicating edits across all matching substrings when `target` appeared multiple times in a note; `modify_file` now fails fast with exact 1-indexed line numbers and enclosing `Parent > Child` heading paths.
- Fixed `check_write_instruction_gate` false-blocking stacked `modify_file` calls after an agent renamed an inline-governed heading in an earlier edit on the same note or targeted a later identically named section via `section_heading`.

### Removed
- Retired `gemini-3.8-flash` (and `gpt-5.4-mini`) from active tier defaults, `_MODEL_CATALOG_META`, and `FALLBACK_MODELS` ahead of the Jan 1, 2027 Gemini 3.8 Flash price hike, while retaining date-aware historical rate and label lookups (`cost.py`, `RETIRED_MODEL_REPLACEMENTS`, `LEGACY_MODEL_LABELS`) for SQLite audit accuracy.
- Excised unused `os`/`subprocess` imports and dead commented `scripts/sync_vault.py` block from `src/nexus/api/routers/hitl.py`.
- Removed `nexus_user_name` from `EngineSettings` (`src/nexus/core/config.py`), `{user_name}` runtime substitution from `engine_constitution.py`, and the hardcoded inline `subagent_protocol` string from `src/nexus/agent/subagent.py`.
- Pruned vestigial `subagent_tracer` global, dead module-level `_primary_tier` / `llm` / `llm_with_tools` client instantiations in `graph.py`, redundant `global _active_turn_provider` assignment in `call_model`, and unused imports (`json`, `Path`, `ChatOpenAI`, `AI_MODEL_LOW`, `AI_MODEL_MEDIUM`, `VAULT_PATH`, `RESULT_TRUNCATE_LEN`, `_truncate`).
- Excised duplicate unhardened `_extract_docx_bytes_to_markdown` (`python-docx`) and `_extract_xlsx_bytes_to_markdown` parsers (plus unused `io`, `xml.etree.ElementTree`, and `zipfile` imports) from `src/nexus/shared_tools/gmail_engine.py`, consolidating onto `vault_reader.py`.
- Removed post-migration legacy telemetry shims and file scanners across `src/nexus/core/chats_db.py`, `src/nexus/core/run_logger.py`, `src/nexus/api/main.py`, `src/nexus/core/trace.py`, `scripts/audit_agent_health.py`, and `scripts/audit_run_costs.py` (`migrate_legacy_telemetry_if_needed`, `_purge_legacy_files`, `RUNS_DIR`/`--runs-dir`, `message_traces` fallback, `dpfh_injected_files`, and legacy `RESULT_TRUNCATE_LEN`/`_truncate`), replacing `--runs-dir` on the audit CLIs with `--db-path`.
- Deleted `src/nexus/shared_tools/export_conversation.py`, `@tool export_agent_conversation` (`CORE_TOOLS` `40 -> 39`, `TOOLS` `41 -> 40` across `NexusAgent` and `FastMCP`), `tests/test_export_conversation.py`, and `--reload-exclude export_conversation.py` from `start.ps1`.
- Updated `tests/test_unified_mcp_and_tools.py` and `tests/test_unified_telemetry_and_context.py` to assert the retired tool/module are absent and verify exact 1:1 parity across `40` unified tools.
- Removed `src/nexus/shared_tools/medical_xml_parser.py` and `src/nexus/shared_tools/generate_podcast.py` (plus `.podcast_history.json` and unused `edge-tts`/`defusedxml` dependencies).
- Removed broken `/api/vault/podcast/generate` and `/api/vault/podcast/download` routes from `src/nexus/api/routers/vault.py`, `has_audio` from `VaultEntry`, `/api/vault/podcast/download` from `QUERY_TOKEN_EXACT_PATHS` (`src/nexus/api/security.py`), and Podcast Studio UI from `gui/src/app/vault/page.tsx`, `gui/src/app/tools/page.tsx`, and `gui/src/lib/api/vault.ts`.
- Removed `run_shared_tool_cli`, `src/nexus/core/tool_catalog.py` (`{shared_tools}` placeholder injection in `src/nexus/core/engine_constitution.py`), `get_read_note_tool`, `get_propose_write_tool`, `CONSTITUTION_PATH`, and `get_engine_constitution`.

### Security
- **Untracked Live `Vault/Table of Contents.md` from Public Root Git:** Removed `Vault/Table of Contents.md` from the root Git index and whitelists (`.gitignore`, `.gitattributes`) so private clinical, family, and career note titles stay strictly inside private `Vault/.git` while remaining intact on disk.
- **Public `/api/health` Redaction (`S6`):** `get_vault_sync_public_status()` excludes filenames, commit messages, raw stderr, and local paths.
- Expanded `BLOCKED_CLICK_RE` (in both `dom_extractor.js` and `tab_actions.js`) to hard-block `save`, `publish`, `unpublish`, `republish`, `relist`, `re-list`, `appeal`, `payment`, `payout`, and `withdraw` alongside existing `send`/`submit`/`pay`/`checkout`/`delete`/`remove`/`sign out`/`log out` verbs.
- Fixed short-circuit bypass in `tab_actions.js` `clickElementByRefInFrame` so `aria-label`, `title`, `value`, `aria-labelledby`, and shadow-host labels are all concatenated into `labelBundle` (closing bypasses like `<div role="button" aria-label="Delete listing">×</div>`), and added token-bounded `BLOCKED_ATTR_RE` checks for icon-only `delete-btn` / `save_button` classes/testids.
- Extended `form_filler.js` Guard 1 to explicitly block `<a>`, `<summary>`, and non-form ARIA navigation/button/tab/menu roles from draft-fill operations.
- **Stale-Ref Input Redaction:** `browser_audit.py` redacts `value_preview` to `[REDACTED — BLOCKED FIELD]` on `stale_ref` fill attempts just like `blocked` attempts so drafted payloads intended for another thread are never leaked into telemetry.
- Added code-level MIME, extension, and size-cap enforcement (`_classify_attachment_for_save`) to `src/nexus/shared_tools/gmail_engine.py` before staging attachments to disk under `logs/email_attachments/<id>/`. Hard-blocks dangerous executable, script, HTML, SVG, macro-enabled Office, and archive formats (even with spoofed MIME headers, trailing Windows dots, or double extensions), caps safe raster images (`image/jpeg`, `image/png`, `image/webp`) at `5 MB`, allows safe archival documents (`pdf`/`docx`/`xlsx`/`pptx`/`doc`/`xls`/`csv`/`tsv`/`txt`/`md`/`log`/`json`/`ics`/`eml`, up to `25 MB`) in `"safe"` mode, and reports skipped/blocked parts via `skipped_reason` and `[not saved: ...]` notices in `non_text_notice`, Markdown output, and `cache://email/<id>`.

## [3.5.0] - 2026-11-24

### Added
- Added `spawn_seeded_conversation()` in `src/nexus/core/chat_branching.py` to create pre-seeded "seed & wait" conversations in `chats.db` (supporting nested child branches and standalone root threads with `title_source="manual"`) and hydrate LangGraph `memory.sqlite` checkpoints without executing an immediate LLM turn.
- Added `@tool def spawn_conversation(title, context_brief, nest_under_current=True)` in `src/nexus/shared_tools/shared.py` and bound it into `CORE_TOOLS` (`src/nexus/agent/graph.py`), enabling both the Head Agent and `spawn_subagent` workers to spin off dedicated, anchor-packed follow-up threads directly from multi-topic sweeps.
- Added automated regression coverage in `tests/test_chat_branching.py` for nested branches, standalone root threads, and subagent execution-context inheritance.
- **Universal Modal, Portal & Form Control DOM Extraction (`src/nexus/shared_tools/browser_extension/background.js`):** Extended `extractTabMarkdownReadOnly()` to serialize `<input>` (with `type="password"` value redaction), `<textarea>`, `<select>` (selected value + options), checkboxes/radios, `<legend>`, `LABEL`/`FORM`/`FIELDSET` boundaries, and custom ARIA widgets (`role="combobox"`, `aria-haspopup="listbox"`, `role="checkbox"|"radio"|"switch"`, `contenteditable="true"`).
- **Non-ARIA Portal & Embedded Frame Support (`background.js`):** Expanded Step 5 to detect `[aria-modal="true"]`, fixed framework/portal overlays (`lux-modal`, Radix/Floating UI portals, `body`/`#__next`/`#root`/`#app` direct children), and standalone `<form>` elements outside selected content roots under `## Active Modal / Dialog`; updated `handleReadTabs()` to inject across `allFrames: true` (with top-frame fallback) and merge non-empty embedded frames.
- **Extension Version-Drift Detection (`manifest.json`, `popup.html`, `popup.js`, `background.js`, `src/nexus/shared_tools/browser_bridge.py`):** Bumped bridge extension to `v1.1.0`, surfaced loaded version in the popup UI and `--status` output (`expected_bridge_version`, `loaded_bridge_version`, `update_required`), and added a stale-extension reload callout in `format_tab_reads_as_markdown()` when Chrome reports a mismatched `bridge_version`.
- **Regression Tests (`tests/test_browser_extension_dom.js`, `tests/test_browser_bridge.py`):** Added Node DOM tests for Luma-style non-ARIA fixed portal modals + form controls, validation error dialogs (`data-testid="error-message"`), truncation budget reservation, `opacity: 0` closed-modal skipping, and password redaction, plus Python unit tests for version-drift warnings and status flags.
- **Read-Only Conversation Cache Endpoints (`src/nexus/api/routers/agents.py`):** Added `GET /api/agents/ask/conversations/{conversation_id}/captures` (lightweight metadata list omitting `content`) and `GET /api/agents/ask/conversations/{conversation_id}/captures/item?key=...` (full verbatim capture detail with `400` blank-key validation and `404` per-conversation isolation).
- **Frontend Cache API Client (`gui/src/lib/api/agents.ts`):** Added `ConversationCaptureSummary`, `ConversationCaptureDetail`, `ConversationCapturesListResponse`, `getConversationCaptures()`, and `getConversationCaptureItem()`.
- **Chat Header Cache Button & Wide Centered Modal (`gui/src/components/chat/ChatHeader.tsx`, `gui/src/components/chat/ConversationCacheModal.tsx`, `gui/src/app/chat/page.tsx`):** Added a right-side `Cache` button with a live per-conversation capture count badge (refreshing on thread switches, mid-turn external capture tool results, turn completions, and Stop & Revert) and a read-only two-pane `ConversationCacheModal` rendering cached captures via `MarkdownMessage`, with keyboard `Escape` isolation during active streaming turns.
- **API Regression Tests (`tests/test_conversation_cache.py`):** Added `test_http_conversation_captures_list_item_isolation_and_validation()` verifying empty lists, metadata-only list responses, verbatim item reads, cross-conversation isolation, and error status codes.
- **Click-to-Copy Conversation, Thread & Message IDs Under Chat UI Kebab Menus (`gui/src/components/chat/`):**
  - Added shared `formatShortId()` and LAN/Tailscale-safe `copyTextToClipboard()` (Async Clipboard API with offscreen `<textarea>` `execCommand("copy")` fallback for non-HTTPS origins) in `gui/src/components/chat/types.ts` (re-exported via `index.ts`).
  - Added a click-to-copy `Conv ID: <short>…` item (full UUID tooltip + transient `Copied!` feedback) to the existing header three-dots menu in `ChatHeader.tsx`.
  - Added a per-row kebab (`⋮`) menu to every conversation and child branch row in `ChatSidebar.tsx` displaying click-to-copy `Conv ID` / `Thread ID` (and `Parent ID` on child branches), moving row `overflow-hidden` to the title wrapper and stopping click propagation so copying never switches threads.
  - Added a per-message kebab (`⋮`) menu to `ChatMessageItem.tsx` (receiving `conversationId` from `ChatMessageThread.tsx`) with upward popover positioning and click-to-copy `Thread ID: #<id>` (or `turn-<N>` fallback) and `Conv ID: <short>…`.
- Added `context_files: Optional[list[str]] = None` to `spawn_subagent` (`src/nexus/agent/graph.py`) backed by `read_vault_file_with_hitl_overlay()` and `hydrate_subagent_context_files()` (`src/nexus/shared_tools/shared.py`) to pre-hydrate verified disk and staged HITL files under `# Pre-Hydrated Disk Context`, failing fast with nearest-directory sibling listings (`find_nearest_directory_and_matches()` in `src/nexus/shared_tools/vault_reader.py`) when any path does not resolve.
- Added `target_section: Optional[str] = None` and deterministic `verify_context_brief_paths()` link/filename validation to `spawn_conversation` (`src/nexus/shared_tools/shared.py`) and `spawn_seeded_conversation` (`src/nexus/core/chat_branching.py`), appending live section directory snapshots and `[SYSTEM WARNING: ...]` alerts to both the seeded brief and tool receipt when referenced `[[Wiki-Links]]` or `.md`/`.pdf`/`.docx` files do not exist on disk.
- Deterministic tool-layer instruction hydration and write-time gating (`src/nexus/core/instruction_guard.py`), tracking seen `Section Instructions.md`, frontmatter `instructions:`, and inline heading rules per execution scope (`thread_id`) with SHA-256 content-hash invalidation and `ToolNode` parallel batch coordination.
- PyYAML frontmatter `instructions:` contract parsing and Markdown heading-stack context extraction (`parse_frontmatter`, `extract_frontmatter_instructions`, `extract_all_headings_with_rules`, `extract_heading_context_for_line`, `format_partial_read_context`) in `src/nexus/shared_tools/vault_reader.py`.
- Unit and integration tests in `tests/test_instruction_guard.py` covering frontmatter/heading extraction, sliced disk/HITL reads, 3-layer write gating, scope isolation, batch race protection, subagent `Section Instructions.md` auto-hydration, and KV prompt-cache prefix stability.
- Universal **Per-Conversation External Capture Cache** (`src/nexus/core/conversation_cache.py`, `conversation_captures` SQLite WAL table in `logs/chats.db`) providing `put_capture()`, `get_capture()`, `list_captures()`, `format_captures_manifest()`, `inherit_captures()`, `clear_captures()`, and universal tracking-param URL normalization (`normalize_capture_url()`).
- Automatic conversation inheritance across `fork_conversation()` and `spawn_seeded_conversation()` (`src/nexus/core/chat_branching.py`) and automatic capture purge inside `delete_conversation()` (`src/nexus/core/chats_db.py`).
- Universal `cache://` hydration (`read_file("cache://")`, `read_file("cache://<key>")`, cached URLs, and `spawn_subagent(..., context_files=["cache://..."])`) with fail-fast missing-key diagnostics and zero dynamic `SystemMessage` mutation (preserving KV prompt caching).
- Universal deterministic `{{cache:<key>}}` single-pass splicing across both `create_file` and `modify_file` (`src/nexus/shared_tools/shared.py`), plus `NEXUS_CONVERSATION_ID` propagation in `run_shared_tool_cli` and full untruncated email caching (`cache://email/<msg_id>`) in `fetch_emails`.
- Comprehensive regression test suite `tests/test_conversation_cache.py` and expanded Chrome Extension DOM deduplication tests in `tests/test_browser_extension_dom.js`.
- Added `include_archived: bool = False` option to `gmail_engine.list_messages()` and `shared.fetch_emails()`, plus `--include-archived` CLI flag on `nexus.shared_tools.gmail_engine`.
- Added `subagent_max_turns` (default `12`) and `subagent_max_input_tokens` (default `400_000`) circuit-breaker settings to `EngineSettings` in `src/nexus/core/config.py`.
- Enforced turn and cumulative input-token budget caps inside `spawn_subagent()` (`src/nexus/agent/graph.py`) with `_build_tool_free_synthesis_messages()` to force a single unbound (`sub_base_llm`) synthesis response instead of timing out at 900s.
- Added unit tests `test_subagent_turn_cap_triggers_tool_free_synthesis` and `test_subagent_input_token_budget_triggers_tool_free_synthesis` in `tests/test_agent_tracking_and_graph.py`.
- Created `src/nexus/core/chat_titles.py` as a centralized, thread-safe conversation auto-titling service with per-conversation in-flight coalescing (`_inflight_titles`), a bounded background `ThreadPoolExecutor` (`schedule_auto_title`), non-blocking `asyncio.to_thread` + `chat_model.ainvoke` coroutine execution (`auto_generate_title_async`), and atomic Compare-and-Swap (`_commit_title_result`) protection.
- Added `title_source` column (`placeholder` | `auto` | `manual` | `legacy`) and idempotent schema migration to `chats_db.conversations`, plus atomic `expected_title` and `only_if_placeholder` predicates on `update_conversation_title()`.
- Added comprehensive auto-titling concurrency, CAS race, branch-titling, and legacy migration tests in `tests/test_chat_titles.py`.
- **Chrome Tab Group Orchestration (`open_browser_tabs`):** Added `open_tabs` (`browser_bridge.py`), `POST /api/browser/open` (`routers/browser.py`), `handleOpenTabs` (`browser_extension/background.js`), CLI `--open`/`--color`/`--activate` flags, and `@tool open_browser_tabs` (`shared.py`, bound in `CORE_TOOLS`) to open 1–10 `http(s)` URLs directly into new Chrome tabs or Chrome Tab Groups.
- **Interactive Form Refs & Assisted-Draft Filling (`fill_browser_form`):** Added `include_refs=True` transient `data-nexus-ref` stamping to `read_browser_tabs`, plus `fill_form` (`browser_bridge.py`), `POST /api/browser/fill` (`routers/browser.py`), self-contained `fillFormFieldsInFrame` (`background.js` `v1.2.0`), CLI `--refs`/`--fill`/`--fields-json`, and `@tool fill_browser_form` (`shared.py`, bound in `CORE_TOOLS`) with blue review highlights and hard-blocks on passwords, files, disabled/readonly inputs, payment/SSN fields, and form submission.
- Added **Claude Haiku 5.5** (`claude-haiku-5-5`) as the Anthropic `low` / fast tier across `src/nexus/core/config.py`, `src/nexus/core/constants.py`, `scripts/audit_run_costs.py`, `gui/src/components/chat/types.ts`, and `gui/src/lib/api/agents.ts`, establishing a 3-tier Anthropic lineup (`Opus 5.5` strong / `Sonnet 5.5` medium / `Haiku 5.5` low) with `temperature` omitted on `haiku-5` models.
- Added `claude-haiku-5-5` / `claude-haiku-5.5` tiered pricing (`$0.10` input / `$0.01` cached / `$0.50` output per 1M tokens up to 100k input tokens, stepping up 5x to `$0.50` / `$0.05` / `$2.50` above 100k tokens) to `src/nexus/core/cost.py` and `extractTurnCost()` in `gui/src/components/chat/types.ts`.

### Changed
- Updated `gui/src/app/chat/page.tsx` so `spawn_conversation` `tool_result` SSE trace events immediately refresh `ChatSidebar` and `BranchLineageBar` mid-turn.
- Updated `seed_langgraph_thread_from_messages()` (`src/nexus/core/chat_branching.py`) Message #0 anchor to explicitly warn child threads that `Section Instructions` and living notes are not yet loaded and must be hydrated from disk before mutating state or delegating.
- Synced `Vault/Master Instructions.md` and `README.md` with the new `spawn_subagent(..., context_files=...)` and `spawn_conversation(..., target_section=...)` interfaces.
- Extracted cross-Vault email sweep and triage rules from `Vault/1. Core/1.1. Philosophy & Personal North Star/Section Instructions.md` and `Vault/3. Operations/3.1. Career Strategy & Revenue/Section Instructions.md` into an on-demand autopoietic note (`Vault/1. Core/1.2. Personal Knowledge Management (PKM)/Protocol - Email Triage.md`), linked from `Vault/Table of Contents.md`, `Vault/Master Instructions.md`, and `fetch_emails`.
- Removed duplicated bound-tool signatures and orchestration prose from `Vault/Master Instructions.md` and trimmed parent delegation directives from `search_web` and `read_browser_tabs` docstrings in `src/nexus/shared_tools/shared.py`.
- Filtered `get_shared_tools_catalog()` in `src/nexus/core/tool_catalog.py` to include only runnable `[CLI]` modules (`__main__` entrypoint), excluding non-CLI library modules (`shared.py`, `summarizer.py`, `resume_engine.service`).
- Sliced `read_file` reads (`read_note_content` and `read_vault_file_with_hitl_overlay`) prepend missing YAML `instructions:` and enclosing heading rules automatically under `[Document Context]`.
- `modify_file` and `create_file` enforce instruction hydration before staging HITL transactions while letting plain ungoverned notes pass on the first call.
- `hydrate_subagent_context_files` and `spawn_subagent` (`src/nexus/agent/graph.py`) automatically discover and pre-hydrate ancestor `Section Instructions.md` files referenced by `context_files` or `task_prompt` (`prehydrated=True`), pruning ephemeral subagent scopes on exit and conversation scopes in `chats_db.delete_conversation`.
- `browser_bridge.read_tabs()` and `format_tab_reads_as_markdown()` now store captures in `conversation_cache` (`cache://tab/<slug>`) and emit `Cache Key` handles in tab headers.
- `read_webpage.py` (`scrape_url()` / `scrape_url_with_cache()`) now checks `conversation_cache.get_capture()` first, then falls back universally to `trafilatura` + generic Schema.org JSON-LD / `<meta>` extraction and caches the result under `cache://web/<slug>`.
- Updated `Vault/Master Instructions.md`, `Vault/3. Operations/3.1. Career Strategy & Revenue/Section Instructions.md`, `README.md`, and living Engineering docs.
- Enhanced `src/nexus/shared_tools/read_webpage.py` to extract accessible visual metadata (`alt`, `aria-label`, `aria-labelledby`/`aria-describedby`, `title`, `<figcaption>`, and semantic `<svg role="img">` labels) alongside `trafilatura` and JSON-LD/meta fallbacks, resolve relative and lazy-loaded (`data-src`, `srcset`, `<picture>`) image URLs, and filter decorative/tracking pixels (`1x1`, `alt=""`, nav/footer chrome).
- Added unit test `test_read_webpage_extracts_accessible_images_and_filters_noise` in `tests/test_conversation_cache.py` and updated `README.md`.
- Pruned stale `audit_career_drift.py` references from `README.md` and Vault career playbooks (`Section Instructions.md`, `Protocol - Career Maintenance.md`, `LinkedIn Strategy.md`).
- Removed manual `label:Jobs`/`label:Industry` sweep rules from Career `Section Instructions.md` and simplified `fetch_emails(count=10, include_archived=False, query="", ...)` in `src/nexus/shared_tools/shared.py` and `list_messages()` in `src/nexus/shared_tools/gmail_engine.py` to sweep `in:inbox` regardless of labels by default.
- **Shared Chat Model Selector Dropdown (`gui/src/components/chat/ModelSelectorDropdown.tsx`, `ChatSidebar.tsx`, `ChatInputBar.tsx`, `gui/src/app/chat/page.tsx`):**
  - Extracted the per-turn model selector dropdown from `ChatInputBar.tsx` into a reusable `ModelSelectorDropdown` component (exported via `gui/src/components/chat/index.ts`) supporting `placement="up" | "down"` and `fullWidth`.
  - Replaced the 2-column quick preset button grid in `ChatSidebar.tsx` with `<ModelSelectorDropdown placement="down" fullWidth ... />` and wired both `ChatSidebar` and `ChatInputBar` to the same lifted `modelOptions`, `selectedModelTier`, and `handleSelectModelTier` state in `ChatPage`.
  - Removed vestigial inline dropdown state/JSX from `ChatInputBar.tsx`, removed the 2-column preset grid from `ChatSidebar.tsx`, and pruned the unused `initialTier` parameter from `ChatSidebarProps.onNewChat` and `handleNewChat`.
- **Standardized Model Catalog Descriptions, Minimal Dropdown UI & Pricing Display (`src/nexus/core/constants.py`, `gui/src/lib/api/agents.ts`, `gui/src/components/chat/types.ts`, `gui/src/components/chat/ModelSelectorDropdown.tsx`):**
  - Standardized all 6 selectable chat models (`Gemini 4 Argon`, `Gemini 4 Hydrogen`, `Gemini 3.8 Flash`, `Claude Opus 5.5`, `Claude Sonnet 5.5`, `Claude Haiku 5.5`) with concise, non-repetitive single-sentence explainers and symmetrical Gemini/Anthropic tier ordering.
  - Derived structured `pricing` metadata (`input_per_m`, `output_per_m`, `cached_per_m`, `summary`, `note`) directly from `nexus.core.cost.resolve_model_pricing()` in `GET /api/agents/models` and mirrored it in `FALLBACK_MODELS`.
  - Redesigned `ModelSelectorDropdown` into a clean dark minimal menu without tier emoji icons or colored selection borders, displaying a `"Model"` / `"USD / 1M (in / out)"` header, thin provider divider, inline price text, subtle caveat pills (`$4/$20 Dec 1`, `$1.50/$7.50 Jan 1`, `5× >100K`), full one-line explainers, and cached-rate hover tooltips.
- **Verified Google Gemini Pricing Sync (`src/nexus/core/cost.py`, `gui/src/components/chat/types.ts`, `tests/test_cost_tracking.py`, `tests/test_model_config_and_resilience.py`):**
  - Updated `gemini-4-argon` to verified active promotional rates (`$2.00` in / `$0.10` cached / `$10.00` out, flat across 1M context; `$4/$20` starting Dec 1, 2026) and `gemini-3.8-flash` to verified introductory rates (`$0.75` in / `$0.075` cached / `$3.75` out; `$1.50/$7.50` starting Jan 1, 2027), while preserving the `>128k` 2x step-up exclusively for legacy `gemini-1.5-pro` / `gemini-2.5-pro`.
- Updated `src/nexus/agent/graph.py` module docstring prompt-cache telemetry claim from `90–97%` to measured rates (`83.5%` across `748` runs; `90–95%` on static prefixes).
- Triggered automatic server-side Turn-1 auto-titling (`schedule_auto_title`) directly in both `/api/agents/ask/stream` (`_run_pipeline`) and `/api/agents/ask` (`ask_brain`), plus failed-first-turn fallback titling and continued-thread title recovery in `telegram_bridge.py`.
- Updated `POST /api/agents/ask/conversations/{id}/auto-title` with `?force=true|false` (`force=true` default for manual regeneration, `force=false` for non-destructive automatic UI reconciliation) and offloaded `PATCH /api/agents/ask/conversations/{id}` SQLite calls via `asyncio.to_thread`.
- Updated `gui/src/app/chat/page.tsx` and `gui/src/lib/api/agents.ts` with `refreshConversationsAndSyncTitles()` across `onDone`, `onError` DB recovery, `pollActiveRuns`, `recoverActiveView`, and `reconcileHistoryFromServer`, while preserving manual renames (`title_source="manual"`).
- Upgraded default Anthropic `medium` tier model from retiring `claude-sonnet-4-5` to `claude-sonnet-5-5` across `src/nexus/core/config.py`, `src/nexus/core/constants.py`, `scripts/audit_run_costs.py`, `gui/src/components/chat/types.ts`, and `gui/src/lib/api/agents.ts` (keeping `claude-opus-5-5` as the strong tier).
- Added `claude-sonnet-5-5` / `claude-sonnet-5.5` pricing (`$2.00` input / `$0.10` cached / `$10.00` output per 1M tokens) to `src/nexus/core/cost.py` and `extractTurnCost()` in `gui/src/components/chat/types.ts`, while retaining legacy `claude-sonnet-4-5` (`$3/$0.30/$15`) and `claude-opus-4-5` (`$5/$0.50/$25`) entries for accurate historical run audits.
- Added automatic `localStorage` migration in `gui/src/app/chat/page.tsx` mapping retired `claude-sonnet-4-5` / `claude-opus-4-5` selections to `claude-sonnet-5-5` / `claude-opus-5-5` on model catalog load.

### Fixed
- **Dialog Chat Misclassification & Long-Page Modal Truncation (`background.js`):** Replaced overly broad `[data-testid*='message' i]` selector in `MESSAGE_SELECTORS` with chat-specific test IDs and gated chat-thread mode behind `controlsCount < 2` so form dialogs containing error messages render under `## Active Modal / Dialog` instead of `- **Sender:**` chat quotes, and reserved `charBudget` for active modals/overlays so long background pages never push active forms past truncation.
- **Subtree Max-Recency Sorting & Optimistic Send Bump in Chat Sidebar (`gui/src/components/chat/ChatSidebar.tsx`, `gui/src/app/chat/page.tsx`):**
  - Added safe ISO-8601 epoch millisecond parsing (`parseTimestampMs`) and memoized `sortedConversations` in `ChatSidebar.tsx` so both the collapsed rail and the expanded tree operate on consistent `last_updated DESC` ordering.
  - Updated `treeRows` in `ChatSidebar.tsx` to compute each conversation's subtree maximum `last_updated` (with cycle-safe DFS memoization) and sort both root threads and sibling branches descending by subtree recency, preventing active child branches off older parent threads from being buried down the sidebar.
  - Added an optimistic `last_updated` bump and index-0 promotion on `conversations` inside `handleSubmit` (`gui/src/app/chat/page.tsx`) for existing threads so sending a message immediately moves the active thread (or its parent tree) to the top before the turn finishes.
- **Cross-Provider Thought & Thinking Signature Isolation (`src/nexus/agent/graph.py`, `src/nexus/agent/api.py`):** Prevented HTTP 400 `INVALID_THOUGHT_SIGNATURE` errors when switching between model providers mid-conversation (e.g., `claude-opus-5-5` turns followed by `gemini-3.8-flash`). Added provider-aware ephemeral sanitization (`_sanitize_messages_for_provider`) in `call_model()` that strips foreign-provider `thinking`/`redacted_thinking`/`reasoning`/`tool_use` blocks and signature metadata from outgoing request copies while preserving same-provider object identity, KV prompt-cache stability, and persisted `SqliteSaver` checkpoints; added one-shot reactive signature recovery in `_invoke_llm_with_resilience()` and diagnostic guidance in `run_nexus_agent_with_trace()`.
- Guarded reserved `"all"` account alias across `gmail_engine.py` (`load_accounts_map`, `list_available_accounts`, `get_token_filename`, `authenticate_account`, `get_gmail_service`) and removed poisoned `.secrets/token_gmail_all.json` so `list_messages(..., account="all")` can no longer enter a `RecursionError` multiplier loop.
- Added multi-account support to `gmail_engine.list_labels(account="all")` and `--labels --account all` so label discovery aggregates across concrete accounts without triggering an interactive OAuth login for `"all"`.
- Updated `google_auth.get_google_credentials` to persist refreshed tokens atomically to disk, default `allow_interactive=False` (raising an actionable `RuntimeError` in headless/agent contexts instead of hanging on `flow.run_local_server`), and bound interactive `--auth` waits (`timeout_seconds=120`).
- Updated `shared.fetch_emails` to cache per-account Gmail Discovery clients, cap automatic full-body hydration to the newest 20 emails in sweep mode (`include_body=None`), include `labels`, and degrade gracefully per message instead of failing the entire batch on `HttpError 403 rateLimitExceeded`.
- Added 30s `AuthorizedHttp` socket timeouts in `gmail_engine.py`, bounded tool/subagent timeouts (`nexus_tool_timeout=120`, `nexus_subagent_timeout=900`) with detached `ThreadPoolExecutor` cleanup and `tool_error` tracing in `graph.py`, and assistant error + trace persistence in `agents.py` `_run_pipeline` so failed/timed-out runs always terminate cleanly for both the agent and GUI.
- Exempted `cache://...` handles and `{{cache:...}}` placeholders (including ones containing `.md`/`.pdf`/`.docx`) from false `[SYSTEM WARNING]` triggers inside `verify_context_brief_paths()` (`src/nexus/shared_tools/vault_reader.py`).
- Fixed CLI/eval `"nexus_primary"` runs skipping capture inheritance when invoking `spawn_conversation` (`src/nexus/shared_tools/shared.py`), preserving standalone root conversation creation while still passing `source_cache_conversation_id` into `spawn_seeded_conversation()`.
- Appended a lightweight `Inherited External Captures` manifest (via `format_captures_manifest()`) to seeded briefs in `spawn_seeded_conversation()` (`src/nexus/core/chat_branching.py`) and reported the inherited capture count in `spawn_conversation` receipts.
- **KaTeX CSS/DOM Version Alignment, Digit-Prefixed Math Guard & Fenced Code Box Wrapping (`gui/package.json`, `gui/src/components/MarkdownMessage.tsx`, `gui/src/components/chat/ChatMessageItem.tsx`):**
  - Aligned `katex` in `gui/package.json` to `^0.16.47` (matching `rehype-katex@7.0.1`'s `^0.16.0` dependency and eliminating the nested `0.16.47` vs. top-level `0.19.1` mismatch) so `katex/dist/katex.min.css` applies `.rlap > .inner` positioning cleanly and renders `\neq` as `≠` instead of `/=`.
  - Replaced `escapeProseCurrency`'s naive `$<number>` check in `MarkdownMessage.tsx` with `isClosedInlineMathOnSameLine()` and inline-code/display-math span protection (`PROSE_CURRENCY_PROTECTED_SPAN`), preventing digit-prefixed LaTeX expressions like `$2^{\Omega(n)}$`, `$2n + 1$`, and `$100 \text{ ms}$` from being escaped into `\$...` and corrupting downstream math spans while still escaping conversational currency (`$41.20`, `$150k`, `$50–$100`, `$1,200.50`).
  - Enabled `whitespace-pre-wrap break-words` and `max-w-full` on fenced `<pre>` / `<code>` blocks in `MarkdownMessage.tsx` (matching `audit/page.tsx`, `vault/page.tsx`, and `AgentTraceVisualizer.tsx`), fixed untagged fenced blocks (` ``` `) so they no longer inherit inline-code badge styling, added `max-w-full break-words` on inline `<code>` spans, and added `min-w-0 max-w-full` on `MarkdownMessage` and `ChatMessageItem` flex containers so long draft/code blocks wrap inside the card instead of clipping or overflowing off-screen.
- Chrome Extension DOM payload tripling in `extractTabMarkdownReadOnly()` (`src/nexus/shared_tools/browser_extension/background.js`): prioritizes live rendered DOM (`cleanMarkdown`) and includes JSON-LD schema (`jsonLdEntries`, up to `charBudget`) and `metaDescription` only when the rendered DOM is sparse or missing that content.
- Isolated `chats_db.DB_PATH` in `tests/test_gmail_engine.py` so email hydration tests never write to `logs/chats.db`.
- Preserved Windows NTFS creation timestamps (`CreationTime` / `st_birthtime`) across HITL `_atomic_write` replacements and atomic file moves/rollbacks in `src/nexus/core/hitl_queue.py` via `_get_creation_time_ns()` and Win32 `SetFileTime` (`_set_windows_creation_time_ns()`), preventing `os.replace()` from resetting `st_ctime` on edited notes.
- Cross-checked `hitl.db` non-rolled-back `revisions` (`_find_preexisting_files_from_hitl()`) inside `get_recent_modifications()` in `src/nexus/shared_tools/vault_reader.py` so pre-existing notes edited within the query window are accurately badged `[EDITED]` instead of `[NEW]`.
- Wrapped `chats_db._get_conn()` in `@contextlib.contextmanager` so SQLite connections are always committed/rolled back and explicitly closed in `finally` instead of relying on Python's context-manager behavior (which only committed/rolled back transactions and leaked open file descriptors).
- Fixed new branched conversations without user-supplied titles (`fork_conversation`) staying permanently stuck on `🌿 ...` placeholders instead of auto-titling on their first branch turn.

### Removed
- Removed the duplicate `@tool def get_vault_structure` alias from `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` in `src/nexus/agent/graph.py` (retaining `get_directory_structure` and the FastAPI `/api/vault/structure` endpoint).
- All vendor-specific ATS regexes and API scrapers from `src/nexus/shared_tools/read_webpage.py` (`_ASHBY_RE`, `_GREENHOUSE_RE`, `_LEVER_RE`, `_fetch_json`, `_clean_plain_text`, `_scrape_ashby_job`, `_extract_greenhouse_candidates`, `_discover_greenhouse_board_from_html`, `_format_greenhouse_pay_ranges`, `_scrape_greenhouse_job`, `_format_lever_salary`, `_scrape_lever_job`, `_lookup_browser_cache`).
- The legacy global flat JSON tab cache (`logs/browser_tab_cache.json`, `TAB_CACHE_PATH`, `_TAB_CACHE_LOCK`, `_MAX_CACHED_TABS`, `_NOISY_QUERY_PARAMS`, `normalize_job_url`, `_load_tab_cache_unlocked`, `_save_tab_cache_unlocked`, `_cache_read_tabs`, `get_cached_tab_markdown`) from `src/nexus/shared_tools/browser_bridge.py`.
- The folder-specific `"saved job listings/"` hook (`_SYNTHETIC_JD_HEADINGS`, `_extract_frontmatter_source`, `_enforce_verbatim_saved_job_listing()`) from `src/nexus/shared_tools/shared.py` and obsolete `tests/test_job_listing_verbatim_guard.py`.
- Removed vestigial `scripts/audit_career_drift.py` (stale file paths, broken `Platform Profiles.md` regexes, dead `nexusTelemetry.ts` `totalNodes` check, unreachable by `NexusAgent`, and hardcoded personal Vault details inside the public `scripts/` layer).

### Security
- **Loopback-Only Browser Bridge Guard:** Added strict TCP peer-IP validation (`require_loopback_client` and WebSocket `1008` close on non-loopback peers) across `/api/browser/*` so LAN/Tailscale peers cannot drive local Chrome while `start.ps1` binds `0.0.0.0:8000`.

## [3.4.0] - 2026-11-12

### Added
- Created `src/nexus/shared_tools/transcribe_media.py` implementing verbatim multimodal audio (.mp3, .wav, .m4a, .aac, .ogg, .flac) and video (.mp4, .mov, .mkv, .avi) transcription via the Google GenAI File API (`gemini-3.8-flash` with 65,536 output tokens).
- Added support for files up to 2GB directly without local audio extraction, PyTorch, or FFmpeg dependencies on Windows.
- Added asynchronous polling loop for server-side transcode/index states (`PROCESSING` -> `ACTIVE`) with 10-minute timeout and automatic cloud file deletion (`client.files.delete` in `finally:` block).
- Added structured Obsidian Vault note persistence to `Vault/0. Inbox/Transcripts/` with YAML frontmatter (tags, source file, duration, file size, transcription model, timestamp).
- Added LangChain `@tool transcribe_media` in `src/nexus/shared_tools/shared.py` and bound it to `CORE_TOOLS` in `src/nexus/agent/graph.py` returning the full verbatim transcript.
- Added standalone CLI entrypoint (`python -m nexus.shared_tools.transcribe_media`).
- Authored 12 unit tests in `tests/test_transcribe_media.py` covering path resolution, MIME detection, API mocking, poll states, error handling, LangChain `@tool` execution, and CLI flags (212/212 total pytest suite passing).
- **Active Floating Chat Overlay & Active Modal Extraction (`src/nexus/shared_tools/browser_extension/background.js`):**
  - Added dedicated, non-blocking active overlay extraction pass to the read-only browser bridge content extractor (`extractTabMarkdownReadOnly`), running after primary document extraction.
  - Detects expanded chat bubbles and floating dialogs (e.g. LinkedIn InMail/messaging chats via `aside.msg-overlay-container .msg-overlay-conversation-bubble--is-expanded`, `[role="dialog"]`, and active chat widgets) that were previously skipped as boilerplate outside the `<main>` container.
  - Extracts conversation participant names (automatically stripping ephemeral status indicators such as "Active now" or connection degree badges).
  - Extracts chronological message threads, resolving senders (with viewer/`--me` attribution), timestamps (relative/absolute), InMail subject lines, and message body text with inline links preserved.
  - Formats dialogue cleanly as blockquotes appended to the bottom of the page's standard Markdown body under `## Active Chat & Floating Overlays`.
  - Enforces non-blocking progressive enhancement: safely ignores minimized/collapsed bubbles and cookie consent banners (`/cookie|consent|gdpr|onetrust/i`), returning standard page markdown without error or extra headers when no overlays are active.
- **Automated Regression Test Suite (`tests/test_browser_bridge.py`, `tests/test_browser_extension_dom.js`):**
  - Added unit test coverage in `tests/test_browser_bridge.py` verifying formatted Markdown rendering of tabs with active chat overlays.
  - Built a Node.js DOM simulation test (`tests/test_browser_extension_dom.js`) evaluating `extractTabMarkdownReadOnly` against simulated DOM structures for expanded chat bubbles, minimized bubbles, cookie modals, and clean pages.
- Added event ID exposure (`(id: <event_id>)`) to `format_events_as_markdown` in `src/nexus/shared_tools/calendar_engine.py`, guaranteeing that `get_calendar_schedule` and CLI schedule outputs provide exact Google Calendar event IDs for downstream updates and deletions.
- Added `@tool delete_calendar_event` to `src/nexus/shared_tools/shared.py` and bound it to `CORE_TOOLS` in `src/nexus/agent/graph.py`.
- Added `--json` flag to `src/nexus/shared_tools/calendar_engine.py` CLI for deterministic JSON inspection of calendar events.
- Added 4 unit tests in `tests/test_model_config_and_resilience.py` verifying `ToolNode(handle_tool_errors=True)` error wrapping, event ID formatting in markdown digests, and defensive `HttpError` 404 interception across calendar tools (218/218 total pytest suite passing).
- **Chat Header Three-Dots Dropdown Menu (`ChatHeader.tsx`, `page.tsx`):** Folded the inline rename and AI auto-titling buttons into a unified three-dots (`•••`) menu button in the header bar. Added a destructive "Delete conversation" action with browser confirmation dialog and red styling. Added an accessible popover dropdown with outside-click and Escape key dismissal, plus an inline background "Titling..." badge to provide instant visual feedback during AI title generation.
- **Chat Image Uploads & Multimodal Vision Support:** Added native image attachment support to the Nexus Agent chat interface, enabling users to upload, paste from clipboard (`Ctrl+V`), or drag-and-drop images (PNG, JPEG, WEBP, GIF, BMP) for visual analysis alongside their prompts.
- **FastAPI Upload & Asset Serving Routes (`/api/agents/upload`, `/api/agents/uploads/{filename}`):** Added multipart file upload endpoint validating image integrity via Pillow, auto-resizing oversized assets (>1600px max edge) to control token consumption, and serving persisted images from `logs/uploads/` with strict path traversal guards.
- **Multimodal HumanMessage Construction (`src/nexus/agent/api.py`):** Extended `run_nexus_agent_with_trace` to resolve uploaded image paths into base64 data URLs (`data:image/...;base64,...`) and construct structured multimodal LangChain `HumanMessage` content blocks for native processing by Gemini, Claude, and OpenAI frontier models.
- **SQLite Schema Migration (`chats.db`):** Added `images TEXT` column to `messages` table in `chats_db.py`, persisting attached image URLs without database bloat and hydrating message history for thread rendering.
- **Staged Image Attachments Ribbon & User Bubble Grid:** Added thumbnail preview ribbon with removal buttons to `ChatInputBar.tsx` and rich clickable image cards to `ChatMessageItem.tsx` preserving 100% prompt text visibility.
- **Unit Test Coverage (`tests/test_image_upload_and_multimodal.py`):** Added 8 unit tests covering image upload, Pillow downscaling, MIME validation, path traversal prevention, database persistence, and base64 data URL conversion.
- **Chat Stop & Revert Action (`gui/src/` & `src/nexus/`):** Added a first-class Stop & Revert capability to Nexus Chat, allowing users to immediately halt in-flight agent execution and cleanly roll back all turn state with zero orphan mutations left behind.
- **FastAPI Stop & Revert Endpoint (`POST /api/agents/stop-and-revert`):** Implemented an atomic route coordinating thread-safe execution cancellation, pending HITL transaction purging, LangGraph checkpointer rollback, and chats.db message removal, returning the user's prompt text and image attachments for composer recovery.
- **Thread Cancellation Registry & Checks (`src/nexus/agent/graph.py`):** Added `_CANCEL_EVENTS` registry and `is_thread_cancelled(thread_id)`. Wrapped `call_model`, `traced_tool_node`, `route_after_agent`, and `spawn_subagent` with cancellation checks raising `InterruptedError` to halt LangGraph cycles immediately without corrupting SQLite handles.
- **Checkpointer Memory Rollback (`src/nexus/agent/graph.py`):** Authored `rollback_checkpoints_for_thread(thread_id, pre_turn_checkpoint_id)` which prunes newer checkpoints and channel writes from `memory.sqlite` back to the pre-turn baseline.
- **HITL Transaction Cancellation (`src/nexus/core/hitl_queue.py`):** Added `cancel_pending_transactions_for_conversation(conversation_id)` to transition all unapproved pending file mutations staged during the aborted turn to status `'cancelled'`.
- **Chat Message Purging & Prompt Extraction (`src/nexus/core/chats_db.py`):** Added `revert_last_turn(conversation_id)` to purge user and assistant messages from `chats.db` in reverse chronological order and extract prompt text and attached images.
- **Dynamic UI Buttons & Keyboard Shortcuts (`ChatInputBar.tsx`, `ChatMessageThread.tsx`, `ChatMessageItem.tsx`, `page.tsx`):**
  - Replaced disabled send button in `ChatInputBar` with a rose-styled `[ ⏹ Stop & Revert ]` button while streaming.
  - Added an inline `[ ⏹ Stop & Revert ]` button to the live thinking banner in `ChatMessageThread`.
  - Added `Escape` key shortcut during streaming to trigger instant stop & revert.
  - Added a `[ ↩ Revert turn ]` pill button to the latest assistant message bubble when idle for post-turn rollback.
  - Restored query text and images into the composer and focused the textarea upon stop or revert.
- **Automated Regression Suite (`tests/test_stop_and_revert.py`):** Added 9 unit and integration tests verifying mid-turn aborts, completed turn rollbacks, HITL cancellation, checkpointer DAG pruning, thread cancellation lifecycles, and FastAPI endpoint handling.
- **Universal Conversation Exporter Modernization (`src/nexus/shared_tools/export_conversation.py`):** Overhauled transcript exporter with Turn Coalescing to aggregate intermediate tool actions into collapsible `<details>` blocks, classify `type: GENERIC` tool stdout accurately, eliminate 12,000-line transcript bloat, and authored unit tests (`tests/test_export_conversation.py`).
- **Relational Telemetry Decoupling (`message_traces` table in `chats_db.py`):** Separated heavy diagnostic JSON trace arrays out of the primary `messages` table into a dedicated `message_traces (message_id INTEGER PRIMARY KEY, trace TEXT, FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE)` table.
- **Message Metadata Columns (`messages` table):** Added `model_tier TEXT`, `model_name TEXT`, `cost_usd REAL`, and `has_trace INTEGER DEFAULT 0` to `messages` for fast scalar indexing without needing to parse multi-megabyte trace JSON arrays.
- **On-Demand Lazy Telemetry Endpoint (`GET /api/agents/messages/{message_id}/trace`):** Mounted a dedicated FastAPI route in `src/nexus/api/routers/agents.py` fetching untruncated trace arrays on demand for a single message row.
- **Next.js Lazy ThinkingPanel Disclosure (`AgentTraceVisualizer.tsx`, `ChatMessageItem.tsx`, `types.ts`):** Enhanced `ThinkingPanel` to accept `messageId?: number`. When expanding a historical message with `hasTrace=true`, it displays an interactive loading spinner and fetches `getMessageTrace(messageId)` on demand. Active streaming turns retain instant zero-network inspection from client memory (`liveTraceRef.current`).
- **Comprehensive Unit Test Suite (`tests/test_chats_db_telemetry.py`):** Authored 8 unit tests validating schema isolation, lean history retrieval, cascade deletion, lazy endpoint responses, and bounded summary previews.
- Integrated PyMuPDF (`pymupdf`) into the Nexus Engine for layout-aware text extraction, tabular recognition, and high-fidelity page rasterization.
- Implemented `_read_pdf_content()` in `src/nexus/shared_tools/vault_reader.py` with native table detection (`page.find_tables().to_markdown()`), geometric reading block sorting (`sort=True`), scanned document detection, and page/line slicing.
- Extended the `@tool read_file` wrapper in `src/nexus/shared_tools/shared.py` with `start_page` and `end_page` slicing arguments for PDF documents.
- Enabled binary file handling across `move_file`, `delete_file` (`src/nexus/shared_tools/shared.py`), and the Two-Phase Commit HITL queue (`src/nexus/core/hitl_queue.py`), preventing `UnicodeDecodeError` and enabling atomic relocation and rollback of binary assets (PDFs, images).
- Authored 12 automated unit and integration tests in `tests/test_pdf_support.py` validating single-page/multi-page reading, page slicing, line slicing, vault table extraction, synthetic tables, scanned document flagging, tool execution, multi-page upload rasterization, thumbnail capping on >10 page documents, and binary move/delete/rollback lifecycles.
- **Dynamic AI Provider Rate-Limit (429 RESOURCE_EXHAUSTED) Backoff & Rollover:** Implemented `_extract_retry_delay`, `_cooperative_sleep`, and `_invoke_llm_with_resilience` in `src/nexus/agent/graph.py` across `call_model` (including deadline timeout fallback paths) and `spawn_subagent` ReAct loops to intercept 429 quota exhaustion errors, extract provider `retryDelay` metadata (or exponential backoff), stream structured SSE trace events to the Thinking Panel, and automatically retry upon sliding token-window rollover.
- **Demystified 429 User Diagnostic Guidance:** Added an actionable rate-limit diagnostic handler in `src/nexus/agent/api.py` explaining token-per-minute (TPM) sliding windows and sequential orchestration guidance.
- **Automated Regression Suite:** Authored 6 unit tests in `tests/test_model_config_and_resilience.py` verifying rate-limit error classification, delay extraction across Google RPC / natural text / headers, cooperative cancellation polling, backoff retry recovery, retry exhaustion, and diagnostic formatting (188/188 total pytest suite passing, 0 failures).
- **Read-Only Live Chrome Browser & Tab Group Bridge (`src/nexus/shared_tools/browser_bridge.py`, `src/nexus/shared_tools/browser_extension/`, `src/nexus/api/routers/browser.py`):**
  - Created an unpacked Manifest V3 Chrome Extension (`src/nexus/shared_tools/browser_extension/`) with offscreen service-worker keepalive that connects over loopback (`127.0.0.1`) to expose native Chrome Tab Groups (`chrome.tabGroups.query`), open tab metadata (`chrome.tabs.query`), and strictly read-only live DOM-to-Markdown + JSON-LD (`JobPosting` / `Product` / `Article`) extraction (`chrome.scripting.executeScript`).
  - Mounted `/api/browser` router in FastAPI (`ws://127.0.0.1:8000/api/browser/ws`, `GET /status`, `GET /tabs`, `POST /read`) and added automatic standalone ephemeral WebSocket fallback (`ws://127.0.0.1:8765/api/browser/ws`) in `browser_bridge.py` so CLI and IDE Resident agents work seamlessly even when `start.ps1` is offline.
  - Bound `list_browser_tabs` and `read_browser_tabs` `@tool` wrappers in `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` in `src/nexus/agent/graph.py` with a Context Hygiene Directive for parallel `spawn_subagent` fan-out across multi-tab Chrome Tab Groups.
  - Added unit and integration test suite (`tests/test_browser_bridge.py`).
- Built the bidirectional Telegram Mobile Voice & Notification Bridge (`src/nexus/shared_tools/telegram_bridge.py`) supporting asynchronous long-polling queue draining (`getUpdates`), Pixel Gboard STT text, Telegram microphone `.ogg` Opus voice note transcription via Gemini Flash multimodal audio (with OpenAI Whisper fallback), camera photo ingestion, automatic first-user owner enrollment, `📱` conversation creation in `chats.db` with swipe-to-reply thread continuation, and structured HITL staging ping-backs.
- Added `@tool send_telegram_notification` in `src/nexus/shared_tools/shared.py` and bound it to `CORE_TOOLS` in `src/nexus/agent/graph.py` so `NexusAgent` can send proactive push notifications to the user's phone.
- Wired automatic background poller startup into FastAPI's `lifespan` in `src/nexus/api/main.py` (`/api/health` and `/api/telegram/status`), `start.ps1`, and Windows logon (`--install-autostart`) with cross-process `FileLock` coordination.
- Added 6 unit and integration tests in `tests/test_telegram_bridge.py`.
- **Universal Conversation Branching (`chats.db` DAG) & Subroutine Merge Engine (`src/nexus/core/chat_branching.py`, `src/nexus/api/routers/chat_branches.py`):** Implemented engine-level conversation branching (`POST /api/agents/ask/conversations/{id}/branch`) supporting both `'tangent'` mode (proportional `Parent Context Brief` + focal turn in an isolated context window) and `'fork'` mode (verbatim history clone up to `parent_message_id`), plus `POST /api/agents/ask/conversations/{id}/merge` to distill branch takeaways at proportional depth and merge them back into the parent conversation and LangGraph checkpointer (`memory.sqlite`).
- **Modular Next.js Branching UI (`gui/src/components/chat/`, `gui/src/lib/api/branches.ts`):** Added `MessageBranchTrigger.tsx` (per-message `🌿 Branch` popover and inline child branch pills), `BranchLineageBar.tsx` (parent breadcrumb, optional focus guidance note, and `Distill & Merge to Parent ↩` action), `useChatBranching.ts` hook, and collapsible nested branch trees in `ChatSidebar.tsx`.
- **Automated Regression Tests (`tests/test_chat_branching.py`):** Added 6 unit and integration tests covering full history forks, tangent context briefs, Turn-1 tangent optimization, subroutine distillation & merge, parent deletion promotion, and error guards.
- **Auto-Collapsing YAML Frontmatter Component (`gui/src/components/NoteFrontmatter.tsx`):**
  - Built a zero-dependency Obsidian frontmatter parser supporting strings, numbers, booleans, inline flow arrays (`[a, b]`), indented block lists (`- item`), and unquoted scalar fields.
  - Implemented an auto-collapsed metadata panel with a sleek, compact summary bar (showing note type, tags preview, last updated timestamp, and field counts).
  - Built an expanded inspector featuring tabs for a structured property definition table and a raw YAML syntax viewer with a one-click clipboard copy action.

### Changed
- **Main Walk Boilerplate Isolation (`src/nexus/shared_tools/browser_extension/background.js`):**
  - Updated `isElementHidden(el, skipBoilerplate)` to skip floating chat containers (`.msg-overlay-container`, `.chat-window`, `.chat-overlay`) and active dialogs (`[role="dialog"]`, `[role="alertdialog"]`, `<dialog>`) during the primary document body walk when `skipBoilerplate=true`, preventing unformatted drawer buttons and modal noise from polluting the primary document prose.
- **Sidepanel Hover Toolbar & Dead Code Removal (`ChatSidebar.tsx`, `page.tsx`):** Excised the hover action toolbar containing the sidepanel's edit (pencil), auto-title (sparkle), and delete (cross) buttons. In accordance with zero-vestige engineering standards, completely pruned obsolete inline editing states (`editingId`, `editTitle`, `editInputRef`, `handleStartEdit`, `handleSaveEdit`, `handleCancelEdit`) and unused props (`onDeleteChat`, `onAutoGenerateTitle`, `onUpdateTitle`) from `ChatSidebar`. Unlocked 100% full horizontal row width for conversation titles without hover popovers obscuring text or causing accidental taps on touch screens.
- **Persistent Server-Side Trace Buffer & SSE Stream Re-Attachment (`src/nexus/api/routers/agents.py`):**
- Expanded `ActiveRun` with model metadata (`model_tier`, `model_name`, `model_label`), `user_message_id`, thread-safe buffered `trace_events` replay backlog, multi-subscriber fan-out queues (`publish_trace`, `publish_terminal`, `subscribe`, `unsubscribe`), and status snapshots while retaining `event_queue` compatibility.
- Added `GET /api/agents/ask/active`, `GET /api/agents/ask/active/{conversation_id}`, and `GET /api/agents/ask/stream/{conversation_id}` using a shared `_stream_active_run` SSE generator that atomically replays prior execution steps and continues streaming live events (or emits `sync_required` if the turn finished right before attachment).
- Guarded `POST /api/agents/ask/stream` with an `HTTP 409` duplicate-run check per conversation and unified active-run cancellation across `POST /api/agents/stop-and-revert` and `DELETE /api/agents/ask/conversations/{conversation_id}` (`_cancel_active_run_record`).
- Added `_sanitize_for_json` and `_safe_json_dumps` across SSE stream emission (`_stream_active_run` and `reattach_brain_stream` `sync_required`) so non-finite floats (`NaN`, `Infinity`) and non-JSON objects serialize safely instead of breaking browser `JSON.parse()` or aborting streams before `"done"`.
- **Chat GUI Active-Run Discovery, Re-Attachment, Live Indicators & Auto-Completion Recovery (`gui/`):**
- Extended `gui/src/lib/api/stream.ts` (`attachBrainStream`, shared `consumeBrainSseStream`, `"sync_required"` event, `onActivity` callback, `/\r?\n\r?\n/` SSE block framing, and a 35s `SSE_HEARTBEAT_TIMEOUT_MS` inactivity watchdog so silent/half-open sockets trigger recovery instead of hanging indefinitely) and `gui/src/lib/api/agents.ts` (`getActiveRuns`, `getActiveRunStatus`, `ActiveRunStatus`).
- Updated `gui/src/app/chat/page.tsx` to detect active background runs when opening/switching chats, returning to `/chat`, or regaining focus/visibility/network (`visibilitychange`, `window.focus`, `window.online`), restore the live thinking banner + `Stop & Revert` + replayed steps seamlessly, auto-reattach on transient disconnects with 12-attempt bounded exponential backoff and `getActiveRunStatus` probe retries, reconcile finished turns via a 3s loading/active-run watchdog (`historyMatchesMessages`, `minReplyHistoryLength`) even when a `done` frame is missed, and show sidebar active badges.
- Updated `gui/src/components/chat/ChatMessageThread.tsx` (conversation-scoped `key` on live `ThinkingPanel`), `gui/src/components/chat/ChatSidebar.tsx` (`activeRunConvIds` pulsing cyan dots), and `gui/src/components/AgentTraceVisualizer.tsx` (React 19 state derivation cleanup).
- **Automated Verification (`tests/test_chat_stream_reattach.py`):**
- Added tests covering mid-turn trace backlog replay + live continuation, inactive-thread `sync_required`, `409 Conflict` duplicate run rejection, active-run cancellation on conversation deletion, and `_safe_json_dumps` sanitization of non-finite floats and `Path` objects.
**Cost Optimization: Subagent Blackboard Removal, `gemini-3.8-flash` Low-Tier Restoration, Model Dropdown Menu, Anthropic Prompt Caching & User-Message Temporal Injection:**
- **Zero-Vestige Subagent Blackboard Removal (`src/nexus/`, `gui/`, `tests/`):** Removed `blackboard.py`, `/api/board` (`board.py`), `post_to_board`/`read_board` tools, automatic `post_bulletin` in `spawn_subagent`, `BlackboardDrawer.tsx`, `board.ts`, and `test_blackboard.py` to eliminate redundant output-token generation and dead UI/DB surface.
- **Restore `gemini-3.8-flash` as `"low"` Default & Switch UI Model Selector to Dropdown (`config.py`, `constants.py`, `cost.py`, `ChatInputBar.tsx`):** Reverted `"low"` and `"medium"` defaults and tier fallback pricing to `gemini-3.8-flash` while keeping `gemini-4-hydrogen` selectable as an explicit catalog option, and replaced the segmented model pills in `ChatInputBar.tsx` with an accessible dropdown menu.
- **Anthropic Prompt Caching & Subagent Prefix Stability (`constants.py`, `graph.py`):** Enabled top-level `model_kwargs={"cache_control": {"type": "ephemeral"}}` on `ChatAnthropic`, added block-level `cache_control` on Anthropic `SystemMessage` payloads (`_build_system_message`), and removed per-subagent `(Subagent #{serial})` variation from `spawn_subagent` system prompts so subagents hit the Turn-1 prefix cache.
- **User-Message Temporal Injection (`Master Instructions.md`, `engine_constitution.py`, `api.py`):** Removed `{current_time}` from `SystemMessage` and attached `[Current Time: YYYY-MM-DD HH:MM]` idempotently to each newly sent `HumanMessage` (`prepend_current_time_to_prompt`) so historical threads stay cache-stable across hour boundaries while keeping `chats.db` UI bubbles clean.
- **Ultra-Lean Chat History Retrieval (`get_chat_history`):** Updated `get_chat_history()` to default to `include_trace=False`, selecting only lightweight message metadata and returning `trace: []`. Reduced standard chat history HTTP payloads from multi-megabytes down to ~13 KB for a 50-turn conversation (a 99.5% reduction).
- **Trace Event String Duplication Elimination (`AgentTracer` in `trace.py`):** Formatted bounded summary previews in `tool_call` and `tool_result` string messages and terminal prints, while preserving 100% untruncated arguments and results in `event.data` for the DAG visualizer.
- **Automatic Migration & SQLite Vacuum:** `init_db()` automatically migrates legacy `messages.trace` blobs into `message_traces`, populates scalar metadata columns, sets `messages.trace = NULL`, and executes SQLite `VACUUM;` to reclaim disk space.
- Upgraded `POST /api/agents/upload` in `src/nexus/api/routers/agents.py` to persist the full raw PDF file to `logs/uploads/` and cap visual thumbnail rendering to the first 10 pages, eliminating artificial upload rejections on multi-page manuals and reference documents.
- Updated Next.js chat composer (`gui/src/components/chat/ChatInputBar.tsx`) and API client (`gui/src/lib/api/agents.ts`) to accept PDF document uploads, drag-and-drop, and staging of all rendered page thumbnails into the multimodal vision stream.
- Updated `README.md`, `Build Log - Nexus Agentic Engine.md`, and engineering ADRs in `Vault/6. Engineering/Log.md`.
- **SQLite `chats.db` Lineage Schema (`src/nexus/core/chats_db.py`):** Added idempotent schema migrations (`parent_conversation_id`, `parent_message_id`, `branch_mode`, `merged_at`) to `conversations`, exposed `id` (`messages.id`) in `get_chat_history()`, returned inserted row IDs from `log_message()` (emitted in SSE `done` packets), and promoted child branches to root level on parent deletion.
- **Session Transcript Exporter (`src/nexus/shared_tools/export_conversation.py`):** Updated `load_conversation_source()` to prefer `transcript_full.jsonl` over `transcript.jsonl` when resolving brain directories and conversation UUIDs so long assistant turns are exported in full without mid-response `<truncated ... bytes>` placeholders.
- Updated `AGENTS.md` and `.agents/rules/builder_work_tracking.md` to reference `Vault/Gameplan.md` (`# Today` → `## Tasks`) instead of the retired `Vault/1. Core/1.1. Philosophy & Personal North Star/Plan.md` (`## Career & Technical`) path.
- Isolated `chats_db.DB_PATH`, `blackboard.BOARD_DB_PATH`, and `hitl_queue.DB_PATH` to `tmp_path` across conversation and SQLite unit tests so test runs never pollute live databases.
- Upgraded the Anthropic Claude strong-tier model default from Claude Opus 4.5 (`claude-opus-4-5`) to Claude Opus 5.5 (`claude-opus-5-5`) in `src/nexus/core/config.py` and `src/nexus/core/constants.py`.
- Extended `_normalize_anthropic_model_name()` to normalize `claude-opus-5.5`, `opus-5.5`, `opus-5-5`, and `opus 5.5` to canonical `claude-opus-5-5` while preserving `claude-opus-4-5` backwards-compatibility for legacy invocations.
- Handled Anthropic frontier sampling deprecations in `src/nexus/core/constants.py` by omitting `temperature` for models like `claude-opus-5-5` that deprecate custom sampling parameters, preventing HTTP 400 (`temperature is deprecated for this model`). Added automatic sampling parameter self-healing to `_invoke_llm_with_resilience` in `src/nexus/agent/graph.py`.
- Updated `get_available_models()` so the side-by-side Anthropic Strong card reflects `Opus 5.5 (claude-opus-5-5)`.
- Added `claude-opus-5-5` and `claude-opus-5.5` to `MODEL_PRICING` in `src/nexus/core/cost.py` with $4.00 input, $0.20 cached (95% prompt cache discount), and $20.00 output rates per 1M tokens. Preserved legacy `claude-opus-4-5` pricing in the catalog for retrospective auditing and re-routed fuzzy "opus" matches to `claude-opus-5-5`.
- Updated `FALLBACK_MODEL_OPTIONS` in `gui/src/components/chat/types.ts` and `gui/src/lib/api/agents.ts` to present Opus 5.5 (`claude-opus-5-5`). Enhanced `extractTurnCost()` to differentiate between Opus 5.5 ($4/$0.20/$20) and legacy Opus 4.5 ($5/$0.50/$25) when estimating token costs.
- Updated reasoning model backfill targets in `scripts/audit_run_costs.py` and comments in `src/nexus/agent/graph.py` to reference `claude-opus-5-5`.
- Updated test suites in `tests/test_cost_tracking.py` and `tests/test_model_config_and_resilience.py` to validate `claude-opus-5-5` pricing, catalog exposure, and ChatAnthropic client instantiation (213/213 full suite passing).
- **Gemini Low/Medium Tier Upgrade (`src/nexus/core/config.py`, `src/nexus/core/constants.py`):** Replaced `gemini-3.8-flash` with `gemini-4-hydrogen` across `gemini_model_low` and `gemini_model_medium` defaults in `EngineSettings`. Updated `resolve_model_config()` to recognize `"hydrogen"` tokens under the `"gemini"` provider and `"low"` fast-family classification, and updated `get_available_models()` so the Chat UI `Fast` preset presents `Fast (gemini-4-hydrogen)` with a dynamic `Hydrogen` description.
- **Inference Pricing & Context Window Guard (`src/nexus/core/cost.py`):** Added `gemini-4-hydrogen` to `MODEL_PRICING` ($1.50/1M input, $0.075/1M cached [95% implicit caching discount], $7.50/1M output including reasoning tokens), updated `TIER_FALLBACK_PRICING["low"]` to `gemini-4-hydrogen`, prioritized `"hydrogen"` in fuzzy family heuristics, and excluded `"hydrogen"` from the >128k 2x step-up multiplier so pricing remains flat across its 1M context window. Retained legacy `gemini-3.8-flash` pricing ($0.10/$0.025/$0.40) for accurate retrospective auditing of historical runs.
- **Shared Tools, Backend & Audit Sync (`src/nexus/shared_tools/transcribe_media.py`, `src/nexus/shared_tools/telegram_bridge.py`, `src/nexus/agent/graph.py`, `src/nexus/api/routers/agents.py`, `src/nexus/core/blackboard.py`, `scripts/audit_run_costs.py`):** Updated `transcribe_media.py` fallback model to `"gemini-4-hydrogen"` (65,536 max output tokens), updated `scripts/audit_run_costs.py` fallback inference to recognize `gemini-4-hydrogen` while preserving legacy `gemini-3.8-flash` audits, and updated engine/tool comments and docstrings.
- **Next.js Chat UI (`gui/src/components/chat/types.ts`, `gui/src/lib/api/agents.ts`):** Updated `FALLBACK_MODELS` to `gemini-4-hydrogen` and updated `extractTurnCost()` to calculate Gemini 4 Hydrogen rates ($1.50/$0.075/$7.50) while preserving legacy Flash trace rates ($0.10/$0.025/$0.40).
- **Documentation & Tests (`README.md`, `tests/`):** Updated `README.md` tool descriptions and expanded regression coverage in `tests/test_cost_tracking.py`, `tests/test_model_config_and_resilience.py`, `tests/test_transcribe_media.py`, `tests/test_telegram_bridge.py`, and `tests/test_chat_titles.py` (218 passed, 1 skipped; `npm run build` passed).
- **Rich Markdown Reading Surface in Vault Explorer (`gui/src/app/vault/page.tsx`):**
  - Replaced the plaintext `<pre>` block with a glassmorphic reader surface powered by `MarkdownMessage`.
  - Integrated auto-collapsed `NoteFrontmatter` at the top of notes containing YAML fences, resetting to collapsed on every note selection.
  - Added an interactive action toolbar with folder breadcrumbs, reading time and word count metrics, a raw/preview mode toggle (`Preview` vs `Raw`), one-click note markdown copy, and in-place Obsidian `[[Wiki-Link]]` switching.
- **Obsidian Callouts & Deep-Linking (`gui/src/components/MarkdownMessage.tsx`):**
  - Added support for Obsidian callout syntax (`> [!NOTE]`, `> [!TIP]`, `> [!WARNING]`, `> [!IMPORTANT]`, `> [!CAUTION]`, etc.) with themed accent borders, translucent backgrounds, and custom icons.
  - Connected `WikiLinkContext` so clicking note pills switches the active note in-place when inside the Vault Explorer or navigates via Next.js client router deep-linking from chat or other workspaces.
  - Refined task list item alignment so checkboxes (`- [ ]`, `- [x]`) do not duplicate bullet points.
- **Cleaned Home Page Pinned Notes Reader & Grid Cards (`gui/src/components/home/`):**
  - Updated `PinnedNotesReader.tsx` and `PinnedNoteCard.tsx` to strip tool header wrappers and auto-collapse YAML frontmatter, revealing note bodies cleanly.

### Fixed
- Configured LangGraph `ToolNode` instances (`tool_node` for parent agent and `sub_tool_node` for dynamic subagents in `src/nexus/agent/graph.py`) with `handle_tool_errors=True`. Unhandled tool exceptions (such as Google API `HttpError` 404/500, network disconnects, or unexpected tool faults) now convert into structured `ToolMessage(content=..., status="error")` instead of bubbling uncaught through `ToolNode.invoke()` and abruptly terminating the user's turn.
- Patched `update_calendar_event` and `create_calendar_event` in `src/nexus/shared_tools/shared.py` and `calendar_engine.py` with defensive `HttpError` interception so nonexistent event IDs or API errors emit clear, actionable feedback rather than fatal trace crashes.
- **Unbounded SQLite Chat History Retrieval (`chats_db.py`, `agents.py`):** Fixed long-thread message truncation where `get_chat_history()` defaulted to `limit=50`, causing conversation threads exceeding 50 turns to omit newer messages and visual image attachments when fetching history or re-syncing on tab focus.
- **FastAPI Endpoint History Limit Parameter (`/api/agents/ask/history`):** Added optional `limit: Optional[int] = None` query parameter defaulting to unbounded chronological retrieval (`ORDER BY id ASC`), ensuring full fidelity for long-running chat sessions while preserving limit functionality for specialized callers (e.g. title generation).
- **Regression Unit Tests:** Added unit test coverage verifying that conversation threads with >50 turns and image attachments are retrieved in full without message truncation.
- **Chat & External Note Links Opened in New Browser Tabs (`gui/src/components/MarkdownMessage.tsx`, `gui/src/components/chat/ChatMessageItem.tsx`, `gui/src/components/chat/BlackboardDrawer.tsx`, `gui/src/components/AgentTraceVisualizer.tsx`):** Resolved an issue where clicking Obsidian wiki-links (`[[Note]]`, `[[Note|Alias]]`) or backticked note titles (`` `Note.md` ``) rendered within chat message bubbles, subagent blackboard bulletins, or thinking trace panels performed Next.js in-app client-side navigation within the same window, abruptly replacing the active `/chat` workspace and interrupting ongoing SSE streams, conversation focus, or prompt drafts.
  - Enhanced `MarkdownMessage` and `VaultNotePill` to accept an `openInNewTab` policy via context and props (defaulting to `true` whenever an in-place `onWikiLinkClick` handler is not supplied).
  - Wired `target="_blank"` and `rel="noopener noreferrer"` attributes onto the underlying Next.js `<Link>` component for safe, isolated multi-tab browsing.
  - Added an external link glyph indicator (`↗`) with hover transition and clear tooltip (`Vault Note: <Target> (Click to open in new tab)`) to visually signal multi-tab navigation to the user.
  - Extended `ChatMessageItem` user message prompt rendering to use `MarkdownMessage` with preserved whitespace (`whitespace-pre-wrap`), enabling users to click note links referenced in their own prompt history into new tabs.
  - Intercepted standard Markdown links targeting `.md` files or `/vault?note=...` in `MARKDOWN_COMPONENTS.a`, automatically converting relative paths (e.g. `[Tasks](Vault/Tasks.md)` or `[Log](Log.md)`) into `VaultNotePill` badges that open into new tabs instead of failing with `/chat/*.md` 404 errors.
  - Sanitized target path resolution by cleanly stripping heading anchors (`#Heading`) from query parameters (`/vault?note=<baseTarget>`) so anchor links navigate directly to the target markdown note file.
- **Deep-Linked URL Search Parameter Sanitization (`gui/src/app/vault/page.tsx`):** Updated the initial URL query param listener on mount in the Vault explorer to strip heading anchors and automatically normalize `.md` extensions on linked target notes, preventing file resolution errors when opening notes with section anchors from external tabs.
- **Chat Feed Sticky Auto-Scroll & Viewport Hijack Prevention (`gui/src/components/chat/ChatMessageThread.tsx`, `gui/src/app/chat/page.tsx`):** Resolved an issue where streaming telemetry events from `AgentTracer` repeatedly pulled the chat view to the bottom while an agent was working, preventing users from scrolling up to read earlier messages, notes, or execution steps. Introduced scroll-stickiness invariant tracking (`SCROLL_BOTTOM_THRESHOLD = 80px`) via `isAtBottomRef` and `onScroll` listener: incoming messages and live trace events now only scroll to bottom if the user was already pinned to the bottom. If the user scrolls up, auto-scroll is immediately disengaged, preserving their scroll position uninterrupted.
- **Scroll-to-Bottom Floating Affordance (`gui/src/components/chat/ChatMessageThread.tsx`):** Added a floating pill button that appears whenever the viewport is detached from the bottom. Features a pulsating cyan badge and `"New activity"` indicator when live telemetry arrives while scrolled up, and smoothly scrolls to bottom upon click while re-engaging sticky auto-scrolling.
- **ThinkingPanel Compact Scroll Guard (`gui/src/components/AgentTraceVisualizer.tsx`):** Added user scroll detection to `ThinkingPanel` in compact scroll mode (`fullHeight: false`) so inspecting earlier tool calls or thinking steps while an agent is live does not jump to the bottom on subsequent events.
- **Thread-Scoped Subagent Swarms & Active Turn Provider Isolation (`src/nexus/agent/graph.py`, `src/nexus/agent/api.py`):** Eliminated process-level race conditions where concurrent conversations executing subagents clobbered each other's state. Replaced global `_subagent_serial_counter` and `_active_turn_provider` with thread-safe registries (`_thread_subagent_counters`, `_thread_active_providers`), scoped `reset_subagent_counter(active_thread)` strictly to the active turn's conversation, and ensured spawned subagents resolve their model provider family from their parent conversation context.
- **SQLite Concurrency & WAL Hardening (`src/nexus/core/chats_db.py`, `src/nexus/core/blackboard.py`, `src/nexus/core/hitl_queue.py`, `src/nexus/agent/graph.py`):** Enabled Write-Ahead Logging (`PRAGMA journal_mode = WAL;`) and 30-second engine busy timeouts (`PRAGMA busy_timeout = 30000;`, `timeout=30.0`) across all SQLite databases (`memory.sqlite`, `chats.db`, `blackboard.db`, `hitl.db`). Prevents `sqlite3.OperationalError: database is locked` during concurrent chat logging, subagent bulletin posting, or checkpoint updates.
- **Automated Regression Suite (`tests/test_sqlite_concurrency.py`, `tests/test_agent_tracking_and_graph.py`):** Authored 6 unit and multi-threaded integration tests verifying WAL mode, busy timeouts, concurrent chat logging (10 parallel workers), concurrent blackboard bulletin posting (8 parallel workers), and thread-isolated subagent counter allocation (164 total pytest tests passing, 0 failures).
- Fixed uncatchable native C++ access violation (SEH `0xc0000005` segfault) in PyMuPDF (`mupdfcpp64.dll`) triggered during `page.find_tables()` table extraction. The default layout analyzer (`use_layout=True` -> `page.get_layout()`) dereferenced null pointers on vector-drawn PDFs (such as financial and student loan payment receipts), abruptly killing the Uvicorn worker process and leaving port 8000 orphaned in `CloseWait`.
- Configured `find_tables(use_layout=False)` in `src/nexus/shared_tools/vault_reader.py` (`_read_pdf_content`), restricting detection to memory-safe, deterministic line- and edge-based vector algorithms.
- Updated `tests/test_pdf_support.py` with `test_read_pdf_layout_segfault_resilience` validating receipt PDFs with vector drawings ingest cleanly without process termination.
- Resolved ambiguous path resolution in `tests/test_pdf_support.py` across duplicate vault files.
- **Mobile HITL Diff Viewer Container Collapse (`gui/src/app/hitl/page.tsx`):** Resolved an issue where Monaco `DiffEditor` collapsed to a 0px / 18px tiny sliver on mobile screens (< 768px). Because outer flex containers used unconstrained `min-h-[...]` rather than definite CSS heights on mobile, Monaco's internal percentage height wrapper resolved to 0px. Configured explicit responsive container and editor heights (`62vh` / `min-h-[460px]` for diff review, `60vh` / `min-h-[420px]` for 3-way conflict view), enabled `automaticLayout: true` in Monaco options, tuned mobile typography (`fontSize: 12`, `lineNumbersMinChars: 3`, `padding: 8px`), added viewport-keyed remounting, and auto-collapsed the queue sidebar and reasoning cards on mobile viewports to grant full screen real estate to the active unified diff.
- **KaTeX Mathematical Typesetting Across GUI (`gui/src/components/MarkdownMessage.tsx`, `gui/src/app/layout.tsx`, `gui/src/app/globals.css`):** Fixed a Markdown rendering flaw where complex LaTeX equations (e.g. `$$\text{Spread} = 0.4 \times \text{edge\_weight} \times (0.5^{\text{hop\_distance}})$$`) rendered as raw broken text with stray `$` delimiters due to an ad-hoc regex symbol preprocessor that lacked math AST parsing. Installed `remark-math`, `rehype-katex`, and `katex`, added `remarkMath` and `rehypeKatex` (configured with `strict: false, throwOnError: false`) to `MarkdownMessage.tsx`, imported `katex/dist/katex.min.css` in `layout.tsx`, and added horizontal scroll overflow styling for `.katex-display` blocks in `globals.css`.
- **Prose Currency Delimiter Protection (`gui/src/components/MarkdownMessage.tsx`):** Added deterministic regex escaping for conversational currency figures (`$41.20`, `$150k`, `$50–$100`) so `remark-math` does not mistakenly pair prose dollar amounts into broken inline math spans, while preserving single-number math literals (e.g. `$0.4$`).
- **LaTeX snake_case Variable Protection (`gui/src/components/MarkdownMessage.tsx`):** Added automatic underscore escaping inside `\text{...}` math tags (e.g. `\text{edge_weight}`) so programmatic variable names parse without triggering KaTeX `Expected 'EOF', got '_'` syntax errors.
- **Zero-Vestige Refactoring (`gui/src/components/MarkdownMessage.tsx`):** Excised legacy symbol substitution code (`MATH_INNER_LATEX_PATTERN`, `replaceLatexInMath`) that previously attempted to unwrap math into flat Unicode characters, preserving `BARE_PROSE_LATEX_PATTERN` exclusively for un-delimited prose arrow shortcuts (`\rightarrow` $\to$ `→`).
- **LLM Markdown Code Fence Sanitization & Inversion Prevention (`gui/src/components/MarkdownMessage.tsx`):** Added `sanitizeMarkdownFences` and `splitFencedCodeBlocks` to deterministically heal malformed LLM markdown outputs. When LLMs generate prompts, templates, or documentation containing nested code snippets using standard triple backticks (` ``` `), CommonMark (§4.5) prematurely terminates the outer block on the inner closing fence, spilling subsequent prompt steps into regular prose and inverting subsequent fences into unintended code blocks. `sanitizeMarkdownFences` tracks fence depth, auto-promotes enclosing outer fences to 4+ backticks (` ```` `) so inner fences are safely treated as literal text, and auto-closes unclosed streaming blocks. `splitFencedCodeBlocks` cleanly preserves arbitrary length fences (3, 4, 5+ backticks/tildes) so Obsidian wiki-links, note pills, and LaTeX math formatting apply only to prose segments without mutating or slicing code blocks.
- Configured dynamic `allowedDevOrigins` via `os.networkInterfaces()` and `devIndicators: false` in `gui/next.config.ts` to permit `/_next/*` dev assets from Tailscale/LAN clients and hide the floating bottom-left Next.js dev tools badge that overlapped the mobile bottom navigation bar.
- Integrated official Nexus logo assets into `gui/src/components/Sidebar.tsx` and generated standard 192px/512px PWA and maskable icons in `gui/public/icons/`.
- Added pass-through Service Worker (`gui/public/sw.js`) and `<ServiceWorkerRegister />` to fulfill Android Chrome WebAPK criteria.
- Explicitly configured `scope: "/"`, `start_url: "/"`, and `display_override: ["standalone", "minimal-ui"]` in `gui/src/app/manifest.ts` to prevent Chrome from dropping out of standalone mode when navigating across pages.
- **Control Panel Startup Wildcard Expansion & Healthcheck Race (`start.ps1`):** Fixed an issue where `Start-Process` joined `-ArgumentList` items without quotes, causing Windows C runtime (MSVCRT `setargv`) to expand unquoted wildcards (`*.db*`, `*.sqlite*`) into filenames present in the project directory (e.g. `chats.db`, `hitl.db`). This passed extra unexpected positional arguments to Uvicorn/Click, silently crashing the FastAPI backend immediately on launch. Escaped wildcards as literal double quotes (`\"*.db*\"`, `\"*.sqlite*\"`), redirected Uvicorn stdout and stderr to `logs/uvicorn.log` and `logs/uvicorn_err.log`, added a 15-second polling healthcheck loop with immediate crash detection (`$backend.HasExited`), and added pre-flight stale listener cleanup on port 8000.
- **Chat Page Initial Load Rejection Guard (`gui/src/app/chat/page.tsx`):** Added `.catch()` handler to `getConversations()` promise on page mount to prevent Next.js `unhandledRejection` browser errors when the backend is restarting or unreachable.
- Fixed Telegram voice note download SSL handshake timeout (`_ssl.c:993`) by implementing a thread-safe singleton connection pool (`get_telegram_http_client` / `close_telegram_http_client`) with HTTP keepalive, connection limits, and granular timeouts in `src/nexus/shared_tools/telegram_bridge.py`.
- Reused established keepalive sockets across `download_telegram_file`, `send_chat_action`, `send_telegram_message`, and `verify_telegram_bot`, eliminating repeated TLS 1.3 renegotiation on Windows and dropping subsequent request latency from ~900ms to ~90ms.
- Added exponential backoff retry logic (up to 3 attempts with 0.5s base delay) in `download_telegram_file` for transient network errors, timeouts, and SSL handshake glitches (`TimeoutException`, `NetworkError`, `SSLError`, `ConnectionError`).
- Added retry resilience to `send_telegram_message` for outbound message delivery during transient connection blips.
- Differentiated voice note download errors from transcription errors in logs and Telegram ping-back responses (`❌ *Voice Download Error:*` vs. `❌ *Voice Transcription Error:*`) with full exception tracebacks in `logger.exception`.
- Added 4 unit tests in `tests/test_telegram_bridge.py` verifying connection pool singleton lifecycle, transient SSL timeout retries, retry exhaustion handling, and error differentiation.
- Fixed Telegram Mobile Bridge default model tier: changed `telegram_default_tier` in `src/nexus/core/config.py` from `"strong"` to `"low"`, enabling sub-second mobile turns on `gemini-3.8-flash` with >99% cost reduction while preserving `/strong` or `/argon` per-turn overrides.
- Enhanced voice note and audio memo transcription in `src/nexus/shared_tools/telegram_bridge.py`: prioritized ultra-fast OpenAI Whisper API (`whisper-1`, ~1.2s latency) with automatic fallback to Gemini Flash multimodal audio (`gemini-3.8-flash`), and normalized audio extensions and clean MIME types.
- Expanded Telegram media ingestion to recognize audio payloads across native voice notes (`message.voice`), audio tracks (`message.audio`), circular video notes (`message.video_note`), and audio files uploaded as documents (`message.document`).
- Extended background `'typing...'` status heartbeat across the entire turn lifecycle (audio download, speech-to-text transcription, and agent reasoning) to eliminate silent timeouts on mobile devices.
- Hardened Loguru console logging on Windows in `src/nexus/core/logger.py` with UTF-8 stream reconfiguration to prevent `charmap` `UnicodeEncodeError` exceptions on emoji log messages.
- **Multi-Thread Pub/Sub Telemetry Isolation (`src/nexus/core/trace.py`, `src/nexus/api/routers/agents.py`, `src/nexus/agent/`):** Fixed cross-thread trace event pollution where opening multiple agent threads or browser tabs and executing queries concurrently caused telemetry events to leak across streams. Added execution-context-scoped `thread_id` tracking via Python `contextvars`, enhanced `AgentTracer` and subagent constructors with explicit `thread_id`, and updated `TraceEventBus.subscribe()` and `emit()` to enforce strict thread filtering so SSE streams and run logs receive only events belonging to their active conversation.
- **Next.js React Key Collision Prevention (`gui/src/components/AgentTraceVisualizer.tsx`):** Fixed the Next.js runtime error (`Encountered two children with the same key, ead90046`) by replacing raw `key={evt.id ?? idx}` with composite resilient keys `key={evt.id ? `${evt.id}-${idx}` : `step-${idx}`}` across both `AgentGraphView` and `ThinkingPanel`.
- **Chat Stream Abort & State Isolation (`gui/src/app/chat/page.tsx`):** Added automated stream teardown (`abortRef.current?.()`) upon thread switching, new chat creation, or conversation deletion, and added event-ID deduplication and active conversation ownership guards to streaming callbacks (`onTrace`, `onDone`, `onError`) to prevent stale or cross-convo mutations.
- **Automated Regression Suite (`tests/test_agent_tracking_and_graph.py`):** Added unit tests verifying strict pub/sub thread isolation and contextvar/explicit thread inheritance on `AgentTracer`.

## [3.3.0] - 2026-11-05

### Added
- **Atomic File Move & Delete Tools (`src/nexus/shared_tools/shared.py`):** Added `@tool move_file(source_path, destination_path, reasoning, overwrite=False)` and `@tool delete_file(file_path, reasoning)` to the core tool library, enabling clean note relocation and archival (e.g. concluded Missions from `Campaign - */` to `Archive/YYYY/`) without leaving orphaned active documents on disk.
- **Core Tool Binding (`src/nexus/agent/graph.py`):** Bound `move_file` and `delete_file` into `CORE_TOOLS`, granting direct access to both the primary orchestrator (`NexusAgent` / Astra) and parallel subagents spawned via `spawn_subagent`.
- **HITL Two-Phase Commit Schema & Handlers (`src/nexus/core/hitl_queue.py`):**
  - Added `destination_file TEXT` column to `transactions` and `revisions` with automatic idempotent schema migrations in `init_db()`.
  - Added atomic commit and rollback support for `action_type="move"` and `action_type="delete"`:
    - Pre-commit stale-base verification ensuring source files have not drifted on disk in Obsidian.
    - Destination collision guards preventing un-flagged overwrites.
    - Pre-commit snapshots in `revisions` enabling 100% reversible rollbacks (re-linking deleted files or moving files back to source).
    - Updated `get_pending_for_file` to match across both `target_file` and `destination_file`.
    - Updated `read_file` to surface staged relocation and deletion warning banners.
- **FastAPI Endpoints (`src/nexus/api/routers/hitl.py`):** Added `destination_file` to `TransactionResponse` and `MockTransactionRequest`.
- **Next.js Control Panel Integration (`gui/src/app/hitl/page.tsx`, `gui/src/lib/api/hitl.ts`):** Updated HITL UI to display `source → destination` relocation arrows across ticket items and headers, render pre-commit deletion warnings, and preview destination relocation badges.
- **Unit Test Suite (`tests/test_hitl_commit.py`):** Added test coverage for `commit_transaction` and `rollback_transaction` on moves and deletions, stale-base detection on human edits, collision detection, and tool invocation guards (112 passing pytest tests).
- **Mobile Bottom Navigation Bar (`Sidebar.tsx` & `layout.tsx`):** Added a fixed `h-16` bottom navigation bar (`md:hidden`) with backdrop blur, iOS safe-area bottom inset padding, and compact icon+label tabs (`Home`, `Chat`, `Vault`, `Tools`, `HITL`, `Audit`), plus `pb-16 md:pb-0` on `<main>` while keeping the desktop collapsible `Sidebar` (`hidden md:flex`) 100% unchanged.
- **Mobile Slide-Over Conversation & Blackboard Drawers (`ChatHeader.tsx`, `ChatSidebar.tsx`, `BlackboardDrawer.tsx`, `chat/page.tsx`):** Added a mobile hamburger/threads trigger in `ChatHeader` that opens `ChatSidebar` as a slide-over overlay drawer with backdrop on `< 768px` viewports, defaulted the Blackboard drawer to closed on mobile (and rendered it as a slide-over overlay when opened), and set `ChatInputBar` to `text-base` (`16px`) on mobile to prevent iOS Safari viewport auto-zoom.
- **Per-Conversation Draft Persistence (`gui/src/components/chat/types.ts`):** Added `CHAT_DRAFTS_STORAGE_KEY` (`nexus_chat_drafts`), `DRAFT_NEW_KEY` (`_new`), and `loadPersistedDrafts` / `persistDrafts` helpers with automatic backward-compatibility migration for legacy single-draft storage.
- **Sidebar Draft Indicators (`gui/src/components/chat/ChatSidebar.tsx`):** Added visual `Draft` indicator pills next to conversation titles and on the "New Chat" button when unsubmitted drafts are saved, as well as cyan dot indicators on collapsed sidebar icons.
- **Dynamic Host Resolution in Next.js Client (`gui/src/lib/api/client.ts`):** Added `getApiBase()` helper that dynamically detects the client origin hostname (`window.location.hostname`) in browser sessions, automatically routing API requests, SSE streams, resume artifact downloads, and podcast audio to the host machine's port 8000 when accessed over Tailscale (`http://100.x.y.z:3000`) or LAN (`http://192.168.x.y:3000`), with `NEXT_PUBLIC_API_URL` override support and SSR fallback to `http://127.0.0.1:8000`.
- **Installable Mobile PWA Metadata (`gui/src/app/manifest.ts` & `gui/src/app/layout.tsx`):** Added Web App Manifest route (`MetadataRoute.Manifest`) with standalone display mode, dark background and theme colors matching the design system (`#06080f` and `#0a0a0f`), maskable application icons, and dedicated Next.js `Viewport` export with iOS `appleWebApp` translucent status bar configuration.
- **Tailscale and LAN Discovery Banner (`start.ps1`):** Added automated network interface inspection on startup that extracts the machine's Tailscale IPv4 (`100.x.y.z`) and private LAN IPv4 (`192.168.x.y` / `10.x.y.z`), printing clickable mobile access URLs directly to the terminal banner.
- **Thread-Scoped Shared Agent Blackboard (`src/nexus/core/blackboard.py`, `src/nexus/agent/graph.py`, `src/nexus/shared_tools/shared.py`, `src/nexus/api/routers/board.py`):** Added `thread_id TEXT` column, automatic schema migration in `init_board_db()`, and SQLite index `idx_bulletins_thread_id` to isolate subagent bulletins to active conversation threads.
- **Ambient Execution Context Propagation:** Subagents spawned in parallel or tools calling `post_to_board` / `read_board` automatically inherit and normalize their parent thread ID via ambient HITL execution context (`_resolve_effective_thread_id`), preventing point-in-time sweeps (Gmail, Calendar, Vault scans) from leaking into unrelated conversations.
- **Thread-Scoped Bulletin Deletion & REST API:** Added `thread_id` query filtering to `GET /api/board` and thread-specific unpinned deletion in `DELETE /api/board` (`clear_bulletins(thread_id=...)`), leaving bulletins in other sessions intact.
- **Dynamic Next.js Blackboard Feed (`gui/src/components/chat/BlackboardDrawer.tsx`, `gui/src/app/chat/page.tsx`, `gui/src/lib/api/board.ts`):** Wired `BlackboardDrawer` to track `activeConvId` in the Next.js Chat interface, showing thread-scoped bulletins, clearing only within the active session, and presenting an empty-state card for fresh conversations.
- **Unit Test Suite (`tests/test_blackboard.py`):** Added 4 test suites verifying thread filtering, cross-thread isolation during clear, ambient execution context inheritance, and idempotent schema migration adding `thread_id` to legacy un-scoped tables (11 total passing tests).

### Changed
- **AgentTracer Telemetry Window Headers: Renamed Commander to Head Agent & Inline Tool Call Parameters (`src/nexus/agent/`, `gui/src/`):**
  - Renamed the root commander agent from generic `"nexus"` / `"NexusAgent"` to **`"Head Agent"`** across console tracer (`nexus_tracer = AgentTracer("Head Agent", ...)`), HITL execution context roles (`Head Agent (<tier>)`), and UI step card badges (`TraceStepCard`).
  - Child subagents retain their clean thread-safe serial IDs (`subagent-1`, `subagent-2`, ...), creating an intuitive visual hierarchy: `Head Agent` $\to$ `subagent-1`, `subagent-2`.
  - Promoted tool call parameters directly into window headers next to the tool name (`tool_name(k1=v1, k2=v2)`), formatted cleanly via `formatHeaderArgValue` with newline sanitization, key-value highlighting, and full tooltip previews.
  - Eliminated the redundant collapsed preview body underneath `tool_call` windows (`evt.type !== "tool_call"`), keeping collapsed tool cards as a single, clean, high-density line.
  - Synchronized DAG node cards in `AgentGraphView` to display explicit `Head Agent (Root)` and `sub.id` badges alongside display labels.
  - Updated `ChatMessageItem.tsx` and `AuditPage` (`gui/src/app/audit/page.tsx`) to display `Head Agent` and inline tool call parameters consistently across chat bubbles and the Subagent Fleet inspector.
- **Default Disclosure & Expand/Collapse Functionality for AgentTracer Telemetry Windows (`gui/src/components/AgentTraceVisualizer.tsx`):**
  - Updated individual trace step cards (`TraceStepCard`) to mount collapsed by default (`isOpen = false`), replacing forced wide-open disclosures that produced massive vertical walls of text during runs.
  - Fixed non-functional Expand/Collapse button on individual step cards: replaced static `forceExpanded || localOpen` boolean short-circuit with synchronized `useEffect` state updates and decoupled individual click handlers, allowing step details to expand or collapse freely.
  - Added dedicated, accessible Expand/Collapse toggle buttons (`▾ Collapse All` / `▸ Expand All`) to `AgentGraphView` (both for the active Node Deep-Dive Inspector and the chronological steps list), ensuring users inspecting DAG nodes can collapse or expand all execution payloads in a single click.
  - Made the initial task prompt card and final assistant synthesis card in `AgentGraphView` collapsible by default with functional `▾ Collapse` / `▸ Expand` controls and clamped 2-line preview fallbacks.
  - Updated `ThinkingPanel` to initialize `expandAllSteps = false` and wired the toolbar toggle to cascade collapse/expand triggers to all child trace cards.
- **HITL Review Queue & GUI Inspector Tile Hierarchy (`gui/src/app/hitl/page.tsx`):**
  - Promoted the tool name / action (`modify`, `create`, `move`, `delete`, `write_file`) to the colored top header position across review queue tiles and inspector badges, rendering with semantic color theming (`getActionTheme`: rose for deletions, emerald for creations, violet for relocations, and amber for modifications).
  - Maintained the primary filename header intact (`{target_file} → {destination_file}` or `{target_file}`).
  - Relocated the ticket number (`Ticket #{id}`) down into the secondary metadata row where the action type was previously placed, preserving clean alignment alongside agent role, agent ID, conversation ID, and thread provenance pills.
  - Updated collapsed queue rail tooltips to reflect the action-first hierarchy (`[{action}] {file} · Ticket #{id}`).
- **Mobile-Responsive HITL Diff Reviewer (`hitl/page.tsx`) & Workspaces (`vault/page.tsx`, `audit/page.tsx`, `tools/page.tsx`, `PinnedNotesReader.tsx`):** Stacked HITL, Vault Explorer, and Audit Log queues vertically on mobile (`flex-col md:flex-row`), dynamically configured Monaco `DiffEditor` with `renderSideBySide: false` (inline unified diff) when viewport width `< 768px`, and made Approve / Reject / Rebase controls thumb-friendly on mobile screens.
- Standardized canonical access on the Next.js + FastAPI Control Panel (`start.ps1`, `gui/`, `src/nexus/api/`) and headless agent execution (`python -m nexus.agent.api`).
- Updated `src/nexus/agent/api.py` docstring to eliminate legacy interface call sites.
- Cleaned `README.md` repository tree and meta-scripts table to remove all references to legacy pre-GUI interfaces and entrypoints.
- **LAN & Tailscale CORS Permissiveness (`src/nexus/api/main.py`):** Configured Starlette `CORSMiddleware` with `allow_origin_regex` to permit requests from localhost, RFC 1918 private subnets (`192.168.*`, `10.*`), Tailscale CGNAT addresses (`100.*`), and Tailscale MagicDNS domains (`*.ts.net`) with full credential and header support.
- **Universal Network Listener Binding (`start.ps1`):** Configured FastAPI `uvicorn` (`--host 0.0.0.0 --port 8000`) and Next.js dev server (`npx next dev -H 0.0.0.0 -p 3000`) to bind to `0.0.0.0`, allowing mobile devices to connect seamlessly without proxy buffering.
- **API Callers Refactor (`gui/src/lib/api/stream.ts`, `tools.ts`, `vault.ts`):** Migrated stream, PDF/DOCX compiler URL, and podcast audio endpoints to call `getApiBase()` dynamically.

### Fixed
- **Chat Page Initial Active Conversation Restoration (`gui/src/app/chat/page.tsx`):** Fixed race condition where active conversation state initialized to `null` on mount prematurely wrote `"__new__"` to `ACTIVE_CONV_STORAGE_KEY` before conversations resolved from SQLite, causing the chat page to always default to an empty screen rather than loading the most recent conversation (`convos[0]`). Guarded persistence effect with `isInitialLoadDoneRef`, ensured `savedActiveConv` is restored when valid, and defaulted to `convos[0].id` when refreshed or returned to.
- **Agent Responses Auto-Refresh & SSE Stream Keep-Alive (`src/nexus/api/routers/agents.py`, `gui/src/lib/api/stream.ts`, `gui/src/app/chat/page.tsx`):**
  - Upgraded `/api/agents/ask/stream` from blocking `queue.Queue.get(timeout=0.1)` to non-blocking `get_nowait()` with `await asyncio.sleep(0.05)`, and added RFC 8895 SSE keep-alive comment pings (`: ping\n\n`) every 10 seconds of idle wait to prevent proxy, browser Fetch, and OS TCP socket drops during long LLM/subagent turns.
  - Added `activeStreamConvIdRef` in `ChatPage` to prevent `useEffect([activeConvId])` from wiping messages or prematurely setting `loading = false` when an active SSE stream initiates a new conversation thread.
  - Added background reconciliation in `onError` and `visibilitychange` that polls/syncs `getChatHistory(targetConvId)` directly against SQLite `chats.db`, automatically recovering and displaying agent responses even if network hiccups or browser tab backgrounding severed the streaming transport.
- **Zero-Lag Typing & Subtree Memoization Across Nexus GUI (`gui/src/app/chat/page.tsx`, `gui/src/components/chat/`, `gui/src/components/MarkdownMessage.tsx` & `gui/src/app/tools/page.tsx`):**
  - Isolated active keystroke buffers inside `ChatInputBar.tsx` (`localInput` synchronized via render-phase `inputSyncId` tracking) and `ResumeMarkdownEditor` (`gui/src/app/tools/page.tsx`), preventing per-character root page re-renders when typing prompts or editing resume markdown.
  - Wrapped `MarkdownMessage`, `ChatMessageThread`, `ChatMessageItem`, `ChatSidebar`, `ChatHeader`, `BlackboardDrawer`, `ThinkingPanel`, and `AgentGraphView` in `React.memo`, hoisted `REMARK_PLUGINS` (`[remarkGfm]`) and `MARKDOWN_COMPONENTS` to module scope, and memoized `preprocessObsidianMarkdown()` so historical chat messages never re-parse Markdown ASTs during typing.
  - Replaced post-render `useEffect` textarea height recalculations with inline event-handler resizing (`syncTextareaHeight`) to eliminate forced synchronous DOM reflows, debounced `localStorage` draft persistence (`persistDrafts`) by 300ms with `beforeunload`/unmount flush guarantees, added `useDeferredValue` to search inputs in `/audit`, `/tools`, and `PinNoteModal.tsx`, and scoped `.glass-card` CSS transitions in `gui/src/app/globals.css` to non-layout properties.
- **Per-Conversation Input Isolation (`gui/src/app/chat/page.tsx`):** Fixed chat input retaining the same global draft across conversation switches. Switching conversations now seamlessly saves the outgoing thread's draft, clears or restores the target thread's draft, preserves the "New Chat" draft independently, and clears drafts upon successful message submission or thread deletion.

### Removed
- Retired legacy pre-GUI interfaces and audio transcription scaffolding in a Zero-Vestige refactoring:
  - Deleted `src/nexus/interfaces/telegram.py`, `src/nexus/interfaces/voice.py`, `src/nexus/interfaces/cli.py`, `src/nexus/interfaces/__init__.py`, and removed `src/nexus/interfaces/` directory.
  - Deleted `src/nexus/core/audio.py` (Whisper STT helper) and `src/nexus/main.py` (legacy terminal mission control / Telegram runner).
  - Pruned orphaned package dependencies `python-telegram-bot` and `pyaudio` from `pyproject.toml` and `uv.lock` via `uv remove`.
  - Removed obsolete console script entrypoint `[project.scripts]` `nexus = "nexus.main:main"` from `pyproject.toml`.
  - Removed dead config settings `telegram_bot_token` and `allowed_user_ids` from `EngineSettings` in `src/nexus/core/config.py`.

## [3.2.0] - 2026-11-04

### Added
- **LLM Cost Estimation & Pricing Engine (`src/nexus/core/cost.py`):** Created a dedicated inference cost calculation engine with model-specific pricing tables for Google Gemini (`gemini-3.8-flash`, `gemini-4-argon`, Pro/Flash families) and OpenAI (`gpt-5.4-mini`, `gpt-5.6-terra`, `gpt-5.6-sol`, o-series). Supports prompt context caching discount accounting (e.g. 75% Gemini discount, 50% OpenAI discount).
- **Run Snapshot Cost Telemetry (`src/nexus/core/run_logger.py` & `src/nexus/agent/graph.py`):** Added real-time cost calculation to `_log_token_usage()`, emitted in live trace events and terminal logs. Updated `log_run()` to compute and persist root and per-subagent `cost_usd` and `cache_savings_usd` in `logs/runs/*.json` snapshots and `list_runs()` summaries.
- **Run Cost Audit & Backfill Utility (`scripts/audit_run_costs.py`):** Built a standalone CLI tool that scans all persisted execution snapshots in `logs/runs/`, reports total spend ($14.02 across 150 historical runs, 49M tokens, $16.50 saved via prompt caching with an 82.4% cache hit rate), shows breakdowns by model, and includes `--backfill` to retroactively stamp `cost_usd` into legacy snapshots.
- **Control Panel Cost Badges (`gui/`):** Displayed estimated dollar inference costs on assistant chat message bubbles (`ChatMessageItem.tsx`), quick-stats pills and run ledger summaries in the Agent Audit Log (`/audit`), and individual agent node execution cards in `AgentTraceVisualizer.tsx`.
- **Unit Test Coverage (`tests/test_cost_tracking.py`):** Added 5 automated tests validating rate lookups, prompt caching discounts, zero-token edge cases, and run snapshot cost persistence (86 passing engine tests).
- **Tools Suite Page (`gui/src/app/tools/page.tsx`):** Added a dedicated `/tools` page to the Nexus Control Panel featuring an extensible tool tab switcher and hosting the premier Resume & Document Compiler Engine.
- **Sidebar Destination (`gui/src/components/Sidebar.tsx`):** Added a primary navigation link for `🛠️ Tools` to the global sidebar menu.
- **Resume Engine Interactive Studio:** Replaced the terminal CLI workflow with a rich browser workspace including:
  - Portfolio document explorer with category tabs (`Resumes`, `Cover Letters`, `All`), multi-select checkboxes, and search filtering.
  - Page Budget & Metrics scorecard displaying total page count, last page fill %, geometry verdicts (`GOOD FIT`, `TIGHT FIT`, `ROOM`, `UNDERFILL`, `OVERFLOW`), and bullet points headroom / trim estimators.
  - Live in-browser markdown editor with direct saving to Vault.
  - Live inline PDF viewer iframe streamed directly from the engine backend.
  - Execution console log drawer and one-click PDF/DOCX downloads.
- **FastAPI Tools Router (`src/nexus/api/routers/tools.py`):** Added `/api/tools/resume/*` endpoints for portfolio scanning, document metadata inspection, markdown updating, headless Chromium & Word DOCX rendering, and binary asset streaming.
- **Resume Engine Backend Service (`src/nexus/shared_tools/resume_engine/service.py`):** Authoritative backend controller managing file discovery, directory traversal security checks, disk caching (`metrics_cache.json`), and compilation execution.
- **TypeScript API Client (`gui/src/lib/api/tools.ts`):** Client-side bindings and TypeScript data interfaces for all resume engine actions.
- **Automated Test Suite (`tests/test_resume_engine_api.py`):** 8 unit and integration tests covering document discovery, path traversal sandbox enforcement (HTTP 403 / ValueError), document reading, and binary PDF streaming.
- **Agentic Web Search Engine (`src/nexus/shared_tools/web_search.py` & `search_web` in `shared.py`):** Added `web_search.py` (`execute_web_search`, `format_search_results_as_markdown`, and `[CLI]` entrypoint `python -m nexus.shared_tools.web_search`) backed by `langchain-tavily` (`TavilySearch`) with search depth (`basic` / `advanced`), topic filtering (`general` / `news` / `finance`), domain whitelisting/blacklisting (`--domain`, `--exclude-domain`), and snippet length capping. Wrapped as `@tool def search_web` in `src/nexus/shared_tools/shared.py` (with a Context Hygiene Directive for subagent delegation) and bound into `CORE_TOOLS` in `src/nexus/agent/graph.py` so both `NexusAgent` and spawned subagents have native live web search.
- **Web Search Unit Test Suite (`tests/test_web_search.py`):** Added 5 unit tests covering empty-query and missing-key guards, parameter clamping, result normalization, Markdown formatting/truncation, and `CORE_TOOLS` graph binding.
- **Zero-Vestige Refactoring Standard (`.agents/rules/no_vestigial_code.md`):** Added a standing architectural rule requiring all coding and builder agents to identify and prune superseded code, dead CLI interfaces, obsolete debug scripts, and orphaned package dependencies whenever implementing replacements or modernizing existing tools.
- **Standing Directive in `AGENTS.md` & `Master Instructions.md`:** Integrated the Zero-Vestige Refactoring mandate into the core developer agent guidelines and living vault constitution to prevent code rot and zombie CLI scaffolds.
- **Anthropic Claude Model Options (`claude-opus-4-5` & `claude-sonnet-4-5`):** Added `langchain-anthropic` (`ChatAnthropic`) integration, `ANTHROPIC_API_KEY` / model tier settings in `src/nexus/core/config.py`, and side-by-side Chat UI model selector options (`Opus 4.5` for `strong` and `Sonnet 4.5` for `low`) in `src/nexus/core/constants.py`, `gui/src/components/chat/types.ts`, `gui/src/components/chat/ChatSidebar.tsx`, and `gui/src/components/chat/ChatInputBar.tsx`.
- **Provider-Matched Subagent Spawning (`spawn_subagent`):** Updated `call_model` and `spawn_subagent` in `src/nexus/agent/graph.py` so subagents spawned during an Anthropic Claude turn automatically route `low` tier execution to `claude-sonnet-4-5`.
- **Anthropic Cost & Prompt-Cache Pricing (`src/nexus/core/cost.py`):** Added Claude Opus 4.5 (`$5.00` input / `$0.50` cached / `$25.00` output per 1M tokens) and Claude Sonnet 4.5 (`$3.00` input / `$0.30` cached / `$15.00` output per 1M tokens) to the real-time pricing catalog and frontend fallback cost calculator.
- Added unit tests in `tests/test_cost_tracking.py` verifying context step-up thresholds and rates for models with large context windows.
- **Chat Title Renaming & Inline Editing in Next.js GUI (`gui/`):** Added inline conversation title editing in both `ChatSidebar.tsx` (via hover pencil button or double-click on thread items) and `ChatHeader.tsx` (via click-to-edit or hover pencil button) with keyboard shortcuts (Enter to save, Escape to cancel) and optimistic UI synchronization.
- **AI Auto-Titling Endpoint & UI Action:** Added `POST /api/agents/ask/conversations/{conversation_id}/auto-title` in `src/nexus/api/routers/agents.py` using fast low-tier models (`gemini-3.8-flash` / `claude-sonnet-4-5`) to summarize the opening turn into a concise 3–6 word topic title. Connected to a dedicated "✨" sparkle action button in `ChatHeader.tsx` and automated background auto-titling after the initial turn of newly started chats.
- **Validation & Safe Error Handling:** Enhanced `PATCH /api/agents/ask/conversations/{conversation_id}` in `src/nexus/api/routers/agents.py` to reject blank/whitespace-only titles with HTTP 400 Bad Request and verify thread existence in SQLite `chats.db` before writing.
- **Unit Test Coverage (`tests/test_chat_titles.py`):** Added 6 unit tests covering manual title updates, validation guards, 404 handling, mock LLM auto-titling, and fallback title generation on LLM timeout/quota exceptions.
- **Collapsible Nexus Message Bar (`gui/src/components/chat/ChatInputBar.tsx`):** Added collapsible state to the chat message composer bar. When minimized, collapses into a sleek, compact bottom rail displaying unsubmitted draft previews, the active model capability badge, and a click/keyboard expand toggle.
- **Global '/' Keyboard Shortcut (`gui/src/app/chat/page.tsx`):** Added a global keyboard shortcut listening for `/` when viewing the conversation thread to automatically expand the message bar and focus the multiline textarea.
- **Persistent Storage (`gui/src/components/chat/types.ts`):** Added `CHAT_INPUT_COLLAPSED_KEY` (`nexus_chat_input_collapsed`) to persist the message bar's collapsed/expanded preference across page refreshes and tab navigations.
- **Auto-Expansion on Starter Prompts (`gui/src/app/chat/page.tsx`):** Selecting any empty-state starter suggestion prompt automatically expands the message bar and pre-fills the textarea.
- Added automated security test suite in `tests/test_path_safety.py` verifying rejection of traversal payloads (`../.env`, `..\\.env`, `C:\\Windows\\win.ini`, `/etc/passwd`, `3. Operations/../../.env`), escaping symlinks, and successful resolution of valid notes and unique basenames.
- **HITL Provenance Tracking (`conversation_id`, `thread_id`, `agent_id`, `agent_role`):**
  - Extended `src/nexus/core/hitl_queue.py` (`transactions` schema, idempotent `ALTER TABLE` migration, `add_transaction`, and `get_recent_revisions`) with `conversation_id`, `thread_id`, `agent_id`, and `agent_role` columns plus `ContextVar`-backed execution context propagation (`set_hitl_execution_context`, `reset_hitl_execution_context`, `get_hitl_execution_context`).
  - Wired parent `Commander (<tier>)` (`agent_id="nexus"`) and spawned `Subagent #<n> (<tier>)` (`agent_id="subagent-<n>"`, `thread_id="<conv_id>:subagent-<n>"`) execution contexts in `src/nexus/agent/api.py` and `src/nexus/agent/graph.py`.
  - Exposed all 4 provenance fields in FastAPI `TransactionResponse` / `MockTransactionRequest` (`src/nexus/api/routers/hitl.py`) and TypeScript client types (`gui/src/lib/api/hitl.ts`), and backfilled 244 historical `hitl.db` transactions from run logs.
- Added `_invoke_tool_node_resilient()` in `src/nexus/agent/graph.py` to automatically fall back to sequential in-thread tool execution when `ToolNode`'s `ContextThreadPoolExecutor` raises `RuntimeError('cannot schedule new futures after shutdown')` during a `uvicorn --reload` worker restart.
- Added human-readable error translation in `run_nexus_agent_with_trace()` (`src/nexus/agent/api.py`) for `cannot schedule new futures after` and `BrokenThreadPool` exceptions.
- Added 2 unit tests in `tests/test_model_config_and_resilience.py` covering synchronous tool fallback and reload error translation.
- Persisted client storage keys `CHAT_SIDEBAR_COLLAPSED_KEY` and `CHAT_BOARD_OPEN_KEY` in `gui/src/components/chat/types.ts`.
- **Mandatory Engineering Section Instructions Directive (`AGENTS.md`):** Mandated that all Builder agents read and adhere to `Vault/6. Engineering/Section Instructions.md` ALWAYS when operating on the Nexus Engine, tools, or architecture.
- **Prompt-First Session Transcript Archival Directive (`Vault/6. Engineering/Section Instructions.md`):** Codified Section 2.D requiring AI agents to proactively offer to export and archive high-signal co-engineering session transcripts into `<Project>/Transcripts/` via `export_conversation.py` linked to `[[Build Log - <Project>]]` at the conclusion of non-trivial milestones. Explicitly prohibits silent or automated transcript exports without user confirmation.
- **Master Instructions Flush Integration (`Vault/Master Instructions.md`):** Integrated prompt-first transcript archival as step 3 of the Cognitive Boundary Flush protocol.
- **Resizable Conversation History Sidebar (`gui/src/components/chat/ChatSidebar.tsx`):** Added a draggable right-border resize handle with native pointer coordinate tracking (`PointerEvent`), min/max boundary clamping (`200px` to `640px`), double-click reset to default width (`256px`), and smooth transition prevention during active drag.
- **Persistent Sidebar Width Storage (`gui/src/components/chat/types.ts`):** Added `CHAT_SIDEBAR_WIDTH_KEY` (`nexus_chat_sidebar_width`) to save custom sidebar width in `localStorage`, maintaining user sizing across tab navigation and reloads.

### Changed
- **Headless Compiler Streamlining (`src/nexus/shared_tools/resume_engine/render.js`):** Refactored `render.js` into a dedicated headless Chromium PDF and page metrics compiler accepting CLI paths or batch flags (`--all`).
- **Native Python Execution (`src/nexus/shared_tools/resume_engine/service.py`):** Replaced the indirect Node-to-Python subprocess hop for Word DOCX generation with direct Python invocation via `render_docx.render_docx()`.
- **Updated `README.md`:** Added documentation for `src/nexus/api/routers/tools.py` and the Control Panel `/tools` page.
- **Vault Instruction Sets & Project Documentation (`Master Instructions.md`, `Section Instructions.md`, `README.md`, `Project - *.md`):** Updated `Master Instructions.md`, `2. Health/Section Instructions.md`, `3.1. Career Strategy & Revenue/Section Instructions.md`, and `6. Engineering/Section Instructions.md` to prompt `search_web` for live market/company verification, peer-reviewed clinical literature lookups, and frontier library/benchmark verification; reconciled doc-vs-disk drift across `Project - Nexus Agentic Engine.md`, `Project - Nexus GUI.md`, `Project - Nexus Demo.md`, and `README.md`.
- **Audit Run Ledger Conversation ID Badges (`gui/src/app/audit/page.tsx`):** Replaced the redundant static `"nexus"` agent badge on each run card in the left ledger with a compact conversation badge (`conv: <short_id>`) that displays the full UUID on hover. Falls back to agent name if unassociated with a thread.
- **Audit Search Filter (`gui/src/app/audit/page.tsx`):** Added `r.thread_id` to the search filter and updated placeholder to `Search runs by query, run ID, or conversation...` so users can filter all execution runs by conversation thread.
- **Default Disclosure of Live Agent Execution (`gui/`):** Configured real-time agent trace visualization (`ThinkingPanel`) in `ChatMessageThread.tsx` to mount collapsed by default (`defaultExpanded={false}`), preventing UI jumpiness while streaming responses.
- **Trace Panel Disclosure Polishing (`gui/`):** Updated default prop value in `AgentTraceVisualizer.tsx` to `defaultExpanded = false` and removed extraneous bottom border when the control bar is in collapsed state.
- **Blackboard Empty State Description (`gui/`):** Generalized placeholder copy in `BlackboardDrawer.tsx` from Astra-specific terminology to reference primary agents dispatching subagents.
- **HITL Review Queue UI Hierarchy (`gui/src/app/hitl/page.tsx`):**
  - Replaced the legacy `NEXUS_AGENT` label at the top of review queue cards with prominent `Ticket #{id}` badges matching conversational agent citations.
  - Promoted the target note title to the card's primary header (`font-semibold text-sm`) with tooltip truncation.
  - Displayed `agent_role`, `agent_id`, `conversation_id`, and `thread_id` pills in the card's secondary header and the main review inspector header.
  - Updated action notices and recently applied ledger entries to consistently cite `Ticket #{id}`.
- Updated `start.ps1` to scope Uvicorn file watching with `--reload-dir src/nexus`, exclude standalone CLI tools and SQLite files (`--reload-exclude export_conversation.py`, `--reload-exclude *.db*`, `--reload-exclude *.sqlite*`), and set `--timeout-graceful-shutdown 30`.
- Refactored `gui/src/app/chat/page.tsx` to restore and sync left conversation history menu (`ChatSidebar`) and right situational feed drawer (`BlackboardDrawer`) open/collapsed states via `localStorage`, ensuring user sidebar choices persist across Nexus page navigations.
- **Full-Width Conversation Titles with Floating Hover Actions (`gui/src/components/chat/ChatSidebar.tsx`):** Restructured conversation history items so titles take up 100% of available row width instead of reserving 70px of space for hidden action buttons. Action buttons (rename, AI auto-title, delete) now float seamlessly over the right edge on hover inside a backdrop-blurred pill container, avoiding text truncation.

### Fixed
- Calibrated real-time LLM cost estimation in `src/nexus/core/cost.py` for Gemini Pro and Argon models exceeding 128k context tokens, applying Google's 2x tier step-up pricing ($2.50/1M prompt, $0.625/1M cached, $10.00/1M output).
- Upgraded `scripts/audit_run_costs.py` to infer model names and capability tiers from agent reasoning strings on legacy snapshots and parse token usage from historical trace telemetry.
- Backfilled 83 historical run snapshots in `logs/runs/` with accurate token counts and tiered pricing.
- **SSE Stream Disconnect Recovery:** Hardened `gui/src/lib/api/stream.ts` to detect abrupt HTTP socket closures before a terminal `done` or `error` packet is emitted (e.g. backend reloads or network drops). Previously, an abrupt closure exited the read loop silently, leaving the chat UI permanently hung in a loading state. Now, it flushes trailing buffer data and invokes `callbacks.onError()` to cleanly stop the spinner and notify the user.

### Removed
- **Vestigial Terminal CLI Code (`src/nexus/shared_tools/resume_engine/render.js`):** Removed legacy interactive terminal prompt (`readline`, `promptFileSelection()`, `createInterface()`) now superseded by the `/tools` web studio.
- **Obsolete Debug Scripts & Unused Packages:** Deleted unused `inspect_docx.js` and removed unneeded `html-to-docx` and `adm-zip` dependencies from `src/nexus/shared_tools/resume_engine/package.json`.
- **Legacy Multi-Agent Run Logs (`logs/runs/`):** Pruned obsolete historical run snapshots from deprecated multi-agent routing (`librarian`, `career`).
- Removed orphaned 0-byte `src/nexus/agent/hitl.db` file.

### Security
- Fixed arbitrary-file-read and path traversal vulnerability in `src/nexus/shared_tools/vault_reader.py` (`resolve_vault_note_path`): rejected absolute paths and Windows drive letters upfront, resolved all candidate paths (direct and basename fallback) against `VAULT_PATH.resolve()` (or resolved domain root), and enforced `is_relative_to()` containment before reading or returning paths.
- Hardened path containment across all path-accepting functions in `src/nexus/shared_tools/vault_reader.py` (`get_directory_tree`, `search_within`, `get_recent_modifications`) via `_resolve_vault_dir` and pruned symlinks escaping the Vault.
- Hardened FastAPI Vault routes in `src/nexus/api/routers/vault.py` (`/structure`, `/note`, `/search`, `/list`, `/podcast/generate`, `/podcast/download`) by rejecting absolute/drive-letter inputs and resolving both sides against `VAULT_PATH.resolve()`.
- Hardened `get_run()` in `src/nexus/core/run_logger.py` and `GET /api/agents/runs/{run_id}` in `src/nexus/api/routers/agents.py`: rejected `run_id` inputs containing path separators or `..`.
- Hardened `read_file` and `create_file` LangChain tool wrappers in `src/nexus/shared_tools/shared.py` with strict Vault boundary enforcement.

## [3.1.0] - 2026-10-28

### Added
- **Builder Agent Work Tracking & Attribution Rule (`.agents/rules/builder_work_tracking.md`):** Established a standing builder rule mandating that any agent doing Nexus work must update `Vault/1. Core/1.1. Philosophy & Personal North Star/Plan.md` under `# Today` (`## Career & Technical`). Requires explicit delineation of human direction vs. agent execution, ensuring the daily synthesis captures what was done, by whom, and through what mechanisms.
- **DAG Execution Graph View (`AgentGraphView`)**: Visual topology canvas reconstructing parent-child execution graphs from trace telemetry, linking Commander (`NexusAgent`) to parallel subagent swarms (`Subagent #1`, `Subagent #2`) with status badges, tool call counts, token meters, and an interactive node inspector showing full untruncated prompts, step logs, and returned syntheses.
- **Agent Audit Log Cockpit (`gui/src/app/audit/page.tsx`)**: Full-screen observability surface accessible via the primary sidebar and Mission Control quick actions, featuring live search across historical run snapshots in `logs/runs/`, complete untruncated query and response inspection, subagent fleet breakdowns, and execution DAG visualization.
- **Hierarchical Agent Telemetry**: Added `agent_id` and `parent_id` tracking to `AgentTracer` and trace events, plus thread-safe subagent serial numbering (`subagent-1`, `subagent-2`, ...) and `reset_subagent_counter()`.
- **Lossless Subagent Fleet Logging**: `log_run` in `src/nexus/core/run_logger.py` now groups subagent steps, prompts, tool calls, and syntheses into structured `subagents` arrays and persists aggregated token metrics.
- Created modular Home UI subcomponents under `gui/src/components/home/`:
  - `HomeHeader.tsx`: Title, active pinned note count badge, refresh disk content trigger, layout view mode segmented switcher (Grid vs Split Reader), and "+ Pin Note" launcher.
  - `HomeEmptyState.tsx`: Onboarding empty state container with quick-pin suggestions for default notes (`Tasks.md`, `Goals.md`) and Vault browse button.
  - `PinnedNoteCard.tsx`: Individual pinned note card in Grid view with header controls (re-ordering arrows, copy markdown with checkmark feedback, open in Vault explorer link, height expand/collapse toggle, unpin button), loading/error states, and word metrics footer.
  - `PinnedCardGrid.tsx`: Multi-column responsive grid container rendering pinned cards.
  - `PinnedNotesReader.tsx`: IDE-style split workspace reader with a left navigation rail and main document viewer pane.
  - `PinNoteModal.tsx`: Searchable note picker modal dialog with search filtering, folder category chips, keyboard Escape dismissal, and pin toggle actions.
  - `types.ts`: Shared data contracts, prop interfaces, storage keys, and fallback defaults.
  - `index.ts`: Clean barrel export for all home components and types.
- **Per-Turn Model Selection in Nexus Chat UI (`gui/src/app/ask/page.tsx` & `gui/src/lib/api.ts`):** Added a segmented model selector directly inside the `/ask` chat input bar (`Strong (gemini-4-argon)` vs. `Fast (gemini-3.8-flash)`), quick-start model buttons under `+ New Chat`, `localStorage` persistence (`nexus_chat_model_tier`), live streaming status indicators, and model execution badges on assistant message bubbles.
- **Model Catalog Endpoint & Dynamic Tier Resolution (`src/nexus/core/constants.py` & `src/nexus/api/routers/agents.py`):** Added `resolve_model_config()`, `get_available_models()`, and `GET /api/agents/models` to expose configured model tiers and active provider identifiers to the frontend.
- **Per-Turn `RunnableConfig` Model Routing (`src/nexus/agent/graph.py` & `src/nexus/agent/api.py`):** Updated `call_model(state, config)` and `run_nexus_agent_with_trace(..., model_tier=...)` to pass `model_tier` via LangGraph `RunnableConfig` (`configurable.model_tier`), enabling per-turn model switching without mutating checkpointed message history or invalidating KV prompt caches.
- **Pinned Notes Home Workspace (`gui/src/app/page.tsx`)**: Replaced the legacy Mission Control and Agent Fleet dashboard with a personal, distraction-free Pinned Notes workspace. Supports both a multi-column Cards Grid view and an IDE-style Split Workspace Reader with full Markdown rendering, code blocks, checklists, and Obsidian wiki-links.
- **Pin / Unpin Note Modal**: Added a searchable, keyboard-friendly dialog enabling one-click pinning across all 300+ Vault notes with category chips for top-level folders, live search, and pin/unpin toggles.
- **Vault Flat Notes API (`GET /api/vault/notes`)**: Added FastAPI endpoint and TypeScript client wrapper `getAllVaultNotes()` returning sorted markdown note summaries (title, path, folder, size, mtime) for rapid client-side search.
- **Bi-directional Vault Pinning (`gui/src/app/vault/page.tsx`)**: Added a direct "Pin to Home" toggle to the Brain Explorer note header, and support for the `?note=...` query parameter to link straight from pinned cards into Brain Explorer.
- Created modular Chat UI subcomponents under `gui/src/components/chat/` (`ChatSidebar.tsx`, `ChatHeader.tsx`, `ChatMessageThread.tsx`, `ChatMessageItem.tsx`, `ChatInputBar.tsx`, `BlackboardDrawer.tsx`, `types.ts`, and `index.ts`).
- Created the `/chat` route orchestrator in `gui/src/app/chat/page.tsx`.
- **Blackboard Unit Test Suite (`tests/test_blackboard.py`):** Added 7 comprehensive unit tests covering bulletin posting, pinned-first retrieval, Markdown digest formatting, deletion, clear-all, legacy kwargs tolerance, and schema migration.

### Changed
- **Agent Constitution & Project Documentation (`AGENTS.md` & `README.md`):** Added the `Daily Plan & Work Attribution` directive to `AGENTS.md` under `# Living Project Context & Engineering Standards` and documented `builder_work_tracking.md` in `README.md`.
- **Thinking Panel (`ThinkingPanel`)**: Replaced truncated single-line trace log with an interactive 3-mode visualizer supporting Graph View, All Steps (with expandable uncut tool arguments & results), and Raw JSON, with toggles for compact scroll vs. full uncut height.
- **Lossless Telemetry Across Backends**: Eliminated character truncation across `src/nexus/core/trace.py`, `src/nexus/agent/graph.py`, `src/nexus/agent/api.py`, and `src/nexus/core/run_logger.py`, ensuring subagent prompts, tool payloads, and intermediate reasoning are captured without cutoff.
- **Synchronous Trace Capture**: `POST /api/agents/ask` now subscribes to `trace_bus` to persist complete trace events into `chats.db` and `logs/runs/`.
- **Modular Frontend API Client Layer (`gui/src/lib/api/`):** Refactored the monolithic 595-line `gui/src/lib/api.ts` into a clean modular domain architecture mirroring the FastAPI backend routers:
  - `client.ts`: Base HTTP client, `apiFetch` wrapper, and `ApiError` hierarchy.
  - `stream.ts`: Low-level SSE parser and real-time execution `TraceEvent` streaming engine (`askBrainStream`).
  - `agents.ts`: Swarm agent status, conversations, chat execution, and model catalog endpoints.
  - `vault.ts`: Vault tree browsing, note fetching, note metadata summaries, and podcast TTS synthesis.
  - `hitl.ts`: Human-in-the-Loop approval, rollback, rebase, and conflict resolution type guards.
  - `board.ts`: Shared agent blackboard bulletin board endpoints.
  - `index.ts`: Barrel export preserving 100% backwards compatibility for `@/lib/api` imports across all UI pages.
- Refactored `gui/src/app/page.tsx` from a monolithic 933-line file into a lean ~230-line route orchestrator delegating all presentation to `@/components/home`.
- Resolved all ESLint warnings and guarded initial hydration with `queueMicrotask` to avoid cascading renders in React 19.
- Updated `Project - Nexus GUI.md` and `Build Log - Nexus GUI.md` with the new component hierarchy.
- **Home Navigation & Layout**: Renamed the primary navigation destination from "Mission Control" to "Home" (`📌`) across `Sidebar.tsx` and updated page metadata in `layout.tsx`.
- Renamed the Next.js conversational route from `/ask` ("Ask Brain") to `/chat` ("Chat") in `gui/src/components/Sidebar.tsx` and across GUI components.
- Decomposed the 932-line monolithic chat page into focused, single-responsibility subcomponents and eliminated synchronous `setState`-in-effect lint errors.
- Compacted `ChatInputBar` base height (`minHeight: 10px`, single-row default) and simplified placeholder to "Type message...".
- Streamlined model selection buttons by omitting model name annotations and moved send/newline keyboard shortcuts into button title tooltip.
- Replaced generic chat starter suggestions with tactical daily execution triggers ("What do we got for today?", "Do an email sweep.", "What are my outstanding Missions?").
- Simplified Blackboard drawer title and header toggle tooltips to "Agent Blackboard".
- Standardized agent routing pills in `ChatMessageItem` to display "NexusAgent".
- **Unified Shared Agent Blackboard (`src/nexus/core/blackboard.py`):** Eliminated artificial agent channel tagging and channel inference (`infer_channel`) in favor of a single, unified situational bulletin stream. Added automatic SQLite schema migration in `init_board_db()` using native `ALTER TABLE bulletins DROP COLUMN channel` while safely absorbing deprecated kwargs for backward compatibility.
- **Agent Orchestrator & Tool Signatures (`src/nexus/agent/graph.py` & `src/nexus/shared_tools/shared.py`):** Updated `spawn_subagent` auto-publishing to post directly to the unified blackboard without channel tagging or channel inference. Simplified `post_to_board` and `read_board` tool signatures and docstrings, removing channel arguments.
- **FastAPI Router & Control Panel UI (`src/nexus/api/routers/board.py`, `gui/src/lib/api.ts`, & `gui/src/app/ask/page.tsx`):** Streamlined `/api/board` REST endpoints, removed channel filter tabs from the `/ask` right drawer, and pruned channel badges from bulletin feed cards in favor of author, ID, and pin status indicators.

### Fixed
- **Auto-Expanding Chat Input Field (`gui/src/app/ask/page.tsx`):** Replaced the single-line fixed `<input>` with an auto-expanding `<textarea>` that starts at a comfortable 56px base height and dynamically grows up to 240px as the user types. Added multiline support (`Shift + Enter` for newlines, `Enter` to submit) and refactored the input card to give the textarea full horizontal width with model selection pills and the send button arranged along a dedicated bottom toolbar.
- **Chat Draft & Active Conversation Persistence Across Tab Navigation (`gui/src/app/ask/page.tsx`):** Added hydration-safe client synchronization for unsubmitted prompt drafts (`nexus_chat_input_draft`) and the active conversation ID (`nexus_chat_active_conv_id`), ensuring typed text and selected conversation context never disappear when navigating between Nexus navigation tabs (Home, Ask Brain, Brain Explorer, HITL, Audit Log) or refreshing the page.

### Removed
- **Vestigial `AGENT_REGISTRY` & Status Route (`src/nexus/api/routers/agents.py`):** Removed in-memory `AGENT_REGISTRY`, `AgentStatusEntry` schema, `GET /api/agents/status` route, and per-turn timestamp update loops left over from the pre-Universal-Agent multi-agent swarm architecture.
- **Orphaned `AgentCard` Component & Client Methods (`gui/src/`):** Deleted unmounted `AgentCard.tsx` component and removed unused `AgentStatus` interface and `getAgentStatus()` fetch helper from `gui/src/lib/api/agents.ts`.
- **Dead Engine Dashboard Route & Core Module (`src/nexus/api/routers/agents.py`, `src/nexus/core/dashboard.py`):** Removed `GET /api/agents/dashboard` and deleted orphaned `src/nexus/core/dashboard.py` health aggregator and Markdown generator leftover from the decommissioned Mission Control fleet view.
- **Decommissioned Sticky Routing Residue (`src/nexus/api/routers/agents.py`, `src/nexus/core/chats_db.py`, `gui/`):** Purged vestigial sticky agent session tracking from the codebase. Removed `set_active_agent` and `get_active_agent` database helpers, removed `active_agent` from new conversation creation in SQLite, deleted `POST /api/agents/ask/conversations/{id}/reset` route, removed unused `get_conversation` import, and purged `resetConversationRouting()` API helper, dead "Reset Routing" button, and static `"Auto-Routing"` label from the frontend chat UI.
- Removed the legacy monolithic `gui/src/app/ask/page.tsx` route directory.

## [3.0.0] - 2026-10-26

### Added
- Made the global navigation sidebar (`gui/src/components/Sidebar.tsx`) collapsible into a compact icon rail with tooltips, Ctrl+B hotkey, and localStorage state persistence.
- Made the HITL review queue sidebar (`gui/src/app/hitl/page.tsx`) collapsible into a slim ID switcher rail, and added accordion collapse toggles to the Recently Applied undo drawer and Agent Reasoning panel.
- Made the Brain Explorer directory tree menu (`gui/src/app/vault/page.tsx`) collapsible into a slim rail and added accordion collapse to the Podcast Studio control panel.
- Made the Ask Brain conversation history menu (`gui/src/app/ask/page.tsx`) collapsible into a compact switcher rail, and added a direct collapse toggle to the Shared Agent Blackboard drawer.
- Added collapsible toggles to the Agent Fleet grid and Quick Actions launcher menu on the Mission Control dashboard (`gui/src/app/page.tsx`).
- Created `Vault/3. Operations/3.1. Career Strategy & Revenue/Playbook.md` as the canonical Section 3.1 operational guide, folding in the Career Strategy & Principal Advisor persona, resume rendering (`render.js` page-fill targets), job requirement ingestion (`Employer Skill Requirements.md`), compensation/interview calibration, and section asset routing.
- **Shared Inter-Agent Blackboard (`blackboard.py`, `/api/board`, & GUI Bulletin Drawer):** Created `src/nexus/core/blackboard.py` (`blackboard.db`), added `post_to_board` and `read_board` LangChain tools in `src/nexus/shared_tools/shared.py`, wired automatic subagent bulletin publishing into `spawn_subagent` in `src/nexus/agent/graph.py`, mounted `/api/board` in `src/nexus/api/routers/board.py`, and added a live collapsible Subagent Blackboard drawer with channel filters (`all`, `email`, `calendar`, `vault`, `mission`) in `gui/src/app/ask/page.tsx`.
- **Cumulative Overlay Stacking in HITL Queue (`hitl_queue.py` & `shared.py`):** Added `get_pending_for_file()` and updated `add_transaction()`, `modify_file()`, and `read_file()` so multiple edits to the same Vault note automatically stack onto a single cumulative pending review card in `hitl.db` (preserving the true on-disk baseline and merging reasoning bullets) and `read_file` automatically displays staged pending content.
- **Native Gemini 3+ (`ChatGoogleGenerativeAI`) & Tiered Model Routing (`get_chat_model`):** Added `langchain-google-genai` and `get_chat_model(tier)` in `src/nexus/core/constants.py` with Gemini/tiered configuration in `src/nexus/core/config.py` (`gemini_api_key`, `google_api_key`, `ai_provider`, `nexus_primary_tier="strong"` defaulting to Astra / `gemini-4-argon`, `nexus_subagent_tier="low"` defaulting to Flash / `gemini-3.8-flash`). Uses Google's native `ChatGoogleGenerativeAI` client so Gemini 3+ `thought_signature` tokens (`__gemini_function_call_thought_signatures__` and structured content block signatures) are automatically preserved across multi-step tool loops and cross-model conversation history.
- **Structured Content Block Text Extractor (`extract_message_text`):** Added `extract_message_text(msg)` in `src/nexus/agent/graph.py` (and wired into `api.py` and `summarizer.py`) so Gemini's structured signature content blocks remain intact in `SqliteSaver` checkpointer state while clean Markdown strings are returned to the GUI and CLI.
- **Live Token & Prompt Cache Telemetry (`_log_token_usage`):** Added automatic logging of input tokens, cached prompt token hits (`cache_read`), and output tokens to the console and SSE trace bus in `src/nexus/agent/graph.py`.
- **Rich GFM & Obsidian `[[Wiki-Link]]` Chat GUI Renderer (`gui/src/app/ask/page.tsx`):** Installed `react-markdown` and `remark-gfm` and built `MarkdownMessage` + `preprocessObsidianMarkdown()` in `gui/src/app/ask/page.tsx`, replacing raw `<pre>` output with styled headings, lists, task checkboxes (`- [ ]`), glassmorphic tables, blockquotes, syntax blocks, and glowing cyan Vault wiki-link pills.
- Multi-account support in `src/nexus/shared_tools/gmail_engine.py`:
  - Dynamic token filename resolution (`token_gmail.json` for default backward compatibility, `token_gmail_<alias>.json` for named accounts).
  - Configured account discovery via `list_available_accounts()`.
  - New `--account <alias|all>` and `--accounts` CLI flags for inspecting and targeting specific or all accounts.
  - Cross-inbox search, listing, and threading aggregation (`--account all`).
- Added HITL commit integrity (`commit_transaction`, `rollback_transaction`, `three_way_merge`, `rebase_transaction`, `get_recent_revisions`) and a pre-commit `revisions` snapshot table in `src/nexus/core/hitl_queue.py`.
- Added `POST /api/hitl/{tx_id}/rebase`, `POST /api/hitl/{tx_id}/rollback`, `GET /api/hitl/revisions/recent`, and structured HTTP 409 (`stale_base` / `merge_conflict`) responses in `src/nexus/api/routers/hitl.py`.
- Added Pre-Commit Preview tab, 3-Way Stale-Base Conflict Viewer, Rebase/Force actions, and Recently Applied Undo list in `gui/src/app/hitl/page.tsx` plus shared `gui/src/components/MarkdownMessage.tsx`.
- Added 20 unit and FastAPI integration tests in `tests/test_hitl_commit.py` (`pytest` dev dependency).
- **Universal `NexusAgent` (`src/nexus/agent/`):** Implemented the Single Universal Agent LangGraph runtime (`src/nexus/agent/graph.py` and `src/nexus/agent/api.py`) with dynamic `inject_root_instructions()` injection, pre-bound core Vault/HITL/comms tools, on-demand CLI execution (`run_shared_tool_cli`), prompt-driven subagent delegation (`spawn_subagent(task_prompt: str)`), and a deterministic $\le 5$ tool-iteration circuit breaker.
- **Surgical File Modification (`modify_file`) & Creation (`create_file`):** Replaced full-file rewrites on existing Vault notes with exact `target` $\rightarrow$ `replacement` block patching in `src/nexus/shared_tools/shared.py` (with CRLF/LF normalization) that stages complete pre/post diffs to the SQLite HITL queue (`hitl.db`). Added line-range slicing (`start_line`, `end_line`) and `resolve_vault_note_path` to `vault_reader.py`.
- Added `get_recent_modifications` to `src/nexus/shared_tools/vault_reader.py` along with a `[CLI]` entrypoint (`python -m nexus.shared_tools.vault_reader --today` / `--hours` / `--since` / `--path` / `--tree` / `--read` / `--search`) to deterministically list Vault documents created or edited within a time window.
- Added `@tool def get_recent_modifications` wrapper in `src/nexus/shared_tools/shared.py` and bound it to the Librarian agent (`src/nexus/agents/librarian/tools.py` & `graph.py`).
- Enhanced `src/nexus/interfaces/telegram.py` with automatic 4,000-character message chunking (`_split_telegram_message`), non-blocking `asyncio.to_thread` execution with a live typing heartbeat (`_keep_typing`), per-chat conversation thread management (`/new`), and remote HITL queue commands (`/pending`, `/approve <id|all>`, `/reject <id>`).

### Changed
- **Compact Directory Tree & Simplified Resident Hydration (`vault_reader.py`, `engine_constitution.py`, `AGENTS.md`):** Added `max_depth` support with inline leaf-folder bracket formatting (`[sub1, sub2]`) to `get_directory_tree()`, compressing `{vault_structure}` from ~100 lines to 28 lines while preserving all 3rd-level section headings, and stripped Obsidian YAML frontmatter/navigation links in `get_engine_constitution()`. Simplified `AGENTS.md` Role A instructions so IDE agents read `Vault/Playbook.md` directly alongside the hydrated structure/tools output.
- Standardized Self-Managing Document contracts (`# Document Playbook` headers) into YAML frontmatter `playbook:` properties across `Vault/Playbook.md`, `AGENTS.md`, and active living Vault documents, strictly separating document maintenance/archival rules from substantive domain content.
- Consolidated all Resident Vault skills and workflows into `Vault/Playbook.md`, `Vault/1. Core/1.1. Philosophy & Personal North Star/Playbook.md`, `Vault/2. Health/Playbook.md`, `Vault/3. Operations/3.1. Career Strategy & Revenue/Playbook.md`, and `Protocol - Career Maintenance.md`, reserving `.agents/skills/` (`conventional_commits`, `maintain_project_docs`, `skill_creator`, `workflow_creator`) and `.agents/workflows/` (`/release`) strictly for Builder (repo/engine) operations.
- **Subagent Cost Tiering & Parallel Swarming (`spawn_subagent`):** Updated `spawn_subagent(task_prompt: str, model_tier: ModelTier = "low")` to default to the fast, low-cost model tier (`"low"`) while allowing `"medium"` or `"strong"` overrides, and updated `Vault/Master Instructions.md` and tool docstrings to instruct parallel multi-tool/subagent fan-out in a single turn.
- **Prompt Caching Prefix Isolation:** Reordered `Vault/Master Instructions.md` so static constitutional instructions, `{shared_tools}`, and `{vault_structure}` form a contiguous static prefix, and updated `inject_root_instructions(cache_stable=True)` in `src/nexus/core/engine_constitution.py` to align `{current_time}` to the hour boundary (`YYYY-MM-DD HH:00`) at the tail so second-by-second timestamps never invalidate provider KV prompt caches across multi-step tool loops.
- **Dynamic Per-Turn Model Resolution:** `get_chat_model()` and `call_model()` now re-read `EngineSettings()` dynamically on every turn (with `timeout=90, max_retries=2`), allowing `.env` model/tier edits without editing `.py` files or triggering a `uvicorn --reload` worker kill mid-request.
- `fetch_emails` tool in `src/nexus/shared_tools/shared.py`: added `account: str = "all"` argument to support querying across all authenticated Gmail accounts by default or filtering to a specific alias.
- Updated `README.md` and `Vault/6. Engineering/6.1. Projects/6.1.2. Agentic R&D/Project - Nexus Agentic Engine/Project - Nexus Agentic Engine.md` with multi-account documentation and build logs.
- **Renamed `get_engine_constitution()` $\rightarrow$ `inject_root_instructions()`:** Standardized root instruction hydration in `src/nexus/core/engine_constitution.py` (retaining `get_engine_constitution` as a backward-compatible alias).
- **Rewired FastAPI, CLI, Voice, Telegram & Evals:** Connected `/api/agents/ask`, `/api/agents/ask/stream`, `src/nexus/main.py`, `src/nexus/interfaces/telegram.py`, `src/nexus/interfaces/voice.py`, `src/nexus/evals/runner.py`, and GUI agent badges directly to `NexusAgent`.
- Renamed `Vault/Playbook.md` to `Vault/Master Instructions.md`, section-level `Playbook.md` files to `Section Instructions.md`, and YAML frontmatter `playbook:` properties to `instructions:`.
- Updated `src/nexus/core/engine_constitution.py`, `src/nexus/core/tool_catalog.py`, `AGENTS.md`, `README.md`, `Concept - The Nexus Execution Lifecycle.md`, and `Project - Nexus Agentic Engine.md` to align with the Single Universal Agent (`NexusAgent`) + on-demand tool loading + dynamic `spawn_subagent` architecture.
- Updated default `openai_model` fallback in `src/nexus/core/config.py` to `gpt-6-luna`.

### Fixed
- **AI Request Timeout & Retry Resilience (`config.py` & `constants.py`):** Replaced hardcoded `timeout=90` and `max_retries=2` in `src/nexus/core/constants.py` with configurable `ai_request_timeout: int = 300` (default 300s / 5 minutes) and `ai_max_retries: int = 3` in `src/nexus/core/config.py` (`EngineSettings`). Gives thinking/reasoning models (such as `gemini-4-argon`) full latency headroom (5 minutes) and retry tolerance on deep multi-turn synthesis tasks.
- **Graceful Tier Fallback on Deadline Exceeded (`graph.py`):** Added resilient error recovery in `call_model()` (`src/nexus/agent/graph.py`). If the primary model tier (`gemini-4-argon` / `strong`) encounters a `504 DEADLINE_EXCEEDED` or request timeout after retries, `NexusAgent` automatically logs a trace alert and executes a seamless fallback to the low-latency tier (`gemini-3.8-flash` / `low`), preserving the active session and completing the turn instead of crashing.
- **Architect-Drafter Delegation (`shared.py`, `graph.py` & `Master Instructions.md`):** Reinforced `read_file` with a context-hygiene threshold directive against multi-file stuffing in primary threads, and expanded `spawn_subagent` and `Master Instructions.md` with the Architect-Drafter pattern: the Commander formulates strategy and exact replacement content, delegating the `read_file` + `modify_file` execution tool loop to isolated subagents to stage changes to HITL without compounding raw note diffs into the parent context.
- **Diagnostic Guidance for Chat Invocations (`api.py`):** Enhanced error reporting in `run_nexus_agent_with_trace()` (`src/nexus/agent/api.py`) to demystify provider deadline timeouts and provide actionable guidance to the user.
- **Obsidian `[[Wiki-Link]]`, `.md` Note Title & LaTeX Arrow Rendering (`MarkdownMessage.tsx`):** Fixed an issue where backtick-wrapped wikilinks (`\`[[Plan]]\``) and backticked Markdown note titles (`\`1.1. Section Instructions.md\``, `\`Plan.md\``) rendered inconsistently as raw link syntax or split inline `<code>` spans instead of unified cyan `VaultNotePill` badges. Added inline LaTeX arrow/operator normalization (`$\leftrightarrow$` $\rightarrow$ `↔`, `$\rightarrow$` $\rightarrow$ `→`, `$\leftarrow$` $\rightarrow$ `←`), `.md` extension stripping on note pills, and `inline-block` border integrity on inline code tags.
- **Summarizer Turn-Boundary Pruning & Self-Healing History (`summarizer.py` & `_sanitize_messages`):** Updated `summarize_conversation()` to snap message pruning cut-points to `HumanMessage` boundaries (never slicing mid-turn inside a tool loop), and enhanced `_sanitize_messages()` in `src/nexus/agent/graph.py` to strip leading orphaned `ToolMessage` / `AIMessage(tool_calls)` fragments and anchor standalone `AIMessage` responses so Gemini's strict `user -> model` turn ordering is never violated.
- **Historical Calendar Inspection (`get_calendar_schedule`):** Added `days_back: int = 0` parameter to `get_calendar_schedule` in `src/nexus/shared_tools/shared.py` so `NexusAgent` can directly audit yesterday's calendar when rolling `Plan.md` and `Events/YYYY/` receipts forward.
- **Gemini Tool Schema Compatibility (`run_shared_tool_cli`):** Renamed parameter `args` $\rightarrow$ `cli_args` on `run_shared_tool_cli` in `src/nexus/shared_tools/shared.py` to prevent Pydantic v2 from emitting an untyped `v__args` property that caused Gemini `GenerateContentRequest` schema validation errors.
- Fixed `src/nexus/core/seed_hitl.py` import path (`nexus.core.hitl_queue`) and post-action selection state in `gui/src/app/hitl/page.tsx`.
- Fixed race condition in concurrent HITL tool calls (`modify_file` and `create_file` executed across parallel LangGraph `ToolNode` worker threads) modifying the same Vault document in a single LLM turn.
- Introduced `get_file_mutation_lock` in `src/nexus/core/hitl_queue.py` (`threading.RLock` per normalized target note) to strictly serialize in-flight checks, surgical replacements, and cumulative overlay stacking so concurrent edits coalesce cleanly into a single review card.
- Added concurrency test `test_concurrent_modify_file_stacks_cleanly_into_single_transaction` in `tests/test_hitl_commit.py`.

### Removed
- Retired all 6 IDE-locked Resident skills (`generate_obsidian_note`, `cleanup_orphans`, `project_work`, `archive_project`, `cognitive_boundary_flush`, `career_counselor`) from `.agents/skills/` and all 14 Resident workflows (`add_job_requirement`, `archive_contact`, `ask_brain`, `audit_career`, `audit_inbox`, `capture_content`, `create_new_note`, `create_project`, `distill_learning`, `flush`, `ingest_medical_record`, `plan_activity`, `render_resume`, `weekly_review`) from `.agents/workflows/`.
- **Mid-Session Message Pruning (`summarizer_node`):** Removed `summarizer_node` (and `SystemMessage` summary mutation) from `src/nexus/agent/graph.py` so `route_after_agent` routes directly to `END` when tool calls finish. Preserves 100% lossless conversation history within event-bounded threads and prevents `RemoveMessage` from invalidating the left-to-right provider KV prompt cache across multi-turn sessions.
- **Custom Tool-Iteration Circuit Breaker (`MAX_TOOL_ITERATIONS_PER_TURN`):** Removed the custom step-counting circuit breaker from `src/nexus/agent/graph.py` and `Vault/Master Instructions.md`, allowing multi-file Vault workflows to converge naturally while relying on LangGraph's built-in `recursion_limit` for infinite-loop protection.
- **Retired Legacy Multi-Agent Packages:** Removed `src/nexus/agents/router/`, `src/nexus/agents/career/`, and `src/nexus/agents/librarian/`.

## [2.15.0] - 2026-10-16

### Added
- `src/nexus/shared_tools/gmail_engine.py`: Gmail REST API v1 data layer + CLI (native Gmail search, read/thread as markdown, labels, archive, trash, drafts). Scope `gmail.modify`; token isolated in `.secrets/token_gmail.json`. No send function by design.
- `src/nexus/core/tool_catalog.py`: static `ast`-based catalog of `src/nexus/shared_tools/` for prompt hydration.
- `{shared_tools}` placeholder and `## Shared Tools` section in `Vault/Playbook.md`, hydrated by `engine_constitution.py`.
- `python -m nexus.core.engine_constitution` entrypoint that prints the fully hydrated Playbook.
- Module docstrings for `summarizer.py`, `generate_podcast.py`, `medical_xml_parser.py`.
- **Deterministic Vault Structure Hydration Tool (`get_vault_structure`):** Standardized and exported `get_vault_structure(path=None)` in `src/nexus/shared_tools/shared.py` as a shared cross-agent tool for recursive folder orientation (`path=None`) and targeted subtree drill-downs (`path="<section>"`).
- **Dynamic Vault Structure Prompt Hydration:** Added `{vault_structure}` placeholder to `Vault/Playbook.md` and wired `src/nexus/core/engine_constitution.py` to deterministically inject the live Vault folder tree into the engine constitution prefix at runtime.

### Changed
- Consolidated and upgraded health, clinical research, and psychological architecture guidelines into `Vault/2. Health/Playbook.md` as the Vault-native single source of truth.
- Router `fetch_emails` now calls `gmail_engine` directly (Gmail search syntax, optional `count`, bodies capped at 4,000 chars) instead of delegating to an Email Agent subgraph.
- `AGENTS.md`: Resident agents inject the hydrated Playbook via the engine instead of reading the raw template.
- Migrated `src/nexus/core/ENGINE_CONSTITUTION.md` to `Vault/Playbook.md` (`aliases: [Vault Playbook, Root Playbook, Engine Constitution]`) and updated `src/nexus/core/engine_constitution.py` and `AGENTS.md` to load the root Vault Playbook directly from `Vault/Playbook.md`.
- Consolidated `.agents/rules/zero_sycophancy.md` into `Vault/Playbook.md` §11 and removed build-level implementation details from the Resident constitution.
- Simplified `.agents/skills/cognitive_boundary_flush/SKILL.md` and fixed stale `Plan.md` path in `.agents/skills/career_counselor/SKILL.md`.
- Fixed stale module paths in `README.md` (`vault_reader.py`, `shared.py`, `graph.py`).
- Streamlined `AGENTS.md` into a lean standing operational contract covering agent role routing, safety boundaries, execution environment rules, and git/changeset policy.
- Migrated granular coding standards and engineering invariants (tool factories, ephemeral prompt checkpointer hygiene, absolute imports, educational commenting) into `Project - Nexus Agentic Engine.md`.

### Removed
- Deleted legacy `.agents/skills/analyze_health/` (and `references/medical_research_protocol.md`) and `.agents/skills/analyze_psych/` skill directories after folding their rules into `Vault/2. Health/Playbook.md`.
- Email Agent subgraph (`src/nexus/agents/email/`, including its evals).
- IMAP/XOAUTH2 email client and `src/nexus/shared_tools/read_email.py`.
- `email_address` / `imap_*` settings from `core/config.py`.
- Removed `src/nexus/core/ENGINE_CONSTITUTION.md` (moved to `Vault/Playbook.md`) and `.agents/rules/zero_sycophancy.md` (folded into `Vault/Playbook.md` §11).

## [2.14.0] - 2026-10-07

### Added
- Added rule 22 to `AGENTS.md` (Self-Managing Documents): Establishing the `# Document Playbook` architecture for complex living state documents, encapsulating maintenance/archival logic directly inside the data layer.
- Created `src/nexus/shared_tools/calendar_engine.py` providing deterministic Google Calendar API integration (`list_events`, `create_event`, `update_event`, `delete_event`, `clean_html_description`, and CLI commands) with UTF-8 Windows terminal support.
- Added agentic shared LangChain `@tool` wrappers in `src/nexus/shared_tools/shared.py` (`get_calendar_schedule`, `create_calendar_event`, `update_calendar_event`).
- Documented `calendar_engine.py` in `README.md` under Deterministic Tools.
- Standardized first-class `Events/` directory (`<Section>/Events/YYYY/`) for Tier 4 Episodic Memory across all universal section sub-brains, housing discrete historical records (`YYYY-MM-DD - <Topic>.md`: networking exchanges, screens, interviews, agent sessions).
- Added Rule 12 (`Zero Sycophancy & Grounded Reality`) and `.agents/rules/zero_sycophancy.md` enforcing absolute anti-sycophancy and fact-grounded communication across all agent interactions.

### Changed
- Refactored `Protocol - Career Maintenance.md` cadences to natively trigger the `Employer Skill Requirements.md` document playbook rather than duplicating logic.
- Extended `src/nexus/core/google_auth.py` with `token_filename` parameter to enable isolated OAuth tokens per service (`token_calendar.json` vs `token.json`).
- Updated AGENTS.md, README.md, and Glossary to reference the new Concept - The Nexus Execution Lifecycle SSOT, removing duplicated anatomy schemas and formalizing the Operational vs. Conceptual section classification rule.
- Refactor and condense Section 6.2 (`Library & Learning`) from 14 sprawling academic sub-sections into a focused 4-part AI Engineering Core (`6.2.1. Intelligent Agents & Autonomy`, `6.2.2. Language Models & Production RAG`, `6.2.3. Programming & Software Engineering`, `6.2.4. Data Engineering & MLOps`).
- Consolidate foundational mathematics, classical machine learning, deep learning theory, and biomedical AI into `Technical Reference Archive.md` (MOC) under `Archive/`, eliminating 166 lines of syllabus clutter from `Table of Contents.md` while preserving 100% of user notes. Prune 6 empty stub directories.
- Moved the engine constitution to `src/nexus/core/ENGINE_CONSTITUTION.md`, loaded by `engine_constitution.py`, so internal agents and IDE agents (Resident + Builder) read one shared rule file. Slimmed AGENTS.md to a boot sequence plus Builder coding standards. The resident behaviors (life archiving, flush trigger, Document Playbooks, grounding) moved into the constitution, and the section anatomy now points to the Execution Lifecycle SSOT (Operational vs. Conceptual).
- Decoupled Cold Storage (`<Section>/Archive/`) from Episodic Neocortex (`<Section>/Events/`), clarifying `Archive/` strictly as cold storage for retired Tier 3 Living State (superseded documents, completed projects, closed CRM contacts) rather than burying active life history.
- Migrated legacy `Archive/Conversations/` to `Events/2026/` across `3.1. Career Strategy & Revenue`, `6. Forge`, and `2. Health/2.3. Psych`.
- Updated engine specifications, section building protocols, and agent instructions in `AGENTS.md`, `src/nexus/core/engine_constitution.py`, `Project - Nexus Agentic Engine.md`, and `Glossary - Nexus Engine Terminology.md`.
- Reworded AGENTS.md standards 2 and 19 and the README headline to mark the SubagentFactory and Cognitive Inheritance as planned architecture, since `src/nexus/` has no agent-spawning tooling and all agents are hardcoded LangGraph graphs.
- Moved the documented location of Section 1.1 daily execution logs from `Archive/YYYY/MM/` to `Events/YYYY/` (AGENTS.md standard 20, Table of Contents) for consistency with the universal section anatomy.
- Executed top-level Vault taxonomy refactor to establish single-word, sovereign life domains:
  - `1. The Core` $\to$ `1. Core`
  - `3. Operations & Wealth` $\to$ `3. Operations`
  - `4. Playground` $\to$ `4. Life`
  - `5. Capture & Archive` $\to$ `5. Reference`
  - `6. Forge` $\to$ `6. Engineering`
- Cleaned Vault root: moved loose `0. Quick Capture.md` into `0. Inbox/`, loose psychology guide into `2. Health/2.3. Psych/`, `Movies/` into `4. Life/4.3. Culture & Inspiration/`, and `Project Helix Instructions/` into `6. Engineering/6.1. Projects/`.
- Updated `Table of Contents.md` section headers and deprecated fragile `obsidian://search` URI links in favor of clean, sovereign Markdown structure.
- Updated path references across all engine agents (`src/nexus/agents/career/`), resume engines (`render.js`, `render_docx.py`, `inspect_docx.js`), maintenance scripts (`scripts/audit_career_drift.py`), `.agents/skills/`, and `.agents/workflows/`.
- Updated `AGENTS.md` and `README.md` to reflect the new taxonomy.

## [2.13.0] - 2026-09-27

### Added
- Added `cognitive_boundary_flush` skill (`.agents/skills/cognitive_boundary_flush/SKILL.md`) implementing the 4-tier Hippocampal Flush protocol.
- Added `/flush` slash-command workflow (`.agents/workflows/flush.md`) for explicit event boundary execution.
- Added Engine Coding Standard 21 to `AGENTS.md` mandating proactive Hippocampal Flush prompting upon session conclusion or context switches.
- Updated Section 10 of Engine Constitution (`src/nexus/core/engine_constitution.py`) with the formal 5-step Hippocampal Flush protocol.
- Added `/archive_contact` agentic workflow (`.agents/workflows/archive_contact.md`) for systematic pruning of closed, rejected, or stale networking contacts and requisitions.
- Defined formal CRM Archiving Protocol in `Vault/3. Operations & Wealth/3.1. Career Strategy & Revenue/Protocol - Career Maintenance.md` to preserve Tier 3 living state context windows by migrating inactive rows to `Professional CRM - Archive.md`.
- Integrated Standardized Section Anatomy (Section 9) and Event-Driven Cognitive Boundaries (Section 10) into `src/nexus/core/engine_constitution.py`.
- Added FastMCP dependency (`mcp>=1.30.0`) to `pyproject.toml` and `uv.lock`.
- Updated public `Table of Contents.md` with link to `Concept - Cognitive Boundaries & Event-Driven Agent Memory`.
- Added Engine Standard 20 (`Episodic Life Archiving & Anti-Hallucination Grounding`) to `AGENTS.md` and established Section 1.1 `Playbook.md` to ensure agents interactively verify daily events via calendar and user confirmation, reject copy-pasting aspirational container templates or routine habits, and preserve a grounded 4-compartment life/mission record.
- Integrated the rolling working-set sliding envelope protocol into `.agents/workflows/weekly_review.md` and `.agents/skills/career_counselor/SKILL.md` to ensure `Short Term Execution Plan.md` tracks active working sets only (excluding rest days), places today's granular containers at the top for ADHD focus, enforces proactive prior-day reconciliation prompting, and heavily compresses past/future sets.

### Changed
- Clarified the Project Scope Docs hierarchy in `AGENTS.md` to distinguish software infrastructure projects (compiled Python subgraphs in `src/nexus/` and GUI apps) from declarative domain section subagents (governed natively by standardized section files in `Vault/<Section>/`, eliminating duplicate child project docs).

### Deprecated
- Deprecated and removed legacy `log_llm_conversation` skill in favor of localized atomic episodic archiving in `<Section>/Archive/Conversations/` and domain-scoped ADR logging.

## [2.12.0] - 2026-09-04

### Added
- Implemented structured JSON execution run logger in `src/nexus/core/run_logger.py` persisting complete agent snapshots to `logs/runs/`.
- Integrated `loguru` structured logging in `src/nexus/core/logger.py` with colorized stdout and rotated file persistence at `logs/engine.log`.
- Created unified engine telemetry and health aggregator in `src/nexus/core/dashboard.py` with Markdown summary generator.
- Added `/api/agents/runs`, `/api/agents/runs/{run_id}`, and `/api/agents/dashboard` REST endpoints in FastAPI router.
- Embedded SOTA agentic engineering standards into `AGENTS.md` and `src/nexus/core/engine_constitution.py`: Pydantic-first structured outputs, deterministic AST/YAML pre-commit lint gates, native LangGraph `interrupt()` & `Command` HITL state pausing/resumption, prompt caching prefix isolation, loop circuit breakers, and Sub-Brain living state with atomic conversation archiving (`Archive/Conversations/`).
- Updated master scope doc `Project - Nexus Agentic Engine.md` and all child docs (`Project - Career Agent.md`, `Project - Health Agent.md`, `Project - Forge Agent.md`, `Project - Librarian Agent.md`, `Project - Content Router Agent.md`, `Project - Basic Engine Control Panel.md`) with modern Sub-Brain architectural blueprints, universal shared tooling (`search_my_domain`), and logged architectural evolution to `Log - LLM Conversations.md`.

### Changed
- Clarified `log_llm_conversation` skill trigger and execution boundary to focus exclusively on macro architectural decisions and cognitive idea forging, excluding tactical life task minutiae.
- Architectural paradigm shift: Dynamic Section Subagent Factory & Meta-Orchestration.
- Evolved from static N-agent swarm (one hardcoded Python package per domain) to a Unified Dynamic Section Subagent Factory where one generic SectionSubagent LangGraph engine is parameterized by standardized Vault directory modules (Section Profile.yaml, Playbook.md, Lessons Learned.md, Section Map.md, Tasks.md, Archive/, Logs/).
- Upgraded memory architecture from 3-tier to 5-tier (Working → Session → Procedural → Semantic → Episodic) with Cognitive Inheritance (CI) across parent-child sections.
- Content Router evolved into dual-mode Meta-Orchestrator (Sticky Handoff + Supervisor Worker Spawning).
- Updated all project scope docs, AGENTS.md, engine_constitution.py, and README.md to reflect new architecture.
- Created Glossary - Nexus Engine Terminology note and conversation archive.
- Standardized Section Anatomy in `AGENTS.md` (Standard 18) and `Glossary - Nexus Engine Terminology.md` to formally codify `Log.md` (Operational Rep Log / Event Journal) and `Framework.md` (Permanent Architecture & Living Baseline) per section.
- Migrated technical architecture dialogue records to `Vault/6. Forge/Log.md` and operational cognitive engineering reps to `Vault/2. Health/2.3. Psych/Log.md`.

### Fixed
- Resolved split-brain thread ID isolation bug by propagating UI `conversation_id` down to LangGraph `thread_id` checkpointers across Router, Career, and Librarian agents.

## [2.11.0] - 2026-08-26

### Added
- Created `scripts/audit_career_drift.py` for deterministic Tier-1 career document drift auditing (timestamp staleness, character bounds, skill coverage, telemetry).
- Created `.agents/workflows/audit_career.md` (`/audit_career` slash command) for running cross-document career audits.
- Added Three-Tier Drift Prevention & Sync Architecture and Phase 2 roadmap milestones to `Project - Career Agent.md`.
- Integrated `/audit_career` checks into `Protocol - Career Maintenance.md`.
- Created `.agents/rules/code_commenting_standards.md` establishing mandatory granular, educational code-commenting standards tailored to the developer's learning style.
- Updated `AGENTS.md` (both in Nexus and Portfolio) and `README.md` with standing directives and architectural documentation requiring line-by-line syntax breakdowns, concrete examples for generics/types, and strict preservation of existing educational comments.
- Implemented `HTMLToMarkdownParser` in tools.py for stream parsing HTML emails into clean Markdown while preserving clickable hyperlinks `[text](url)`, headings, and lists.
- Added `_fetch_headers_batch` to execute single-trip IMAP header queries, eliminating N+1 network latency.
- Added `_build_imap_query` to translate natural-language and freeform search phrases into valid RFC-3501 IMAP query filters.
- Upgraded read_email.py CLI with `--search` flag and formatted tabular display.

### Changed
- Added dense, pedagogical inline and pre-block educational comments across `gui/src/lib/api.ts`, `src/nexus/api/routers/agents.py`, `src/nexus/core/trace.py`, `src/nexus/agents/router/graph.py`, and `src/nexus/agents/career/graph.py` adhering to `.agents/rules/code_commenting_standards.md`.

### Fixed
- Corrected relative path resolution in `src/nexus/shared_tools/resume_engine/render.js`, `render_docx.py`, and `inspect_docx.js` following the engine folder reorganization.
- Fixed relative paths to virtual environment and vault directories in `generate_podcast.py` and `ingest_phone.py`.
- Fixed silent body omission bug in `_extract_body` where empty `text/plain` multipart payloads prevented rich HTML fallback.
- Suppressed non-visual HTML containers (`<style>`, `<script>`, `<head>`, `<svg>`, `<noscript>`) to eliminate stylesheet leakage into parsed emails.

## [2.10.0] - 2026-08-20

### Added
- Added `/weekly_review` workflow to systematize Sunday evening weekly review and planning.

### Changed
- `project_work` skill: Added Build Log formatting standards enforcing past-tense action verbs and prohibiting redundant `- **Completed:**` prefixes.
- `/create_project` workflow: Modernized workflow to scaffold the canonical 7-section project note architecture (`Goal`, `Current State`, `Architecture`, `Standing Guidelines`, `Build Log`, `Roadmap`, `Resources`), TOC back-links, and To Do List registration.
- Standardized instruction hierarchy, atomic sub-bullet density, and clean structural anchors across all `.agents/skills/` and `.agents/workflows/`.
- Refactored `skill_creator` and `workflow_creator` meta-standards from first principles to prioritize structural hierarchy and atomic instruction density.
- Extracted shared medical research, citation, and safely caveated tone guidelines into `analyze_health/references/medical_research_protocol.md` to eliminate instruction duplication between `analyze_health` and `analyze_psych`.
- Fixed stale path references in `add_job_requirement.md` (`3.1. Career Strategy & Revenue`) and `AGENTS.md`.
- Synchronized `/create_new_note` and `/release` into `README.md` workflow index.

## [2.9.0] - 2026-08-18

### Added
- Created `src/nexus/shared_tools/export_conversation.py` as a universal JSON/JSONL chat transcript parser and formatter (supporting generic JSON message lists, JSONL streams, ChatGPT exports, stdin piping, and local Antigravity transcripts).
- Added CLI capabilities for direct Markdown export (`-o`), Obsidian Inbox ingestion with YAML frontmatter (`-v` / `--vault-inbox`), thinking blocks accordion (`-t`), and stdout output (`--stdout`).
- Added local conversation transcript discovery helpers (`--list`, `--latest`, UUID prefix matching).
- Documented tool in `README.md` and `Project - Nexus Agentic Engine.md`.
- Created `scripts/` directory to separate meta/maintenance scripts from engine runtime tools.
- New `/release` slash command workflow added in `.agents/workflows/release.md`.
- `release.py` now explicitly handles text encoding `errors='replace'` to avoid crashing on non-UTF-8 changeset fragments.
- Created `src/nexus/shared_tools/` as the new home for all deterministic Python integration scripts (e.g. `read_email.py`, `generate_podcast.py`, `ingest_phone.py`).

### Changed
- Moved meta scripts `release.py`, `backup_vault.py`, `check_folders.py`, `create_folders.py`, `sync_vault.py`, and `add_gitkeeps.py` from `tools/` to the new `scripts/` directory.
- Updated `AGENTS.md` and `README.md` to reflect the new `scripts/` directory and `/release` workflow integration.
- Moved all engine runtime tools from the root `tools/` directory into `src/nexus/shared_tools/`.
- Deleted the root `tools/` directory to enforce a strict boundary between repository maintenance scripts (`scripts/`) and engine components (`src/nexus/`).
- Updated `AGENTS.md` and `README.md` to reflect the new architecture.
- Updated slash command workflows (`/add_job_requirement`, `/capture_content`, `/distill_learning`, `/ingest_medical_record`, `/render_resume`) to point to the new `src/nexus/shared_tools/` paths.
- `scripts/sync_vault.py`: Automatically runs `git push` after committing changes (and pushes pre-existing unpushed commits if working tree is clean). Added cross-platform UTF-8 stream handling.
- `README.md`: Updated maintenance scripts table and sections.

### Removed
- Cleaned up obsolete temporary BLOB inspection scripts (`scripts/inspect_antigravity_db.py`, `scripts/extract_antigravity_preview.py`).
- `scripts/backup_vault.py`: Removed obsolete backup script in favor of direct external backup tools.
- `scripts/create_folders.py`: Removed obsolete initial folder scaffolding script.
- `scripts/check_folders.py`: Removed obsolete dry-run folder checker script.
- `scripts/add_gitkeeps.py`: Removed manual gitkeep script in favor of agentic gitkeep rules.

## [2.8.0] - 2026-08-04

### Added
- Multi-Conversation Chat Architecture: The Ask Brain UI now supports multiple parallel conversation threads decoupled from eternal agent memory.
- Added CRUD API endpoints for conversations under `/api/agents/ask/conversations`.
- `AGENTS.md`: New `Project Scope Docs: Ultimate Authority` section establishing the parent/child project scope hierarchy as the ground truth for all Nexus engine work, with read-before and update-after obligations and conflict resolution rules.
- `project_work` skill: New §5 `Nexus Engine: Parent + Child Project Scope Doc Hierarchy` detailing the exact folder path, doc structure, and mandatory before/after protocol for reading and updating scope docs on every engine task.

### Changed
- Refactored `chats_db.py` to use a `conversations` table instead of a single `sessions` table.
- Career Agent now receives Domain Boundary instructions and emits `[HANDOFF]` to release sticky routing locks.
- Frontend AskBrainPage updated with a two-pane layout featuring a conversation sidebar and "Reset Routing" control.
- Updated model constants in `src/nexus/core/constants.py` by renaming `AI_MODEL` to `AI_MODEL_LOW` and including `AI_MODEL_MEDIUM` and `AI_MODEL_HIGH`. Updated the Career Agent (`src/nexus/agents/career/graph.py`) to use `AI_MODEL_MEDIUM` for main LLM operations and `AI_MODEL_LOW` for conversation summarization, and updated all other model references across router, librarian, email agent, and eval runners to `AI_MODEL_LOW`.
- Updated `/add_job_requirement` workflow to use chronological YYYY-MM-DD naming convention for saved job listings to better track industry trends over time.

### Fixed
- Fixed bug where `RemoveMessage` objects from `summarize_conversation` were incorrectly appended to agent states instead of deleting old messages, causing an OpenAI `BadRequestError` (stringified as `Got unknown type`). Replaced `operator.add` with LangGraph's `add_messages` across career, router, librarian, and email agents.

## [2.7.0] - 2026-07-03

### Added
- Created `src/nexus/core/chats_db.py` to manage unified frontend chat history and sticky routing state.
- Integrated LangGraph `SqliteSaver` checkpointer for working memory in `career` and `librarian` agents.
- Created `src/nexus/shared_tools/summarizer.py` with `summarize_conversation` for pruning and summarizing short-term recall.
- Added `summarizer_node` to `src/nexus/agents/career/graph.py` to compress working memory on the fly.

### Changed
- Updated `src/nexus/api/routers/agents.py` to persist chat history and implement sticky routing for active agents.
- Updated Next.js frontend (`AskBrainPage`) to fetch chat history on mount.
- Refactored Career Agent (`api.py` and `graph.py`) to build the system prompt ephemerally inside `call_model`, preventing duplication bugs in the checkpointer state.
- Refactored `.gitignore` to explicitly ignore `*.db`, `*.db-shm`, and `*.db-wal` files and untracked existing tracked db files (`logs/chats.db` and `src/nexus/agents/career/memory.sqlite`).
- Refactored `read_note` logic across domain agents. Moved bounded path resolution and fuzzy-searching natively into `vault_reader.read_note_content`.
- Extracted LangChain tool wrapper into `shared.py`'s `get_read_note_tool` factory function.
- Updated `AGENTS.md` Rule 6 to explicitly clarify architectural boundaries between pure Python data access layers (like `vault_reader.py`) and agentic `@tool` wrappers.

### Fixed
- Fixed an issue where the Career Agent would crash with an OpenAI `invalid_request_error` (400) due to dangling tool calls in the LangGraph state checkpoint after interruptions.
- Hardened the `propose_write` tool by resolving paths dynamically based on domain scopes and gracefully de-duplicating path nesting, preventing the creation of redundant directories outside of the Vault (such as in `PROJECT_ROOT`).
- Updated the career agent prompt to use this new simplified pathing behavior.

## [2.6.0] - 2026-06-22

### Added
- Created `src/nexus/core/config.py` using Pydantic `BaseSettings` to serve as the centralized source of truth for environment variables.
- Added dynamic injection of `{datetime}` and `User` to `src/nexus/core/engine_constitution.py`.
- Installed `pydantic-settings` via `uv` and updated `requirements.txt`.

### Changed
- Refactored `src/nexus/core/constants.py`, `src/nexus/interfaces/telegram.py`, and `src/nexus/agents/email/tools.py` to replace scattered `os.getenv` calls with strongly-typed `settings` from `config.py`.
- Moved the `.secrets` directory from `tools/.secrets` to the project root `.secrets` to align with the new `src/nexus` engine architecture and industry standards for credential management.
- Updated `.gitignore` and `src/nexus/agents/email/tools.py` to reflect the new root `.secrets` location.
- Refactored `AGENTS.md` to act strictly as the Builder rulebook, removing internal engine architecture principles.
- Added Standing Guidelines to `AGENTS.md` to enforce strict file structures and centralized logging/validation for all future engine agents.
- Migrated default package management workflow from `uv pip install` & `requirements.txt` to `uv add` and `uv.lock`.
- Updated `AGENTS.md` and `maintain_project_docs` skill to formally deprecate `requirements.txt` in favor of `pyproject.toml`.

### Fixed
- Fixed `OPENAI_API_KEY` missing error when starting Next.js/FastAPI via `start.ps1` by explicitly injecting `.env` into `os.environ` within `src/nexus/core/config.py`.
- Fixed execution failure in `tools/read_email.py` by removing legacy `sys.path.append` hacks and updating to the `nexus.*` import namespace.
- Fixed double chat response bug in Nexus GUI AskBrainPage caused by React Strict Mode double-invoking state updaters

### Removed
- Removed static `ENGINE_CONSTITUTION.md` and replaced it with a dynamic Python module.
- Deleted legacy `requirements.txt`.

## [2.5.0] - 2026-06-09

### Added
- Real-time agent trace streaming from the Python engine to the Next.js GUI via Server-Sent Events (SSE).
- `POST /api/agents/ask/stream` endpoint in FastAPI that yields live trace events.
- `TraceEventBus` pub/sub system in `engine/core/trace.py` that broadcasts `AgentTracer` events.
- Collapsible "Thinking Panel" in the Ask Brain GUI that displays live agent tool calls, routing decisions, and LLM reasoning steps with colors and icons.
- Persisted trace logs for past messages in the chat history.

### Changed
- Wire GUI Ask Brain page to the Content Router agent instead of calling the Librarian directly. The /api/agents/ask endpoint now routes through classify → domain dispatch, and the frontend displays which agent handled each query with domain and confidence metadata.
- Migrated python environment management from `pip` and `python -m venv` to Astral's `uv` for improved speed and determinism.
- Updated `AGENTS.md`, `README.md`, and `maintain_project_docs` skill to enforce `uv pip` usage.
- Restructured `engine/` directory into a standard `src/nexus/` Python package layout.
- Replaced `requirements.txt` with `pyproject.toml` (using `uv` and `hatchling` backend).
- Updated all internal imports to absolute imports under the `nexus.*` namespace.
- Replaced the standalone `python engine/main.py` command with a managed `nexus` CLI executable.
- Updated `start.ps1` to use absolute imports (`nexus.api.main:app`) and project-root working directory.

### Fixed
- Fixed `IndentationError` in `engine/agents/email/tools.py` due to missing `try` block for `list_recent_emails`.
- Fixed Content Router LLM hallucination where it aggressively triggered `fetch_emails` for local notes by tightening the `fetch_emails` tool docstring and router prompt.

### Removed
- Deleted `requirements.txt` in favor of PEP-621 `pyproject.toml` management.
- Removed legacy `sys.path.insert()` and `sys.path.append()` hacks used for standalone script execution.

## [2.4.0] - 2026-06-04

### Changed
- Add real-time console tracing to all agents (Router, Career, Librarian, Email) via new `core/trace.py` AgentTracer. Replace interactive 1/2/3 menu in `main.py` with a persistent chat REPL that never clears the console.
- Refactored entire agent swarm architecture (Router, Email, Career, Librarian) into modular `api.py`, `graph.py`, `tools.py` structure.
- Globalized pure Python vault filesystem I/O operations into `engine/shared_tools/vault_reader.py`.
- Extracted shared cross-agent @tool wrappers (e.g. `ask_librarian_escalation`, `propose_write`) into `engine/shared_tools/shared.py`.
- Updated all API routes and CLI tools to consume agents strictly via their public `api.py` boundaries.
- Refactor career agent to move tools from `agent.py` to a dedicated `tools.py` file, matching other agents' structure and improving separation of concerns.
- Updated `generate_obsidian_note` and `project_work` skills to enforce the new canonical project template structure (Overview, Current State, Architecture, Standing Guidelines, Build Log, Roadmap).

### Removed
- Deleted legacy monolithic `engine/tools/vault_tools.py` and `engine/tools/` directory.

## [2.3.0] - 2026-06-01

### Added
- Created the **Email Agent** compiled LangGraph subgraph under `engine/agents/email/` to fetch and search IMAP emails.
- Added `search_emails` tool to `engine/agents/email/tools.py`.
- Established the Email Agent Golden Dataset evaluation suite in `engine/agents/email/evals/`.
- Added 5 new evaluation cases to the Career Agent dataset in `engine/agents/career/evals/dataset.json`.
- Created decentralized `evals` framework for the Content Router and Career Agent.
- Added `dataset.json` and `runner.py` to `engine/agents/router/evals/` and `engine/agents/career/evals/`.
- Configured LangSmith tracing inside `.env`.
- Added high-resolution PNG and Windows multi-resolution ICO icon assets for the sync-vault shortcut button inside the GUI's public directory.
- Installed `pillow` Python package in the project environment for image manipulation.
- `get_master_resume()` tool for the Career Agent — reads `Resume - Master.md` for resume tailoring workflows.
- Resume Tailoring Protocol in the Career Agent system prompt — agent reads master resume, crafts tailored version, and proposes via HITL.
- `run_career_agent_with_trace()` API — returns tool call metadata alongside agent response for eval observability.
- Known Cross-Domain File Paths section in the Career Agent prompt — provides exact vault paths for files outside the career domain (Current Learning, To Do List).

### Changed
- Migrated `engine/tools/email_tool.py` to `engine/agents/email/tools.py`.
- Refactored **Content Router** (`engine/agents/router/agent.py`) into a ReAct agent to support `fetch_emails` tool calling prior to classification.
- Updated `tools/read_email.py` to import from the new agent tools module.
- Hardened Career Agent HITL compliance via mandatory trigger rules in the system prompt (interview status changes, learning completions, skill acquisitions, job applications).
- Upgraded eval runner grader to use actual tool call traces instead of inferring HITL compliance from response prose.
- Renamed "Vault Explorer" to "Brain Explorer" in the GUI Sidebar navigation and Vault page component.
- Unified Nexus entry points (`engine/main.py` and `engine/interfaces/telegram.py`) to use the Content Router (`route_content`) instead of the Librarian directly.
- Updated the Content Router's fallback logic to escalate general knowledge queries to the Librarian Agent rather than returning a placeholder.
- Added `filters` support to the Router to propagate CLI tags/domains to the Librarian subgraph.
- Updated `README.md` Repository Structure to include `capture_content.md`.
- Added `release.py` to the Deterministic Tools table in `README.md`.

### Fixed
- Career Agent HITL compliance: pass rate improved from 33% (1/3) to 100% (3/3), avg score from 5.0 to 8.0.
- Career Agent failing to call `propose_write` for cross-domain files (e.g., `Current Learning.md`) because it couldn't see them in its domain listing.
- Fixed a `UnicodeEncodeError` on Windows consoles by forcing `sys.stdout` to UTF-8 in `engine/main.py`.

## [2.2.0] - 2026-05-28

### Added
- **Changeset Release Compilation System (Agent Context Optimization - Phase 1):**
  - Created `.changeset/` staging directory with `.gitkeep` for storing fragmented change notes.
  - Implemented `tools/release.py` Python compiler script to parse changeset fragments, determine semantic version bumps, update `CHANGELOG.md` and keep a rolling 3-release window in `CHANGELOG-RECENT.md`, and clean up staging.
  - Created `CHANGELOG-RECENT.md` as a low-token active context file for developer agents.

### Changed
- **Changelog Policies & Skills:**
  - Updated `maintain_project_docs` skill (`.agents/skills/maintain_project_docs/SKILL.md`) to instruct agents to write to `.changeset/` instead of directly modifying `CHANGELOG.md`.
  - Updated `AGENTS.md` Git & Changelog Policy rules to mandate changesets for engine changes.
  - Checked off Phase 1 tasks in the `Project - Agent Context Optimization & Changeset Automation.md` project log.
  - **Conversation Logging Optimization:**
  - Updated `log_llm_conversation` skill instructions to prepend entries at the top of `Log - LLM Conversations.md` instead of appending them at the bottom.
  - Re-ordered `Log - LLM Conversations.md` to place newer entries first, enabling future agents to verify duplicates by reading only the first 20 lines of the file.

## [2.1.0] - 2026-05-28

### Added
- **Multi-Agent Pipeline (Content Router → Career Agent → Librarian):**
  - **Content Router Agent (`engine/agents/router/`):** LangGraph-based classifier that categorizes incoming content into domain categories (career, health, general) via structured JSON output and routes to the appropriate domain agent using conditional edges. Includes fallback handling for unparseable LLM responses.
  - **Career Agent (`engine/agents/career/`):** Domain-specialized LangGraph ReAct agent for job analysis, skill gap detection, and career strategy. Implements the **Deterministic Pre-flight Hydration (DPFH)** pattern — before each LLM invocation, a pure-Python orchestration node reads the career domain file listing (`os.listdir`), `My Skills.md`, and `Employer Skill Requirements.md` and injects them into the system prompt at zero LLM cost. Includes domain-scoped `search_career_domain` tool, `ask_librarian` escalation tool for cross-domain queries, and `propose_write` tool that submits modifications to the existing HITL transaction queue for human approval.
  - **Librarian Integration:** The existing Librarian Agent (`engine/agents/librarian/`) now serves as the cross-domain search escalation service, callable as a tool by the Career Agent for queries outside its domain folder.
  - **End-to-End Orchestration:** The Router's `career_agent` node invokes the real Career Agent subgraph (replacing the Step 1 placeholder), enabling a full pipeline: raw content → classification → domain-specific analysis with live vault context → optional cross-domain retrieval → structured response.
- **Direct Execution Fix:** Added `sys.path` bootstrapping to both `router/agent.py` and `career/agent.py` so they can be run directly from the project root (`python engine/agents/router/agent.py`) without `ModuleNotFoundError`.
- **Vault Explorer & Podcast Studio:**
  - Implemented `gui/src/app/vault/page.tsx` offering a dual-pane layout with an interactive tree browser and markdown preview.
  - Added visual badges (`🎧`) to markdown files indicating ready-to-play generated audio.
  - Created a 1-click generation Podcast Studio in the frontend with a dark-mode friendly HTML5 audio player for in-browser playback.
- **Podcast Vault Endpoints:** Added `/api/vault/list`, `/api/vault/podcast/generate`, and `/api/vault/podcast/download` endpoints to the FastAPI backend to safely bridge the GUI to the local filesystem.
- **Typed API Client (`gui/src/lib/api.ts`):** Added `VaultEntry` interfaces and methods for the new Vault endpoints.

### Changed
- **Podcast Generation Tool (`tools/generate_podcast.py`):**
  - Refactored to save generated `.mp3` files directly alongside the source `.md` files instead of a central `Audio/` folder.
  - Migrated history tracking to `.podcast_history.json`.
  - Fixed Windows CLI character limits and `edge-tts.exe` crashes by writing text to a temporary file and invoking `python -m edge_tts --file`.
- **Developer Agent Constitution Refactor (`AGENTS.md`):**
  - Slimmed down `AGENTS.md` by >70%, removing redundant verbatim listings of skills, workflows, and tools that are already managed by the platform or documented in `README.md`.
  - Added explicit Meta-Boundary guidelines separating the external Developer Agent from the internal Nexus Agentic Engine.
  - Added explicit authorization for developer agents to read and use `Vault/` files for personal domain context and run `tools/` and `engine/` scripts.
  - Summarized the 4 core engine architectural principles (Agentic File System, Folder-Mapped Swarm, Pre-flight Hydration, and HITL Queue) that developer agents must respect when editing engine code.
  - Simplified the `maintain_project_docs` skill rules to remove the obsolete "Compiler Pattern" for auto-generating `AGENTS.md`.



## [2.0.0] - 2026-05-26

### Added
- **Nexus Engine Control Panel — Phase 1 (Full-Stack Foundation):**
  - **FastAPI Backend (`engine/api/`):** New HTTP bridge layer between the Next.js GUI and the Python engine. Includes CORS middleware, health check endpoint, agent status registry (6 agents), real `ask_librarian()` integration, vault structure/note/search endpoints.
  - **Next.js Frontend (`gui/`):** Scaffolded with TypeScript, Tailwind CSS v4, App Router. Premium dark-mode design system with deep space palette, glassmorphism cards, glowing status pills, staggered entrance animations, and gradient text.
  - **Mission Control Dashboard (`/`):** Real-time agent fleet overview with summary stat cards (engine status, active agents, pending HITL, errors), agent cards populated from the live API with 15-second polling, and quick-launch action buttons.
  - **Ask Brain Chat Interface (`/ask`):** Conversational page wired to the Librarian agent via `POST /api/agents/ask`. Features message history, example queries, typing indicator, and responsive layout.
  - **Typed API Client (`gui/src/lib/api.ts`):** Centralized fetch wrapper with full TypeScript types for all backend endpoints.
  - **Sidebar Navigation:** Logo, active-link highlighting, disabled items for future phases (Vault Explorer, HITL Queue, Audit Log), live system status indicator.
- **HITL Transaction Queue & Review Surface (Phase 1.5 — Core Safety):**
  - **SQLite HITL Queue (`engine/core/hitl_queue.py`):** Persistent transaction queue storing proposed agent writes with original content, proposed content, agent reasoning, and approval status. Durable across restarts.
  - **HITL API Router (`engine/api/routers/hitl.py`):** Endpoints for listing pending transactions, approving (writes to disk with PROJECT_ROOT resolution), rejecting, and mock seeding for development.
  - **HITL Review Page (`gui/src/app/hitl/page.tsx`):** Full review surface with a sidebar queue list, agent reasoning context panel, and Monaco Editor (`@monaco-editor/react`) side-by-side diff viewer for VS Code-quality pre-commit previews.
  - **Dashboard Integration:** Mission Control now fetches live pending HITL counts from the API and displays a "Review Queue" quick-action button with badge count.
- **Dependency:** Added `fastapi` and `starlette` to `.venv` and `requirements.txt`. Added `@monaco-editor/react` to `gui/`.

### Changed
- **`.gitignore`:** Added `gui/node_modules/`, `gui/.next/`, `gui/out/` exclusions for the frontend build artifacts.
- **`start.ps1` Process Cleanup:** Replaced `Stop-Process` with `taskkill /T /F` to kill the entire uvicorn process tree on exit, preventing zombie worker processes from holding port 8000 across restarts.

### Fixed
- **`start.ps1` Encoding:** Saved `start.ps1` with UTF-8 BOM encoding to prevent PowerShell 5.1 from misinterpreting Unicode characters (such as emojis and boxes) as ANSI smart quotes, resolving the script parsing and launch errors.

## [1.17.2] - 2026-05-23

### Changed
- **README Technical Restructure:** Refactored the introduction of [README.md](file:///c:/Users/Willi/Documents/Projects/Nexus/README.md) to prioritize technical utility, highlighting the system's architectural pillars (Agentic search engine, workflows, skills, and tools) and framing the personal vault layout as a live production case study.
- **RAG Architecture Cleanup:** Removed outdated RAG architecture references in the overview text and directory tree diagram to align with the active local agent-based traversal architecture.

## [1.17.1] - 2026-05-22

### Added
- **LLM Conversation Logger Skill (`log_llm_conversation`):**
  - New agentic skill to automatically summarize and log design discussions, architectural decisions, and key technical trade-offs at the end of AI conversations.
  - Target journal note created at [Log - LLM Conversations.md](file:///c:/Users/Willi/Documents/Projects/Nexus/Vault/1.%20The%20Core/1.1.%20Philosophy%20&%20Personal%20North%20Star/1.1.1.%20Personal%20Logs/Journal/Log%20-%20LLM%20Conversations.md) to serve as a running history of cognitive system evolution.

## [1.17.0] - 2026-05-21

### Added
- **Phase 2 Search: Tree-Based Navigation & Targeted Grep (Librarian Item 9):**
  - New `get_vault_structure(path)` tool — recursive "Agentic ls" that returns the full folder tree (root) or files + folders (drilled subtree). Replaces blind full-vault searches with cheap structural orientation.
  - New `search_vault(keyword, path, tags)` params — optional `path` for targeted subtree grep and `tags` for YAML frontmatter filtering via lightweight regex.
  - New `_parse_frontmatter_tags()` and `_build_tree()` helpers in `vault_tools.py`.
- **Dynamic Structure Injection:** `execute_vault_query()` now calls `get_vault_structure()` programmatically at query time and injects the live folder tree into the system prompt via `{vault_structure}` placeholder. Eliminates one LLM round-trip per query while staying fresh after vault restructures.
- **Token Usage Tracking:** Both `run_logs.jsonl` and `evals/runner.py` now extract `usage_metadata` from LangChain AI messages and log `prompt_tokens`, `completion_tokens`, and `total_tokens` per query. Eval summary prints aggregate token stats.
- **Resume Engine Page Metrics:** `render.js` now measures rendered content height via Playwright after every PDF generation and outputs a structured `📐 PAGE METRICS` summary with: page count, last page fill %, verdict (`UNDERFILL`/`ROOM`/`GOOD FIT`/`TIGHT FIT`/`OVERFLOW`), approximate bullet points remaining, and a machine-readable `[METRICS_JSON]` line for agent consumption. Agents can now make data-driven add/trim decisions to optimize page utilization.
- **Extended Resume Version:** Created `Resume - Master (Extended).md` — a multi-page "wishful thinking" resume with 7 Nexus bullets (content ingestion, architectural evolution narrative), full work experience detail, and expanded technical skills.

### Changed
- **Global Paradigm Shift (Rename):** Renamed the "Brain 2" project to "Nexus" across all documentation, files, folders, and code interfaces. Ideological references to generic "Brain" remain intact.
- **Librarian System Prompt Rewrite:** Enforces a "navigate-first, search-second" strategy. Step 1 is now "review the vault structure above" (pre-injected), followed by targeted drill-down and scoped grep. Full-vault search is an explicit last resort.
- **Ignored Directories:** Added `.stfolder`, `.vscode`, `__pycache__` to `IGNORE_DIRS` in `constants.py`.
- **Eval Runner Output:** Now displays per-case duration and token count, plus aggregate token stats in the summary (prompt/output/total tokens, avg tokens/query).
- **Eval Runner Output:** Restructured `report_*.json` output to include a top-level `summary` object containing aggregate token stats, scores, and runtimes, alongside the `results` array.
- **Resume Overhaul:** Upgraded all Nexus bullet points across `Resume - Master.md` to surface previously undersold technical accomplishments: dynamic prompt injection, LLM-as-a-Judge eval pipeline, JSONL observability, 11-platform ADB scraper, dual-format resume engine, compiled meta-skills, content ingestion infrastructure. Added `LangChain`, `LangSmith`, `Whisper`, `ADB/Android`, `Telegram Bot API`, `IMAP/OAuth2` to technical skills. Compressed Handshake and VRMC sections. Tightened cover letters (Agentic AI: replaced "Project Feeder" with eval/observability story; Java: generalized addressee).
- **Render Resume Workflow:** Updated `/render_resume` workflow to document the page metrics feedback loop, agent decision rules (UNDERFILL → add content, OVERFLOW → trim), and the two-version resume strategy (Master 1-page + Extended).

### Fixed
- **YAML Frontmatter & Link Stripping:** Updated frontmatter and navigation link parsing regexes across the resume engine (`render.js`, `render_docx.py`), podcast generator (`generate_podcast.py`), and vault tools (`vault_tools.py`) to support Windows CRLF (`\r\n`) line endings, preventing frontmatter leak into rendered output.


## [1.16.0] - 2026-05-19

### Added
- **New Tool: Phone Chat Ingestion (`ingest_phone.py`):** Universal ADB screen-scraper that captures conversations from any Android app (Google Messages, Tinder, Hinge, WhatsApp, Signal, Bumble, etc.) via `uiautomator dump` and saves structured Markdown notes to `Vault/0. Inbox/`. Features include: auto-scroll to bottom before capture, multi-screen scroll with deduplication, contact name detection from toolbar, sender alignment detection (me vs them), and timestamp divider rendering. Zero dependencies (pure stdlib), zero third-party phone apps required — only USB Debugging.
- **New Skill: Project Work (`project_work`):** Enforces keeping active project notes in the vault up-to-date automatically whenever task lists are completed/modified or conceptual project plans change.


### Fixed
- **Phone Chat Ingestion (`ingest_phone.py`):** Increased empty screen tolerance from 1 to 3 consecutive screens. This prevents the scraper from prematurely terminating when encountering long voice notes or large emoji reactions that register as zero text nodes in the UI hierarchy.

### Changed
- **Analyze Health & Analyze Psych Skills:** Updated `analyze_health` and `analyze_psych` skills to mandate safely caveated, probabilistic language when discussing medical symptoms, diagnoses, or physiological mechanisms (e.g., using "may be a cause" instead of absolute declarations). Updated their descriptions in `AGENTS.md` to reflect this tone adjustment.

## [1.15.1] - 2026-05-16

### Added
- **Structured Run Logs for Librarian:** Implemented a lightweight, append-only JSONL run logger (`engine/logs/run_logs.jsonl`) that captures execution details for every vault reader query (CLI, interactive, voice, Telegram, and evals). Logs include ISO timestamp, raw query, execution status, deduplicated cited sources (extracted from tool calls and final text), errors, and sequential tool calls with arguments.

### Changed
- **Local-First Security Ignore Rules:** Updated `.gitignore` to explicitly exclude `engine/logs/` from version control, preserving the local-only nature of the user's private query history and thoughts.

## [1.15.0] - 2026-05-15

### Added
- **Shared Google Auth Module:** Created `engine/core/google_auth.py` to centralize OAuth2 handling (refreshing, token management, and browser-based auth) for all Google-integrated tools.
- **Agentic Email Tool:** Created `engine/tools/email_tool.py` containing the core IMAP and MIME parsing logic, allowing the AI Agent to import email capabilities directly.

### Fixed
- **Email Tool Imports:** Resolved a `ModuleNotFoundError` where `engine/tools/email_tool.py` could not locate the `core` package when imported from the project root. Improved path injection robustness for standalone tool execution.

### Changed
- **Email Tool Refactor:** Modularized `tools/read_email.py` into a thin CLI wrapper. It now imports its core logic from the engine and stores credentials in a dedicated, gitignored `tools/.secrets/` folder.
- **Improved Security:** Updated `.gitignore` to protect the new `tools/.secrets/` directory and transitioned to the standard `https://mail.google.com/` OAuth scope for more reliable IMAP access.

## [1.14.1] - 2026-05-14

### Added
- **New Tool: Email Reader:** Created `tools/read_email.py`, a lightweight IMAP email reader analogous to `read_webpage.py`. Fetches a single email by UID and outputs clean markdown (subject, from, date, body). Supports Gmail App Passwords via env vars (`EMAIL_ADDRESS`, `EMAIL_PASSWORD`, `IMAP_SERVER`). Includes a `--list-recent N` flag for browsing the inbox before fetching. No external deps beyond stdlib; `python-dotenv` used optionally for `.env` loading.
- **New Tool: Webpage Reader:** Created `tools/read_webpage.py`, a lightweight, deterministic webpage scraper using `trafilatura`. Designed to provide clean markdown content for the Nexus Agentic Engine's content ingestion and career search pipelines.
- **Librarian Eval Framework:** Created `engine/evals/dataset.json` (Golden Dataset) with 12 real-world Q&A cases and `engine/evals/runner.py` for automated agent benchmarking and groundedness grading.
- **Dependency Update:** Added `python-dotenv`, `trafilatura`, and `lxml_html_clean` to the project environment and updated `requirements.txt`.

### Changed
- **Agentic Instructions Enhancement:** Updated `generate_obsidian_note` skill to mandate a `list_dir` pattern check before proposing filenames to prevent hallucinated prefixes. Added physical folder structure priority rules to resolve discrepancies with logical nesting in `Table of Contents.md`. Added mandatory **Localized Synthesis Check** rule instructing agents to scan target folders for local synthesis/hub notes and integrate external article findings into them.
- **Workflow Chaining & Synthesis:** Updated `/audit_inbox` workflow to actively identify and chain specialized downstream workflows (e.g., `/add_job_requirement`, `/ingest_medical_record`, `/distill_learning`), and enforce Localized Synthesis Integration Checks when filing articles or external research.
- **Resume Engine Refactor:** `render.js` now scans `3.1. Career Strategy & Revenue` and `3.1.3. Professional Portfolio & Evidence` for renderable markdown documents (resumes, cover letters, docs) and presents an interactive selection menu. Supports rendering one, multiple, or all documents in a single pass. Also accepts a CLI path argument for scripted/workflow use.
- **DOCX Renderer:** `render_docx.py` now accepts an optional file path argument instead of hardcoding `Resume - Master.md`. Falls back to Master Resume when no argument is given.
- **Obsidian Cleanup:** Both renderers now strip YAML frontmatter and Obsidian navigation links (`Back to:` lines) before rendering to PDF/DOCX.
- **Workflow Integration:** Integrated `read_webpage.py` into `/capture_content`, `/distill_learning`, and `/add_job_requirement` workflows to ensure clean, boilerplate-free text extraction from URLs.
- **Workflow Update:** Updated `/render_resume` workflow to reflect the new interactive document picker and non-interactive CLI mode.
- **Portfolio Restructure:** Created `Resumes/` and `Cover Letters/` subfolders inside `3.1.3. Professional Portfolio & Evidence`. Moved all resume and cover letter files (md, pdf, docx) into their respective folders. Updated `Table of Contents.md`, `render.js`, and `render_docx.py` scan paths accordingly.

---

## [1.14.0] - 2026-05-07

### Added
- **Nested Heart Architecture (Item 23):** Created a private Git repository inside `Vault/` to track personal history without polluting the public engine repository.
- **Nested Heart Tool:** Added `tools/sync_vault.py` to automate the context-switch required to commit to the nested Vault repository.
- Created `Project - Librarian Agent.md` to chart the new Agentic File System (AFS) Navigator architecture, replacing standard ChromaDB RAG.
- **Librarian Agent Implementation:** Built `engine/tools/vault_tools.py` (`read_toc`, `read_note`, `search_vault`) and the LangGraph ReAct agent (`engine/agents/librarian/agent.py`) to actively navigate the local filesystem.

### Changed
- **Agent Rules:** Added Rule 11 to `AGENTS.md` explicitly instructing agents to ignore the `Vault/.git` directory.
- Pivoted `/ask_brain` architecture from Vector RAG to Agentic Librarian to solve Context Fragmentation and preserve Zettelkasten hierarchy.
- Archived `engine/agents/rag/` into `Vault/6. Forge/6.1. Projects/6.1.4. Script Attic/Legacy RAG Engine/`.
- Updated `Project - Nexus Agentic Engine.md`, `Table of Contents.md`, and `To Do List.md` to reflect the pivot.
- Updated `engine/main.py` dispatcher to point to the new Librarian agent for CLI text queries.
- Updated `ask_brain` workflow documentation in `AGENTS.md` and `README.md` to reflect removal of vector indexing requirement.
- **Presentation Layer Centralization:** Refactored `engine/main.py` to be the sole presentation layer (using a new `print_agent_response` helper). Stripped execution and printing logic from `engine/interfaces/cli.py` and `engine/interfaces/voice.py`, turning them into pure input parsers (`parse_cli_args`, `capture_voice_query`).

### Removed
- Uninstalled `chromadb` and deleted `.chroma_db/` index and `.rag_index_manifest.json` as part of the pivot.
- Removed `engine/agents/rag/ingest_vault.py` and `engine/agents/rag/eval_rag.py` from tool index.

## [1.13.0] - 2026-05-07

### Added
- **Engine Coordinator Mode:** Upgraded `engine/main.py` from a one-off dispatcher to a persistent "Mission Control" coordinator.
  - Launches the Telegram Bot in a background thread by default for "always-on" remote access.
  - Implements an interactive CLI menu with numbered options for Text Query, Voice Query, Ingestion, and Maintenance.
- **Shared Audio Utility:** Created `engine/core/audio.py` to centralize Whisper transcription logic.

### Changed
- **Interface Refactor:** Updated `engine/interfaces/voice.py` (Local) and `engine/interfaces/telegram.py` (Remote) to use the new shared `transcribe_audio` service, eliminating redundant transcription code.
- **Improved CLI UX:** Suppressed verbose library logs (`httpx`, `telegram`) to keep the Mission Control interface clean and focused.

## [1.12.1] - 2026-05-07

### Added
- **Unified Engine Dispatcher:** Refactored `engine/main.py` into a central dispatcher that handles CLI, Voice, Telegram, and Ingestion via flags (`--voice`, `--telegram`, `--ingest`).
- **Engine Interfaces Layer:** Created `engine/interfaces/` to isolate entry-point logic (`cli.py`, `voice.py`, `telegram.py`) from core agent logic.
- **PowerShell Command Sync:** Added `brain-telegram` function and updated `ask-brain`, `brain-voice`, and `ingest-vault` in the Windows PowerShell profile to use the unified `main.py` entry point.

### Changed
- **Architectural Cleanup:** Deleted redundant root-level wrappers (`engine/ask_brain.py`, `engine/brain_voice.py`, `engine/brain_telegram.py`) in favor of the unified dispatcher.
- **Agent Modularity:** Moved `execute_rag_query` and `ask_librarian` from `engine/main.py` to `engine/agents/rag/agent.py`.
- **Ingestion Refinement:** Updated `engine/agents/rag/ingest_vault.py` with a proper `main()` entry point and fixed internal module pathing for the new architecture.

### Fixed
- Corrected a module import shadowing issue in `ingest_vault.py` by using absolute package imports for RAG tools.

## [1.12.0] - 2026-05-07

### Added
- **Incremental Indexing (Phase 8):** `engine/ingest_vault.py` now tracks file modification times via a JSON manifest (`.rag_index_manifest.json`) and only re-embeds files that have changed since the last run. Added `--force` flag for full re-indexing.
- **Orphan Cleanup (Phase 8):** After each ingestion run, the system queries ChromaDB for entries whose source files no longer exist on disk and purges them automatically.
- **Frontmatter Metadata Extraction (Phase 8):** Ingestion now parses YAML frontmatter (`tags`, `type`) and derives a `domain` category (health, career, tech, etc.) stored as ChromaDB filterable metadata on every chunk.
- **Filtered Search (Phase 8):** `engine/main.py` now accepts `--domain`, `--tag`, and `--type` CLI flags that generate ChromaDB `where` clauses to constrain retrieval by metadata.
- **Schema Foresight Audit (Phase 8):** Documented current metadata distribution (1,577 chunks, 60% domain-tagged) and evaluated future fields (`word_count`, `date_created`, `confidence`) with accept/defer/reject decisions.
- **Phase 8.5 Tech Debt Tracked:** Flagged that ~60% of `engine/core/` and `engine/tools/` is RAG-specific code that should be scoped to `engine/agents/rag/` before building domain agent #2.
- **RAG Module Consolidation:** Moved RAG-specific utilities (`ingest_vault.py`, `eval_rag.py`, `eval_dataset.json`) from `engine/` root to `engine/agents/rag/` to ensure a clean boundary between the dispatcher and domain-specific RAG logic. Updated all internal paths and added `sys.path` bootstrapping to maintain CLI script functionality.

### Changed
- Replaced raw `sys.argv` parsing in `engine/main.py` with `argparse` for structured CLI flag support.
- Moved index manifest logic to `engine/agents/rag/index_manifest.py` (RAG-scoped, not shared core).
- **Module Ownership Cleanup (Phase 8.5):** Refactored the engine's internal structure to improve modularity and prepare for multi-agent support.
  - Moved RAG-specific constants from `engine/core/constants.py` to `engine/agents/rag/constants.py`.
  - Moved `AgentState` from `engine/core/state.py` to `engine/agents/rag/state.py`.
  - Relocated RAG-specific tools (`chroma_tool.py`, `text_utils.py`) from `engine/tools/` to `engine/agents/rag/tools/`.
  - Updated all internal imports across the engine (`main.py`, `ingest_vault.py`, `nodes.py`, `graph.py`, `eval_rag.py`) to reflect the new scoped architecture.

---

## [1.11.4] - 2026-05-06

### Added
- **Domain-specific Sources Architecture:** Created `Sources/` subfolders in all 14 subsections of `6.2. Library & Learning` to separate raw captures from synthesized concept notes.

### Changed
- **Library Organization:** Relocated technical articles (IBM Granite, VALID Framework, TRIBE v2) from domain roots into specialized `Sources/` subfolders.
- **TOC Refinement:** Standardized the Table of Contents with `📁 Sources` headers for all technical domains.
- **Workflow Refinement:** Updated `/audit_inbox` to avoid adding granular inbox items directly to the Table of Contents and to use existing hubs, MOCs, project notes, logs, or folders for routine filing.
- **Documentation Sync:** Refreshed `/audit_inbox` descriptions in `AGENTS.md` and `README.md` to reference the current Brain Inbox and Quick Capture paths.

---

## [1.11.3] - 2026-05-06

### Added
- **Telegram Bot Integration:** Created `engine/brain_telegram.py` to provide a remote, smartphone-friendly interface to the RAG Agent.
- **Voice-first RAG Query:** Implemented `engine/brain_voice.py` to capture microphone input via OpenAI Whisper.
- **Enhanced YouTube Transcripts:** Updated `tools/youtube_transcript.py` to save Obsidian-ready markdown notes directly to `Vault/Inbox` with YAML frontmatter and video title fetching.
- **Workflow Refinement:** Updated `/distill_learning` to include a mandatory redundancy check, prioritizing the augmentation of existing notes over creating duplicates.

### Changed
- **Architectural Refactor:** Extracted core LangGraph execution into `execute_rag_query` in `engine/main.py` to unify the RAG pipeline across CLI, Voice, and Telegram interfaces.
- **Podcast Generation Tool:** Refactored `tools/generate_podcast.py` to process a single markdown file specified via command-line argument instead of scanning the entire Vault. Added a `--force` flag to bypass modification time checks.
- **Telegram UX Refinement:** Removed source citations from Telegram responses to optimize for mobile display and avoid broken `obsidian://` deep links on mobile clients.
- **Voice Note Support:** Added secure `.ogg` voice note transcription for the Telegram bot, bridging the Phase 6A Whisper logic to mobile.
- **RAG Retrieval Quality Enhancements (Phase 7):**
  - **Eval Framework:** Created `engine/eval_rag.py` using an LLM-as-a-judge approach and `engine/eval_dataset.json` to systematically test the agent's accuracy against a golden dataset.
  - **Similarity Threshold:** Added a cosine distance filter (`SIMILARITY_THRESHOLD = 0.7`) to drop low-quality retrieval chunks before they pollute the context window.
  - **HyDE (Hypothetical Document Embedding):** Modified the `retrieve` node in `engine/agents/rag/nodes.py` to generate a hypothetical perfect answer using GPT-4o before vector search, bridging the vocabulary gap between short user queries and dense markdown notes.
  - **LLM Re-Ranking:** Added an LLM-based re-ranker step to score and sort the top retrieved chunks from ChromaDB, drastically improving the signal-to-noise ratio.


## [1.11.2] - 2026-05-05

### Changed
- **RAG Engine Modularization:** Completed the architectural refactor of the RAG system from flat scripts into a scalable, modular engine:
  - `engine/core/`: Shared constants and state definitions.
  - `engine/agents/rag/`: Isolated RAG nodes and LangGraph definitions.
  - `engine/tools/`: Atomic utilities for ChromaDB, text splitting, and vault crawling.
  - `engine/main.py`: New universal dispatcher for multi-agent support.

### Fixed
- **RAG Engine:** Corrected import path errors in modularized components to ensure reliable execution from the project root.

---

## [1.11.1] - 2026-05-04

### Changed
- **Resume Engine:** Integrated `tools/resume_engine/render_docx.py` into `render.js`. Running the Node.js renderer now automatically triggers the Python DOCX renderer using the project's virtual environment, ensuring both PDF and DOCX formats are generated in a single pass.
- **Workflow:** Updated `/render_resume` to consolidate PDF and DOCX rendering into a single step, reflecting the tool integration.

---

## [1.11.0] - 2026-04-28

### Added
- Created the `archive_project` agentic skill to systematically manage and archive completed projects while maintaining contextual Vault architecture.

### Changed
- Executed **Radical Transparency Public Release Strategy**:
  - Restructured `.gitignore` to use a robust wildcard approach (`Vault/**`) to untrack all vault content files while retaining folder structure and `.gitkeep` files.
  - Added `.gitattributes` rule to explicitly exempt `Vault/Table of Contents.md` from `git-crypt` encryption, establishing it as the public-facing cognitive map.
  - Untracked 200+ personal vault files from the repository via `git rm --cached` while preserving local copies.
  - Rewrote `README.md` to articulate the "Human Context Statement" and document architectural methods (Engine/Vault separation, Agentic Config mirror).
  - Verified `AGENTS.md` as public-facing agentic constitution.
  - Formally licensed the repository under AGPL-3.0.

---

## [1.10.2] - 2026-04-27

### Added
- Added `ipython` and `langchain-tavily` to `requirements.txt` for agent development and updated Tavily integration.

---

## [1.10.1] - 2026-04-23

### Changed
- **Resume Engine:** Updated `render.js` to automatically save a copy of the generated PDF to the user's `Downloads` folder for easier access.
- **Generalization:** Removed hardcoded names from the resume engine and workflow. The output PDF filename is now dynamically extracted from the first H1 header in the Markdown source.

---

## [1.10.0] - 2026-04-22

### Added
- **Career Counselor Skill:** Implemented `career_counselor` agentic skill to act as a high-stakes career architect.
  - Mandates synthesis of three pillars: Career Strategy (3.1), Technical Evidence (6.1), and Cognitive Architecture (2.3).
  - Integrated `search_web` for real-time market alignment and compensation benchmarking.
  - Enforces non-sycophantic, analytical advice grounded in the "AI Superagency" and "Proof of Work" frameworks.

---

## [1.9.0] - 2026-04-21

### Added
- **RAG Engine Integration:** Implemented a Retrieval-Augmented Generation (RAG) system for semantic search across the entire Vault.
  - Added `engine/ingest_vault.py` for indexing markdown notes into a local ChromaDB vector store.
  - Added `engine/ask_brain.py` as a RAG query agent to provide grounded answers with citations.
  - Added `/ask_brain` agentic workflow to allow natural language vault queries via slash command.

---

## [1.8.4] - 2026-04-16

### Added
- **LangGraph Integration:** Formally integrated `langgraph` and `langchain-openai` into the development stack to start development of AI agent orchestration.
- **Vault Restructure:** Created new `6.2.12. AI for Science & Healthcare` section to un-clutter Agent frameworks. Shifted `Robotics` (now 6.2.13) and `AI Ethics` (now 6.2.14) down.

### Changed
- **Environment Management:** Updated `requirements.txt` with new dependencies for stateful agent development.
- **Hygiene:** Verified global Python 3.12 install remains pristine (pip-only) while project environment manages 60+ specialized libraries.

---

## [1.8.3] - 2026-04-14

### Changed
- Upgraded `analyze_health` skill (Step 9 & 10: Update the Vault) to explicitly mandate active narrative restructuring and visual re-weighting of `Health Summary.md`. Added strict requirements for table hygiene (re-sorting, consolidation) and mandatory syncing of medical action items to the master `To Do List.md`.

---

## [1.8.2] - 2026-04-13

### Changed
- Promoted **Career Strategy & Revenue** from `3.3` to `3.1` to align with priority and daily usage.
- Re-ordered Section 3 (Operations & Wealth) folders: Wealth & Asset Management shifted to `3.2`, Infrastructure & Logistics shifted to `3.3`.
- Updated `Table of Contents.md` and `README.md` to map to the new hierarchy.
- **Fixed:** Reconstructed broken `.venv` configuration caused by absolute path fragmentation (moved from `Knowledge Base`).
- **Added:** Integrated `openai`, `langgraph`, `httpx`, and `python-dotenv` into `requirements.txt` for agentic development.
- **Added:** Created `sandbox_langgraph.py` in `Vault/6. Forge/6.1. Projects/6.1.2. Agentic R&D/` for isolated state machine testing.

---

## [1.8.1] - 2026-04-12

### Added
- In `generate_obsidian_note` skill (Formatting and Structure section), mandated the use of synchronized horizontal navigation bars for "tight clusters" of notes (e.g., Auto, Health, Career) to allow lateral movement between related Map of Content (MOC) notes.

### Changed
- Refactored **Rules 4 & 5** in `AGENTS.md` into a single unified **Git & Changelog Policy** with a structured decision table to eliminate model ambiguity at rule execution time. Previously, two prose rules with overlapping scope caused false-positive commits for routine note/TOC-link additions.
- Implemented **Compiled Portability Architecture** across core skills:
  - Added strict Compiler Rules to `maintain_project_docs` to force verbatim YAML transcription into `AGENTS.md` to prevent context drift.
  - Refactored `skill_creator` and `workflow_creator` to delegate `AGENTS.md` updates to `maintain_project_docs`.
  - Wrapped `AGENTS.md` lists in strict `<!-- AUTO-COMPILED -->` warnings to preserve system portability.
  
---

## [1.8.0] - 2026-04-11

### Changed
- Executed **Vault Structural Refactor & Friction Reduction** (Roadmap Item #5):
  - Moved **`Inbox/`** and **`Quick Capture.md`** out of deep nesting into the Vault root (`0. Inbox/`, `0. Quick Capture.md`) to eliminate capture friction.
  - Re-allocated **`Memories`** and Journaling into **`1.1. Philosophy & Personal North Star / Personal Logs`**, rather than creating an unnecessary extra section format.
  - Split Personal Logs into `Daily Notes (Journal)` for stream-of-consciousness, and `Memories/` for curated milestones and Trophy Case.
  - Renamed `5. Capture & Archive` subsections to reflect the removal of the Brain Dump.
- Updated `audit_inbox` and `capture_content` workflows to use the new zero-friction paths.
- Updated `Table of Contents.md` and `README.md` to reflect the new architecture.

---

## [1.7.0] - 2026-04-11

### Added
- Created new educational sections in **6.2 Library & Learning**:
  - **6.2.3. Algorithms & Data Structures**: Core CS fundamentals for technical depth and interview preparation.
  - **6.2.4. System Design & Distributed Systems**: Architectural principles for scaling complex systems.
  - **6.2.11. Knowledge Graphs & GraphRAG**: Integrated graph theory and applied graph-based retrieval into the NLP and Math domains.
- Added boilerplate study frameworks for all new sections to facilitate future knowledge synthesis.
- Added `.gitkeep` to new empty folders to ensure structural tracking in Git.

### Changed
- Re-architected Section **6.2 Library & Learning** for optimal pedagogical flow:
  - Moved **Data Engineering (6.2.5)** before Machine Learning to treat it as a prerequisite.
  - Grouped all Deep Learning application domains (NLP, Computer Vision, Reinforcement Learning) into a continuous sequence (6.2.8 - 6.2.10).
  - Promoted **Intelligent Agents (6.2.11)** as the culmination of the Deep Learning sequence.
- Renamed the master index alias from "Table of Contents" to include "Map of Content" (MOC) to reflect the Zettelkasten organizational paradigm.
- Updated `README.md` directory tree to reflect the deep restructure of the Forge.

---

## [1.6.2] - 2026-04-07

### Added
- Created new Vault section **2.5. Mom's Health Tracking** in the TOC and filesystem.
- Implemented **Mom's Health Summary** dashboard for centralized symptom, medication, and visit tracking.
- Created `Mom_Health_Logs` and `Mom_Lab_Work` folder structure for clinical record organization.
- Added `2.5. Mom's Health Tracking/` to the `README.md` directory tree.
- Created `tools/medical_xml_parser.py` script to parse complex HL7 CDA medical XML files into structured Markdown.
- Added `/ingest_medical_record` workflow to automate standardizing and importing raw patient records.

### Changed
- Upgraded `analyze_health` skill to optionally integrate checking Section 2.2 Medical insurance coverage documents for realistic financial/logistical medical planning.
- Standardized `analyze_health` skill to support multi-profile diagnostics (handling multiple health summaries like Mom's vs. Primary) via patient-context switching.

## [1.6.1] - 2026-04-05

### Changed
- Upgraded `analyze_health` skill with mandatory `search_web` step before forming any diagnostic hypothesis or treatment recommendation:
  - Open-ended recency queries (no year pinning — uses "latest", "current guidelines" language)
  - Evidence quality hierarchy: meta-analyses > RCTs > guidelines > case reports
  - Explicit instruction to surface conflicting evidence rather than defaulting to most recent
- Upgraded `analyze_psych` skill with the same web research step:
  - Open-ended recency queries; vigilance flags for psychedelic-assisted therapy, sleep science, neuroinflammation, gut-brain axis
  - Same evidence quality hierarchy and conflict-surfacing rule
- Added mandatory **Source Citation** rule (step 7) to both `analyze_health` and `analyze_psych` skills:
  - Preferred source hierarchy defined per skill (PubMed/NCBI, Cochrane, domain-specific clinical guidelines, Mayo Clinic, Cleveland Clinic, JAMA/NEJM/Lancet, NIH)
  - Blocklist: wellness blogs, product sites, Reddit, non-peer-reviewed sources
  - Mandatory inline markdown link format beside each claim
  - Fallback: cite institution + document name if direct URL unavailable
  - Links must be written into Vault note updates for persistent reference

## [1.6.0] - 2026-04-05

### Added
- New meta-skill `skill_creator` — moved from `Vault/SKILL.md` into `.agents/skills/skill_creator/SKILL.md`. Covers full skill anatomy, progressive disclosure, writing patterns, and eval guidance.
- New meta-skill `workflow_creator` — `.agents/skills/workflow_creator/SKILL.md`. Covers workflow anatomy, format rules, overlap resolution, sharp descriptions, and registration checklist. Mirrors `skill_creator` for the workflow domain.
- Both new skills registered in `AGENTS.md`, `README.md`, and `List - Agentic Instructions.md`.

### Changed
- Standardized all 6 existing skills against the `skill_creator` spec:
  - Added missing `name:` frontmatter field to `cleanup_orphans`, `conventional_commits`, `generate_obsidian_note`, `maintain_project_docs`.
  - Upgraded all weak descriptions to "pushy" triggering language (explicit context cues and imperative phrasing).
  - Fixed typo in `maintain_project_docs` description ("warrent" → "warrant").
  - Removed redundant `## Trigger` body sections from `analyze_health` and `analyze_psych` — trigger logic consolidated into `description:` only.
- Standardized all 8 workflows:
  - Removed redundant `## Trigger` body sections from `add_job_requirement`, `audit_inbox`, `create_project`, `distill_learning`, `plan_activity`, `render_resume`.
  - Sharpened overlapping descriptions on `capture_content`, `distill_learning`, and `create_new_note` — each now explicitly cross-references the other two to prevent agent confusion.

## [1.5.1] - 2026-04-01

### Added
- Implemented `/capture_content` workflow and agentic scaffolding (Template, SKILL updates) for logging videos, articles, and raw snippets.
- Created `tools/youtube_transcript.py` script to extract YouTube video transcripts directly to text files.
- Added `youtube-transcript-api` to `requirements.txt`.

## [1.5.0] - 2026-03-31

### Added
- Added `analyze_psych` agentic skill to provide science-based, non-sycophantic psychological support and cognitive architecture analysis.
- Mandatory context check of Section 2.3 ("Psych") in the TOC before providing emotional or mental health support.
- Updated `AGENTS.md`, `README.md`, and `Workshop - Agentic Instructions.md` to register the new skill.
- New Vault subsections under `2.2. Medical/`: `Health Logs/` (doctor visit notes) and `Lab Work/` (bloodwork results).
- New Vault subsections under `3.3. Career Strategy & Revenue/`: `3.3.2` through `3.3.6` (Interview Prep, Portfolio, Networking CRM, Income Streams, Compensation).
- Updated `README.md` directory tree to reflect all new subsections.
- Updated `Table of Contents.md` with wiki-links for all new Health Logs and Lab Work notes.

### Fixed
- Fixed stale references in `audit_inbox.md`, `add_job_requirement.md`, and `create_project.md`.
- Updated `create_project.md` to include mandatory registration in the `To Do List`.
- Updated `distill_learning.md` to optionally update `Current Learning.md` with new study materials.
- Significant improvements to `AGENTS.md`: fixed Rule 4 typo, added deterministic Tools documentation (Python scripts and Resume Engine), and added Rule 11 for mandatory `To Do List` registration for projects/protocols.

## [1.4.0] - 2026-03-30

### Added
- Added `analyze_health` agentic skill to enforce reading Section 2 of the TOC and performing comprehensive context checks before analyzing user health issues.
- Updated `AGENTS.md` to register `analyze_health` as a mandatory behavior skill.

## [1.3.0] - 2026-03-21

### Added
- Implemented `resume-engine` tool for generating professional PDF resumes from Markdown sources.
- Added `tools/resume_engine/` directory with `render.js` script and `style.css`.
- Updated `AGENTS.md` to include `resume-engine` as a deterministic capability for generating resumes.
- Added `tools/resume_engine/package-lock.json` for dependency management.

### Changed
- Deepened `README.md` repository structure to show one more header level (H2 equivalent) for all primary Vault sections.
- Added concise descriptive comments to all Vault and Agent Workflow files in the `README.md` directory tree for improved clarity.

## [1.2.0] - 2026-03-20

### Added
- Implemented `git-crypt` for transparent, local-only encryption of all Vault contents (`Vault/**`) before syncing to GitHub.
- Added strict ignore rules to `.gitignore` to prevent committing the `git-crypt` master key and other sensitive credential files.
- Updated `AGENTS.md` and `conventional_commits` skill to explicitly enforce batching of commits and pushes (forbid micro-commits).
- Added Production Engineering - Meta job listing to `Employer Skill Requirements.md` and refreshed the AI summary.
- Transitioned to an "Engine-only" Git policy: AI agents will no longer commit individual notes or "thoughts" in the `Vault/` directory, focusing Git operations on tools, skills, workflows, and project structure.

## [1.1.0] - 2026-03-19

### Added
- Four new Agentic Workflows to simplify knowledge management and cognitive load:
  - `/audit_inbox` — Zettelkasten maintenance and raw note structuring.
  - `/create_project` — Task extraction and project planning from raw notes.
  - `/distill_learning` — Concept extraction and atomic note generation from complex papers/articles.
  - `/plan_activity` — Intelligent itinerary generation using relationship/activity data.
- Updated `Protocol - System Maintenance.md` to include running `/audit_inbox`.

## [1.0.4] - 2026-03-19

### Added
- `Vault/Sensitive/` folder for sensitive notes/files gitignored

### Changed
- Renamed `scripts/` to `tools/`.
- Updated `AGENTS.md` and `README.md` to reflect the new unified "Tools & Workflows" structure.
- Updated `conventional_commits` skill and `AGENTS.md` to require TOC section references for Vault changes in git commit messages.
- Updated `maintain_project_docs` skill and `AGENTS.md` to require README, CHANGELOG and AGENTS.md updates when needed & to maintain README's vault structure diagram.
- Put section 3.Forge at the end of the TOC b/c it's so big. Changed TOC & folder structure.
- Added "Brain Functions & Automation" conceptual framework to `README.md` and `AGENTS.md` to clarify the use of Active Procedures (Workflows) vs. Deterministic Capabilities (Tools).

### Removed
- Section 3.2.12 - "Career" - moved to section 4.3

## [1.0.3] - 2026-03-18

### Added
- Note generation rules enforcing prefixed filenames (`Project -`, `Protocol -`, etc), banning redundant H1 headers, and moving the Table of Contents link to the top of the file
- Rule 10 in `AGENTS.md` enforcing `.gitkeep` files for empty directories.
- Folder maintenance scripts: `scripts/create_folders.py`, `scripts/check_folders.py`, and `scripts/add_gitkeeps.py`.
- `/add_job_requirement` workflow for automated PDF/URL job criteria extraction.

### Changed
- Moved all python scripts into the `scripts/` root directory.
- Updated all script references across `README.md`, `CHANGELOG.md`, and `AGENTS.md`.
- Readjusted relative paths in `scripts/generate_podcast.py`.

## [1.0.2] - 2026-03-17

### Changed
- Updated documentation to use conventional "Affirm Vault Structure" language instead of deprecated sync_vault.py
- Updated `AGENTS.md` rules to require `CHANGELOG.md` updates and `git push` on every commit.

### Removed
- All active references to `sync_vault.py` from `AGENTS.md` and `README.md`


## [1.0.1] - 2026-03-16

### Added
- "Middle ground" TOC header structure in section 3.2 (3.2.x numbered, children unnumbered)
- Top-level files in `Vault/` created to match full TOC structure
- Added new category files and documentation
- New CSS snippet `headers.css` for custom header styling in Obsidian

### Changed
- Relocated Library & Learning resources from `Vault/` root to `Vault/3. Forge/`

### Removed
- `sync_vault.py` — script deleted in favor of direct agentic structure management

## [1.0.0] - 2026-03-14

### Added
- `scripts/generate_podcast.py` — converts all Vault notes to MP3 via edge-tts
- `sync_vault.py` — syncs Vault folder structure with Table of Contents H1 sections
- `AGENTS.md` — central AI agent constitution for the repository
- `README.md` — project documentation with setup, scripts, and structure
- `requirements.txt` — pinned Python dependencies
- `.agents/skills/generate_obsidian_note` — skill for creating Zettelkasten-formatted notes
- `.agents/skills/sync_vault_structure` — mandatory skill for folder/TOC sync
- `.agents/skills/maintain_project_docs` — mandatory skill for requirements.txt and README updates
- `.agents/skills/conventional_commits` — mandatory skill for commit message format
- `.agents/workflows/create_new_note` — end-to-end note creation workflow
- Vault folder structure created for all 12 TOC sections
- `.gitkeep` normalisation across all empty Vault folders

### Changed
- Reorganised repo: moved all Obsidian content into `Vault/` subfolder
- `scripts/generate_podcast.py` resolves edge-tts from `.venv` automatically
- `.gitignore` updated to exclude `.venv/`, `Vault/Audio/`, and `podcast_history.json`
