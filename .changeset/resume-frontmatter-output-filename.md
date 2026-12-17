---
type: minor
---
### Added
- Added declarative YAML frontmatter `output_filename` support across the Resume Engine (`service.resolve_output_stem()`, `render.js`, `render_docx.py`, `/api/tools/resume/*` schemas, and Resume Studio GUI) so Vault `.md` filenames and Obsidian `[[Wiki-Links]]` stay intact while compiled PDF/DOCX artifacts and `~/Downloads` copies export with clean candidate-branded filenames.
- Added unit and FastAPI integration tests in `tests/test_resume_engine_api.py` covering frontmatter parsing, extension stripping, path-traversal/illegal-character fallbacks, `render_docx()`/`render.js` artifact paths, source-stem `metrics_cache.json` preservation, and `Content-Disposition` download headers.
