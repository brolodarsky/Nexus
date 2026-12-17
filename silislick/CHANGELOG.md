# SiliSlick Toolkit Changelog

All notable changes to the `silislick/` inventory, marketplace API, and review-packet pipeline are documented in this file.

---

## [0.3.0] - 2026-12-16
### Added
- `silislick/silislick_review.py`: Reusable plain-English **Print-to-PDF HTML+CSS Review Packet** and **Markdown companion** generator reading `silislick.db`, `silislick/logs/latest_xray.json`, and latest staged `silislick/plans/*.json` files so Bill and Leonard can visually review and check off multi-channel changes before any live write.
- `silislick/README.md` & `silislick/CHANGELOG.md`: Plain-English operator documentation and chronological changelog for the `silislick/` codebase.
- Vault `SiliSlick Agent - Operating Instructions.md`: Standing operating instructions (mandatory `SiliSlick Agent` identity/signature, plain-English reporting, visual PDF review pipeline, Path A privacy, docs/changelog sync).
- Unit test coverage in `tests/test_silislick_ops.py` verifying HTML+CSS and Markdown review packet generation without secret leakage.

### Changed
- `.gitignore`: Added `silislick/reviews/` alongside `plans/`, `backups/`, and `logs/`.

---

## [0.2.0] - 2026-12-16
### Added
- `silislick/__init__.py` and `silislick/ops_db.py`: Operational SQLite schema (`sync_runs`, `mutation_audit`, `alert_events`, `api_credentials_meta`, `channel_orders`, `channel_returns`), nullable `channel_listings.canonical_sku` migration, multi-pack UPC/SKU crosswalk (`MULTIPACK_UPC_MAP`, `EXTRA_SKU_MAP`), `Protocol §1.3` physical + BOM allocation calculator, and `sqlite3.Connection.backup()` retention helper.
- `silislick/clients/common.py`, `silislick/clients/walmart.py`, `silislick/clients/shopify.py`: Official Walmart Marketplace v3 OAuth client and Shopify Admin GraphQL (`2026-10`) Dev Dashboard client with `429`/`5xx` `Retry-After` backoff and `401`/`403` single-refresh circuit breaker.
- `silislick/silislick_xray.py`: 100% read-only live audit across Walmart v3 (`55` items, `156` 2026 SF+WFS orders, `8` returns) and Shopify (`51` variants, `790` paginated blog articles, `9` pages, `0` webhooks), surfacing open Walmart SF order `129135021832683` and `718` AI blog spam candidates.
- `silislick/silislick_sync.py`: HITL `--dry-run` $\rightarrow$ `pre_write` + DB backup $\rightarrow$ `--apply --approve` $\rightarrow$ `--rollback` engine enforcing COGS+fee loss-floor and `>5` batch-zero guardrails.
- `tests/test_silislick_ops.py`: Offline mocked pytest suite (`3 passed`) covering BOM/quarantine allocation, auth circuit breaker, X-Ray persistence, `--approve`/`--allow-loss` gates, and `--rollback`.

### Fixed
- `silislick/silislick_ledger.py`: Moved `product_bom` insertion after all 38 `products` rows are seeded so `cmd_init` succeeds on brand-new databases with `PRAGMA foreign_keys=ON`.

---

## [0.1.0] - 2026-12-15
### Added
- `silislick/silislick_ledger.py`, `silislick/silislick.db`, `silislick/.env.example`: Initial three-layer SQLite master inventory ledger seeded with `503` verified Home Closet units and `10,040` Hackensack Room 2244 units across `38` canonical SKUs, `product_bom` on-demand Starter Set recipes, `home_returns_quarantine` return intake/promotion CLI, and Amazon FBA/FBM + Walmart CSV crosswalk ingestion.
