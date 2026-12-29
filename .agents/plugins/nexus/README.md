# Nexus External Agent Adapter Plugin

This plugin packages Nexus's containerized **External Agent Adapter** so external IDE and CLI coding agents (Antigravity, Claude Code, Cursor, Codex, etc.) operate safely on `Vault/` through the Nexus HITL GUI (`src/nexus/hitl.db`).

## Bundle Contents

- **`plugin.json`** — Plugin manifest (`nexus`).
- **`mcp_config.json`** — Registers the unified `nexus` FastMCP server via the pure-stdlib zero-drop hot-reload supervisor (`python -m nexus.mcp.supervisor` over `python -m nexus.mcp.server --worker`), including read-only resources `nexus://instructions/master` and `nexus://diagnostics/frontend` (live Next.js 16 Redbox/console + FastAPI error diagnostics).
- **`hooks.json`** — Antigravity lifecycle hooks wired to `python -m nexus.adapters.hook_cli --harness antigravity`:
  - `PreToolUse` (native writers/editors): Blocks direct writes inside `Vault/` and redirects the agent to `nexus` MCP (`modify_file`, `create_file`, `move_file`, `delete_file`). Engine code (`src/`, `gui/`, `.agents/`, etc.) passes straight through.
  - `PreToolUse` (MCP tool calls): Records the active external `conversationId` + `agent_id="external:<harness>"` + `agent_role="External Agent"` cursor in `hitl.db`.
  - `PostToolUse` (native readers): Overlays pending `hitl.db` edits onto `Vault/` reads (avoiding MCP's 4 KB truncation cap and disk split-brain) and syncs read digests into `external_seen_rules` for `instruction_guard.py`.
  - `PreInvocation` (`invocationNum == 0`): Delivers any unread `hitl_outcomes` (approvals, rejections with reasons, rollbacks, rebases) back into the agent turn.

## Connecting Other Harnesses

Any harness that supports JSON stdin/stdout hooks or `NEXUS_CONVERSATION_ID` can reuse the same adapter entrypoint:

```powershell
.venv\Scripts\python.exe -m nexus.adapters.hook_cli --harness <harness_name>
```

Or pass explicit environment overrides to `nexus-mcp`:
- `NEXUS_CONVERSATION_ID`: Owning conversation/session UUID.
- `NEXUS_AGENT_ID`: Optional stable external agent ID (e.g., `external:claude_code`).
- `NEXUS_AGENT_ROLE`: Optional role label (defaults to `External Agent`).
