---
type: minor
---
### Added
- Pillar 4 deterministic once-per-scope on-read `Section Instructions.md` auto-injection (`collect_on_read_section_instructions` + `AUTO_HYDRATED_SECTION_MARKER`) in `src/nexus/core/instruction_guard.py`, wired into `read_vault_file_with_hitl_overlay` (`src/nexus/shared_tools/shared.py`) for Markdown/text, HITL-staged, and PDF reads inside governed Vault sections.
- Pure-stdlib external adapter parity (`external_section_injections` table, `_find_ancestor_section_instructions_stdlib`, and `consume_undelivered_section_injections`) in `src/nexus/adapters/bridge.py`, drained on any `PreInvocation` in `src/nexus/adapters/hook_cli.py` so native IDE reads automatically surface unread governing `Section Instructions.md` files before the next model call.
- Unit tests covering nested outermost-to-innermost injection, parallel-batch deduplication and write gating, disk/HITL hash invalidation, binary/PDF and HITL-staged read triggers, parallel-batch suppression, combined `PreInvocation` delivery, and AST-verified pure-stdlib isolation across `tests/test_instruction_guard.py` and `tests/test_external_agent_adapter.py`.

### Changed
- Updated `read_file` tool docstring (`src/nexus/shared_tools/shared.py`) and `README.md` to document Pillar 4 on-read `Section Instructions.md` auto-injection across both in-process `NexusAgent` and external IDE/CLI harnesses.
