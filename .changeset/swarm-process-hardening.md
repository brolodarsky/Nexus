---
type: minor
---

Harden the general Nexus agent swarm verification process based on the run `3454a6c4` post-mortem:
- Generalize `read_file` and `get_directory_structure("logs")` to allow strictly read-only inspection of non-sensitive files under `logs/` (docs, text, logs, images) while denying live DBs, WAL/SHM sidecars, locks, dotfiles, and `telegram_state.json`, and pointing audio/video media files to `transcribe_media`/`extract_media_audio`.
- Add `src/nexus/core/image_attachments.py` providing process-scoped nonce-authenticated image markers, Pillow EXIF-transposed `<=1600px` JPEG encoding (`<=25 MB` source cap), 4-image-capped multimodal `HumanMessage` delivery for both the Orchestrator (`traced_tool_node`) and subagents (`spawn_subagent`, including `context_files`), and a zero-image visual-claim warning guard.
- Enforce `NEXUS_READ_FILE_EXPLICIT_MAX_CHARS` (default `24,000`) on explicit `end_line` reads across Markdown, Office/logs extractions, HITL overlays, and `cache://` captures—including wide single-row clamping—so wide spreadsheet rows cannot bypass context ceilings.
- Track tab IDs opened via `open_browser_tabs` and refuse `read_browser_tabs(navigate_url=...)` on pre-existing user tabs unless `allow_user_tab_navigation=True` is explicitly passed.
- Update `Vault/Orchestrator Instructions.md` and `Vault/Subagent Instructions.md` with delegate-without-pre-reading, neutral extractive prompts, local visual evidence, browser tab ownership, and mandatory `Not Verified / Capability Gaps` return rules.
