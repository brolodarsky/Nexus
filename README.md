# Nexus: Agent-Integrated Knowledge OS & Cognitive Engine

Nexus is a agent-orchestrated knowledge engine designed to bridge unstructured markdown notes (Zettelkasten) with autonomous agentic workflows, deterministic tools, and dynamic subagent delegation. Its core architecture is a **Single Universal Agent (`NexusAgent`)** that boots with `Vault/Master Instructions.md`, navigates your knowledge Vault directly, reads domain-specific `Section Instructions.md` on demand, uses one unified 39-tool registry shared identically between `NexusAgent` and the local `FastMCP` server (`src/nexus/mcp/server.py`), and spawns isolated subagents hydrated for parallel or deep subtasks.

Rather than a static archive or a generic note template, Nexus acts as a cognitive framework. It couples a structured knowledge vault with a backend agent engine to ingest, search, process, and output real-world information.

## Key Technical Pillars

*   **Single Universal Agent + Dynamic Subagents (`src/nexus/`):** Instead of hardcoded domain agent packages or rigid YAML manifests per folder, one universal agent boots with `Vault/Master Instructions.md` + `Vault/Orchestrator Instructions.md` (hydrated with `{vault_structure}`), reads `<Section>/Section Instructions.md` when entering a domain, uses one unified typed toolset (`shared.py` ↔ `FastMCP`), and spawns capability-scoped subagents (`readonly` by default, `drafter` for HITL Vault writes) hydrated with `Master + Subagent` instructions and context files.
*   **Agentic File System (AFS):** Deterministic Python filesystem utilities (`vault_reader.py`) navigate the local Vault to locate, read, and cross-reference documents without requiring pre-indexing or external vector databases.
*   **Plain-English Instructions Hierarchy (`Master` + `Orchestrator`/`Subagent Instructions.md` $\to$ `Section Instructions.md` $\to$ YAML `instructions:` $\to$ Inline Heading Rules):** Universal Vault integrity gates, role overlays, domain SOPs, note-level maintenance contracts, and inline section rules live natively inside the Vault in plain Markdown/YAML and are deterministically injected on sliced reads, auto-injected once per scope on the first read inside a governed section (across both in-process `read_file` and the external IDE adapter `PostToolUse` $\to$ `PreInvocation`), pre-hydrated into subagents, and enforced before HITL writes (`instruction_guard.py`).
*   **Unified Single-Registry Tool & MCP Layer (`src/nexus/shared_tools/`, `src/nexus/mcp/server.py`, `src/nexus/adapters/`):** One canonical 39-tool registry (`shared.py` + `spawn_subagent`, 40 total) powers `NexusAgent` in-process and external MCP clients (`.agents/plugins/nexus/`, `nexus-mcp`) identically—covering Vault HITL ops (including SHA-256-verified binary archival via `archive_vault_asset`) and outcome inspection, Gmail triage/drafts (with MIME file attachments), Google Calendar, Google Contacts (People API v1), dual-mode PDF form inspection/filling (`pdf_engine.py`), Tavily web search, webpage extraction, YouTube transcripts, live Chrome Tab Group & form bridge, Telegram mobile bridge, Gemini media transcription, Android ADB chat capture, and PDF/DOCX resume rendering. A pure-stdlib Universal External Agent Adapter (`src/nexus/adapters/` + `.agents/plugins/nexus/hooks.json`) intercepts direct `Vault/` edits from external IDE/CLI harnesses into `nexus` MCP, overlays pending `hitl.db` state onto native reads, syncs `instruction_guard` rules, queues one-shot on-read `Section Instructions.md` injections (`PostToolUse` $\to$ `PreInvocation`), and delivers `hitl_outcomes` back into external turns under an `"External Agent"` badge.
*   **Next.js 16 Control Panel, Conversation Branching DAG & Multimodal Vision (`gui/`, `src/nexus/api/`):** Full-stack web studio protected by Bearer token authentication and `Host`-header validation (`src/nexus/api/security.py`, auto-synced by `start.ps1` into `gui/.env.local`) for localhost, LAN Wi-Fi, and Tailscale mobile PWA access, featuring real-time SSE execution telemetry ("Thinking Panel"), Universal Conversation Branching (`chats.db` DAG with proportional `Parent Context Brief` tangent slicing, full history forking, and `Distill & Merge` subroutine returns), per-turn model selector dropdown (`Ultra` Carbon/Fable, `Strong` Neon/Opus, `Medium` Helium/Sonnet default, `Low` Flash-Lite 3.5/Haiku) with `1× Boost` single-turn Ultra/Strong auto-revert, HITL diff review queue with two-phase commit, and multimodal vision analysis with image and PDF document uploads, clipboard screenshot paste (`Ctrl+V`), and drag-and-drop.

## Production Case Study: Radical Transparency

To demonstrate real-world utility and verify agent performance under complex, non-trivial conditions, this repository is configured as a live, production deployment. 

*   **Public Engine Layer:** The entire agent architecture, tools, evaluations, and directory structures are public to serve as a reference implementation.
*   **Private Data Layer (Gitignored):** The actual markdown content, files, and personal databases are kept strictly local (synced via Syncthing and encrypted/gitignored), preserving privacy while showing the system's structural schema in action.

## Repository Structure

```
Nexus/
├── .agents/                    # AI agent instructions
│   ├── plugins/                # Workspace IDE plugins
│   │   └── nexus/              # Nexus External Agent Adapter plugin (plugin.json, mcp_config.json, hooks.json)
│   ├── rules/                  # Builder coding constraints
│   │   ├── builder_work_tracking.md     # Daily plan updating & collaborative attribution
│   │   └── code_commenting_standards.md # Learning-first educational commenting
│   ├── skills/                 # Builder mandatory behaviors (repo/git/docs)
│   │   ├── conventional_commits/     # Commit message format rules
│   │   ├── maintain_project_docs/    # Keep README & changesets in sync
│   │   ├── skill_creator/            # Create & improve Builder skills
│   │   └── workflow_creator/         # Create & improve Builder workflows
│   └── workflows/              # Builder procedures (slash commands)
│       └── release.md                # Release compilation & changelog bump
├── .changeset/                 # Release fragments
├── .venv/                      # Python virtual environment (not committed)
├── gui/                        # Next.js 16 Control Panel (Mobile PWA & Desktop)
├── scripts/                    # Maintenance & release utilities
│   ├── release.py              # Changeset compiler & release automation
│   └── sync_vault.py           # Nested Vault repository git synchronization
├── Vault/                      # All Brain content lives here
├── AGENTS.md                   # AI agent constitution
├── CHANGELOG.md                # Running log of notable changes
├── src/nexus/                      # Agentic search & coordinator engine
│   ├── adapters/                # Universal External Agent Adapter (pure-stdlib SQLite/hook bridge)
│   │   ├── bridge.py            # Vault write guard, byte-aware HITL read overlays, per-call MCP claim correlation, external_seen_rules, on-read section injections & outcome delivery
│   │   └── hook_cli.py          # Synchronous stdin/stdout JSON hook CLI (`nexus-adapter-hook`) recording MCP claims, pending-create overlays, outcomes (`inv=0`) & on-read section injections (any `inv`)
│   ├── agent/                   # Single Universal Agent (NexusAgent)
│   │   ├── api.py               # Public entrypoints (run_nexus_agent, route_content, execute_vault_query)
│   │   ├── graph.py             # LangGraph StateGraph topology & Head Agent orchestration (call_model, traced_tool_node, route_after_agent)
│   │   ├── runtime.py           # Shared execution runtime (CORE_TOOLS, cancellation registry, provider tracking, resilient LLM/ToolNode callers)
│   │   ├── browser_worker.py    # Sandboxed multi-relay cheap-model visual browser worker (`run_browser_task` + Set-of-Mark vision)
│   │   ├── sanitization.py      # Message extractors & cross-provider thought/signature sanitization
│   │   └── subagent.py          # Isolated dynamic subagent worker loop (spawn_subagent, pre-hydration, tier clamp, budget caps, synthesis landings)
│   ├── api/                     # FastAPI backend application, auth/host security & routers
│   │   └── security.py          # Bearer/X-Nexus-Token verification, scoped media ?token=, & pure-ASGI Host validation
│   ├── core/                    # Shared engine configuration
│   │   ├── chat_branching.py    # Universal Conversation Branching, Subroutine Merge & Agent Seeded Conversation Engine
│   │   ├── chat_titles.py       # Thread-safe conversation auto-titling engine (coalescing + SQLite CAS)
│   │   ├── chats_db.py          # Unified UI chat, DAG lineage, canonical thread state & SHA-256 telemetry (chats.db)
│   │   ├── constants.py         # Global constants
│   │   ├── engine_constitution.py # Loader for Vault/Master Instructions.md (inject_root_instructions())
│   │   ├── google_auth.py       # Reusable OAuth2 manager
│   │   ├── hitl_queue.py        # SQLite HITL transaction queue
│   │   └── instruction_guard.py # Per-scope instruction ledger, write-time hydration gate & subagent section auto-discovery
│   ├── evals/                   # Benchmarking & Golden Dataset
│   │   ├── dataset.json         # Grounded Vault Q&A evaluation dataset
│   │   ├── runner.py            # Automated eval script
│   │   └── results/             # Structured eval reports
│   ├── mcp/                     # Unified FastMCP server exposing `nexus.agent.graph.TOOLS`
│   │   ├── server.py            # Stdio/HTTP MCP entrypoint (`nexus-mcp`, `--worker`, `--no-reload`)
│   │   └── supervisor.py        # Pure-stdlib zero-drop `stdio` hot-reload supervisor
│   └── shared_tools/            # Shared engine utilities & unified `@tool` registry
│       ├── telegram_bridge.py   # Bidirectional Telegram Mobile Voice & Notification Bridge (long-polling queue + Gemini/Whisper STT)
│       ├── media_engine.py      # Bundled FFmpeg (`imageio-ffmpeg`) OBS/video prober, `<20 MB` dynamic audio extractor & 1-FPS proxy builder
│       ├── transcribe_media.py  # Multimodal audio & video verbatim transcription via FFmpeg pre-extraction + Gemini File API (`cache://media/<slug>`)
│       ├── vault_reader.py      # Pure-Python Vault navigation & search functions
│       ├── pdf_engine.py        # Dual-mode PDF form inspector & filler (AcroForm + flat/scanned overlays, underline detection, QA previews)
│       ├── contacts_engine.py   # Google Contacts (People API v1) integration (search/list/get/create/update, Other Contacts)
│       └── shared.py            # Canonical 39-tool CORE_TOOLS registry (`NexusAgent` + `FastMCP`) plus HITL overlay & context-file hydration helpers
├── start.ps1                   # Launches backend + frontend Control Panel
├── pyproject.toml              # UV dependency configuration
└── uv.lock                     # Reproducible dependency lock
```

---

## Setup

First time on a new machine:

```powershell
uv venv
.venv\Scripts\Activate.ps1
uv sync
```

> The `.venv/` folder is excluded from Git. `pyproject.toml` and `uv.lock` are the source of truth for dependencies.

### Phone Chat Ingestion Setup (`ingest_phone.py`)
To use the universal chat scraper, you must have ADB (Android Debug Bridge) installed and your phone configured:
1. **Install ADB**: On Windows, you can use Winget: `winget install Google.PlatformTools --accept-source-agreements`. Ensure the installation directory is in your system `PATH`.
2. **Enable USB Debugging**: On your Android phone, go to Settings → Developer Options → Enable "USB Debugging".
3. **Connect**: Connect via USB (or wireless ADB) and tap "Allow" on the phone's authorization dialog.
4. **Run**: Open the chat you want to save on your phone's screen and run `python src/nexus/shared_tools/ingest_phone.py --screens <N>`.

### Live Chrome Browser, Tab Group & Assisted-Draft Bridge Setup (`browser_bridge.py`)
To allow Nexus to inspect open Chrome Tab Groups, extract rendered DOM Markdown from authenticated tabs, open/group/close tabs, and draft-fill form fields (never auto-submitting) across one or more live Chrome profiles simultaneously:
1. Open Chrome and navigate to `chrome://extensions` in each Chrome profile you want connected.
2. Enable **Developer mode** (toggle in the top-right corner).
3. Click **Load unpacked** (top-left) and select `src/nexus/shared_tools/browser_extension`. (When pulling extension updates, click **Reload** on the extension card in `chrome://extensions` if `--status` or tab reads report a version mismatch.)
4. Click the **Nexus Browser Bridge** extension icon in each Chrome profile and save a friendly **Profile Label** (e.g., `Bill`, `Mom`) so Nexus labels tabs/groups clearly and accepts `--profile "<label>"` / `profile="..."` targeting.
5. Verify connection via `python -m nexus.shared_tools.browser_bridge --status` or list tabs/groups via `python -m nexus.shared_tools.browser_bridge --list`.

## The Engine (Skills, Workflows & Tools)

This repository distinguishes between capabilities and constraints that define how the Brain automation works. It is critical to understand the distinction between Rules, Skills, Workflows, and Tools:

1. **Vault Instructions (`Vault/Master Instructions.md` & `Vault/<Section>/Section Instructions.md`)**: **Resident Agent Constitution, Domain Laws & Vault SOPs**. Universal Vault note standards, inbox triage, augment-first distillation, project lifecycle/archiving, orphan audits, Cognitive Boundary Flushes, weekly reviews, medical record ingestion, career counseling, JD ingestion, and resume rendering live natively inside the Vault so both LangGraph runtime agents and IDE Resident agents inherit them with zero drift.
2. **Rules (`.agents/rules/`)**: **Builder Coding Standards**. Developer guidelines (e.g., granular educational commenting requirements) loaded automatically across IDE sessions.
3. **Builder Skills (`.agents/skills/`)**: **Developer & Repo Mandatory Behaviors**. Rules that an IDE Builder Agent must follow when modifying engine code, git history, or `.agents/` definitions.
4. **Builder Workflows (`.agents/workflows/`)**: **Developer Release & Repo Procedures**. Explicit slash-command recipes for repository releases (`/release`).
5. **Engine Runtime Tools (`src/nexus/shared_tools/` & `src/nexus/mcp/server.py`)**: **Unified Deterministic Capabilities**. One canonical Python tool registry (`shared.py`) bound directly to `NexusAgent` and exposed identically over FastMCP (`nexus-mcp` / `.agents/plugins/nexus/`).
6. **Meta Scripts (`scripts/`)**: **Repository Maintenance**. Dev/CI tools used for cost auditing, releases, and backups.

### Builder Agent Skills (`.agents/skills/`)

| Skill | Trigger |
|---|---|
| `conventional_commits` | On every `git commit` |
| `maintain_project_docs` | Keep README.md, AGENTS.md, and changesets up to date after engine/tool/skill changes |
| `skill_creator` | When asked to create, edit, evaluate, or optimize a Builder skill |
| `workflow_creator` | When asked to create, edit, or improve a Builder workflow |

### Builder Workflows (`.agents/workflows/`)

- `/release`: Automates the release process by compiling `.changeset/` fragments into the changelog, bumping the version, and committing/pushing the release.

### Deterministic Tools (Scripts)

| Tool | Purpose | Usage |
|---|---|---|
| `youtube_transcript.py` | Downloads YouTube transcripts to text files and `cache://youtube/<id>`; `@tool get_youtube_transcript` caps inline replies at `6,500` chars with a line-numbered preview + jump index (`full_transcript=True` bypasses), while the CLI prints full transcripts. | `python src/nexus/shared_tools/youtube_transcript.py <url>` |
| `web_search.py` | Agentic web search engine backed by Tavily (`basic` / `advanced` depth, domain filters, and Markdown citation formatting). | `python -m nexus.shared_tools.web_search "<query>" [-n 5] [-d basic\|advanced] [--domain <domain>]` |
| `browser_bridge.py` | Multi-profile Live Chrome Browser, Tab Group & Assisted-Draft Form bridge (`chrome.tabGroups`, persistent per-profile UUID `profile_id` + editable `profile_label`, occlusion-filtered Set-of-Mark `[ref]` annotated viewport screenshots + 2D spatial layout archetypes/regions with occluded-window safe layout flush + bounded capture timeouts, Pillow `<=1440px` JPEG downscaling, `<dl>` key-value & icon-control label rescue, standalone card/action `<a href>` `[ref]` stamping (capped at `80`/frame, skipping inline prose & hover-hidden links), native `<table>` interactive cell link/button/Shadow DOM widget stamping (`<slot>` projection + custom-element fallback + negative-currency toggle guard), `collapsed_disclosures`, text/combobox SSR header-control + LinkedIn SDUI loader/scroll hydration guards, closed Shadow DOM piercing (`chrome.dom.openOrClosedShadowRoot`), `<body aria-hidden>` modal safety, brief focus-and-restore (`focus_tab` / `--focus-tab`) unfreezing background-tab CSS fade-in modals (`opacity: 0 -> 1`), hidden `<input type="file\|checkbox\|radio">` ref stamping with non-recursive visibility rescue, allowlisted local file uploads via `File` + `DataTransfer` (`Vault/`, allowlisted `logs/` staging, `~/Downloads`, magic-byte verified, base64 redacted from Markdown/audit), opt-in two-tier `allow_save` modal `Save`/`Update`/`Done`/`Confirm`/`Continue`/`Next` gating (permanently hard-blocking `send`/`apply`/`pay`/`checkout`/`delete-account`/`logout`/OAuth and password/payment forms) + internal `--allow-remove-item` card cleanup (including trash-icon `Remove`/`Delete` buttons while keeping email/message/conversation/account/profile/all actions hard-blocked), autocomplete-safe post-fill blur (`--blur-after-fill` / `--no-blur`) + MAIN-world React `_valueTracker` sync, `--reload-ext` soft reload RPC, MAIN-world `window.open` popup capture & child-tab detection on `click_ref`, deferred two-phase macrotask `Enter` search/combobox triggering, separated FastAPI status probe vs. RPC error reporting so timeouts never mask as disconnects, plus full Shadow DOM, ARIA grid, Google Messages, navigation, scrolling, `hover_ref`, `click_ref`, slicing, `save_media`, and draft-only `fill_form` with epoch-pinned `[ref]` CAS (`f0_e<epoch><urlTag>_<N>`), stamped-URL verification (`STALE_REF` fail-closed rejection), and per-tab execution mutex via `browser_extension/` `v1.9.4`). | `python -m nexus.shared_tools.browser_bridge --status [--profile NAME]` / `--reload-ext [--profile NAME]` / `--list [--profile NAME]` / `--group "<name>" [--profile NAME] [--read] [--refs] [--focus-tab] [--allow-save] [--allow-remove-item] [--screenshot] [--no-annotate] [--selector CSS] [--text-filter TEXT] [--navigate URL] [--scroll up\|down\|top\|bottom --scroll-passes N] [--hover-ref REF] [--click-ref REF] [--save-media]` / `--open <url...> --group "<name>" [--profile NAME]` / `--close --tab-id <id...> [--allow-pinned] [--profile NAME]` / `--tab-id <id> --fill [--fields-json '{...}'] [--files-json '{...}'] [--blur-after-fill\|--no-blur] [--submit-search] [--profile NAME]` |
| `browser_audit.py` | Privacy-safe structured `browser_audit` telemetry builders (redacting blocked form inputs to `[REDACTED — BLOCKED FIELD]`), allowlisted `/api/agents/browser-media/{folder}/{filename}` URL normalization, thread-safe output correlation registry (`record`/`pop`), and run-level `browser_summary` KPI aggregation powering `/audit` Visual Browser Replay and inline Thinking Panel screenshot previews. | N/A (imported by `browser_worker.py`, `shared.py`, `graph.py`, `subagent.py`, `run_logger.py`) |
| `browser_formatters.py` | Markdown report formatters (`list_tabs`, `read_tabs`, `open_tabs`, `close_tabs`, `fill_form`) with multi-profile summaries + `[Profile: <label>]` tab/group tags, embedded-document / `media_errors` / `submit_search` trigger summaries, and thread-safe per-conversation MV3 extension version-drift deduplication ledger (`version_drift_callout`, `reset_version_drift_warnings`). | N/A (imported by `browser_bridge.py` & `chats_db.py`) |
| `read_webpage.py` | Universal webpage extractor & conversation cache reader: checks `conversation_cache` first, else extracts cleanly via `trafilatura` (with generic Schema.org JSON-LD / `<meta>` fallback on static SPA shells) and enriches Markdown with accessible visual metadata (`alt`, `aria-label`, `<figcaption>`, `<svg role="img">`, resolved URLs while filtering decorative noise), caching per conversation; `@tool read_webpage` caps inline Markdown/text at `7,500` chars / `200` lines with heading outline (`full_content=True` bypasses). | `python src/nexus/shared_tools/read_webpage.py <url> [-o output.md]` |
| `gmail_engine.py` | Gmail REST API v1 multi-account integration: sweeps `in:inbox` regardless of labels by default (`--include-archived` expands to archived non-inbox mail), deduplicates `account="all"` results by Gmail message `id` (preferring verified email addresses over aliases), reads/threads as markdown with automatic in-memory text/table extraction from `.pdf` (PyMuPDF `use_layout=False`), `.docx`, `.xlsx`, and `.csv`/`.txt` attachments, policy-enforced binary/raster-photo staging (`--save-attachments` into gitignored `logs/email_attachments/<id>/` with `--save-attachments-filter safe\|images_only`: hard-blocks executables/scripts/HTML/SVG/macros/archives, caps `jpeg`/`png`/`webp` at `<= 5 MB` and safe archival docs at `<= 25 MB`, reports `skipped_reason` + `[not saved: ...]` notices), non-plain-text notices (attachment inventory, `cid:`/external/embedded image placeholders, `text/calendar`/`message/rfc822` alerts, and tracking-pixel filtering), lists Gmail "Send mail as" aliases (`--list-send-as`), labels (`--labels --account all` supported), archives, trashes, drafts with verified `--send-as`/`--from` identity selection and optional MIME file attachments (`--attach`, <= 25 MB raw total; third-party mail stays draft-only), and sends self-only Markdown-to-HTML digest emails locked to the primary `"default"` mailbox (`send_self_email` / `--send-self [--no-html]`). Supports `--accounts`, `--auth --account <name>`, and `--account all` multi-inbox aggregation with isolated OAuth tokens at `.secrets/token_gmail*.json`, reserved-alias guards preventing `"all"` token recursion, 30s HTTP socket timeouts (`AuthorizedHttp`), and headless OAuth safeguards. | `python -m nexus.shared_tools.gmail_engine --accounts` / `--auth --account <name>` / `--list 10 [--account all] [--include-archived]` / `--search "from:x newer_than:7d" [--include-archived]` / `--read <id> [--save-attachments [--save-attachments-filter safe\|images_only]]` / `--list-send-as [--account all]` / `--draft TO SUBJ BODY [--attach FILE ...] [--account all --send-as alias@domain.com]` / `--send-self SUBJ BODY [--no-html]` |
| `pdf_engine.py` | Dual-mode PDF form inspector, filler, and visual QA engine using PyMuPDF, Pillow, and NumPy (zero `find_tables()` SEH risk): inspects AcroForm widgets (`acroform`/`hybrid`) or renders coordinate-gridded PNGs (`logs/pdf_work/`) + NumPy-detected horizontal underline coords (`flat`), fills widgets with optional `doc.bake()` flattening and/or flat-page text overlays (`max_width` auto-shrink, script/signature font fallback), vector checkmarks (`check`/`x`), and image stamps (e.g. `.secrets/signature.png`), defaulting outputs to gitignored `logs/pdf_outputs/` with post-fill preview PNGs. | `python -m nexus.shared_tools.pdf_engine --inspect form.pdf [--no-grid] [--no-lines]` / `--fill form.pdf [--out filled.pdf] [--fields-json '{...}'] [--overlays-json '[...]'] [--checkmarks-json '[...]'] [--images-json '[...]'] [--no-flatten] [--no-preview]` |
| `calendar_engine.py` | Deterministic Google Calendar integration for listing, creating, updating, and deleting events with local OAuth token isolation, native `eventLabelId` / named color label resolution (`Priority`, `Work`, `Life-Ops`, `Fitness`, `Routine` via `eventLabelVersion=1`), custom native `reminders` notification overrides (`popup` / `email` up to 5 alerts, mute via `[]` / `none`, and calendar-default restore via `default`), RFC 5545 `recurrence` (`RRULE`/`EXDATE`/`RDATE`, auto-resolved IANA `timeZone` for timed recurring events, clear via `[]`), per-day date-delimited Markdown digests (`#### Weekday, Mon DD (YYYY-MM-DD)`), event ID exposure, and raw JSON export. | `python -m nexus.shared_tools.calendar_engine --today [--json]` / `--days N` / `--create "Title" START END [--label LABEL] [--reminder SPEC] [--recurrence RRULE] [--timezone IANA_TZ]` / `--delete <id>` |
| `contacts_engine.py` | Deterministic Google Contacts (People API v1) integration for searching, listing, reading, creating, and updating contacts (no delete by design) on a single primary account with isolated OAuth token `.secrets/token_contacts.json`, distinct `otherContacts` field masks, `pageSize <= 30` clamping, local phone-digit/substring fallback scans, fetch-then-merge `etag` updates, and 30s HTTP socket timeouts (`AuthorizedHttp`). | `python -m nexus.shared_tools.contacts_engine --auth` / `--search "Name"` / `--list [--max N] [--include-other]` / `--get people/<id>` / `--create Jane --family Doe --email work:j@acme.com --phone mobile:+1-555-0100` |
| `ingest_phone.py` | Universal ADB screen-scraper for Android chat ingestion (`ingest_phone_chat`). Captures any app on screen. | `python src/nexus/shared_tools/ingest_phone.py --screens 50` |
| `vault_reader.py` | Deterministic Vault filesystem inspector: lists documents created or edited today (`--today`), within the last N hours (`--hours`), or since a date (`--since`), plus folder tree browsing (`--tree`), note reading (`--read`), and single-pass single/multi-keyword search (`--search kw1 kw2`). | `python -m nexus.shared_tools.vault_reader --today` / `--hours 6` / `--since YYYY-MM-DD` / `--path "<section>"` / `--tree` / `--search kw1 kw2` |
| `telegram_bridge.py` | Bidirectional Telegram Mobile Voice & Notification Bridge: long-polling store-and-forward queue (`getUpdates`), Pixel Gboard STT text & Telegram mic voice note ingestion (`.ogg` Opus $\to$ Gemini multimodal audio / Whisper STT), automatic `📱` thread creation & swipe-to-reply continuity in `chats.db`, HITL staging ping-backs, and Windows logon autostart. | `python -m nexus.shared_tools.telegram_bridge --status` / `--poll` / `--send "<msg>"` / `--install-autostart` |
| `media_engine.py` | Bundled FFmpeg (`imageio-ffmpeg`) OBS/video stream prober, `<20 MB` dynamic multi-track audio extractor (`ogg`/`opus`, `mp3`, `m4a`, `wav`, `flac`, `copy` with auto-bitrate scaling, auto-segmentation for marathon recordings, clip bounds, and silence trimming), and 1-FPS 720p visual proxy builder (`logs/media_audio/`). | `python -m nexus.shared_tools.media_engine --list-obs` / `--probe <file\|latest>` / `<file\|latest> [-f ogg\|mp3\|m4a\|wav\|flac\|copy] [--max-mb 19] [--tracks mix\|0\|1\|0,1] [--start MM:SS] [--end MM:SS] [--trim-silence] [-o out]` |
| `transcribe_media.py` | Multimodal audio and video transcriber: pre-extracts `<19 MB` mixed mono Ogg Opus audio (or auto-switches silent screen captures / `--visuals` to 1-FPS 720p `.mp4` proxies with `[Screen: ...]` annotations) before uploading to Gemini File API (default `gemini-3.5-flash-lite` / `gemini_model_low`), caches unabridged text at `cache://media/<slug>`, saves notes with YAML `description:` into `Vault/0. Inbox/Transcripts/`, and emits compact digest + timestamped line index (`--compact`). | `python -m nexus.shared_tools.transcribe_media <file\|latest> [-o <out.md>] [--visuals] [--tracks mix\|0\|1] [--start MM:SS] [--end MM:SS] [--digest] [--compact] [--no-timestamps] [--no-save]` |

### Meta Scripts (`scripts/`)

| Script | Purpose | Usage |
|---|---|---|
| `audit_agent_health.py` | Deterministically audits subagent breaker rates, normal vs. synthesis KV-cache integrity, truncation/rework signals, and token percentiles from SQLite `chats.db` (`--db-path` override supported). | `python scripts/audit_agent_health.py [--days N] [--since YYYY-MM-DD] [--compare-since UTC_TS] [--db-path PATH] [--json]` |
| `audit_frontend_health.py` | Aggregates live Next.js 16 `/_next/mcp` Redbox/runtime errors (source-mapped stack traces), `gui/.next/dev/logs/next-development.log`, teed `logs/nextjs.log`, and FastAPI `logs/uvicorn_err.log` / `logs/engine.log` into a compact `<8.5 KB` report. | `python scripts/audit_frontend_health.py [--port 3000] [--tail 300] [--include-info] [--json] [--fail-on-error]` |
| `audit_run_costs.py` | Queries SQLite `runs`, calculates token costs & prompt-caching savings ($ USD), and backfills missing cost fields. | `python scripts/audit_run_costs.py [--backfill] [--top 10] [--db-path PATH]` |
| `release.py` | Compiles `.changeset/*.md` fragments into the changelog and bumps version. | `python scripts/release.py` |
| `sync_vault.py` | CLI & Windows Scheduled Task wrapper for `nexus.core.vault_sync` synchronizing the private nested `Vault/.git` repository (dry-run, `--no-push`, `--quiet`, `--status`, `--install-schedule` / `--uninstall-schedule` for hourly + logon `Nexus-VaultAutoSync`). | `python scripts/sync_vault.py [--dry-run] [--no-push] [--status] [--install-schedule]` |
| `src/nexus/evals/runner.py` | Benchmarks `NexusAgent` against the Golden Dataset. | `python -m nexus.evals.runner` |
| `src/nexus/agent/graph.py` | Single Universal Agent (`NexusAgent`) LangGraph `StateGraph` (`call_model`, `traced_tool_node`, `route_after_agent`, `TOOLS`, `nexus_graph`), booting with static cache-stable `inject_root_instructions()` and routing across Gemini / Anthropic / OpenAI tiers (`get_chat_model` / `resolve_model_config`) with full `llm_call` SHA-256 context manifests. | `python -m nexus.agent.api` |
| `src/nexus/agent/subagent.py` | Isolated dynamic subagent worker loop (`spawn_subagent`), booting with `Master + Subagent` instructions and least-privilege `capability_profile` (`"readonly"` default, `"drafter"`, `"vault_readonly"`, `"vault_drafter"`), provider-independent `"ultralow"` tier routing (`NEXUS_MODEL_ULTRALOW`), fail-fast disk/`cache://` pre-hydration with `:1-60,tail:40` line slicing, duplicate pre-hydrated `read_file` short-circuiting, drafter-scoped ancestor `Section Instructions.md` auto-discovery, deterministic new-`cache://` capture receipt footers, uncached token & turn budgets (`450_000` / `25`), and cache-preserving soft/hard synthesis landings. | N/A (bound via `TOOLS` in `graph.py`) |
| `src/nexus/agent/runtime.py` | Shared agent execution runtime: `CORE_TOOLS` & `SUBAGENT_TOOLS_READONLY` / `SUBAGENT_TOOLS_DRAFTER` / `SUBAGENT_TOOLS_VAULT_READONLY` / `SUBAGENT_TOOLS_VAULT_DRAFTER` bindings (`resolve_subagent_tools`), thread-scoped subagent serial/provider tracking, Stop & Revert cancellation registry (`register_cancel_event`, `is_thread_cancelled`), cooperative tool-batch timeout cancellation (`_current_tool_batch_cancel_event`, `is_tool_batch_cancelled`), provider-aware prompt-cache `SystemMessage` builder, token/cost telemetry (`_log_token_usage`), cooperative 429/signature-healing LLM caller (`_invoke_llm_with_resilience`), and bounded-timeout `ToolNode` wrapper (`_invoke_tool_node_resilient`, injecting a standalone `Runtime()` when run outside a `StateGraph` such as MCP `spawn_subagent`). | N/A (library module) |
| `src/nexus/agent/sanitization.py` | Pure leaf message extraction (`extract_message_text`, `extract_message_thinking`) and non-mutating cross-provider history/signature sanitization (`_sanitize_messages`, `_sanitize_messages_for_provider`). | N/A (library module) |
| `src/nexus/shared_tools/vault_reader.py` | Pure-Python filesystem utilities for Vault navigation, PDF ingestion (text, layout, Markdown tables), recent modification queries (`get_recent_modifications`, `get_directory_tree`, `resolve_vault_note_path`, `read_note_content`, `search_within` including single-file `L<n>` line grep), PyYAML frontmatter `instructions:` + enclosing heading context extraction (`parse_frontmatter`, `extract_frontmatter_instructions`, `extract_heading_context_for_line`, `format_partial_read_context`), disambiguated Markdown section editing (`apply_markdown_section_edit`), fast `[[Wiki-Link]]` resolution (`find_unresolved_wikilinks`), nearest-directory sibling discovery (`find_nearest_directory_and_matches`), and brief link/path verification (`verify_context_brief_paths`). | `python -m nexus.shared_tools.vault_reader --today` |
| `src/nexus/shared_tools/shared.py` | Canonical unified `@tool` registry (`get_directory_structure`, `read_file` with HITL overlays + `cache://`, `modify_file` with duplicate-match & mixed-mode guards, multi-hunk `edits`, hierarchical `section_heading` modes, `{{cache:<key>}}` splicing, `[[Wiki-Link]]` checks, and instruction gating, `create_file`, `move_file`, `delete_file`, `archive_vault_asset`, `get_hitl_outcomes`, `search_vault`, `get_recent_modifications`, `search_web`, `read_webpage`, `get_youtube_transcript`, `list_browser_tabs`, `read_browser_tabs` with multi-profile `profile` routing, parallel `Promise.all` multi-tab fan-out, CSS `selector`/`text_filter` slicing, SPA nav/sidebar/tab/pagination/`Expand` ref discovery, `navigate_url`/scrolling/guarded `hover_ref` & `click_ref` + safe GET filter submits/`save_media`, `open_browser_tabs`, `close_browser_tabs`, `fill_browser_form`, `fetch_emails` with automatic PDF/DOCX/XLSX/CSV extraction to `cache://email/<id>/att/<idx>` & policy-filtered `save_attachments=True` staging (`save_attachments_filter="safe"|"images_only"`), `modify_emails`, `trash_emails`, `create_email_draft` (with optional MIME `attachments`), `send_self_email`, `get_calendar_schedule`, `create_calendar_event`, `update_calendar_event`, `delete_calendar_event`, `search_contacts`, `create_contact`, `update_contact`, `send_telegram_notification`, `extract_media_audio`, `transcribe_media`, `render_resume_documents`, `ingest_phone_chat`, `spawn_conversation`, `inspect_pdf_form`, `fill_pdf_form`) plus HITL overlay & sliced subagent context-file hydration helpers. | N/A (bound in `CORE_TOOLS` & `FastMCP`) |
| `src/nexus/mcp/server.py` | Unified `FastMCP` server exposing the identical `nexus.agent.graph.TOOLS` registry over `stdio` or `streamable-http` (packaged in `.agents/plugins/nexus/`); delegates top-level `stdio` launches to `supervisor.py` unless `--worker`/`--no-reload`, persists standalone `source="mcp"` run snapshots + `browser_summary` metrics in `logs/chats.db` for `_AUDITED_MCP_TOOLS` (`run_browser_task`, `spawn_subagent`, browser tools) with zero `stdout` output, and enforces a `<= 9,500`-byte inline cap (`NEXUS_MCP_MAX_INLINE_BYTES`, `<= 0` disables) caching uncached overflow under `cache://mcp/<tool>-<hash>` with omitted tail `cache://` & heading landmarks. | `python -m nexus.mcp.server` / `nexus-mcp` |
| `src/nexus/mcp/supervisor.py` | Pure-stdlib zero-drop `stdio` hot-reload supervisor proxying JSON-RPC frames to `nexus.mcp.server --worker`; watches `.py`/`.js`/`.json` mtimes under `src/nexus/` (ignoring `node_modules`/`__pycache__`/SQLite), runs transactional candidate `initialize` handshakes while idle (rolling back broken edits cleanly), upgrades `listChanged: true`, emits `notifications/tools/list_changed` + `notifications/resources/list_changed`, and returns `-32603` errors with automatic respawn on worker crashes. | `python -m nexus.mcp.supervisor` |
| `src/nexus/core/instruction_guard.py` | Deterministic per-scope (`thread_id`) instruction hydration ledger, Pillar 4 once-per-scope on-read `Section Instructions.md` auto-injection (`collect_on_read_section_instructions`), content-hashed (`sha256`) write-time gate (`check_write_instruction_gate`) with parallel `ToolNode` batch-ID coordination, and automatic ancestor `Section Instructions.md` discovery for `spawn_subagent` (`discover_section_instructions_for_subagent`). | N/A (library module) |
| `src/nexus/core/conversation_cache.py` | Per-conversation external capture & chat-draft cache (`conversation_captures` SQLite WAL table + `chats.db` `messages` fenced-block indexer) assigning `cache://tab/<slug>`, `cache://web/<slug>`, `cache://youtube/<id>`, `cache://email/<id>`, `cache://media/<slug>`, and `cache://chat/m<id>-b<n>` handles with External Adapter CLI session fallback, full fork inheritance, scoped `spawn_conversation` capture attachment (`cache_keys` / `extract_cache_keys_from_text`), and cascade deletion (`chats_db.py`). | N/A (library module) |
| `src/nexus/api/routers/browser.py` | Multi-profile loopback-only (`127.0.0.1`/`::1`) WebSocket relay (`/api/browser/ws`, `BrowserSession` registry keyed by `profile_id`, isolated per-session `pending_requests`, per-`(profile_id, tab_id)` `asyncio.Lock` + co-operative short caller tab leases via `caller_id` (`8s` TTL, immediate release on `fill`/`close`), and `tab_id -> set[profile_id]` routing cache with 409 collision disambiguation) and REST endpoints (`/status` with `session_count`/`sessions`, `/tabs` concurrent fan-out, `/read` with `profile`/`selector`/`text_filter`/SPA `navigate_url`/scrolling/guarded `hover_ref` & `click_ref`/`save_media`, `/open`, `/close`, `/fill`) connecting simultaneous unpacked Chrome Extension profiles (`browser_extension/`) to the Nexus Engine. | Via CLI or local API |
| `src/nexus/core/engine_constitution.py` | Composes static `Vault/Master Instructions.md` + `Vault/Orchestrator Instructions.md` (`inject_root_instructions()`) and `Master Instructions.md` + `Subagent Instructions.md` (`inject_subagent_instructions()`), hydrated with `{vault_structure}`. `NexusAgent` injects its output in-process at boot, while IDE agents read `Vault/Master Instructions.md` + `Vault/Orchestrator Instructions.md` directly via native `read_file` (avoiding `<10 KB` shell stdout middle-truncation) and use the CLI as an integrity smoke check. | `python -m nexus.core.engine_constitution [--role orchestrator\|subagent\|master]` |
| `src/nexus/core/cache_gc.py` | TTL garbage collector for strictly allowlisted ephemeral staging directories under `logs/` (`email_attachments`, `browser_media`, `pdf_work`, `pdf_outputs`, `media_audio`; default `14d` via `NEXUS_EPHEMERAL_CACHE_RETENTION_DAYS`, `<= 0` disables; never touches `logs/uploads/` or DBs). Runs automatically on FastAPI and MCP server startup. | `python -m nexus.core.cache_gc [--days N] [--dry-run] [--json]` |
| `src/nexus/core/vault_sync.py` | Two-layer automated sync engine for private nested `Vault/.git` (`brolodarsky/nexus-vault`): `FileLock` cross-process mutex (`logs/vault_sync.lock`), zero-`os.chdir()` `git -C` runner, auto-untracking of newly gitignored index files, zero-network idle checks, safe `pull --rebase --autostash` / `rebase --abort`, zero-LLM-cost `hitl.db` commit-body provenance trailers (`[HITL #<id> | <action>] <path> — <reasoning> (conv: <id>)`, `+ manual` drift tags, `[manual]` / `[untracked-ignored]` lines via `last_synced_outcome_id` cursor), FastAPI 60s debounced HITL + 30m periodic background worker, privacy-redacted `/api/health` summary (`S6`), authenticated `/api/vault/sync*` endpoints, and `Nexus-VaultAutoSync` Windows Scheduled Task helpers. | Via FastAPI, `/api/vault/sync`, or `scripts/sync_vault.py` |
| `src/nexus/core/hitl_queue.py` | SQLite-backed HITL transaction queue (`transactions` with `contributors_json` multi-conversation lineage), pre-commit snapshot ledger (`revisions`), and asynchronous lifecycle outcome ledger (`hitl_outcomes`) with `@contextmanager` handle hygiene, cumulative overlay stacking (preserving `move` / clearing stale `destination_file`), multi-contributor outcome fan-out, surgical 3-way shared-card unstacking on cancel/discard, stale-base conflict detection, 3-way line-level rebase, atomic rollback, governed SHA-256 binary asset archival (`archive_asset`), conversation-delete cleanup, and `nexus_hitl_retention_days` pruning (including expired external adapter rows). | `python -m nexus.core.hitl_queue --prune [--days N] [--dry-run]` |
| `src/nexus/core/chats_db.py` | Unified SQLite WAL persistence for UI chat history (`conversations`, `messages`), canonical LangChain thread state (`thread_messages`), live run/step telemetry (`runs`, `trace_events`), paginated audit conversation grouping (`list_audit_conversations`, `get_audit_conversation_runs`), content-addressed `trace_blobs` (`SHA-256`), and reference-counted GC (`run_blob_refs`, `upload_refs`). | N/A (library module) |
| `src/nexus/core/context_telemetry.py` | Builds SHA-256 deduplicated `context_manifest` and `context_summary` (`chars · ~tok`) payloads for `agent_start` and per-turn `llm_call` steps across Head Agent and Subagents. | N/A (library module) |
| `src/nexus/core/secret_scrubber.py` | Pre-hash API key / Bearer token scrubber (`scrub_secrets`, `scrub_structure`) and deterministic `approx_token_count` (`ceil(chars / 4)`) estimator. | N/A (library module) |
| `src/nexus/core/chat_titles.py` | Thread-safe auto-titling service (`_inflight_titles` coalescing, non-blocking async/executor execution, atomic SQLite CAS, branch/mobile prefix preservation). | N/A (library module) |
| `src/nexus/agent/browser_worker.py` | Sandboxed multi-relay cheap-model (`low`/`ultralow`) visual browser worker (`@tool run_browser_task`) binding 4 tools (`browser_step`, `browser_fill`, `record_finding`, `complete_or_handoff`), enforcing strict tab/domain/IP/query sandboxing with URL punctuation stripping, safe redirect-origin admission (`start_urls`/`navigate_url`), & safe ATS popup/child-tab admission + 1-step in-tab auto-follow (`_KNOWN_SAFE_ATS_DOMAINS`), pre-hydrating opened `start_urls` tabs, `## Post-Fill Live UI & Updated Refs` + slice-protected priority `## Live Tab Snapshot` digests, redacted blocked-fill & `search_trigger=BLOCKED` diagnostics + `submit_search` logging, `PROGRESS:`/`NEXT:` baton deduplication, 0-step-cost bookkeeping (`record_finding`/`complete_or_handoff`), final-step `record_finding` nudges, single-frame ephemeral Set-of-Mark screenshot injection, `cache://browser_task/` append-only relay ledgers (defaults `steps_per_relay=15`, `max_relays=4`, clamps `30`/`8`, `65,000` input tokens), internal `nexus_browser_task_timeout` (`360s`) wall-clock + cooperative parent-timeout cancellation (`is_tool_batch_cancelled`), 3-strike stuck-loop circuit breaker, and structured `browser_audit` telemetry. | N/A (bound in `CORE_TOOLS` & `FastMCP`) |
| `src/nexus/core/trace.py` | Lossless event bus (`TraceEventBus`) and dual console/SSE telemetry tracer (`AgentTracer` with optional `quiet=True` mode) with `run_id`, `agent_id`, `parent_id`, optional non-clobbering `tool_result(..., metadata=...)`, and `~tok` summary telemetry. | N/A (library module) |
| `src/nexus/core/run_logger.py` | Live `trace_bus` SQLite subscriber and SQL-backed run ledger (`log_run`, `list_runs`, `get_run`, `export_run_snapshot`) with CLI flags for GC and JSON export. | `python -m nexus.core.run_logger [--gc [--dry-run] \| --export ID [--hydrate-blobs]]` |
| `src/nexus/api/routers/hitl.py` | HITL transaction endpoints: list pending, query lifecycle outcomes (`/outcomes`), approve with stale-base guard (`?force=true` override), reject with optional agent feedback reason, 3-way rebase (`/{id}/rebase`), rollback (`/{id}/rollback`), and recent revisions (`/revisions/recent`). | Via GUI or API |
| `src/nexus/api/routers/tools.py` | Operational tools endpoints: resume/cover letter portfolio scanning, markdown editing, headless Chromium/Word rendering, and asset streaming. | Via GUI (`/tools`) or API |
| `resume_engine/` | PDF and DOCX document compiler with YAML frontmatter `output_filename` export overrides (preserving Vault `.md` names/Wiki-Links), flush-right trailing date alignment on `H3`/`H4` headings (PDF flexbox + DOCX right tab stops), and page geometry budget metrics. Accessible via the Control Panel Tools page (`/tools`) or headless CLI. | GUI `/tools` or `node src/nexus/shared_tools/resume_engine/render.js` |
| `start.ps1` | Syncs `.secrets/api_token` into `gui/.env.local`, launches the full Nexus Control Panel (FastAPI + Next.js), and tees Next.js stdout/stderr (ANSI-stripped) to `logs/nextjs.log`. | `.\start.ps1` |

## Architectural Methods

Nexus relies on several specific architectural patterns to maintain a clean boundary between the "Engine" (public) and the "Vault" (private).

### 1. Engine + Vault Separation
The repository is split into two layers:
- The **Engine** (`scripts/`, `src/nexus/`, `.agents/`, root docs) is the public portfolio—tracked, readable, and version-controlled.
- The **Vault** (`Vault/`) is the private content layer—mostly gitignored, synced locally via Syncthing.

### 2. Git-Crypt Defense-in-Depth
While all vault content (including `Vault/Table of Contents.md`) is intentionally gitignored so it never enters the public engine repository, `.gitattributes` keeps **`git-crypt`** rules as defense-in-depth for anything inside `Vault/`.
- `.gitkeep` folder-skeleton files remain explicitly excluded so the public folder taxonomy stays readable on GitHub.

### 3. Syncthing + Git Dual Sync
- **Git** handles the Engine (code, skills, workflows).
- **Syncthing** handles the Vault content (notes, large binaries) across personal devices without bloating the Git engine repo.

### 4. Learning-First Codebase (Granular Educational Commenting)
Both the Python engine (`src/nexus/`) and the TypeScript frontend (`gui/`) are maintained as learning-first codebases. AI coding agents and human contributors adhere to a strict educational commenting standard:
- Complex signatures, generics (`<T>`, `TypeVar`), async flows (`Promise`, `async/await`, tasks), streaming buffers, and framework idioms are demystified line-by-line with concrete examples.
- Code comments serve as first-class educational scaffolding for developers with foundational coding knowledge, eliminating cryptic syntax and preserving long-term comprehensibility across all languages in the repo.

---


## How to Fork This Brain

If you want to use this as a starting point for your own system:
1. **Clone the repo** (you will only get the engine and the vault skeleton).
2. **Replace the vault content** by populating the folders with your own notes.
3. **Adapt the text instructions** to match your own domain context and personal rules.

> [!tip] The "Nested Heart" (Automated Private Versioning)
> Because the `Vault/` folder (including `Vault/Table of Contents.md`) is explicitly gitignored in this main repository, your personal notes live outside root Git. To version-control your private thoughts without exposing them in your public engine fork, initialize a *second, nested* Git repository directly inside `Vault/` (`cd Vault; git init`) and push it to a separate private remote. `src/nexus/core/vault_sync.py` + `scripts/sync_vault.py` automate this via two layers: a `60s` debounced post-HITL / `30m` periodic FastAPI worker and an optional hourly + logon Windows Scheduled Task (`Nexus-VaultAutoSync`, installed via `python scripts/sync_vault.py --install-schedule`).

## Obsidian Setup

Point Obsidian at the **`Vault/`** subfolder, not the repo root.

> Settings → About → Vault path → `…/Nexus/Vault`
