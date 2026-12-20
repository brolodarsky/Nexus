---
type: patch
---
### Fixed
- Render attribute-free HTML `<br>` / `<br/>` / `<br />` tags (including uppercase `<BR>`, consecutive `<br><br>`, and standalone block breaks) as native `{ type: "break" }` line breaks via a safe AST-level `remarkHtmlBreaks` plugin in `gui/src/components/MarkdownMessage.tsx` without enabling `rehype-raw`. Code spans, fenced code blocks, escaped `\<br>`, attribute-bearing `<br ...>`, and all other raw HTML tags remain inert.
- Sync `gui/src/lib/rehypeInlineDiff.ts` with `remarkHtmlBreaks` and skip synthetic formatting `"\n"` text nodes emitted immediately after `<br>` by `mdast-util-to-hast` so editing or appending `<br>`-separated table cells or paragraphs never wraps a lone newline in `<ins>`/`<del>`.
- Add regression tests in `tests/test_markdown_math.js` (table-cell screenshot case, variants, code/escape preservation, raw-HTML security guards) and `tests/test_markdown_diff.js` (`rehypeInlineDiff` parity for inline `<br>` edits and appends).
