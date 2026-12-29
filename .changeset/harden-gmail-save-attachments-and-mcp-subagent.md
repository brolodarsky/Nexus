---
type: patch
---
### Security
- Added code-level MIME, extension, and size-cap enforcement (`_classify_attachment_for_save`) to `src/nexus/shared_tools/gmail_engine.py` before staging attachments to disk under `logs/email_attachments/<id>/`. Hard-blocks dangerous executable, script, HTML, SVG, macro-enabled Office, and archive formats (even with spoofed MIME headers, trailing Windows dots, or double extensions), caps safe raster images (`image/jpeg`, `image/png`, `image/webp`) at `5 MB`, allows safe archival documents (`pdf`/`docx`/`xlsx`/`pptx`/`doc`/`xls`/`csv`/`tsv`/`txt`/`md`/`log`/`json`/`ics`/`eml`, up to `25 MB`) in `"safe"` mode, and reports skipped/blocked parts via `skipped_reason` and `[not saved: ...]` notices in `non_text_notice`, Markdown output, and `cache://email/<id>`.
### Added
- Added `save_attachments_filter` (`"safe"` default or `"images_only"`) to `gmail_engine.py` (`get_message`, `get_thread`, `save_message_attachments`, CLI `--save-attachments-filter`) and `@tool fetch_emails` in `src/nexus/shared_tools/shared.py`.
- Added pytest unit coverage in `tests/test_gmail_engine.py` (blocked extensions/MIME spoofing, `safe` vs. `images_only` filters, exact `5 MB` image cap and document cap, invalid filter rejection, `fetch_emails` forwarding, CLI forwarding) and `tests/test_agent_tracking_and_graph.py` (standalone `ToolNode` runtime injection outside `StateGraph`).
### Fixed
- Fixed `spawn_subagent` failing with `ValueError: Missing required config key 'N/A' for 'tools'.` when invoked directly over MCP outside a LangGraph `StateGraph` by injecting a default `langgraph.runtime.Runtime()` in `_ensure_tool_node_runtime_config()` inside `src/nexus/agent/runtime.py` whenever `__pregel_runtime` is absent.
