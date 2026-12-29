---
type: patch
---
### Fixed
- **Browser Bridge `v1.9.1` Closed Shadow DOM, Custom Hidden Checkboxes, `<body aria-hidden>` & Wizard Save Gating:**
  - Added `getOpenOrClosedShadowRoot()` (`chrome.dom.openOrClosedShadowRoot` with open-shadow fallback) across `dom_extractor.js`, `tab_actions.js`, and `form_filler.js`.
  - Expanded hidden-control rescue (`isAttachedHiddenInputControl`) to enabled visually hidden `checkbox`/`radio` inputs with label/wrapper fallbacks, fixed the Shadow DOM mutual-recursion loop by using a non-recursive disabled check and invoking rescue only when self-visibility fails, and exempted `HTML`/`BODY` from `aria-hidden="true"` blackouts.
  - Extended `allow_save` gating to `Continue`/`Next` wizard buttons while keeping OAuth `Continue with ...` / `Sign in` / `Log in` permanently hard-blocked (exempting safe `<form method="get">` filter submits).
  - Added internal-only `allow_remove_item` (`browser_bridge.read_tabs`, `--allow-remove-item`, `POST /api/browser/read`; not exposed on LLM `@tool` schemas) for scoped card/row cleanup while blocking account/profile/repo/inbox/all deletions.
  - Added React `_valueTracker` reset + `blur`/`focusout` dispatch on non-combobox text/textarea fills and fixed the pre-existing `config=None` lambda signature in `tests/test_browser_worker.py`.
  - Verified live auto-reload (`v1.9.0` → `v1.9.1` via `--reload-ext`), Node DOM tests (36 groups green), and `56/56` pytest tests.
