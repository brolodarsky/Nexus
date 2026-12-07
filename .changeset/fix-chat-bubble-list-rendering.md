---
type: patch
---

Fix broken list rendering in user chat message bubbles caused by `className="whitespace-pre-wrap"` in `gui/src/components/chat/ChatMessageItem.tsx` (replacing CSS `pre-wrap` with AST-level `remarkSoftBreaks` via `preserveLineBreaks={true}` in `gui/src/components/MarkdownMessage.tsx`), and polish `<ul>`/`<ol>`/`<li>` typography (normal list body weight with tabular-num markers, `start` forwarding, nested marker hierarchy, `first:mt-0`/`last:mb-0`, `[&>p+p]:mt-2`, and `<br />` copy-serialization cleanup).
