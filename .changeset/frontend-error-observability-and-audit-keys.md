---
type: patch
---
### Added
- Pure-stdlib full-stack error diagnostic engine (`src/nexus/core/frontend_diagnostics.py`) aggregating live Next.js 16 `/_next/mcp` (`get_errors` / `get_page_metadata`), `gui/.next/dev/logs/next-development.log`, teed `logs/nextjs.log`, and FastAPI `logs/uvicorn_err.log` / `logs/engine.log` into a deduplicated `<8.5 KB` report.
- Standalone CLI `scripts/audit_frontend_health.py` (`--port`, `--tail`, `--include-info`, `--json`, `--fail-on-error`) and read-only FastMCP resource `nexus://diagnostics/frontend` in `src/nexus/mcp/server.py` (preserving exact `40`-tool `TOOLS` parity).
- ANSI-stripped `logs/nextjs.log` teeing (`ReadWrite` shared stream) in `start.ps1` while preserving colored interactive console output.
- Unit tests in `tests/test_frontend_diagnostics.py` and resource/regression coverage across `tests/test_unified_mcp_and_tools.py`, `tests/test_audit_storyline.js`, and `tests/test_markdown_math.js`.

### Fixed
- Eliminated duplicate React key errors (`agent-nexus`, `leg-3-...`) in `/audit` `BrowserAuditReplay` by adding `groupKey` (for contiguous merging) and unique segment `id` suffixes (`--seg-N`) in `gui/src/lib/browserAudit.ts`.
- Suppressed unconditional KaTeX `No character metrics for ...` console warning spam for Unicode/emoji text via `rehypeKatexQuiet` in `gui/src/components/MarkdownMessage.tsx` and `gui/src/lib/rehypeInlineDiff.ts` while forwarding all other warnings untouched.
