---
type: patch
---
### Added
- Added pure-stdlib zero-drop `stdio` hot-reload supervisor (`src/nexus/mcp/supervisor.py`) that proxies JSON-RPC frames to `nexus.mcp.server --worker`, monitors `.py`/`.js`/`.json` mtimes under `src/nexus/`, performs transactional candidate `initialize` handshakes while idle with rollback on boot failure, upgrades `listChanged: true`, emits `notifications/tools/list_changed` and `notifications/resources/list_changed`, and recovers cleanly from unexpected worker exits with `-32603` error replies.
### Changed
- Updated `src/nexus/mcp/server.py` (`--worker` / `--no-reload` flags, automatic supervisor delegation on top-level `stdio` launches), `.agents/plugins/nexus/mcp_config.json` (launch `python -m nexus.mcp.supervisor`), `.agents/plugins/nexus/README.md`, and `README.md`.
