---
type: minor
---
Move SiliSlick FBA Pick & Pack Sheets out of `silislick/reviews/` into a dedicated gitignored `silislick/pick_sheets/` directory, render a tight 1-page US Letter PDF via headless Chrome/Edge, and automatically email the PDF attachment to `silislickny@gmail.com` via Nexus's Gmail OAuth client on `create-plan --approve` (or `pick-sheet --email`).
