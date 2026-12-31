---
type: minor
---
### Added
- Expanded `src/nexus/core/cache_gc.py` with `gdrive_staging` TTL pruning (now covering all 7 allowlisted staging caches under `logs/`).
- Added read-only reference-counted orphaned `logs/uploads/` sweeping (`prune_orphaned_uploads`) opening `logs/chats.db` strictly via SQLite `?mode=ro` URI mode (zero mutations/VACUUM to `chats.db`), failing closed if missing/unreadable, and protecting PDF-to-page siblings (`<hex>.pdf` kept when any `<hex>_p<N>.png` is referenced).
- Added pending HITL `archive_asset` source-file pin protection (`_load_pending_hitl_source_paths`, opening `src/nexus/hitl.db` strictly read-only).
- Added periodic background GC worker (`start_cache_gc_worker` / `stop_cache_gc_worker`) wired into FastAPI lifespan, configurable via `NEXUS_CACHE_GC_INTERVAL_HOURS` (default `24h`; `<= 0` disables).
- Added `--skip-uploads` and `--uploads-only` CLI flags to `python -m nexus.core.cache_gc`.
- Added unit tests covering `gdrive_staging`, pending HITL pins, read-only `chats.db` invariance, PDF-sibling protection, fail-closed missing-DB handling, and periodic worker lifecycle.
### Changed
- Wired `run_maintenance_gc()` into FastAPI startup (`src/nexus/api/main.py`) and MCP server boot (`src/nexus/mcp/server.py`).
- Updated `README.md` script reference for `src/nexus/core/cache_gc.py`.
