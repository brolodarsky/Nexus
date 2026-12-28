---
type: patch
---
### Fixed
- Replaced `python -m nexus.core.engine_constitution` shell-stdout IDE boot loading in `AGENTS.md` (and synced `README.md`) with parallel native `read_file` reads of `Vault/Master Instructions.md` and `Vault/Orchestrator Instructions.md` so `<10 KB` IDE `run_command` middle-truncation no longer clips `Master` §§3–6 and `Orchestrator` §§1–2 (`Real-Time State Sync`).

### Changed
- Documented explicit RTSS + recommended next-step task queueing and `<10 KB` MCP/shell inline output ceilings (`read_browser_tabs`, `fetch_emails`, `read_file("cache://...")`) in `AGENTS.md`.
