# SiliSlick Commerce & Inventory Toolkit (`silislick/`)

Automated, human-approved inventory, pricing, and storefront health toolkit for **SiliSlick Knives**, backed by a local SQLite ledger (`silislick.db`) and official marketplace APIs (Walmart Marketplace v3, Shopify Admin GraphQL `2026-10`, and upcoming Amazon SP-API).

---

## Safe 4-Stage Workflow (Zero Unattended Live Writes)

1. **Read-Only X-Ray (`silislick_xray.py`)**
   Pulls live listings, stock, prices, orders, returns, and blog content from Walmart and Shopify, compares them against verified physical stock (`home_closet`) and Starter Set Bills of Materials (`product_bom`) in `silislick.db`, and flags oversells, pricing gaps, and spam.
2. **Staged `--dry-run` Plans (`silislick_sync.py --dry-run`)**
   Computes exact before $\rightarrow$ after diffs and saves a JSON plan in `silislick/plans/` while enforcing automated guardrails (never price below `COGS + estimated fees` without `--allow-loss`; never zero/deactivate `>5` items without `--confirm-batch`).
3. **Human Visual Review Packet (`silislick_review.py`)**
   Converts the latest X-Ray and staged `--dry-run` JSON plans into a plain-English **Print-to-PDF HTML+CSS Review Packet** (`silislick/reviews/*.html`) and **Markdown companion** (`silislick/reviews/*.md`) so Bill and Leonard can inspect every change before anything touches live stores.
4. **Approved Apply & Rollback (`silislick_sync.py --apply <plan.json> --approve`)**
   Snapshots exact pre-mutation field values (`silislick/backups/pre_write_*.json`) and runs an online `silislick.db` backup (`sqlite3.Connection.backup()`) before sending API writes, then verifies applied state and logs to `mutation_audit`. Supports `--rollback <pre_write_backup.json> --approve`.

---

## Directory & Module Map

| File / Folder | Purpose |
| :--- | :--- |
| `silislick.db` | Local SQLite WAL master ledger (`products`, `stock_pools`, `product_bom`, `sku_crosswalk`, `channel_listings`, `sync_runs`, `mutation_audit`, `alert_events`, `api_credentials_meta`, `channel_orders`, `channel_returns`). Gitignored. |
| `.env` / `.env.example` | Isolated SiliSlick business API credentials (`.env` is gitignored; never commit or print secrets). |
| `silislick_ledger.py` | Layer A physical inventory CLI (`init`, `summary`, `drift`, `restock-plan`, `log-return`, `promote-return`, `kit`). |
| `ops_db.py` | Shared ops schema migration, deterministic SKU/UPC crosswalk, `Protocol §1.3` allocation/BOM math, deduplicated alerts, and SQLite online backup retention. |
| `clients/common.py` | Secret-safe `.env` loader (`dotenv_values`), `429`/`5xx` `Retry-After` jittered backoff, and `401`/`403` single-refresh circuit breaker. |
| `clients/walmart.py` | Official Walmart Marketplace API v3 OAuth client (`15m` in-memory token). |
| `clients/shopify.py` | Official Shopify Admin GraphQL `2026-10` Dev Dashboard client (`24h` in-memory token). |
| `silislick_xray.py` | Strictly read-only live audit across Walmart + Shopify updating `silislick.db` and `silislick/logs/latest_xray.json`. |
| `silislick_sync.py` | HITL `--dry-run` $\rightarrow$ `--apply --approve` $\rightarrow$ `--rollback` mutation engine. |
| `silislick_review.py` | Generates Print-to-PDF HTML+CSS and Markdown review packets in `silislick/reviews/` from live X-Ray + staged plans. |
| `plans/`, `backups/`, `reviews/`, `logs/` | Runtime artifacts (all gitignored). |

---

## Common Commands (PowerShell from Repo Root)

```powershell
# 1. Check physical stock & cross-channel drift (offline SQLite only)
.venv\Scripts\python.exe silislick\silislick_ledger.py summary
.venv\Scripts\python.exe silislick\silislick_ledger.py drift

# 2. Run read-only live Walmart + Shopify X-Ray
.venv\Scripts\python.exe silislick\silislick_xray.py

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
.venv\Scripts\pytest.exe tests\test_silislick_ops.py -v
```

---

## Safety & Privacy Guardrails
- **Path A Privacy:** Bank statements, credit cards, tax returns, and brokerage accounts are strictly excluded. `.env` secrets stay in memory only and are never written to `silislick.db`, logs, review packets, or Vault notes.
- **Quarantine-First:** Shopify blog cleanup unpublishes (`isPublished: false`) instead of deleting, preserving all 2015–2023 human articles.
- **Governing Vault Docs:**
  - `Vault/3. Operations/3.3. Infrastructure & Logistics/3.3.2. Family & Care/Campaign - SiliSlick Turnaround/SiliSlick Agent - Operating Instructions.md`
  - `Vault/3. Operations/3.3. Infrastructure & Logistics/3.3.2. Family & Care/Campaign - SiliSlick Turnaround/Protocol - SiliSlick API Ops, Schedules & Alerts.md`
  - `Vault/3. Operations/3.3. Infrastructure & Logistics/3.3.2. Family & Care/Campaign - SiliSlick Turnaround/Campaign - SiliSlick Turnaround.md`
