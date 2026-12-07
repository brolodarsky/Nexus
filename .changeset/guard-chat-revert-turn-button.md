---
type: patch
---
### Fixed
- Guarded the completed-turn `Revert turn` pill in `gui/src/components/chat/ChatMessageItem.tsx` with a 2-step inline `Confirm revert?` confirmation (4s auto-disarm, outside-click/Escape cancel) to prevent accidental single-click turn deletion while keeping active-stream `Stop & Revert` instant.
