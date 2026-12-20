---
type: minor
---
### Added
- Dual-mode PDF form engine (`src/nexus/shared_tools/pdf_engine.py`) powered by existing `pymupdf`, `pillow`, and `numpy` (zero new dependencies, zero `find_tables()` SEH risk): inspects AcroForm widgets or flat/scanned PDFs (rendering labeled coordinate-grid PNGs to `logs/pdf_work/` + NumPy horizontal-underline coordinates), fills widgets with optional `doc.bake()` flattening and/or flat-page text overlays (`max_width` auto-shrink, alignment, script/signature font resolution), vector checkmarks (`check`/`x`), and image stamps (`.secrets/signature.png`), defaulting outputs to gitignored `logs/pdf_outputs/` with post-fill QA preview PNGs.
- Registered unified `@tool` wrappers `inspect_pdf_form` and `fill_pdf_form` in `src/nexus/shared_tools/shared.py` and `CORE_TOOLS` (`src/nexus/agent/runtime.py`), expanding the unified `NexusAgent` + `FastMCP` registry to `37` core / `38` total tools with 1:1 parity.
- Ephemeral staging cache TTL garbage collector (`src/nexus/core/cache_gc.py`) and `nexus_ephemeral_cache_retention_days: int = 14` (`EngineSettings` in `src/nexus/core/config.py`, `<= 0` disables) strictly scoped to `logs/email_attachments/`, `logs/browser_media/`, `logs/pdf_work/`, and `logs/pdf_outputs/` (never touching `logs/uploads/`, DBs, or `.log` files). Wired automatically into FastAPI lifespan (`src/nexus/api/main.py`) and MCP server startup (`src/nexus/mcp/server.py`).
- Unit tests in `tests/test_pdf_engine.py` and `tests/test_cache_gc.py`, plus attachment and PDF wrapper coverage in `tests/test_gmail_engine.py` and `tests/test_unified_mcp_and_tools.py`.

### Changed
- Upgraded `gmail_engine.create_draft()` (and CLI `--attach`) plus `@tool create_email_draft` with optional `attachments: list[str]` MIME attachment support enforcing file existence checks and Gmail's 25 MB cumulative raw size ceiling while preserving Nexus's draft-only external mail HITL boundary.
- Updated `README.md` tool counts (`36` → `38` total, `35` → `37` `CORE_TOOLS`) and added `pdf_engine.py` and `cache_gc.py` entries.
