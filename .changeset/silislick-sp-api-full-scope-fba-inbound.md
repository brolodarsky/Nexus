---
type: minor
---

Expand `silislick/clients/sp_api.py` to all 12 active Amazon SP-API domains (Reports `2021-06-30`, Catalog, Pricing, Fees, Finances, Sales, and Fulfillment Inbound `v2024-03-20` + v0 labels), add the HITL-gated `silislick/silislick_fba.py` Send-to-Amazon CLI, wire live SP-API restock reports into `silislick_xray.py`, and enforce `BOM_ONLY_COMPONENT_SKUS = {"MR-BLK-1"}` so Black 12" Magnetic Knife Bars remain reserved strictly for Starter Set BOM assembly.
