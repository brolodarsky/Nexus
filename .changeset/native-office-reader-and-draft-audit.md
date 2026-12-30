---
type: minor
---
### Added
- Native `.xlsx` and `.docx` extraction in `src/nexus/shared_tools/vault_reader.py` (`read_note_content`, `extract_xlsx_bytes_to_markdown`, `extract_docx_bytes_to_markdown`) with sheet inventory headers, Excel 1900/1904 serial-date formatting, uncached formula display, reading-order DOCX headings/lists/`w:tbl`/`w:gridSpan`/`w:sdt` parsing (`w:del` suppressed), `start_line`/`end_line` slicing, and `EngineSettings` unbounded truncation banners with `[Section Outline]`.
- Read-only allowlisted `logs/email_attachments/` access in `read_file` (`_resolve_allowlisted_email_attachment_path` in `src/nexus/shared_tools/shared.py`) enforcing symlink-free containment and document-extension allowlisting so staged Gmail attachments (PDF/XLSX/DOCX/CSV/TXT) can be audited directly.
- Unit test suite `tests/test_vault_office_reader.py` covering multi-sheet `.xlsx`, `.docx` reading order, slicing/truncation, ZIP-bomb & XXE guards, and Gmail `DRAFT` PDF attachment auditing end-to-end.

### Changed
- Added Roadmap `#45` `S5` OOXML decompression-bomb and XML/XXE defenses (`_validate_office_zip_archive`, `_read_zip_member_safe`, `_parse_xml_safe` using `defusedxml` with explicit `forbid_dtd`/`forbid_entities`/`forbid_external` plus pure-stdlib DTD/ENTITY fallback) across both Vault reads and Gmail attachment parsing.
- Generalized `.pdf`-only binary guards (`BINARY_DOCUMENT_EXTENSIONS`) across `vault_reader.py` and `shared.py` (including `search_within`, `read_vault_file_with_hitl_overlay`, `hydrate_subagent_context_files`, and pre-hydrated read deduplication).
- Surfaced explicit `text_truncated` / `read_full_hint` metadata on `fetch_emails` attachment previews exceeding `1,500` chars and explicit `[Truncated at 4,000 of ... chars]` markers in `cache://email/<id>` pointing to full `cache://email/<id>/att/<idx>` captures.

### Removed
- Excised duplicate unhardened `_extract_docx_bytes_to_markdown` (`python-docx`) and `_extract_xlsx_bytes_to_markdown` parsers (plus unused `io`, `xml.etree.ElementTree`, and `zipfile` imports) from `src/nexus/shared_tools/gmail_engine.py`, consolidating onto `vault_reader.py`.
