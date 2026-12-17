---
type: minor
---
### Added
- In-memory document extraction in `src/nexus/shared_tools/gmail_engine.py` (`_extract_pdf_bytes_to_markdown`, `_extract_docx_bytes_to_markdown`, `_extract_xlsx_bytes_to_markdown`, and UTF-8 `.csv`/`.txt`/`.json` parsing) wired into `_inspect_non_text_parts()`, `get_message()`, `get_thread()`, and `message_to_markdown()`.
- Opt-in traversal-safe attachment and non-pixel inline-photo staging (`--save-attachments`, `save_message_attachments()`, and `fetch_emails(..., save_attachments=True)`) saving payloads into gitignored `logs/email_attachments/<message_id>/`, plus per-attachment `cache://email/<id>/att/<idx>` captures in `src/nexus/shared_tools/shared.py`.
