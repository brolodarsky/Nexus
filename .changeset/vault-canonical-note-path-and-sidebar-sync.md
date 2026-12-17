---
type: patch
---

### Fixed
- **Canonical Vault Note Path Resolution (`src/nexus/api/routers/vault.py`):** Updated `GET /api/vault/note` (`get_note`) to return the resolved Vault-relative POSIX path (`resolved_path.relative_to(resolved_vault).as_posix()`) in `NoteContentResponse.path` instead of echoing back bare wikilink names or `Vault/`-prefixed inputs.
- **Brain Explorer Sidebar, Breadcrumb & History Sync (`gui/src/app/vault/page.tsx`):** Updated `handleSelectNote` to normalize the returned canonical path (`parseCanonicalNotePath`), synchronize `selectedNote` and the left Brain Explorer directory (`currentPath`), and update `?note=` via `replaceState` (on initial bare-wikilink load) or `pushState` (on in-app note/wikilink clicks) with `popstate` support; added monotonic request-ID guards (`listRequestIdRef`, `selectRequestIdRef`) to prevent initial mount listing races and made document header folder breadcrumbs clickable to jump straight to any ancestor folder.
- **Regression Coverage (`tests/test_path_safety.py`):** Added `test_http_get_note_returns_canonical_relative_path` covering bare wikilinks, `Vault/`-prefixed Windows paths, and root-level notes.
