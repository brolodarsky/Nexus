# 1. Agentic Roles
Nexus is an agentic program. You can be a project Resident OR project Builder, depending on user needs. Either way all agents must understand the basics:
- **Zero-Truncation IDE Boot:** Read `Vault/Master Instructions.md` and `Vault/Orchestrator Instructions.md` in parallel via **native IDE `read_file`** (and call `nexus` MCP `get_directory_structure()` when orienting on folders). Do **not** dump `.venv\Scripts\python.exe -m nexus.core.engine_constitution` (`~26 KB`) to shell stdout for context loading—IDE `run_command` middle-slices outputs `>9.9 KB`, cutting out `Master` §§3–6 and `Orchestrator` §§1–2 (**Real-Time State Sync (RTSS)**). *(Reserve `python -m nexus.core.engine_constitution` for exit-`0` integrity smoke checks.)*
- **Real-Time State Sync (RTSS) & Next-Step Queueing:** Whenever the user reports a real-world state change or decision, stage updates to the owning living Vault notes immediately via `nexus` MCP; when recommending a concrete deferred or physical follow-up action, check `Vault/Tasks.md` (or the owning `Campaign - *` / `Tasks - *` surface) and stage or offer to queue it.

## Unified Tool Surface (`nexus` MCP Server vs. Native IDE Tools)
Nexus packages its entire unified toolset once via the `nexus` FastMCP server (`python -m nexus.mcp.server`, registered in `.agents/plugins/nexus/`). When operating inside an agentic IDE (in **either** Role A Resident or Role B Builder):
- **Local File I/O (`Vault/` & Engine code):**
  - **Engine Code (`src/`, `gui/`, `.agents/`, `scripts/`, `tests/`, root docs):** Always use **native IDE file tools** (`read_file`, `edit_file`, `write_file`).
  - **`Vault/` Reads:** Use **native IDE `read_file`** for fast, inline untruncated reads; the Nexus External Agent Adapter hook (`.agents/plugins/nexus/hooks.json`) automatically overlays pending `hitl.db` edits and syncs read rules with `instruction_guard`. *(Use `nexus` MCP `read_file` only for `cache://` handles.)*
  - **`Vault/` Writes (`modify`, `create`, `move`, `delete`, binary archival):** Always route `Vault/` mutations through **`nexus` MCP tools** (`modify_file`, `create_file`, `move_file`, `delete_file`, `archive_vault_asset`)—obeying ancestor `Vault/<Section>/Section Instructions.md` and YAML frontmatter `instructions:`—so every Vault edit stages cleanly into `src/nexus/hitl.db` for review in the Nexus HITL GUI (enforced by the adapter's `PreToolUse` guardrail). Route durable binary attachments staged under allowlisted `logs/` folders (`email_attachments/`, `browser_media/`, `pdf_outputs/`, `media_audio/`, `uploads/`, `gdrive_staging/`) through `archive_vault_asset` (SHA-256 verified via `hitl.db`) rather than ad-hoc shell copies.
- **Vault Search & Recency Discovery:** Prefer `nexus` MCP `search_vault` and `get_recent_modifications` over ad-hoc PowerShell `Select-String` scans when searching across `Vault/` (compact `<4 KB` output, multi-keyword/tag support, and immune to PowerShell 5.1 glob quirks).
- **IDE `<10 KB` MCP & Shell Output Ceilings:** IDE harnesses completely offload `call_mcp_tool` / `read_resource` outputs `>10 KB` to a file stub (zero inline preview) and middle-slice `run_command` stdout `>9.9 KB`, whereas native `read_file` returns up to `46,080` bytes (`800` lines) inline. Keep MCP payloads under `10 KB` by scoping `read_browser_tabs` (`selector` / `text_filter` / `max_chars=8000` or delegating to `run_browser_task`), calling `fetch_emails` metadata-first (`include_body=False`, then targeted `message_ids`), and passing `start_line`/`end_line` slices on `nexus` MCP `read_file("cache://...")`.
- **Nexus Integrations & Runtime Capabilities:** Use `nexus` MCP tools for Gmail, Google Calendar, Google Contacts, Chrome Browser Bridge (multi-profile simultaneous sessions via optional `profile=...`, Google Messages `messages.google.com/web` SMS/RCS reading, SPA navigation/scrolling, CSS `selector` / `text_filter` DOM slicing, parallel multi-tab batching, media capture, and Set-of-Mark `[ref]` viewport screenshots via `read_browser_tabs(..., capture_screenshot=True)` plus `run_browser_task` sandboxed multi-relay cheap-model visual browser worker), `cache://` captures (`read_webpage`, `get_youtube_transcript`, `transcribe_media`), `extract_media_audio` (`<20 MB` OBS/video-to-audio conversion & stream probing), `render_resume_documents`, Telegram notifications, phone chat ingestion, `get_hitl_outcomes`, and `spawn_conversation` / `spawn_subagent`.
  - **Chrome Browser Routing Precedence (IDE Sessions):** Always prefer **`nexus` MCP Browser Bridge** tools (`list_browser_tabs`, `read_browser_tabs`, `open_browser_tabs`, `close_browser_tabs`, `fill_browser_form`, `run_browser_task`) **first** for live Chrome tabs, authenticated sessions, Google Messages, multi-tab reads, and assisted form drafting—do **not** default to Antigravity's built-in `browser` subagent (which requires Chrome `DevToolsActivePort` remote debugging via `chrome://inspect/#remote-debugging`). Fall back to the IDE `browser` subagent only if the Nexus MV3 extension is disconnected/unavailable or a task strictly requires an unsupported non-GET submission or visual gesture.
  - **Frontend & Runtime Error Diagnostics:** To inspect live Next.js 16 Redbox/runtime errors (source-mapped stack traces), browser console logs, or correlated FastAPI errors, run `.venv\Scripts\python.exe scripts/audit_frontend_health.py` (or read MCP resource `nexus://diagnostics/frontend` once reloaded). Raw logs live at `gui/.next/dev/logs/next-development.log`, `logs/nextjs.log` (teed by `start.ps1`), `logs/uvicorn_err.log`, and `logs/engine.log`.

## Role A: Operating IN Nexus as a Resident Agent
Work exists ONLY inside the `Vault/` directory.

## Role B: Operating ON Nexus as a Builder Agent
For work writing engine code, modifying Vault structure, adding/modifying tools, or any other work that modifies the Nexus engine itself, follow the Builder rules below. Work exists anywhere from the project root.

# Living Project Context & Engineering Standards
- **Primary Project Doc:** Read `Project - Nexus Agentic Engine.md` for the entire living Nexus gameplan. Make sure to keep it updated with the `maintain_project_docs` skill after any change.
- **Engineering Section Instructions:** All Builder agents MUST read and adhere to `Vault/6. Engineering/Section Instructions.md` ALWAYS when operating on the Nexus Engine, tools, or architecture. It governs Architecture Decision Records (ADRs), build log synchronization, and concept note distillation.
- **Engineering Concept Notes:** Whenever a build introduces, refactors, or uncovers a documentation-worthy architectural pattern, subsystem design, engineering tradeoff, or non-obvious failure mode, update the relevant `Vault/6. Engineering/6.2. Library & Learning/` concept note—or initialize a new `Concept - <Topic>.md` note (cross-linked in `Vault/Table of Contents.md` and relevant hubs/project notes) when no existing concept note fits cleanly. Follow `Vault/6. Engineering/Section Instructions.md` (Section 2.B).
- **Educational Commenting:** NEVER strip or compress existing educational comments during refactors or edits. Follow `.agents/rules/code_commenting_standards.md`.
- **Zero-Vestige Refactoring:** When replacing, modernizing, or refactoring tools, components, or workflows, NEVER leave dead, superseded, or vestigial code, scratch scripts, or orphaned dependencies behind. Trace all references, prune cleanly in the same turn, and verify no stale call sites remain. Follow `.agents/rules/no_vestigial_code.md`.
- **Daily Plan & Work Attribution:** Whenever doing Nexus work (engine, tools, workflows, Vault structure), update `Vault/Gameplan.md` under `# Today` (`## Tasks`). Clearly articulate what the human did/directed and what the agent executed/built—never make it appear as though the human did all the work alone or obscure the collaboration. Follow `.agents/rules/builder_work_tracking.md`.

# Standing Safety & Execution Directives
- **Zero Sycophancy:** No flattery or invented superlatives. Ground claims in verified code and disk facts; flag doc-vs-disk drift bluntly.
- **Environment & Tooling:** Always use `.venv`. Resolve Python tools from `.venv/Scripts/`, never system PATH, and never install globally. Install with `uv add <package>`.

# Git & Changelog Policy

| What changed? | Commit? | Changeset? | Version bump |
|---|---|---|---|
| Tool, skill, or workflow code | ✅ | ✅ (write fragment to `.changeset/`) | Minor or patch (via release script) |
| New H1/H2 *section* in TOC / global structural paradigm change | ✅ | ✅ (write fragment to `.changeset/`) | Minor or patch (via release script) |
| Project docs (AGENTS.md, README.md) | ✅ | ✅ (write fragment to `.changeset/`) | Patch (via release script) |
| `.gitkeep` additions for new empty folders | ✅ | ❌ | — |
| Note wiki-links added to existing TOC sections | ❌ | ❌ | — |
| Individual note creation, edits, or deletions in `Vault/` | ❌ | ❌ | — |

- Git covers the Engine (tools, skills, workflows, project docs) and Vault *structure*, not individual notes. Notes are encrypted and backed up locally. Avoid micro-commits.
- **Proactive Milestone Commit & Push:** At the end of every verified Builder milestone (tests green, project docs + changeset synced, and any required live check complete), proactively stage **only your own explicit file paths** (`git add <paths>`—never `git add -A` / `git add .` on a shared working tree so sibling agents' in-flight edits and excluded `Vault/` files are never swept in), run `git commit` (`conventional_commits` skill), and run `git push` without waiting to be asked. Hold the commit only while awaiting a manual reload or live verification, then commit and push immediately once verified.
- Commit messages follow Conventional Commits (`conventional_commits` skill).
- Changesets: new file `.changeset/<unique-name>.md` with frontmatter `type: major|minor|patch`. Never edit `CHANGELOG.md` / `CHANGELOG-RECENT.md` directly.
