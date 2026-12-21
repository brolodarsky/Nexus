# SiliSlick Commerce & Inventory Toolkit (`silislick/`)

Automated, human-approved inventory, pricing, order-polling, and storefront health toolkit for **SiliSlick Knives**, backed by a local SQLite ledger (`silislick.db`) and official marketplace APIs (Walmart Marketplace v3, Shopify Admin GraphQL `2026-10`, Amazon SP-API LWA, GoShippo, plus ready-to-plug Temu Partner API and TikTok Shop US Open API clients).

---

## Safe 4-Stage Workflow (Zero Unattended Live Writes)

1. **Read-Only X-Ray (`silislick_xray.py`)**
   Pulls live listings, stock, prices, orders, returns, and blog content across Walmart, Shopify, Amazon SP-API (FBA summaries + orders), GoShippo, and optional Temu/TikTok Shop, compares them against the unified **`owned_local`** physical stock pool (Home Closet + Hackensack combined; units decrement only when leaving our possession) + Starter Set Bills of Materials (`product_bom`) in `silislick.db`, and flags oversells, pricing gaps, and spam.
2. **Scheduled Order Polling & Alerts (`silislick_ops.py` — `SiliSlick-OpsPoller`)**
   Runs every 2 hours (`08:30–20:30 ET`, `StartWhenAvailable`) via Windows Task Scheduler. Automatically promotes the first run after `08:30 ET` to a full `daily_ops_check` X-Ray, creates Monday weekly online SQLite backups, idempotently deducts newly shipped self-fulfilled orders from `owned_local` (`order_inventory_deductions`, baseline `>= 2026-12-15T19:00:00+00:00`), and sends explicit `SiliSlick Agent` Telegram alerts to Bill on new deductions, unnotified P0s (`12h` dedupe), or daily/weekly digests (quiet hours `21:00–08:30 ET`).
3. **Staged `--dry-run` Plans (`silislick_sync.py --dry-run`)**
   Computes exact before $\rightarrow$ after diffs and saves a JSON plan in `silislick/plans/` while enforcing automated guardrails (never price below `COGS + estimated fees` without `--allow-loss`; never zero/deactivate `>5` items without `--confirm-batch`).
4. **Human Visual Review Packet (`silislick_review.py`) & Approved Apply (`silislick_sync.py --apply <plan.json> --approve`)**
   Converts the latest X-Ray and staged `--dry-run` JSON plans into a plain-English Print-to-PDF HTML+CSS Review Packet (`silislick/reviews/*.html`) and Markdown companion (`silislick/reviews/*.md`). Applying requires explicit `--approve`, snapshots pre-mutation field values (`silislick/backups/pre_write_*.json`), runs an online `silislick.db` backup, verifies applied state, and supports `--rollback <pre_write_backup.json> --approve`.

---

## Directory & Module Map

| File / Folder | Purpose |
| :--- | :--- |
| `silislick.db` | Local SQLite WAL master ledger (`products`, `stock_pools` [`owned_local`, `returns_quarantine`, `in_transit`], `product_bom`, `sku_crosswalk`, `channel_listings`, `sync_runs`, `mutation_audit`, `alert_events`, `api_credentials_meta`, `channel_orders`, `channel_returns`, `order_inventory_deductions`, `shippo_labels`). Gitignored. |
| `.env` / `.env.example` | Isolated SiliSlick business API credentials (`.env` is gitignored; never commit or print secrets). |
| `silislick_ledger.py` | Layer A physical inventory CLI (`init`, `summary`, `drift`, `restock-plan`, `log-return`, `promote-return`, `kit`, `log-transfer`) with automatic migration from legacy split pools to unified `owned_local`. |
| `ops_db.py` | Shared ops schema migration, deterministic SKU/UPC crosswalk, unified `owned_local` + BOM allocation math, idempotent shipped-order deduction engine (`apply_shipped_order_deductions`), deduplicated alerts, and SQLite online backup retention. |
| `clients/common.py` | Secret-safe `.env` loader (`dotenv_values`), `429`/`5xx` `Retry-After` jittered backoff, and `401`/`403` single-refresh circuit breaker. |
| `clients/walmart.py` | Official Walmart Marketplace API v3 OAuth client (`15m` in-memory token). |
| `clients/shopify.py` | Official Shopify Admin GraphQL `2026-10` Dev Dashboard client (`24h` in-memory token). |
| `clients/sp_api.py` | Official Amazon SP-API pure-LWA client (zero AWS SigV4; FBA inventory summaries + non-PII orders & MFN items). |
| `clients/shippo.py` | Official GoShippo REST client (`2018-02-08`) returning non-PII shipping label/tracking summaries. |
| `clients/temu.py` | Ready-to-plug Temu Partner Platform Open API client (US router, uppercase MD5 signing, `bg.order.list.v2.get`). |
| `clients/tiktok.py` | Ready-to-plug TikTok Shop US Open API (`202309`) client (HMAC-SHA256 signing, `orders/search`). |
| `silislick_xray.py` | Strictly read-only multi-channel live audit updating `silislick.db` and `silislick/logs/latest_xray.json`. |
| `silislick_ops.py` | Headless read-only order poller, automatic daily X-Ray & Monday weekly backup runner, idempotent `owned_local` deduction trigger, Telegram alert router, and Windows Task Scheduler manager (`SiliSlick-OpsPoller`). |
| `silislick_sync.py` | HITL `--dry-run` $\rightarrow$ `--apply --approve` $\rightarrow$ `--rollback` mutation engine. |
| `silislick_wfs.py` | End-to-end Walmart WFS inbound CLI (`status`, `preview`, `create-shipment`, `box-label`, `quote`, `buy-label`). |
| `silislick_review.py` | Generates Print-to-PDF HTML+CSS and Markdown review packets in `silislick/reviews/` from live X-Ray + staged plans. |
| `plans/`, `backups/`, `reviews/`, `labels/`, `logs/` | Runtime artifacts and downloaded PDF labels (all gitignored). |

---

## Common Commands (PowerShell from Repo Root)

```powershell
# 1. Check physical stock & cross-channel drift (offline SQLite only)
.venv\Scripts\python.exe silislick\silislick_ledger.py summary
.venv\Scripts\python.exe silislick\silislick_ledger.py drift

# 2. Run read-only multi-channel X-Ray (Walmart + Shopify + Amazon + Shippo + optional Temu/TikTok)
.venv\Scripts\python.exe silislick\silislick_xray.py

# 2b. Headless poller, status dashboard, and Windows Task Scheduler registration
.venv\Scripts\python.exe silislick\silislick_ops.py --job poll_orders
.venv\Scripts\python.exe silislick\silislick_ops.py --job daily_ops_check --no-notify
.venv\Scripts\python.exe silislick\silislick_ops.py --job status
.venv\Scripts\python.exe silislick\silislick_ops.py --register-schedule

# 3. Stage --dry-run plans (zero live marketplace writes)
.venv\Scripts\python.exe silislick\silislick_sync.py --dry-run --action non_kittable_zero
.venv\Scripts\python.exe silislick\silislick_sync.py --dry-run --action repricing
.venv\Scripts\python.exe silislick\silislick_sync.py --dry-run --action oversell_caps
.venv\Scripts\python.exe silislick\silislick_sync.py --dry-run --action shopify_blog_quarantine

# 4. Generate plain-English Print-to-PDF HTML + Markdown Review Packet
.venv\Scripts\python.exe silislick\silislick_review.py

# 5. Apply an approved plan (requires explicit --approve; add --confirm-batch if >5 zero/unpublish ops)
.venv\Scripts\python.exe silislick\silislick_sync.py --apply silislick\plans\<plan_file>.json --approve

# 6. Roll back an applied plan from its pre-write backup
.venv\Scripts\python.exe silislick\silislick_sync.py --rollback silislick\backups\<pre_write_file>.json --approve

# 7. Run unit & guardrail tests (100% mocked HTTP, zero live calls)
.venv\Scripts\pytest.exe tests\test_silislick_ops.py tests\test_silislick_wfs.py -v
```

---

## WFS Inbound Workflow (`silislick_wfs.py`)

Configure default return/origin contact fields locally in `silislick/.env` (`WFS_RETURN_*` keys from `.env.example`—never commit personal addresses or phone numbers). Downloaded PDFs are saved to `silislick/labels/` (gitignored).

```powershell
# 1. Inspect an existing WFS shipment, its SKU lines, and live FedEx rate quote (read-only)
.venv\Scripts\python.exe silislick\silislick_wfs.py status --shipment-id 6458364WFB

# 2. Preview FC routing from a manifest JSON (read-only)
.venv\Scripts\python.exe silislick\silislick_wfs.py preview --manifest silislick\plans\wfs_manifest.json

# 3. Stage shipment creation (dry-run by default; add --approve to create live)
.venv\Scripts\python.exe silislick\silislick_wfs.py create-shipment --manifest silislick\plans\wfs_manifest.json
.venv\Scripts\python.exe silislick\silislick_wfs.py create-shipment --manifest silislick\plans\wfs_manifest.json --approve

# 4. Download WFS FC receiving box label PDF
.venv\Scripts\python.exe silislick\silislick_wfs.py box-label --shipment-id 6458364WFB

# 5. Request a read-only FedEx carrier rate quote (repeatable --box LxWxH@WEIGHT)
.venv\Scripts\python.exe silislick\silislick_wfs.py quote --shipment-id <SHIPMENT_ID> --box 19x13x12@31.2

# 6. Double-gated carrier booking + label PDF (dry-run without --approve; hard --max-cost cap)
.venv\Scripts\python.exe silislick\silislick_wfs.py buy-label --shipment-id <SHIPMENT_ID> --quote-id <QUOTE_ID> --max-cost 15.00
.venv\Scripts\python.exe silislick\silislick_wfs.py buy-label --shipment-id <SHIPMENT_ID> --quote-id <QUOTE_ID> --max-cost 15.00 --approve
```

**Live API Notes:**
- `GET /v3/token/detail` reports `"fulfillment": "no_access"` on this seller account even though all WFS endpoints return HTTP `200`.
- Legacy carrier endpoints (`carrier-rate-quotes`, `carrier-rate-quote/confirm`, `carrier-label/{shipmentId}`) are scheduled for Walmart sunset on **Feb 9, 2027**. `silislick_wfs.py` and `WalmartClient` default to Walmart's new WFS Preferred Carrier endpoints (`inbound-shipments-quote`, `v4/fulfillment/inbound-shipments-booking`, `generate-label`), with `--legacy` / `use_legacy=True` kept as an explicit fallback.

---

## Safety & Privacy Guardrails
- **Path A Privacy:** Bank statements, credit cards, tax returns, and brokerage accounts are strictly excluded. `.env` secrets stay in memory only and are never written to `silislick.db`, logs, review packets, or Vault notes.
- **Quarantine-First:** Shopify blog cleanup unpublishes (`isPublished: false`) instead of deleting, preserving all 2015–2023 human articles.
- **Governing Vault Docs:**
  - `Vault/3. Operations/3.3. Infrastructure & Logistics/3.3.2. Family & Care/Campaign - SiliSlick Turnaround/SiliSlick Agent - Operating Instructions.md`
  - `Vault/3. Operations/3.3. Infrastructure & Logistics/3.3.2. Family & Care/Campaign - SiliSlick Turnaround/Protocol - SiliSlick API Ops, Schedules & Alerts.md`
  - `Vault/3. Operations/3.3. Infrastructure & Logistics/3.3.2. Family & Care/Campaign - SiliSlick Turnaround/Campaign - SiliSlick Turnaround.md`
