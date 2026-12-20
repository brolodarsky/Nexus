---
type: patch
---
### Changed
- **Proactive Milestone Commit & Push Policy (`AGENTS.md`, `.agents/skills/conventional_commits/SKILL.md`):** Added an explicit standing mandate requiring Builder agents to stage only their own explicit file paths (`git add <paths>`—never `git add -A` / `git add .` on a shared tree), commit atomically, and `git push` automatically once a milestone is verified (tests green, docs/changeset synced, any live check confirmed).
- **Nexus Plugin Metadata & Hooks (`.agents/plugins/nexus/plugin.json`, `hooks.json`):** Added `displayName`/`description` metadata and switched Antigravity hook commands to absolute `.venv\Scripts\python.exe` paths.
