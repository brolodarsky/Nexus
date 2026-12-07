---
type: patch
---

Fix inconsistent YAML frontmatter display across Vault notes by serving raw untruncated note text (without LLM `--- File: ... ---` / `[Description: ...]` wrappers or 250-line truncation, with UTF-8 BOM stripped) from `GET /api/vault/note` in `src/nexus/api/routers/vault.py`, and centralizing BOM/wrapper/frontmatter extraction (`splitNoteFrontmatter`) plus 0-indent YAML list support in `gui/src/components/NoteFrontmatter.tsx` across `PinnedNotesReader.tsx`, `PinnedNoteCard.tsx`, `PinnedCardGrid.tsx`, and `gui/src/app/vault/page.tsx`.
