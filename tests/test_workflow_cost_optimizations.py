"""
test_workflow_cost_optimizations.py — Unit tests for workflow cost & accuracy optimizations:
  1. Provider-independent `"ultralow"` tier routing (`config.py`, `constants.py`, `cost.py`, `subagent.py`).
  2. Fail-fast duplicate `target` ambiguity guard in `modify_file` (`_apply_surgical_replacement_checked`).
  3. Multi-hunk `edits=[...]` atomic patching in `modify_file`.
  4. Hierarchical `section_heading` (`append` & `replace`) with duplicate-heading disambiguation.
  5. Deterministic `[[Wiki-Link]]` verification warning on staged writes (`modify_file` & `create_file`).
  6. Single-file line-numbered `search_vault` grep (`vault_reader.search_within`).
  7. Line-sliced `context_files` (`path.md:1-10,tail:5`) and duplicate full-file `read_file` short-circuiting.
  8. Lean `vault_readonly` (4 tools) and `vault_drafter` (8 tools) subagent capability profiles.
"""
import os
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from langchain_core.messages import AIMessage, HumanMessage
import pytest

from nexus.agent import runtime as runtime_mod, subagent as subagent_mod
from nexus.core import chats_db, hitl_queue as hq
from nexus.core.constants import resolve_model_config
from nexus.core.cost import calculate_token_cost, resolve_model_pricing
from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context
from nexus.core.instruction_guard import clear_seen_instructions
from nexus.core.trace import reset_trace_thread_id, set_trace_thread_id
from nexus.shared_tools import shared as shared_mod, vault_reader


@pytest.fixture
def isolated_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Create an isolated temporary Vault + SQLite HITL/chats environment."""
    vault_dir = tmp_path / "Vault"
    vault_dir.mkdir(parents=True, exist_ok=True)
    hitl_db = tmp_path / "hitl.db"
    chats_path = tmp_path / "chats.db"

    monkeypatch.setattr(vault_reader, "VAULT_PATH", vault_dir)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", vault_dir)
    monkeypatch.setattr(hq, "DB_PATH", hitl_db)
    monkeypatch.setattr(chats_db, "DB_PATH", chats_path)

    hq.init_db()
    chats_db.init_db()
    clear_seen_instructions()
    try:
        yield {"vault": vault_dir, "hitl_db": hitl_db, "chats_db": chats_path}
    finally:
        clear_seen_instructions()


def _write(vault_dir: Path, rel: str, content: str) -> Path:
    """Helper writing UTF-8 Markdown into the isolated test Vault."""
    fp = vault_dir / rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(content, encoding="utf-8")
    return fp


def test_ultralow_tier_resolves_independently_of_parent_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify `ultralow` routes to `NEXUS_MODEL_ULTRALOW` across providers while falling back cleanly if keys are absent."""
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-key")
    monkeypatch.setenv("OPENAI_API_KEY", "oa-key")
    monkeypatch.setenv("NEXUS_MODEL_ULTRALOW", "claude-haiku-5-5")

    cfg = resolve_model_config("ultralow")
    assert cfg["tier"] == "ultralow"
    assert cfg["provider"] == "anthropic"
    assert cfg["model_name"] == "claude-haiku-5-5"
    assert cfg["label"] == "Ultra-Low · claude-haiku-5-5"

    # Explicit provider prefix (`openai:ultralow`) overrides default ultralow provider
    oa_cfg = resolve_model_config("openai:ultralow")
    assert oa_cfg["tier"] == "ultralow"
    assert oa_cfg["provider"] == "openai"
    assert oa_cfg["model_name"] == "gpt-6-luna"

    # Pricing fallback resolves ultralow to Haiku 5.5 rates ($0.10 / $0.01 / $0.50 <= 100k)
    rates = resolve_model_pricing(tier="ultralow", input_tokens=20_000)
    assert rates == {"input": 0.10, "cached": 0.01, "output": 0.50}
    assert calculate_token_cost(100_000, 10_000, cached_tokens=50_000, tier="ultralow") == pytest.approx(0.0105)

    # When ANTHROPIC_API_KEY is absent, ultralow falls back to OpenAI Luna -> Gemini Flash-Lite
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setattr("nexus.core.constants.ANTHROPIC_API_KEY", None)
    fb_oa = resolve_model_config("ultralow")
    assert fb_oa["provider"] == "openai"
    assert fb_oa["model_name"] == "gpt-6-luna"

    # Verify spawn_subagent(model_tier="ultralow") ignores Gemini parent provider lock and uses Anthropic Haiku 5.5
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-key")
    captured_models: list[tuple[str, str]] = []
    runtime_mod.set_active_turn_provider("gemini", thread_id="conv-ul")
    monkeypatch.setattr(subagent_mod, "get_chat_model", lambda tier=None, temperature=0.0: MagicMock())
    monkeypatch.setattr(
        subagent_mod,
        "_invoke_llm_with_resilience",
        lambda **kw: (captured_models.append((kw["tier"], kw["model_name"])) or AIMessage(content="Summarized.")),
    )
    tok = set_hitl_execution_context(conversation_id="conv-ul", thread_id="conv-ul")
    try:
        out = subagent_mod.spawn_subagent.invoke(
            {"task_prompt": "Summarize email batch.", "model_tier": "ultralow"}
        )
        assert out == "Summarized."
        assert captured_models == [("ultralow", "claude-haiku-5-5")]
    finally:
        reset_hitl_execution_context(tok)
        runtime_mod.reset_subagent_counter("conv-ul")


def test_modify_file_duplicate_target_guard_multi_hunk_and_section_modes(
    isolated_vault: dict[str, Path],
) -> None:
    """Verify ambiguity rejection, multi-hunk `edits`, hierarchical `section_heading`, and Wiki-Link checks."""
    vault = isolated_vault["vault"]
    _write(vault, "Tasks.md", "# Tasks\n- Master item\n")
    doc = (
        "# Today (Monday, Nov 30)\n"
        "*Active daily checklist.*\n\n"
        "## Tasks\n"
        "- [ ] Item A\n\n"
        "## Protocols\n"
        "- [ ] CBT Thought Record\n\n"
        "# Backlog\n\n"
        "## Tasks\n"
        "- [ ] Item A\n"
    )
    _write(vault, "Gameplan.md", doc)

    tok = set_hitl_execution_context(conversation_id="conv-m", thread_id="conv-m")
    try:
        shared_mod.read_file.invoke({"file_path": "Gameplan.md"})

        # 1. Duplicate `target` ("- [ ] Item A" appears under both `# Today > ## Tasks` and `# Backlog > ## Tasks`) fails fast!
        ambig_res = shared_mod.modify_file.invoke(
            {
                "file_path": "Gameplan.md",
                "target": "- [ ] Item A",
                "replacement": "- [x] Item A",
                "reasoning": "Checkoff",
            }
        )
        assert ambig_res.startswith("Error: Ambiguous `target` matched 2 locations")
        assert "`# Today (Monday, Nov 30) > ## Tasks`" in ambig_res
        assert "`# Backlog > ## Tasks`" in ambig_res
        assert hq.get_pending_transactions() == []

        # 2. Ambiguous bare `section_heading="## Tasks"` also fails fast instead of duplicating into both sections!
        ambig_sec = shared_mod.modify_file.invoke(
            {
                "file_path": "Gameplan.md",
                "section_heading": "## Tasks",
                "section_mode": "append",
                "replacement": "- [ ] New Priority",
                "reasoning": "Append task",
            }
        )
        assert ambig_sec.startswith("Error: Ambiguous `section_heading='## Tasks'` matched 2 sections")
        assert hq.get_pending_transactions() == []

        # 3. Hierarchical `section_heading="# Today (Monday, Nov 30) > ## Tasks"` appends cleanly ONLY to the first section!
        ok_append = shared_mod.modify_file.invoke(
            {
                "file_path": "Gameplan.md",
                "section_heading": "# Today (Monday, Nov 30) > ## Tasks",
                "section_mode": "append",
                "replacement": "- [ ] Reply to Andy (see [[Tasks]] and [[Missing Note]])",
                "reasoning": "Disambiguated append",
            }
        )
        assert "✅ Surgical modification staged to HITL queue" in ok_append
        # Valid `[[Tasks]]` is NOT flagged, while nonexistent `[[Missing Note]]` surfaces a deterministic warning!
        assert "[[Tasks]]" not in ok_append
        assert "[[Missing Note]]" in ok_append

        staged_after_append = hq.get_pending_for_file("Vault/Gameplan.md")["proposed_content"]
        assert staged_after_append.count("Reply to Andy") == 1
        assert "## Tasks\n- [ ] Item A\n- [ ] Reply to Andy" in staged_after_append

        # 4. Multi-hunk `edits=[...]` patches multiple non-adjacent blocks in a single call!
        ok_batch = shared_mod.modify_file.invoke(
            {
                "file_path": "Gameplan.md",
                "edits": [
                    {"target": "# Today (Monday, Nov 30)", "replacement": "# Today (Tuesday, Dec 1)"},
                    {"target": "- [ ] CBT Thought Record", "replacement": "- [ ] CBT Achievements List"},
                ],
                "reasoning": "Atomic multi-hunk update",
            }
        )
        assert "(2 hunks)" in ok_batch
        staged_after_batch = hq.get_pending_for_file("Vault/Gameplan.md")["proposed_content"]
        assert "# Today (Tuesday, Dec 1)" in staged_after_batch
        assert "- [ ] CBT Achievements List" in staged_after_batch

        # 5. `section_mode="replace"` preserves heading + inline `*Active daily checklist.*` rule when body omits heading!
        ok_replace = shared_mod.modify_file.invoke(
            {
                "file_path": "Gameplan.md",
                "section_heading": "# Backlog > ## Tasks",
                "section_mode": "replace",
                "replacement": "- [ ] Fresh backlog item",
                "reasoning": "Replace backlog tasks",
            }
        )
        assert "✅ Surgical modification" in ok_replace
        final_staged = hq.get_pending_for_file("Vault/Gameplan.md")["proposed_content"]
        assert "# Backlog\n\n## Tasks\n\n- [ ] Fresh backlog item" in final_staged
    finally:
        reset_hitl_execution_context(tok)


def test_modify_file_rejects_mixed_edit_modes(isolated_vault: dict[str, Path]) -> None:
    """Reject mixed `modify_file` modes (run 5e8ba4b5 / Tx #2147 regression) while tolerating empty defaults."""
    vault = isolated_vault["vault"]
    original_tasks = (
        "# Priority: High\n"
        "## One-Offs\n\n"
        "- **Frier Levitt:** details\n"
        "- **Other Task:** keep me\n"
    )
    tasks_path = _write(vault, "Tasks.md", original_tasks)

    tok = set_hitl_execution_context(conversation_id="conv-mix", thread_id="conv-mix")
    try:
        shared_mod.read_file.invoke({"file_path": "Tasks.md"})

        # 1. Exact run 5e8ba4b5 repro: `section_heading` + `section_mode="replace"` + `target` + `replacement`
        repro_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "section_heading": "# Priority: High > ## One-Offs",
                "section_mode": "replace",
                "target": "- **Frier Levitt:**",
                "replacement": "- **Get 2 New Car Key Copies:** details\n- **Frier Levitt:**",
                "reasoning": "Add car key task",
            }
        )
        assert repro_err.startswith("Error: Cannot combine `section_heading` with `target`")
        assert hq.get_pending_transactions() == []
        assert tasks_path.read_text(encoding="utf-8") == original_tasks

        # 2. `section_heading` + `section_mode="append"` + `target`
        append_mix_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "section_heading": "# Priority: High > ## One-Offs",
                "section_mode": "append",
                "target": "- **Frier Levitt:**",
                "replacement": "- **New:** item",
                "reasoning": "Mixed append + target",
            }
        )
        assert append_mix_err.startswith("Error: Cannot combine `section_heading` with `target`")
        assert hq.get_pending_transactions() == []

        # 3. `section_heading` + `section_mode="replace"` + `edits=[...]`
        sec_edits_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "section_heading": "# Priority: High > ## One-Offs",
                "section_mode": "replace",
                "edits": [{"target": "- **Other Task:** keep me", "replacement": "- **Other Task:** updated"}],
                "reasoning": "Mixed section + edits",
            }
        )
        assert sec_edits_err.startswith("Error: Cannot combine `section_heading` with `edits`")
        assert hq.get_pending_transactions() == []

        # 4. `edits=[...]` combined with top-level `target` or top-level `replacement`
        edits_target_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "edits": [{"target": "- **Other Task:** keep me", "replacement": "- **Other Task:** updated"}],
                "target": "- **Frier Levitt:**",
                "reasoning": "Mixed edits + target",
            }
        )
        assert edits_target_err.startswith("Error: Cannot combine `edits` with top-level `target` or `replacement`")

        edits_repl_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "edits": [{"target": "- **Other Task:** keep me", "replacement": "- **Other Task:** updated"}],
                "replacement": "extra",
                "reasoning": "Mixed edits + replacement",
            }
        )
        assert edits_repl_err.startswith("Error: Cannot combine `edits` with top-level `target` or `replacement`")
        assert hq.get_pending_transactions() == []

        # 5. `section_mode` without `section_heading` (both with `target`+`replacement` and alone)
        mode_with_target_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "section_mode": "replace",
                "target": "- **Frier Levitt:**",
                "replacement": "- **Frier Levitt:** updated",
                "reasoning": "Dangling section_mode with target",
            }
        )
        assert mode_with_target_err.startswith("Error: `section_mode` can only be used together with `section_heading`")

        mode_alone_err = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "section_mode": "replace",
                "reasoning": "Dangling section_mode alone",
            }
        )
        assert mode_alone_err.startswith("Error: `section_mode` can only be used together with `section_heading`")
        assert hq.get_pending_transactions() == []
        assert tasks_path.read_text(encoding="utf-8") == original_tasks

        # 6. Empty-default tolerance: valid `target` + `replacement` with `section_heading=""` and `edits=[]` succeeds cleanly
        ok_res = shared_mod.modify_file.invoke(
            {
                "file_path": "Tasks.md",
                "target": "- **Frier Levitt:**",
                "replacement": "- **Get 2 New Car Key Copies:** details\n- **Frier Levitt:**",
                "section_heading": "",
                "edits": [],
                "reasoning": "Clean surgical prepend with empty defaults",
            }
        )
        assert "✅ Surgical modification staged to HITL queue" in ok_res
        staged = hq.get_pending_for_file("Vault/Tasks.md")["proposed_content"]
        assert "- **Get 2 New Car Key Copies:** details" in staged
        assert "- **Other Task:** keep me" in staged
    finally:
        reset_hitl_execution_context(tok)


def test_single_file_search_context_slicing_dedup_read_and_lean_profiles(
    isolated_vault: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify single-note `search_vault`, `context_files` line slicing, duplicate read short-circuit, and Vault profiles."""
    vault = isolated_vault["vault"]
    log_lines = [
        "---",
        "instructions:",
        "  - Append entries chronologically.",
        "---",
        "# Psych Log",
    ] + [f"Line {i}: entryalpha" if i in (8, 48) else f"Line {i}: filler" for i in range(6, 51)]
    _write(vault, "2. Health/Log.md", "\n".join(log_lines) + "\n")
    _write(vault, "Short.md", "# Short\nBody text here.\n")

    # 1. Single-file `search_vault` returns exact `L<n>` line numbers instead of failing with "not a directory"
    grep_out = shared_mod.search_vault.invoke({"keyword": "entryalpha", "path": "2. Health/Log.md"})
    assert "Found 'entryalpha' on 2 line(s) in '2. Health/Log.md':" in grep_out
    assert "- L8:" in grep_out
    assert "- L48:" in grep_out

    # 2. `context_files` slice syntax (`2. Health/Log.md:1-10,tail:5`) hydrates only the requested spans + context banner
    digests: dict[str, tuple[str, int]] = {}
    hydrated, err = shared_mod.hydrate_subagent_context_files(
        ["2. Health/Log.md:1-10,tail:5", "Short.md"],
        auto_discover_section_instructions=False,
        out_full_digests=digests,
    )
    assert err is None
    assert hydrated is not None
    assert "*(slice `1-10,tail:5`)*" in hydrated
    assert "Line 8: entryalpha" in hydrated
    assert "Line 48: entryalpha" in hydrated
    assert "Line 25: filler" not in hydrated
    # Sliced file is NOT marked as full-digest, whereas unsliced `Short.md` IS recorded for duplicate-read short-circuiting
    assert "2. health/log.md" not in digests
    assert "short.md" in digests

    # 3. Inside the subagent digest context, full `read_file("Short.md")` short-circuits, while sliced `Log.md` reads normally!
    tok = shared_mod.set_prehydrated_subagent_digests(digests)
    try:
        dup_read = shared_mod.read_file.invoke({"file_path": "Short.md"})
        assert dup_read.startswith("[Already pre-hydrated verbatim in `# Pre-Hydrated Disk Context` above")
        full_log_read = shared_mod.read_file.invoke({"file_path": "2. Health/Log.md", "start_line": 20, "end_line": 26})
        assert "Line 25: filler" in full_log_read
    finally:
        shared_mod.reset_prehydrated_subagent_digests(tok)

    # 4. Lean Vault capability profiles bind strictly 4 (`vault_readonly`) and 8 (`vault_drafter`) Vault tools
    prof_ro, tools_ro = runtime_mod.resolve_subagent_tools("vault_readonly")
    assert prof_ro == "vault_readonly"
    assert [t.name for t in tools_ro] == [
        "read_file",
        "get_directory_structure",
        "search_vault",
        "get_recent_modifications",
    ]

    prof_dr, tools_dr = runtime_mod.resolve_subagent_tools("vault_drafter")
    assert prof_dr == "vault_drafter"
    assert len(tools_dr) == 8
    assert {"modify_file", "create_file", "move_file", "delete_file"} <= {t.name for t in tools_dr}


def test_unbounded_read_file_default_cap_description_and_section_outline(
    isolated_vault: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify unbounded `read_file` caps lines/chars, surfaces frontmatter `description:`, and appends `[Section Outline]`."""
    vault = isolated_vault["vault"]
    monkeypatch.setenv("NEXUS_READ_FILE_DEFAULT_MAX_LINES", "25")
    monkeypatch.setenv("NEXUS_READ_FILE_DEFAULT_MAX_CHARS", "3000")

    short_note = (
        "---\n"
        "description: Concise daily status note for testing.\n"
        "---\n"
        "# Short Note\n"
        "Just a few lines.\n"
    )
    _write(vault, "ShortDesc.md", short_note)

    large_lines = [
        "---",
        "description: Master interview question bank across systems and behavioral rounds.",
        "---",
        "# Interview Bank",
        "## Systems Design",
    ] + [f"- Systems prompt #{i}" for i in range(1, 26)] + [
        "## Behavioral Stories",
    ] + [f"- Behavioral story #{i}" for i in range(1, 26)]
    _write(vault, "LargeBank.md", "\n".join(large_lines) + "\n")

    # 1. Untruncated unbounded read surfaces `[Description: ...]` without truncation footer
    short_out = shared_mod.read_file.invoke({"file_path": "ShortDesc.md"})
    assert "[Description: Concise daily status note for testing.]" in short_out
    assert "[Truncated:" not in short_out

    # 2. Bounded slice omits unbounded description banner (keeps slice output lean)
    short_slice = shared_mod.read_file.invoke({"file_path": "ShortDesc.md", "start_line": 4, "end_line": 5})
    assert "[Description:" not in short_slice

    # 3. Unbounded read on a large file (both `end_line=None` and `start_line=1, end_line=None`) truncates & appends outline
    large_out = shared_mod.read_file.invoke({"file_path": "LargeBank.md"})
    assert "[Description: Master interview question bank across systems and behavioral rounds.]" in large_out
    assert "[Truncated: showing lines 1–25 of 56" in large_out
    assert "[Section Outline]:" in large_out
    assert "`## Behavioral Stories` (L31–56)" in large_out
    assert "- Behavioral story #1" not in large_out

    large_open_end = shared_mod.read_file.invoke({"file_path": "LargeBank.md", "start_line": 1})
    assert "[Truncated: showing lines 1–25 of 56" in large_open_end
    assert "[Description: Master interview question bank across systems and behavioral rounds.]" in large_open_end

    # 4. Explicit bounded read (`start_line=31, end_line=56`) reads the requested section completely without truncation
    bounded_out = shared_mod.read_file.invoke({"file_path": "LargeBank.md", "start_line": 31, "end_line": 56})
    assert "[Truncated:" not in bounded_out
    assert "- Behavioral story #25" in bounded_out

    # 5. Pending HITL-staged large file also enforces default cap + description + heading outline
    tok = set_hitl_execution_context(conversation_id="conv-cap", thread_id="conv-cap")
    try:
        hq.add_transaction(
            agent_name="nexus_agent",
            action_type="create",
            target_file="Vault/StagedLarge.md",
            proposed_content="\n".join(large_lines) + "\n",
            original_content=None,
            reasoning="Test staged large cap",
        )
        staged_out = shared_mod.read_file.invoke({"file_path": "StagedLarge.md"})
        assert "[Description: Master interview question bank across systems and behavioral rounds.]" in staged_out
        assert "[Truncated: showing lines 1–25 of 56" in staged_out
        assert "`## Behavioral Stories` (L31–56)" in staged_out
    finally:
        reset_hitl_execution_context(tok)

    # 6. Explicit `hydrate_subagent_context_files(["LargeBank.md"])` bypasses default cap so pre-hydrated files stay complete
    hydrated, err = shared_mod.hydrate_subagent_context_files(
        ["LargeBank.md"], auto_discover_section_instructions=False
    )
    assert err is None and hydrated is not None
    assert "[Truncated:" not in hydrated
    assert "- Behavioral story #25" in hydrated


def test_spawn_subagent_appends_new_captures_footer_only_when_captures_added(
    isolated_vault: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `spawn_subagent` appends newly created `cache://` handles on both normal and budget-cap returns."""
    from langchain_core.messages import ToolMessage
    from nexus.core import conversation_cache

    convo_id = "conv-cap-footer"
    conversation_cache.put_capture(
        conversation_id=convo_id,
        source_type="web",
        title="Preexisting Page",
        content="already cached",
        source_url="https://example.com/old",
        cache_key="cache://web/preexisting",
    )

    monkeypatch.setattr(subagent_mod, "get_chat_model", lambda tier=None, temperature=0.0: MagicMock())
    runtime_mod.set_active_turn_provider("gemini", thread_id=convo_id)
    tok = set_hitl_execution_context(conversation_id=convo_id, thread_id=convo_id)
    try:
        # Case A: No new captures written -> exact LLM text returned with zero footer noise
        monkeypatch.setattr(
            subagent_mod,
            "_invoke_llm_with_resilience",
            lambda **_kw: AIMessage(content="Done."),
        )
        out_a = subagent_mod.spawn_subagent.invoke({"task_prompt": "Quick check.", "model_tier": "low"})
        assert out_a == "Done."

        # Case B: Subagent tool writes `cache://email/msg_intro` -> footer surfaces only the new handle
        turns_b = {"count": 0}

        def fake_llm_b(**_kw):
            turns_b["count"] += 1
            if turns_b["count"] == 1:
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "fetch_emails", "args": {"message_ids": ["msg_intro"]}, "id": "tc_b1"}],
                )
            return AIMessage(content="Triaged.")

        def fake_tool_b(_tool_node, _state, timeout_seconds=None):
            conversation_cache.put_capture(
                conversation_id=convo_id,
                source_type="email",
                title="Andy Intro",
                content="CC Jon Levitt",
                cache_key="cache://email/msg_intro",
            )
            return {"messages": [ToolMessage(content="ok", name="fetch_emails", tool_call_id="tc_b1")]}

        monkeypatch.setattr(subagent_mod, "_invoke_llm_with_resilience", fake_llm_b)
        monkeypatch.setattr(subagent_mod, "_invoke_tool_node_resilient", fake_tool_b)
        out_b = subagent_mod.spawn_subagent.invoke({"task_prompt": "Sweep inbox.", "model_tier": "low"})
        assert out_b.startswith("Triaged.\n\n[New captures cached in this conversation: ")
        assert "cache://email/msg_intro (13 chars)" in out_b
        assert "cache://web/preexisting" not in out_b

        # Case C: Budget-cap synthesis (`max_turns=2`) also appends newly created captures
        monkeypatch.setattr(subagent_mod.settings, "subagent_max_turns", 2)
        turns_c = {"count": 0}

        def fake_llm_c(**kw):
            turns_c["count"] += 1
            msgs = kw["messages"]
            if msgs and isinstance(msgs[-1], ToolMessage) and "do not call any more tools" in str(msgs[-1].content).lower():
                return AIMessage(content="Budget cap summary.")
            return AIMessage(
                content="",
                tool_calls=[{"name": "fetch_emails", "args": {"message_ids": ["msg_cap"]}, "id": f"tc_c{turns_c['count']}"}],
            )

        def fake_tool_c(_tool_node, _state, timeout_seconds=None):
            conversation_cache.put_capture(
                conversation_id=convo_id,
                source_type="email",
                title="Cap Email",
                content="Body text",
                cache_key="cache://email/msg_cap",
            )
            return {"messages": [ToolMessage(content="ok", name="fetch_emails", tool_call_id="tc_c1")]}

        monkeypatch.setattr(subagent_mod, "_invoke_llm_with_resilience", fake_llm_c)
        monkeypatch.setattr(subagent_mod, "_invoke_tool_node_resilient", fake_tool_c)
        out_c = subagent_mod.spawn_subagent.invoke({"task_prompt": "Hit cap.", "model_tier": "low"})
        assert out_c.startswith("Budget cap summary.\n\n[New captures cached in this conversation: ")
        assert "cache://email/msg_cap (9 chars)" in out_c
        assert "cache://email/msg_intro" not in out_c
        assert "cache://web/preexisting" not in out_c
    finally:
        reset_hitl_execution_context(tok)
        runtime_mod.reset_subagent_counter(convo_id)
