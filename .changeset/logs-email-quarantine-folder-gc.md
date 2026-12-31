---
type: patch
---
### Changed
- Added `logs/email_quarantine/` to `MANAGED_CACHE_SUBDIRS` in `src/nexus/core/cache_gc.py` with a 30-day default retention override (`SUBDIR_DEFAULT_RETENTION_DAYS`, matching Gmail's 30-day Trash recovery window) and `[ttl=30d]` CLI reporting.
- Moved active `mem10065_quarantine_manifest_*.json` files out of top-level `logs/` into `logs/email_quarantine/`, and updated `Protocol - Mom Email Triage.md` plus the weekly Sunday automation prompt.
- Updated `README.md` and `tests/test_cache_gc.py` for the 8th managed directory and per-subdirectory default TTL.
