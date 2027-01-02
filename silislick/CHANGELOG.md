# SiliSlick Toolkit Changelog

All notable changes to the `silislick/` inventory, marketplace API, and review-packet pipeline are documented in this file.

---

## [0.5.4] - 2027-01-02
### Fixed
- `silislick/silislick_ops.py`: Switched `SiliSlick-OpsPoller` scheduled task registration from `python.exe` to windowless `pythonw.exe` (with fallback to `python.exe`) and added `-Hidden` to `New-ScheduledTaskSettingsSet` to eliminate the every-2-hour `:30` console window flash. Added `os.devnull` detached stream guards for `sys.stdout`/`sys.stderr` in `main()` when launched under `pythonw.exe`.
- `tests/test_silislick_ops.py`: Added `test_register_scheduled_task_uses_pythonw_and_hidden_flag()` covering windowless executable selection and the `-Hidden` task setting.

---

## [0.5.3] - 2027-01-01
### Problem Diagnosed
- **Lossy SP-API Projection & Blind Restock Trap:** `silislick_xray.py` previously ingested only `GET_RESTOCK_INVENTORY_RECOMMENDATIONS_REPORT` (`Recommended replenishment qty`, `Units Sold Last 30 Days`, `Price`, `Recommended ship date`, `Alert`), omitting health status, days of supply (DOS), 90-day velocity, excess stock, and Aged Inventory Surcharge (AIS) brackets available in `GET_FBA_INVENTORY_PLANNING_DATA`.
- **Consequence (`SILISLICK-FBA-20261231-44U`):** A legacy `12-week` Seller Central Restock Frequency (plus hidden `Case pack = 30`, `Warehouse = 1,000`, `Cost = $13.549`) caused Amazon's Restock report to recommend `30` units on **Rainbow 5 Black** (`9Y-M81U-ERJM`), even though Planning Data flags it as **`Healthy` (`3` on-hand, `52` DOS, `$0.85/mo` AIS, `3/5` sold in `30d/90d`)**. Capping to Home Closet stock produced `11` units on the 44-unit pick sheet and silently capped `RBMB_BND6` (`11 -> 9`). Live Planning Data also revealed **Orange Sharpener** (`83-4VIC-67XM`) carries a `$0.02/mo` AIS (`0/0` sold in `30d/90d`) among `5` total AIS-charged SKUs (`$8.65/mo`).

### Added
- `silislick/silislick_xray.py`: Added `_parse_fba_planning_row()` and `_check_fba_restock_anomaly()` to fetch and persist all normalized health/DOS/aging/AIS/90d-velocity fields from the 100-column `GET_FBA_INVENTORY_PLANNING_DATA` SP-API report into `channel_listings.raw_meta_json["fba_planning"]` (separate `try/except` so transient throttling never drops Inventory Summaries or Restock data; `planning_rows_count`, `ais_skus_count`, `ais_monthly_usd_total`, and `fba_restock_anomalies` returned and printed under `[AMAZON]`).
- `silislick/silislick_fba.py`: Added `evaluate_fba_restock_candidates()`, `suggest-manifest` CLI subcommand (`--db`, `--name`, `--max-healthy-dos`, `--max-cover-days`, `--include-kitted`, `--out`, `--json`), and `audit_manifest_items()` pre-flight risk checks enforcing deterministic exclusions (`BOM_ONLY_COMPONENT_SKUS`, `Excess`, active AIS, `Healthy >= 30` DOS, velocity inflation `> max(12, 2x ceiling)`, unbuilt Starter Sets, and open self-ship holdbacks).
- `tests/test_silislick_ops.py` & `tests/test_silislick_fba.py`: Added offline mocked tests covering `GET_FBA_INVENTORY_PLANNING_DATA` ingestion/anomaly detection, `suggest-manifest` filtering, and fail-closed `create-plan --approve` gating (`33 passed`).

### Changed
- `silislick/silislick_fba.py`: Shared `_load_open_holdbacks()` and `_parse_raw_meta()` helpers across pick-sheet generation and manifest auditing. Wired `audit_manifest_items()` into `create-plan` so `HARD` risk flags fail-closed before calling `createInboundPlan` unless `--allow-risky` is explicitly passed; warnings persist in both dry-run and live receipt JSONs. Kept the printable 1-page Pick & Pack Sheet strictly 5 columns.

---

## [0.5.2] - 2026-12-31
### Added
- `silislick/silislick_fba.py`: Added dedicated gitignored `silislick/pick_sheets/` output directory (`PICK_SHEETS_DIR`, replacing misplaced reuse of `reviews/`), headless Chrome/Edge 1-page US Letter PDF rendering (`render_pick_sheet_pdf`), and allowlisted Gmail PDF delivery (`email_fba_pick_sheet_pdf`, defaulting to `silislickny@gmail.com`). `create-plan --approve` now auto-renders the 1-page `.pdf` and emails it to `silislickny@gmail.com` (`--no-pdf`, `--no-email`, `--email-to`), while `pick-sheet` supports `--email` / `--no-pdf` / `--email-to`.
- `.gitignore` & `silislick/.env.example`: Gitignored `silislick/pick_sheets/` and added optional `SILISLICK_PICK_SHEET_EMAIL=silislickny@gmail.com`.
- `tests/test_silislick_fba.py`: Added allowlist/MIME attachment and `create-plan --approve` auto-PDF/auto-email tests (`30 passed` across `test_silislick_{ops,wfs,fba}.py`).

### Changed
- `silislick/silislick_fba.py`: Tightened US Letter print CSS (single-line flex `Box 1/2/3` write-in rows and compact cell padding) so the live 9-SKU / 44-unit sheet prints cleanly onto 1 single page (verified visually via `read_file`).

---

## [0.5.1] - 2026-12-31
### Added
- `silislick/silislick_fba.py`: Added standardized large-print, 1-page US Letter **HTML Pick & Pack Sheet** generator (`render_fba_pick_sheet_html`, `generate_fba_pick_sheet`) and standalone read-only `pick-sheet` subcommand (`--receipt` offline or `--plan-id` live). Strictly enforces the 5-column layout (`Product Name` | `Qty Needed` | `SKU` | `Prep Rule` | `Total Inventory`) with inline pen checkboxes, B&W-safe warning borders for `STICKER REQUIRED` / `sealed polybag` prep rules, automatic open self-ship order holdback notes from `channel_orders`, a pen write-in box-measurement card, and zero PII. `create-plan` now auto-emits the HTML pick sheet into `silislick/reviews/` on both `--dry-run` and `--approve`.
- `tests/test_silislick_fba.py`: Added `test_pick_sheet_renders_exact_five_columns_and_plain_prep_rules` and verified auto-emission + zero PII in `test_create_plan_dry_run_never_mutates_or_leaks_pii` (`28 passed`).

---

## [0.5.0] - 2026-12-31
### Added
- `silislick/clients/sp_api.py`: Expanded pure-LWA SP-API client to all 12 active Seller domains verified live (`HTTP 200`): Reports API `2021-06-30` (`list_reports`, `create_report`, `get_report`, `download_report_document` without leaking LWA headers to S3, `fetch_report_rows` with GZIP/TSV/CSV parsing & fresh-report reuse), Catalog Items `2022-04-01`, Product Pricing v0, Product Fees v0, Finances v0 & `2024-06-19`, Sales v1, and Fulfillment Inbound `v2024-03-20` (Send to Amazon: `list_prep_details`, `resolve_inbound_item_owners`, `discover_source_address`, plan/packing/placement/transportation lifecycle, async operation polling) + v0 shipment label download.
- `silislick/silislick_fba.py`: Added end-to-end HITL-gated Amazon FBA Inbound `v2024-03-20` CLI (`status`, `prep-check`, `create-plan`, `pack-boxes`, `quote-carrier`, `confirm-and-buy`, `cancel-plan`) enforcing fail-closed `--approve`, exact box-item sum validation, `--max-cost` carrier cap, and redacted `City, ST ZIP` origin output.
- `silislick/.env.example`: Added commented optional `FBA_SHIP_FROM_*` override keys.
- `tests/test_silislick_fba.py`: Added `6` offline mocked tests covering SP-API GZIP/TSV report reuse, Amazon prep-constraint mapping, `MR-BLK-1` BOM-only standalone cap vs. Starter Set preservation, box-item validation, dry-run PII redaction, and `--max-cost` gating (`27 passed` across `test_silislick_{ops,wfs,fba}.py`).

### Changed
- `silislick/silislick_ledger.py`, `silislick/ops_db.py`, `silislick/silislick_xray.py`, `silislick/silislick_sync.py`: Codified `BOM_ONLY_COMPONENT_SKUS = frozenset({"MR-BLK-1"})` (single source of truth in `silislick_ledger.py`, re-exported by `ops_db.py`) so standalone Black 12" Magnetic Knife Bar offers stay capped at `0` and excluded from standalone restock add-ons while preserving all `230` `owned_local` units for Starter Set BOM assembly. Wired `GET_RESTOCK_INVENTORY_RECOMMENDATIONS_REPORT` into `pull_amazon_xray(...)` and preserved `recommended_restock_qty`/`sales_30d`/`asin`/`fnsku`/`requires_x00_sticker` across X-Ray refreshes. Updated `tests/test_silislick_ops.py` `_FakeAmazonClient` with `fetch_report_rows`.

---

## [0.4.0] - 2026-12-21
### Added
- `silislick/clients/sp_api.py`, `silislick/clients/shippo.py`, `silislick/clients/temu.py`, `silislick/clients/tiktok.py`: Added official pure-LWA Amazon SP-API client (zero AWS SigV4; FBA inventory summaries + non-PII orders & MFN items), GoShippo REST client (`2018-02-08`), Temu Partner Platform Open API client (US router, uppercase MD5 signing, `bg.order.list.v2.get`), and TikTok Shop US Open API (`202309`) client (HMAC-SHA256 signing, `orders/search`).
- `silislick/ops_db.py`: Added `order_inventory_deductions`, `shippo_labels`, `alert_events.last_notified_at`, `OWNED_LOCAL_BASELINE_UTC = "2026-12-15T19:00:00+00:00"`, and idempotent `apply_shipped_order_deductions()` (auto-deducting newly shipped self-fulfilled orders from `owned_local` with BOM auto-kit fallback for zero-prebuilt Starter Sets while skipping `AFN`/`WFSFulfilled`/`FBT`).
- `silislick/silislick_ops.py`: Added headless read-only order poller, automatic daily `daily_ops_check` promotion & Monday weekly SQLite backups, `SiliSlick Agent` Telegram operator alert routing (`12h` P0 dedupe + `21:00–08:30 ET` quiet hours), and `--register-schedule` / `--unregister-schedule` for Windows Task Scheduler (`SiliSlick-OpsPoller`, every 2h `08:30–20:30` local, `StartWhenAvailable`).
- `silislick/.env.example`: Added commented placeholders for Temu, TikTok Shop, and optional dedicated SiliSlick Telegram override credentials.
- `tests/test_silislick_ops.py`: Expanded offline mocked unit tests to `12` tests (`21 passed` combined with `test_silislick_wfs.py`) covering pool migration, idempotent order deductions + BOM fallback, SP-API pure-LWA & PII stripping, Temu/TikTok signing, Shippo non-PII parsing, and ops poller promotion/dedupe.

### Changed
- `silislick/silislick_ledger.py`, `silislick/ops_db.py`, `silislick/silislick_xray.py`, `silislick/silislick_sync.py`, `silislick/silislick_review.py`: Collapsed legacy split `home_closet` + `hackensack_2244` pools into one unified possession-boundary **`owned_local`** pool (`home_returns_quarantine` -> `returns_quarantine`) via idempotent `migrate_to_owned_local_pool()`. `seed_products_and_physical_pools(reset_stock=False)` no longer overwrites existing `owned_local` quantities on `init`. Wired Amazon SP-API, GoShippo, and optional Temu/TikTok into `silislick_xray.py` plus 180-day SP-API LWA secret rotation warning (`2027-06-14`).

### Removed
- Excised superseded 2-tier split-pool logic: `get_buildable_at_home_map`, `hackensack_pickup_notices`, `effective_home_avail` / `effective_total_avail` aliases, and `silislick_sync.py`'s `--home-only` / `cap_scope="home"` branch.

---

## [0.3.3] - 2026-12-19
### Changed
- `silislick/ops_db.py`, `silislick/silislick_xray.py`, `silislick/silislick_sync.py`: Implemented the **2-Tier Inventory Model** separating **Hard Oversells** (`listed > Home + Hackensack` total clean physical stock, or inactive/uncataloged phantom qty) from soft **`P2` Hackensack Pickup Notices** (`listed > Home Closet`, fully backed by `Home + Hackensack` via a 15-min pickup). `oversell_caps` now defaults to `Home + Hackensack` total (`cap_scope="total"`); pass `--home-only` to cap strictly to `Home Closet`.
- `tests/test_silislick_ops.py`: Added `test_two_tier_inventory_model_separates_hard_oversells_from_hackensack_notices` verifying `effective_home_avail` vs. `effective_total_avail`, X-Ray tier separation, and `--home-only` toggle (`8 passed`).

---

## [0.3.2] - 2026-12-19
### Added
- `silislick/silislick_ledger.py`: Added atomic `log-transfer` CLI subcommand (`cmd_log_transfer`) to move stock between pools with dual audit entries in `inventory_transactions` (e.g., `home_closet` -> `walmart_wfs_inbound` `in_transit`), and added an `In-Transit Outbound Pools` summary line to `cmd_summary`.
- `tests/test_silislick_ops.py`: Added `test_log_transfer_moves_stock_and_excludes_in_transit_from_home_avail` verifying pool transfer audit rows, insufficient-stock rejection, exclusion of `in_transit` from `effective_home_avail`, blade+handle variant labels, and SKU alias resolution (`7 passed`).

### Changed
- `silislick/silislick_ledger.py` & `silislick/ops_db.py`: Updated `PRODUCTS_SEED` product names and `EXTRA_SKU_MAP` aliases to explicitly distinguish blade+handle variants (`STK-BLKBLK-*` / `STK-FBLK-*` full black blade+handle vs. `STK-BLK-*` rainbow blade+black handle; `SS-FBLK-BLK` full black blade+handle vs. `SS-BLK-BLK` rainbow blade+black handle; same for `BLU` vs. `FBLU`), plus Temu numeric aliases `37533182370749` and `35456565694973` -> `SS-FBLK-BLK`.

---

## [0.3.1] - 2026-12-17
### Fixed
- `silislick/clients/walmart.py`: Updated `WalmartClient.update_inventory` for multi-node `PUT /v3/inventories/{sku}` to URL-encode `sku` and send the official Walmart v3 `{"inventories": {"nodes": [{"shipNode": ..., "inputQty": {"unit": "EACH", "amount": ...}}]}}` payload.
- `silislick/clients/shopify.py`: Updated `ShopifyClient.set_inventory_quantities` to match Shopify Admin GraphQL `2026-10` (`@idempotent(key: $idempotencyKey)` directive and `quantityAfterChange` on `InventoryChange`).
- `tests/test_silislick_ops.py`: Added unit tests covering both the Walmart multi-node `PUT /v3/inventories/{sku}` payload and Shopify `2026-10` `inventorySetQuantities` schema (`6 passed`).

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
