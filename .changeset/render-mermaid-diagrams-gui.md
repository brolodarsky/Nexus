---
type: minor
---
### Added
- Installed `mermaid@^12.4.1` in `gui/` and built a lazy-loaded, deep-space-themed `<MermaidBlock />` client-side vector renderer inside `gui/src/components/MarkdownMessage.tsx` (with companion SVG stage styling in `gui/src/app/globals.css`), rendering fenced ` ```mermaid ` and ` ```mmd ` diagrams across `/vault`, `/chat`, `/hitl`, Home pinned readers, and `ConversationCacheModal`.
- Added interactive `Diagram | Code` view switching, inline `50%–250%` zoom controls with readable minimum stage widths for wide horizontal `flowchart LR` / `sequenceDiagram` / `gantt` blueprints, a full-viewport `⤢ Expand` lightbox modal, one-click raw Markdown copy, bounded `120`-entry LRU SVG caching (`MERMAID_SVG_CACHE`), serialized `mermaid.render()` mutex queuing, `\n` -> `<br/>` label-break normalization + fallback flowchart quote healing (`normalizeMermaidSource`, `healMermaidFlowchartQuotes`), fenced-source drag-copy serialization, and `tests/test_markdown_mermaid.js` (validating all Vault Mermaid blocks).
