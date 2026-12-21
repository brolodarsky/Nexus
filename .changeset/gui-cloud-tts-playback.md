---
type: minor
---
### Added
- Added pure-Python OpenAI Cloud Text-to-Speech engine (`src/nexus/core/tts.py`) featuring deterministic Markdown/Obsidian speech normalization, fast-start paragraph/sentence chunking, SHA-256 disk caching (`logs/tts_audio/`), persistent chunk manifests, and per-chunk `asyncio.Lock` synthesis coalescing.
- Added FastAPI TTS routes (`src/nexus/api/routers/tts.py`, mounted at `/api/tts`): `GET /config`, `POST /prepare` (raw text or strictly contained `note_path`), `POST /prefetch/{chunk_id}`, and `GET|HEAD /audio/{chunk_id}` (with HTTP `Range` support for scrubbing).
- Added persistent GUI read-aloud state provider (`TtsPlayerProvider`), global floating mini-player (`TtsMiniPlayer`, cleared above the mobile `h-16` bottom nav), and reusable `SpeakButton` controls under `gui/src/components/tts/`, wired into `app/layout.tsx`, Brain Explorer (`/vault`), Home Pinned Notes reader/cards, and assistant Chat message bubbles.
- Added unit and regression tests in `tests/test_tts.py`, `tests/test_tts_player.js`, and extended `tests/test_api_security.py` and `tests/test_chat_revert_confirm.js`.

### Changed
- Added `nexus_tts_model` (`gpt-4o-mini-tts`) and `nexus_tts_voice` (`coral`) to `EngineSettings` in `src/nexus/core/config.py`.
- Registered `tts_audio` in `MANAGED_CACHE_SUBDIRS` (`src/nexus/core/cache_gc.py`) for automatic 14-day TTL pruning.
- Added `"/api/tts/audio/"` to `QUERY_TOKEN_PREFIXES` (`src/nexus/api/security.py`) so native `<audio>` elements authenticate via `?token=` while `/api/tts/config`, `/prepare`, and `/prefetch` keep strict header auth.
