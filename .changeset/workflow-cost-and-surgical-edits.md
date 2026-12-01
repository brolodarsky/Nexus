---
type: minor
---
### Added
- Added provider-independent `"ultralow"` capability tier (`NEXUS_MODEL_ULTRALOW`, defaulting to `claude-haiku-5-5` with automatic API-key fallback across Anthropic, OpenAI, and Gemini) in `src/nexus/core/config.py`, `constants.py`, `cost.py`, and `src/nexus/agent/subagent.py` so the Orchestrator can opt into ~$0.10/$0.50 workers for high-volume email, webpage, and tab summarization while keeping `"low"` as the safe subagent default.
- Extended `@tool modify_file` (`src/nexus/shared_tools/shared.py`, `vault_reader.py`) with atomic multi-hunk `edits=[{"target", "replacement"}, ...]`, disambiguated hierarchical `section_heading="# Parent > ## Child"` (`section_mode="append" | "replace"`), and deterministic `[[Wiki-Link]]` verification warnings on staged writes (`modify_file` & `create_file`).
- Added `:1-60`, `:head:N`, and `:tail:N` (including combined `:1-60,tail:40`) line-slice syntax to `spawn_subagent(context_files=[...])`, SHA-256 short-circuiting for redundant full-file `read_file` calls on already pre-hydrated notes, single-file `L<n>` line-grep support in `search_vault` / `vault_reader.search_within`, and lean Vault-only subagent capability profiles (`vault_readonly` with 4 tools, `vault_drafter` with 8 tools).
- Completed Roadmap `C5` unbounded `read_file` protection (`nexus_read_file_default_max_lines = 250`, `nexus_read_file_default_max_chars = 14_000` across both disk and HITL-staged overlays), surfacing YAML frontmatter `[Description: ...]` on unbounded reads and appending a compact line-numbered `[Section Outline]` footer whenever truncated.

### Changed
- Replaced the hair-trigger `>2` file-read and `>1` file-mutation subagent triggers in `Vault/Orchestrator Instructions.md` (and removed the vestigial `>2-file` directive from `read_file`'s docstring) so focused few-note Vault workflows stay inside the Orchestrator's warm KV-cached context window while complex multi-note/external sweeps use single-wave subagents.
- Scoped automatic `Section Instructions.md` discovery in `spawn_subagent` strictly to drafter profiles (`drafter`, `vault_drafter`) so read-only lookup and extraction workers avoid unneeded governance prompt bloat.

### Fixed
- Fixed `_apply_surgical_replacement` in `src/nexus/shared_tools/shared.py` silently duplicating edits across all matching substrings when `target` appeared multiple times in a note; `modify_file` now fails fast with exact 1-indexed line numbers and enclosing `Parent > Child` heading paths.
- Fixed `check_write_instruction_gate` false-blocking stacked `modify_file` calls after an agent renamed an inline-governed heading in an earlier edit on the same note or targeted a later identically named section via `section_heading`.
