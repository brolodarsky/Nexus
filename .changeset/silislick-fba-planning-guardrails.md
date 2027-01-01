---
type: minor
---
### Added
- `silislick/silislick_xray.py` (`v0.5.3`): Ingested the 100-column `GET_FBA_INVENTORY_PLANNING_DATA` SP-API report into `channel_listings.raw_meta_json["fba_planning"]` (health status, days of supply, 7/30/60/90-day velocity, excess stock, age buckets, and 8-bracket Aged Inventory Surcharge totals), plus deterministic `fba_restock_anomalies` surfacing inflated/aged/Healthy restock alerts.
- `silislick/silislick_fba.py` (`v0.5.3`): Added `evaluate_fba_restock_candidates()`, `suggest-manifest` CLI subcommand, and `audit_manifest_items()` pre-flight guardrails blocking `BOM_ONLY_COMPONENT_SKUS`, `Excess`, active AIS, `Healthy >= 30` DOS, velocity inflation, unbuilt Starter Sets, and insufficient `owned_local` stock after open self-ship holdbacks.
- `tests/test_silislick_ops.py` & `tests/test_silislick_fba.py`: Added offline mocked tests for planning report ingestion, anomaly detection, `suggest-manifest` filtering, and fail-closed `create-plan --approve` gating (`33 passed`).

### Changed
- `silislick/silislick_fba.py`: Wired `audit_manifest_items()` into `create-plan` (fail-closed on `HARD` risk warnings unless `--allow-risky` is explicitly passed; warnings recorded in preview/receipt JSONs) while preserving the strict 5-column 1-page Pick & Pack Sheet layout.
- `silislick/README.md` & `silislick/CHANGELOG.md`: Documented the `SILISLICK-FBA-20261231-44U` lossy-projection diagnosis, `v0.5.3` guardrails, and `suggest-manifest` workflow.
