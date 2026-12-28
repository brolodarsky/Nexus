---
type: minor
---
### Added
- Added `nexus_mcp_max_inline_bytes: int = 9_500` (`NEXUS_MCP_MAX_INLINE_BYTES`, `<= 0` disables) in `src/nexus/core/config.py` and `_cap_mcp_inline_output()` in `src/nexus/mcp/server.py` to keep `FastMCP` responses under the `10 KiB` IDE offload cliff, pretty-formatting 1-line JSON overflow under `cache://mcp/<tool>-<hash>` and surfacing omitted tail `cache://` keys and Markdown headings for lossless `read_file` slicing (leaving `/audit` traces 100% untruncated).
- Added `_build_transcript_line_index()` and optional `max_inline_chars` preview mode (`DEFAULT_YOUTUBE_MAX_INLINE_CHARS = 6_500`) to `src/nexus/shared_tools/youtube_transcript.py`, plus `full_transcript: bool = False` on `@tool get_youtube_transcript` and `full_content: bool = False` (`7,500` chars / `200` lines default) on `@tool read_webpage` in `src/nexus/shared_tools/shared.py`.

### Changed
- Enforced `EngineSettings` default unbounded-read line/char ceilings (`250` lines / `14,000` chars + `[Section Outline]`) on `_format_cached_capture_for_read()` for `read_file("cache://...")` while preserving `apply_default_cap=False` full pre-hydration in `hydrate_subagent_context_files`.
