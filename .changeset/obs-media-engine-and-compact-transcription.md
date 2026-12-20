---
type: minor
---
### Added
- Added `imageio-ffmpeg` (`uv add imageio-ffmpeg`) bundling a static FFmpeg binary inside `.venv` with `libopus`, `libmp3lame`, `aac`, `libx264`, `pcm_s16le`, and `flac` encoders.
- Added `src/nexus/shared_tools/media_engine.py` (library + CLI) with `list_recent_recordings`, `resolve_media_file("latest")` OBS discovery across `~/Videos`, zero-`ffprobe` `probe_media`, multi-track `amix` mixing, dynamic `<19 MB` bitrate solving and auto-segmentation (`extract_audio`), silence trimming, clip bounds, and 1-FPS 720p visual proxy building (`build_visual_proxy`).
- Added `@tool extract_media_audio` to `CORE_TOOLS` (`37 -> 38`) / `TOOLS` (`38 -> 39`) and `FastMCP` with 1:1 parity while keeping all 39 tool descriptions under the `<20,000`-char budget.
- Added `"media_audio"` to `MANAGED_CACHE_SUBDIRS` in `src/nexus/core/cache_gc.py` for automatic 14-day TTL pruning.
### Changed
- Upgraded `src/nexus/shared_tools/transcribe_media.py` and `@tool transcribe_media` with local FFmpeg Ogg Opus audio pre-extraction, automatic 1-FPS visual proxy fallback for silent screen recordings, optional `include_visuals` `[Screen: ...]` annotations, multi-segment timestamp offset shifting, single-pass executive digest + verbatim split, `conversation_cache` (`cache://media/<slug>`) storage, YAML `description:` frontmatter, strict `VAULT_PATH` traversal rejection, and context-window-saving compact digest + timestamped line index returns (`full_transcript=False` default).
