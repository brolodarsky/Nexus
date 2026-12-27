"""
test_external_agent_adapter.py — Verification suite for the Universal External Agent Adapter.

Covers:
1. Path resolution & `Vault/` write-guard enforcement (blocking direct Vault writes, allowing Engine & traversal-safe paths).
2. `PreToolUse` interception across Antigravity/Claude Code/Cursor native write/edit tools and MCP provenance capture.
3. `PostToolUse` native read HITL overlay (`modify`, `create`, `delete`, line slicing) and no-op on clean files.
4. End-to-end `instruction_guard` sync via `external_seen_rules` (zero-retry first MCP write + hash invalidation on rule edit).
5. `nexus.mcp.server` session cursor resolution (`NEXUS_CONVERSATION_ID` -> `external_adapter_sessions` -> `mcp_session` fallback).
6. `PreInvocation` debouncing (`invocationNum == 0` vs `1`) and one-shot `hitl_outcomes` delivery.
7. Real `cmd /c` subprocess execution of `.agents/plugins/nexus/hooks.json`'s command.
"""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from nexus.adapters import bridge, hook_cli
from nexus.core import hitl_queue as hq, instruction_guard as ig
from nexus.mcp.server import mcp
from nexus.shared_tools import shared as shared_mod, vault_reader


@pytest.fixture
def adapter_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Create an isolated temporary project root, Vault, and `hitl.db` for adapter tests."""
    proj_root = tmp_path / "proj"
    vault_dir = proj_root / "Vault"
    (proj_root / "src" / "nexus").mkdir(parents=True, exist_ok=True)
    (vault_dir / "6. Engineering").mkdir(parents=True, exist_ok=True)
    hitl_db = tmp_path / "hitl.db"

    monkeypatch.setattr(hq, "DB_PATH", hitl_db)
    monkeypatch.setattr(bridge, "DEFAULT_DB_PATH", hitl_db)
    monkeypatch.setattr(vault_reader, "VAULT_PATH", vault_dir)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", vault_dir)
    monkeypatch.setattr(shared_mod, "PROJECT_ROOT", proj_root)

    hq.init_db()
    ig.clear_seen_instructions()
    try:
        yield {"root": proj_root, "vault": vault_dir, "db": hitl_db}
    finally:
        ig.clear_seen_instructions()


def test_resolve_vault_target_and_write_guard(adapter_env: dict[str, Path]) -> None:
    """`Vault/` targets resolve cleanly and trigger the write guard; Engine files and traversal escapes do not."""
    root = adapter_env["root"]
    vault_note = adapter_env["vault"] / "6. Engineering" / "Log.md"

    in_vault, rel_path, abs_path = bridge.resolve_vault_target(str(vault_note), project_root=root)
    assert in_vault is True
    assert rel_path == "Vault/6. Engineering/Log.md"
    assert abs_path == vault_note.resolve()

    allowed, reason = bridge.check_vault_write_guard(str(vault_note), project_root=root)
    assert allowed is False
    assert reason is not None
    assert "modify_file" in reason and "Vault/6. Engineering/Log.md" in reason

    # Relative `Vault/...` path even when cwd is a nested subdirectory
    allowed_rel, reason_rel = bridge.check_vault_write_guard(
        "Vault/Gameplan.md",
        project_root=root,
        cwd=str(root / "src" / "nexus"),
    )
    assert allowed_rel is False
    assert "Vault/Gameplan.md" in (reason_rel or "")

    # Engine files pass straight through
    for engine_target in ("src/nexus/foo.py", "AGENTS.md", str(root / "AGENTS.md")):
        ok, msg = bridge.check_vault_write_guard(engine_target, project_root=root)
        assert ok is True
        assert msg is None

    # Path traversal outside Vault must NOT be misclassified as inside Vault
    esc_in_vault, esc_rel, _ = bridge.resolve_vault_target("Vault/../.env", project_root=root)
    assert esc_in_vault is False
    assert esc_rel is None
    esc_ok, _ = bridge.check_vault_write_guard("Vault/../.env", project_root=root)
    assert esc_ok is True


def test_pre_tool_use_native_write_guard_across_harnesses(adapter_env: dict[str, Path]) -> None:
    """`PreToolUse` denies Vault writes across Antigravity/Claude/Cursor tool names and allows Engine writes."""
    root = adapter_env["root"]
    db = adapter_env["db"]

    vault_cases = [
        ("write_file", {"Path": str(adapter_env["vault"] / "Note.md")}),
        ("edit_file", {"Path": "Vault/6. Engineering/Log.md"}),
        ("replace_file_content", {"TargetFile": "Vault/Gameplan.md"}),
        ("Edit", {"file_path": str(adapter_env["vault"] / "Tasks.md")}),
    ]
    for tool_name, args in vault_cases:
        out = hook_cli.handle_hook_event(
            {
                "hookEventName": "PreToolUse",
                "conversationId": "conv-guard-1",
                "cwd": str(root),
                "toolCall": {"name": tool_name, "args": args},
            },
            harness="antigravity",
            project_root=root,
            db_path=db,
        )
        assert out["decision"] == "deny"
        assert "nexus" in out["reason"].lower()

    engine_out = hook_cli.handle_hook_event(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "conv-guard-1",
            "cwd": str(root),
            "toolCall": {"name": "edit_file", "args": {"Path": str(root / "src" / "nexus" / "foo.py")}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert engine_out == {"decision": "allow"}


def test_post_tool_use_pending_read_overlay(adapter_env: dict[str, Path]) -> None:
    """`PostToolUse` overlays staged HITL content (modify/create/delete + line slicing) and returns `{}` when clean."""
    root = adapter_env["root"]
    db = adapter_env["db"]
    note = adapter_env["vault"] / "6. Engineering" / "Draft.md"
    note.write_text("line 1\nline 2\n", encoding="utf-8")

    # Clean file with no pending HITL transaction -> `{}`
    clean_res = hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": "conv-read-1",
            "toolCall": {"name": "read_file", "args": {"Path": str(note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert clean_res == {}

    # Stage a pending modification in hitl.db -> returns `overwriteResult` with line slice
    tx_id = hq.add_transaction(
        agent_name="External Agent",
        action_type="modify",
        target_file="Vault/6. Engineering/Draft.md",
        original_content="line 1\nline 2\n",
        proposed_content="alpha\nbeta\ngamma\ndelta",
        reasoning="Add staged lines",
    )
    sliced_res = hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": "conv-read-1",
            "toolCall": {
                "name": "read_file",
                "args": {"Path": str(note), "StartLine": 2, "EndLine": 3},
            },
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    overlay = sliced_res["overwriteResult"]
    assert f"Tx #{tx_id}" in overlay
    assert "Showing lines 2-3 of 4" in overlay
    assert "2: beta" in overlay and "3: gamma" in overlay
    assert "alpha" not in overlay

    # Stage a pending deletion -> returns deletion banner + prior content
    del_tx_id = hq.add_transaction(
        agent_name="External Agent",
        action_type="delete",
        target_file="Vault/6. Engineering/Draft.md",
        original_content="line 1\nline 2\n",
        proposed_content="",
        reasoning="Delete draft",
    )
    del_res = hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": "conv-read-1",
            "toolCall": {"name": "read_file", "args": {"Path": str(note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert f"STAGED FOR DELETION IN HITL QUEUE (Tx #{del_tx_id}" in del_res["overwriteResult"]
    assert "line 1" in del_res["overwriteResult"]


def test_instruction_guard_sync_and_hash_invalidation(adapter_env: dict[str, Path]) -> None:
    """Native `PostToolUse` reads satisfy `instruction_guard` on first write and invalidate when rules change."""
    root = adapter_env["root"]
    db = adapter_env["db"]
    sec_dir = adapter_env["vault"] / "6. Engineering"
    sec_instr = sec_dir / "Section Instructions.md"
    target_note = sec_dir / "Spec.md"

    sec_instr.write_text("# Section Rules\n- Keep specs concise.\n", encoding="utf-8")
    target_note.write_text(
        "---\ninstructions:\n  - Always cite exact file paths.\n---\n# Spec\nBody\n",
        encoding="utf-8",
    )

    conv_id = "conv-sync-1"
    # Before any read, write gate blocks
    blocked = ig.check_write_instruction_gate(
        "6. Engineering/Spec.md",
        working_base=target_note.read_text(encoding="utf-8"),
        target_text="Body",
        vault_path=adapter_env["vault"],
        scope_id=conv_id,
    )
    assert blocked is not None and "Write Blocked" in blocked

    # Reset and simulate native `PostToolUse` reads of both Section Instructions.md and Spec.md
    ig.clear_seen_instructions(conv_id)
    for path in (sec_instr, target_note):
        hook_cli.handle_hook_event(
            {
                "hookEventName": "PostToolUse",
                "conversationId": conv_id,
                "toolCall": {"name": "read_file", "args": {"Path": str(path)}},
            },
            harness="antigravity",
            project_root=root,
            db_path=db,
        )

    # First MCP write passes with zero retry!
    passed = ig.check_write_instruction_gate(
        "6. Engineering/Spec.md",
        working_base=target_note.read_text(encoding="utf-8"),
        target_text="Body",
        vault_path=adapter_env["vault"],
        scope_id=conv_id,
    )
    assert passed is None

    # Editing Section Instructions.md invalidates the content digest so the gate blocks again
    ig._SEEN_RULES.clear()
    sec_instr.write_text("# Section Rules\n- Keep specs concise.\n- New rule!\n", encoding="utf-8")
    reblocked = ig.check_write_instruction_gate(
        "6. Engineering/Spec.md",
        working_base=target_note.read_text(encoding="utf-8"),
        target_text="Body",
        vault_path=adapter_env["vault"],
        scope_id=conv_id,
    )
    assert reblocked is not None and "New rule!" in reblocked


def test_mcp_provenance_cursor_and_fallbacks(
    adapter_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`PreToolUse` MCP calls stamp real `conversation_id` + `External Agent` into `hitl.db` via FastMCP."""
    root = adapter_env["root"]
    db = adapter_env["db"]
    note = adapter_env["vault"] / "Note.md"
    note.write_text("Hello world\n", encoding="utf-8")

    # 1. `PreToolUse` on `call_mcp_tool` records active external session cursor
    pre_res = hook_cli.handle_hook_event(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "agy-conv-999",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"ServerName": "nexus_nexus", "ToolName": "modify_file", "Arguments": {}},
            },
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert pre_res == {"decision": "allow"}

    # Execute MCP `modify_file` -> stamps `agy-conv-999`, `external:antigravity`, `External Agent`
    asyncio.run(
        mcp.call_tool(
            "modify_file",
            {
                "file_path": "Note.md",
                "target": "Hello world",
                "replacement": "Hello Nexus",
                "reasoning": "Test external provenance",
            },
        )
    )
    pending = hq.get_pending_transactions()
    assert len(pending) == 1
    assert pending[0]["conversation_id"] == "agy-conv-999"
    assert pending[0]["agent_id"] == "external:antigravity"
    assert pending[0]["agent_role"] == "External Agent"

    # 2. `NEXUS_CONVERSATION_ID` env var overrides the cursor
    monkeypatch.setenv("NEXUS_CONVERSATION_ID", "env-override-1")
    asyncio.run(
        mcp.call_tool(
            "create_file",
            {
                "file_path": "0. Inbox/EnvCreated.md",
                "content": "# Created\n",
                "reasoning": "Test env override",
            },
        )
    )
    env_tx = hq.get_pending_for_file("Vault/0. Inbox/EnvCreated.md")
    assert env_tx is not None
    assert env_tx["conversation_id"] == "env-override-1"
    assert env_tx["agent_role"] == "External Agent"
    monkeypatch.delenv("NEXUS_CONVERSATION_ID", raising=False)

    # 3. Expired cursor falls back to `"mcp_session"` with `"External Agent"`
    with bridge._connect(db) as conn:
        conn.execute("UPDATE external_adapter_sessions SET updated_at = 0 WHERE adapter_key = 'active'")
    asyncio.run(
        mcp.call_tool(
            "create_file",
            {
                "file_path": "0. Inbox/FallbackCreated.md",
                "content": "# Fallback\n",
                "reasoning": "Test fallback",
            },
        )
    )
    fb_tx = hq.get_pending_for_file("Vault/0. Inbox/FallbackCreated.md")
    assert fb_tx is not None
    assert fb_tx["conversation_id"] == "mcp_session"
    assert fb_tx["agent_id"] == "external:mcp"
    assert fb_tx["agent_role"] == "External Agent"


def test_pre_invocation_debouncing_and_outcome_delivery(adapter_env: dict[str, Path]) -> None:
    """`PreInvocation` debounces on `invocationNum == 0` and injects undelivered `hitl_outcomes` once."""
    root = adapter_env["root"]
    db = adapter_env["db"]
    conv_id = "agy-outcomes-1"

    tx_id = hq.add_transaction(
        agent_name="External Agent",
        action_type="create",
        target_file="Vault/0. Inbox/Rejected.md",
        original_content=None,
        proposed_content="# Draft\n",
        reasoning="Test outcome delivery",
        conversation_id=conv_id,
        thread_id=conv_id,
        agent_id="external:antigravity",
        agent_role="External Agent",
    )
    hq.reject_transaction(tx_id, reason="Needs concrete examples.")

    # Mid-turn call (`invocationNum == 1`) must NOT inject or consume outcomes
    mid_turn = hook_cli.handle_hook_event(
        {
            "hookEventName": "PreInvocation",
            "conversationId": conv_id,
            "invocationNum": 1,
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert mid_turn == {}

    # Turn-start (`invocationNum == 0`) injects once and stamps delivered
    start_turn = hook_cli.handle_hook_event(
        {
            "hookEventName": "PreInvocation",
            "conversationId": conv_id,
            "invocationNum": 0,
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    msg = start_turn["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[HITL Outcomes Since Last Turn]" in msg
    assert f"Ticket #{tx_id} [REJECTED]" in msg
    assert "Needs concrete examples." in msg

    # Subsequent `invocationNum == 0` has nothing left to deliver
    second_turn = hook_cli.handle_hook_event(
        {
            "hookEventName": "PreInvocation",
            "conversationId": conv_id,
            "invocationNum": 0,
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert second_turn == {}


def test_hook_cli_cmd_subprocess_from_plugin_dir(adapter_env: dict[str, Path]) -> None:
    """Verify `hooks.json`'s Windows `cmd /c` command executes cleanly and outputs valid camelCase JSON."""
    repo_root = Path(__file__).resolve().parents[1]
    plugin_dir = repo_root / ".agents" / "plugins" / "nexus"
    hooks_cfg = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    cmd_template = hooks_cfg["nexus-external-adapter"]["PreToolUse"][0]["hooks"][0]["command"]

    full_cmd = f'{cmd_template} --project-root "{adapter_env["root"]}" --db-path "{adapter_env["db"]}"'
    payload = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "subproc-conv-1",
            "toolCall": {
                "name": "write_file",
                "args": {"Path": str(adapter_env["vault"] / "Blocked.md")},
            },
        }
    )

    # `shell=True` invokes `cmd.exe /c <command>` directly without `list2cmdline` mangling quoted paths.
    proc = subprocess.run(
        full_cmd,
        shell=True,
        cwd=str(plugin_dir),
        input=payload,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    parsed = json.loads(proc.stdout)
    assert parsed["decision"] == "deny"
    assert "Vault/Blocked.md" in parsed["reason"]


def test_external_agent_browser_capture_cache_and_cli_session_parity(
    adapter_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """External Agent MCP `read_browser_tabs` + `read_file('cache://...')` + `create_file` splice + CLI session fallback."""
    from unittest.mock import patch
    from nexus.core import conversation_cache as cc
    from nexus.shared_tools import browser_bridge

    root = adapter_env["root"]
    db = adapter_env["db"]
    conv_id = "agy-browser-conv-1"

    # 1. `PreToolUse` on MCP call records active External Agent cursor
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PreToolUse",
            "conversationId": conv_id,
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"ServerName": "nexus_nexus", "ToolName": "read_browser_tabs", "Arguments": {}},
            },
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )

    # Standalone CLI `get_active_conversation_id()` inherits the active External Agent cursor when env is unset
    monkeypatch.delenv("NEXUS_CONVERSATION_ID", raising=False)
    assert cc.get_active_conversation_id() == conv_id

    # 2. MCP `read_browser_tabs` caches DOM capture under External Agent's `conv_id`
    dispatch_reply = {
        "ok": True,
        "bridge_version": "1.4.0",
        "data": {
            "bridge_version": "1.4.0",
            "requested_count": 1,
            "succeeded_count": 1,
            "tabs": [
                {
                    "tab_id": 88,
                    "title": "Google Messages — Kanishk",
                    "url": "https://messages.google.com/web/conversations/k1",
                    "ok": True,
                    "char_count": 48,
                    "truncated": False,
                    "markdown": "**[Kanishk · 10:05 AM]:** Call me at 2 PM!",
                    "cache_delta": "initial",
                }
            ],
        },
    }
    with patch.object(browser_bridge, "_dispatch_browser_command", return_value=dispatch_reply):
        tab_out = asyncio.run(mcp.call_tool("read_browser_tabs", {"tab_ids": [88]}))
    assert "cache://tab/" in str(tab_out)
    cached = cc.get_capture(conv_id, "https://messages.google.com/web/conversations/k1")
    assert cached is not None
    cache_key = cached["cache_key"]

    # 3. MCP `read_file("cache://tab/...")` and `create_file` with `{{cache:...}}` splice work under External Agent scope
    read_out = asyncio.run(mcp.call_tool("read_file", {"file_path": cache_key}))
    assert "Call me at 2 PM!" in str(read_out)

    short_key = cache_key[len("cache://") :]
    asyncio.run(
        mcp.call_tool(
            "create_file",
            {
                "file_path": "0. Inbox/SMS - Kanishk.md",
                "content": f"# SMS Capture\n\n{{{{cache:{short_key}}}}}\n",
                "reasoning": "Archive captured Google Messages thread",
            },
        )
    )
    tx = hq.get_pending_for_file("Vault/0. Inbox/SMS - Kanishk.md")
    assert tx is not None
    assert tx["conversation_id"] == conv_id
    assert tx["agent_role"] == "External Agent"
    assert "Call me at 2 PM!" in (tx["proposed_content"] or "")


def test_external_agent_subagent_provenance_and_stdio_trace_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subagent spawns under an External Agent inherit `"External Agent"` provenance and `AgentTracer` stays off stdout under `NEXUS_STDIO_MCP=1`."""
    import io
    import sys
    from nexus.core.trace import AgentTracer

    # 1. `AgentTracer` writes to stderr (zero stdout pollution) when `NEXUS_STDIO_MCP=1`
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out_buf)
    monkeypatch.setattr(sys, "stderr", err_buf)
    monkeypatch.setenv("NEXUS_STDIO_MCP", "1")

    tracer = AgentTracer("Subagent #1 (ultralow)", color="magenta")
    tracer.info("Testing stdio MCP safety")
    assert out_buf.getvalue() == ""
    assert "Testing stdio MCP safety" in err_buf.getvalue()

    # 2. Subagent spawned under External Agent inherits `"External Agent"` provenance in `subagent.py`
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from nexus.agent.subagent import spawn_subagent

    observed_ctx: dict[str, object] = {}
    mock_llm = MagicMock()
    mock_bound = MagicMock()

    def _capture_ctx_invoke(*_args, **_kwargs):
        observed_ctx.update(hq.get_hitl_execution_context())
        return AIMessage(content="Done reading thread.")

    mock_bound.invoke.side_effect = _capture_ctx_invoke
    mock_llm.bind_tools.return_value = mock_bound
    monkeypatch.setattr("nexus.agent.subagent.get_chat_model", lambda **kwargs: mock_llm)
    monkeypatch.setattr("nexus.agent.subagent.get_active_turn_provider", lambda *a, **k: "gemini")
    monkeypatch.setattr("nexus.agent.subagent.hydrate_subagent_context_files", lambda *a, **k: ("", None))
    monkeypatch.setattr("nexus.agent.subagent.inject_master_instructions", lambda: "Master instructions")
    monkeypatch.setattr("nexus.agent.subagent.load_subagent_instructions", lambda: "Subagent instructions")

    tok = hq.set_hitl_execution_context(
        conversation_id="agy-sub-1",
        thread_id="agy-sub-1",
        agent_id="external:antigravity",
        agent_role="External Agent",
    )
    try:
        out = spawn_subagent.invoke({"task_prompt": "Summarize tab", "model_tier": "ultralow"})
        assert "Done reading thread." in out
        assert observed_ctx.get("conversation_id") == "agy-sub-1"
        assert str(observed_ctx.get("agent_id") or "").startswith("external:antigravity:subagent-")
        assert str(observed_ctx.get("agent_role") or "").startswith("External Agent (Subagent #")
    finally:
        hq.reset_hitl_execution_context(tok)


def test_external_adapter_on_read_section_injection_and_suppression(adapter_env: dict[str, Path]) -> None:
    """Native `PostToolUse` reads queue once-per-scope `Section Instructions.md` injection delivered on `PreInvocation`."""
    root = adapter_env["root"]
    db = adapter_env["db"]
    sec_dir = adapter_env["vault"] / "6. Engineering"
    sec_instr = sec_dir / "Section Instructions.md"
    spec_note = sec_dir / "Spec.md"

    sec_instr.write_text("# Eng Rules\n- Keep specs grounded.\n", encoding="utf-8")
    spec_note.write_text("# Spec\nBody\n", encoding="utf-8")

    # 1. `PostToolUse` read queues injection -> mid-turn `PreInvocation` (`invocationNum == 1`) injects once
    conv_id = "agy-sec-inj-1"
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": conv_id,
            "toolCall": {"name": "read_file", "args": {"Path": str(spec_note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    mid_turn = hook_cli.handle_hook_event(
        {"hookEventName": "PreInvocation", "conversationId": conv_id, "invocationNum": 1},
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert len(mid_turn.get("injectSteps", [])) == 1
    injected = mid_turn["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert bridge.AUTO_HYDRATED_SECTION_MARKER in injected
    assert "Keep specs grounded." in injected

    # Subsequent `PreInvocation` returns `{}` (never repeats)
    repeat = hook_cli.handle_hook_event(
        {"hookEventName": "PreInvocation", "conversationId": conv_id, "invocationNum": 2},
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert repeat == {}

    # Delivered injection also satisfies `instruction_guard` on the 1st MCP write!
    ig._SEEN_RULES.clear()
    passed = ig.check_write_instruction_gate(
        "6. Engineering/Spec.md",
        working_base=spec_note.read_text(encoding="utf-8"),
        target_text="Body",
        vault_path=adapter_env["vault"],
        scope_id=conv_id,
    )
    assert passed is None

    # 2. Hash invalidation (disk edit & HITL staged edit) re-triggers one fresh injection on next read
    sec_instr.write_text("# Eng Rules\n- Keep specs grounded.\n- Disk v2.\n", encoding="utf-8")
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": conv_id,
            "toolCall": {"name": "read_file", "args": {"Path": str(spec_note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    re_inj = hook_cli.handle_hook_event(
        {"hookEventName": "PreInvocation", "conversationId": conv_id, "invocationNum": 1},
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert "Disk v2." in re_inj["injectSteps"][0]["systemMessage"]["systemMessage"]

    hq.add_transaction(
        agent_name="External Agent",
        action_type="modify",
        target_file="Vault/6. Engineering/Section Instructions.md",
        original_content=sec_instr.read_text(encoding="utf-8"),
        proposed_content="# Eng Rules\n- HITL v3.\n",
        reasoning="Test HITL rule invalidation",
    )
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": conv_id,
            "toolCall": {"name": "read_file", "args": {"Path": str(spec_note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    hitl_inj = hook_cli.handle_hook_event(
        {"hookEventName": "PreInvocation", "conversationId": conv_id, "invocationNum": 1},
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert "HITL v3." in hitl_inj["injectSteps"][0]["systemMessage"]["systemMessage"]

    # 3. Parallel-batch suppression: reading full `Section Instructions.md` before `PreInvocation` suppresses injection
    conv_sup = "agy-sec-sup-1"
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": conv_sup,
            "toolCall": {"name": "read_file", "args": {"Path": str(spec_note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": conv_sup,
            "toolCall": {"name": "read_file", "args": {"Path": str(sec_instr)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    suppressed = hook_cli.handle_hook_event(
        {"hookEventName": "PreInvocation", "conversationId": conv_sup, "invocationNum": 1},
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    assert suppressed == {}

    # 4. Combined `invocationNum == 0` emits outcomes first, section injection second
    conv_both = "agy-sec-both-1"
    tx_id = hq.add_transaction(
        agent_name="External Agent",
        action_type="create",
        target_file="Vault/0. Inbox/BothTest.md",
        original_content=None,
        proposed_content="# Both\n",
        reasoning="Test combined PreInvocation",
        conversation_id=conv_both,
        thread_id=conv_both,
        agent_id="external:antigravity",
        agent_role="External Agent",
    )
    hq.reject_transaction(tx_id, reason="Fix formatting.")
    hook_cli.handle_hook_event(
        {
            "hookEventName": "PostToolUse",
            "conversationId": conv_both,
            "toolCall": {"name": "read_file", "args": {"Path": str(spec_note)}},
        },
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    both_res = hook_cli.handle_hook_event(
        {"hookEventName": "PreInvocation", "conversationId": conv_both, "invocationNum": 0},
        harness="antigravity",
        project_root=root,
        db_path=db,
    )
    steps = both_res["injectSteps"]
    assert len(steps) == 2
    assert "[HITL Outcomes Since Last Turn]" in steps[0]["systemMessage"]["systemMessage"]
    assert bridge.AUTO_HYDRATED_SECTION_MARKER in steps[1]["systemMessage"]["systemMessage"]

    # 5. Pure-stdlib invariant: `bridge.py` must never import framework packages
    import ast

    bridge_tree = ast.parse(Path(bridge.__file__).read_text(encoding="utf-8"))
    imported_modules: set[str] = set()
    for node in ast.walk(bridge_tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
    for mod in imported_modules:
        assert not mod.startswith(("nexus.core", "nexus.shared_tools", "langchain"))
