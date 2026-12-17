---
type: patch
---
### Changed
- Capped `spawn_seeded_conversation()` (`src/nexus/core/chat_branching.py`) `target_section` directory snapshots to `max_depth=2` and `max_files_per_dir=15` via an opt-in tail-preserving file cap in `get_directory_tree()` (`src/nexus/shared_tools/vault_reader.py`), preventing 10K+ char historical `Archive/` and `Saved Job Listings/` dumps in seeded `branch_context` messages.
- Unified `read_browser_tabs` / `read_tabs` / `BrowserReadRequest` default `max_chars` to `35000` across `src/nexus/shared_tools/shared.py`, `src/nexus/shared_tools/browser_bridge.py`, and `src/nexus/api/routers/browser.py` so 30K-char job feeds capture in one pass without truncation retry turns.
