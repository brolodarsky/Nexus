---
type: minor
---
### Added
- Added render-time unfenced code auto-detection (`autoFenceUnfencedCode`, `inferCodeLanguage`) for user chat messages in `gui/src/components/MarkdownMessage.tsx` and enabled it via `autoDetectCodeBlocks={true}` in `gui/src/components/chat/ChatMessageItem.tsx`, wrapping pasted code (including leading `#` comment headers) in language-tagged fenced blocks without altering stored DB payloads.
- Added syntax highlighting via `rehype-highlight` (`lowlight`) with custom Nexus dark-theme `.hljs-*` token styles in `gui/src/app/globals.css`, plus a `<CodeBlock>` header bar featuring a language badge and one-click `Copy` button (excluded from drag-select plain-text copy).
- Added a `</>` insert-code toolbar button and `Ctrl+Alt+C` shortcut in `gui/src/components/chat/ChatInputBar.tsx` (backed by `insertCodeFenceAtSelection`) to insert an empty fenced code block or wrap the active selection with auto-detected language tagging.
- Added Node.js regression suite `tests/test_markdown_user_code.js` and updated `tests/test_markdown_math.js` and `tests/test_markdown_list_copy.js`.
