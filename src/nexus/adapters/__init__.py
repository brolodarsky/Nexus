"""
adapters — Harness-agnostic Universal External Agent Adapter for Nexus.

Provides a lightweight, pure-stdlib bridge between external IDE/CLI coding agents
(e.g., Antigravity, Claude Code, Cursor, Codex) and the Nexus HITL queue (`hitl.db`),
`instruction_guard`, and FastMCP server (`nexus.mcp.server`).
"""

from nexus.adapters.bridge import (
    ACTIVE_SESSION_TTL_SECONDS,
    DEFAULT_DB_PATH,
    EXTERNAL_AGENT_ROLE,
    PROJECT_ROOT,
    VAULT_PATH,
    build_pending_read_overlay,
    check_vault_write_guard,
    clear_external_seen_reads,
    consume_undelivered_outcomes,
    ensure_adapter_schema,
    get_external_seen_reads,
    record_external_read,
    record_external_session,
    resolve_active_external_session,
    resolve_vault_target,
)

__all__ = [
    "ACTIVE_SESSION_TTL_SECONDS",
    "DEFAULT_DB_PATH",
    "EXTERNAL_AGENT_ROLE",
    "PROJECT_ROOT",
    "VAULT_PATH",
    "build_pending_read_overlay",
    "check_vault_write_guard",
    "clear_external_seen_reads",
    "consume_undelivered_outcomes",
    "ensure_adapter_schema",
    "get_external_seen_reads",
    "record_external_read",
    "record_external_session",
    "resolve_active_external_session",
    "resolve_vault_target",
]
