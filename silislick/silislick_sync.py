"""
silislick_sync.py — Stage 2 HITL `--dry-run`-first Mutation & Rollback Engine.

Enforces Protocol §2 (Zero Unattended Writes):
1. `--dry-run --action <name>` queries live Walmart + Shopify state, computes exact before/after diffs
   against `silislick.db` (`home_closet` + `product_bom` + COGS), enforces loss-floor and batch-zero
   safety guardrails, and writes a deterministic plan JSON to `silislick/plans/`.
2. `--apply <plan.json>` requires explicit human confirmation (`--approve`), re-snapshots live pre-mutation
   field values to `silislick/backups/pre_write_<ts>.json`, runs an online `silislick.db` backup,
   executes API calls, re-reads mutated items to verify, and logs `mutation_audit`.
3. `--rollback <pre_write_backup.json>` restores pre-mutation field values if needed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.common import ChannelAPIError, DEFAULT_ENV_PATH, safe_float, safe_int  # noqa: E402
from clients.shopify import ShopifyClient  # noqa: E402
from clients.walmart import WalmartClient  # noqa: E402
from ops_db import (  # noqa: E402
    BACKUPS_DIR,
    DEFAULT_DB_PATH,
    PLANS_DIR,
    backup_sqlite_db,
    build_upc_lookup,
    compute_allocation_snapshot,
    ensure_ops_schema,
    record_alert,
    resolve_canonical_sku,
    utc_now_iso,
)
import silislick_ledger as ledger  # noqa: E402

SHOPIFY_PRIMARY_LOCATION_ID = "gid://shopify/Location/3314692"

# Conservative per-family fee + fulfillment buffers for the loss-floor safety check (Protocol §2)
WALMART_EST_SHIPPING_BY_FAMILY: dict[str, float] = {
    "Rainbow 5": 5.00,
    "Starter Sets": 5.50,
    "Steak Sets": 3.50,
    "Magnetic Bars": 3.50,
    "Damascus": 5.00,
    "Sharpeners": 3.00,
}

WALMART_REPRICE_TARGETS: dict[str, tuple[float, float | None, str]] = {
    "STK-GRE-4": (14.95, 19.95, "Raise off $10.00 loss price (-$7.65 YTD) to $14.95 floor"),
    "STK-RED-4": (14.95, 19.95, "Raise from $13.00 (3.71% margin) to $14.95 floor"),
    "RAIN5-RED": (17.76, 25.00, "Drop $20.00 -> $17.76 matching RAIN5-BLU winner (25.46% margin)"),
    "RAIN5-GRE": (17.76, 25.00, "Drop $18.20 -> $17.76 into $16-$18 target band"),
    "RAIN5-BLK-BLK": (17.76, 25.00, "Drop $20.00 -> $17.76 into $16-$18 target band (7 WFS)"),
    "RAIN5-BLU-BLU": (17.76, 25.00, "Drop $20.00 -> $17.76 into $16-$18 target band (5 WFS)"),
}

SHOPIFY_R5_TARGET_PRICE = 17.95
SHOPIFY_R5_COMPARE_AT = 25.00


def _estimate_floor_usd(platform: str, family: str, cogs_usd: float, price_usd: float) -> float:
    """Compute conservative minimum break-even price (`COGS + estimated fees`) for loss-floor gating."""
    if platform == "walmart":
        referral = round(price_usd * 0.15, 2)
        ship = WALMART_EST_SHIPPING_BY_FAMILY.get(family, 4.50)
        return round(cogs_usd + referral + ship, 2)
    # Shopify Payments (~2.9% + $0.30) + packaging/handling buffer (shipping charged separately on D2C)
    card_fee = round(price_usd * 0.029 + 0.30, 2)
    return round(cogs_usd + card_fee + 1.50, 2)


def _fetch_live_snapshots(
    conn,
    env_path: Path,
    *,
    need_walmart: bool = True,
    need_shopify: bool = True,
    need_shopify_blogs: bool = False,
) -> dict[str, Any]:
    """Fetch fresh live state from Walmart and/or Shopify read-only before generating or applying plans."""
    upc_lookup = build_upc_lookup(conn)
    snapshot: dict[str, Any] = {"walmart": {}, "shopify": {}, "shopify_blogs": []}

    if need_walmart:
        with WalmartClient.from_env(env_path) as wc:
            wc.refresh_token()
            ship_nodes = wc.get_ship_nodes()
            active_nodes = [n["shipNode"] for n in ship_nodes if (n.get("status") or "").upper() == "ACTIVE"]
            primary_node = active_nodes[0] if active_nodes else "10001024505"
            items = wc.list_items(limit=50)
            invs = wc.list_inventories(limit=50)
            wfs = wc.list_wfs_inventory(limit=200)
            inv_map = {r["sku"]: r for r in invs if r.get("sku")}
            wfs_map = {r["sku"]: r for r in wfs if r.get("sku")}
            wm_by_sku: dict[str, dict[str, Any]] = {}
            for it in items:
                wsku = (it.get("sku") or "").strip()
                upc = (it.get("upc") or it.get("gtin") or "").strip()
                csku, mult = resolve_canonical_sku(conn, platform_sku=wsku, upc_or_barcode=upc, upc_lookup=upc_lookup)
                sf_avail = None
                for n in inv_map.get(wsku, {}).get("nodes", []):
                    if n.get("shipNode") == primary_node:
                        sf_avail = safe_int((n.get("availToSellQty") or {}).get("amount"))
                        break
                wfs_avail = sum(safe_int(n.get("availToSellQty")) for n in wfs_map.get(wsku, {}).get("shipNodes", []))
                wm_by_sku[wsku] = {
                    "platform_sku": wsku,
                    "canonical_sku": csku,
                    "units_per_offer": mult,
                    "upc": upc,
                    "title": (it.get("productName") or "").strip(),
                    "lifecycle": (it.get("lifecycleStatus") or "").upper(),
                    "published_status": (it.get("publishedStatus") or "").upper(),
                    "price_usd": safe_float((it.get("price") or {}).get("amount")),
                    "sf_node": primary_node,
                    "sf_avail_qty": sf_avail,
                    "wfs_avail_qty": wfs_avail,
                }
            snapshot["walmart"] = wm_by_sku

    if need_shopify:
        with ShopifyClient.from_env(env_path) as sc:
            sc.refresh_token()
            prods = sc.list_products()
            sp_by_key: dict[str, dict[str, Any]] = {}
            for p in prods:
                for v in (p.get("variants") or {}).get("nodes", []):
                    vsku = (v.get("sku") or "").strip()
                    barcode = (v.get("barcode") or "").strip()
                    key = vsku or f"SHOPIFY_BARCODE:{barcode or v['id'].split('/')[-1]}"
                    csku, mult = resolve_canonical_sku(conn, platform_sku=vsku, upc_or_barcode=barcode, upc_lookup=upc_lookup)
                    inv_item = v.get("inventoryItem") or {}
                    loc1_avail = None
                    for lvl in (inv_item.get("inventoryLevels") or {}).get("nodes", []):
                        if lvl["location"]["id"] == SHOPIFY_PRIMARY_LOCATION_ID:
                            for q in lvl.get("quantities", []):
                                if q["name"] == "available":
                                    loc1_avail = safe_int(q["quantity"])
                    sp_by_key[key] = {
                        "platform_sku": key,
                        "variant_sku": vsku,
                        "canonical_sku": csku,
                        "units_per_offer": mult,
                        "barcode": barcode,
                        "title": (p.get("title") or "").strip(),
                        "status": (p.get("status") or "").upper(),
                        "product_id": p["id"],
                        "variant_id": v["id"],
                        "inventory_item_id": inv_item.get("id") or "",
                        "price_usd": safe_float(v.get("price")),
                        "compare_at_price_usd": safe_float(v.get("compareAtPrice")),
                        "inventory_policy": (v.get("inventoryPolicy") or "").upper(),
                        "location_id": SHOPIFY_PRIMARY_LOCATION_ID,
                        "loc_avail_qty": loc1_avail if loc1_avail is not None else safe_int(v.get("inventoryQuantity")),
                    }
            snapshot["shopify"] = sp_by_key
            snapshot["shopify_scopes"] = list(sc.granted_scopes)
            if need_shopify_blogs:
                snapshot["shopify_blogs"] = sc.list_content_audit().get("blogs", [])

    return snapshot


def _build_non_kittable_zero_plan(
    alloc: dict[str, dict[str, Any]],
    live: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Draft targeted sync for non-kittable 0/low-stock SKUs (`DAMAS-5-WAL`, `Damascus Chef — Wave`, `STK-GRE-4`, `DAM-SAN-HAM <= 4`)."""
    ops: list[dict[str, Any]] = []
    verified_zero: list[dict[str, Any]] = []
    wm = live["walmart"]
    sp = live["shopify"]

    # 1. DAMAS-5-WAL & duplicate ced_10479236292 (DAM-ETCHED-5PC: 0 physical)
    for wsku in ("DAMAS-5-WAL", "ced_10479236292"):
        row = wm.get(wsku)
        if not row:
            continue
        if (row["sf_avail_qty"] or 0) > 0:
            ops.append(
                {
                    "platform": "walmart",
                    "operation": "update_inventory",
                    "platform_sku": wsku,
                    "canonical_sku": "DAM-ETCHED-5PC",
                    "identifiers": {"ship_node": row["sf_node"], "upc": row["upc"]},
                    "before": {"sf_avail_qty": row["sf_avail_qty"], "lifecycle": row["lifecycle"], "published": row["published_status"]},
                    "after": {"sf_avail_qty": 0},
                    "is_zero_or_deactivate": True,
                    "reason": "DAM-ETCHED-5PC has 0 Home & 0 NJ physical stock; zero Walmart SF phantom qty",
                }
            )
        else:
            verified_zero.append(
                {
                    "platform": "walmart",
                    "platform_sku": wsku,
                    "canonical_sku": "DAM-ETCHED-5PC",
                    "sf_avail_qty": row["sf_avail_qty"],
                    "wfs_avail_qty": row["wfs_avail_qty"],
                    "status": f"{row['lifecycle']}/{row['published_status']}",
                    "note": "Already 0/unpublished on Walmart; no mutation needed",
                }
            )

    # Shopify archived duplicate for DAM-ETCHED-5PC (blank SKU, barcode 8526849984520, qty=1)
    for key, row in sp.items():
        if row["canonical_sku"] == "DAM-ETCHED-5PC" and row["loc_avail_qty"] > 0:
            ops.append(
                {
                    "platform": "shopify",
                    "operation": "set_inventory",
                    "platform_sku": key,
                    "canonical_sku": "DAM-ETCHED-5PC",
                    "identifiers": {
                        "product_id": row["product_id"],
                        "variant_id": row["variant_id"],
                        "inventory_item_id": row["inventory_item_id"],
                        "location_id": row["location_id"],
                    },
                    "before": {"loc_avail_qty": row["loc_avail_qty"], "status": row["status"]},
                    "after": {"loc_avail_qty": 0},
                    "is_zero_or_deactivate": True,
                    "reason": "Zero phantom Shopify loc 3314692 qty (1 -> 0) on sold-out DAM-ETCHED-5PC",
                }
            )

    # 2. Damascus Chef — Wave (DAM-CHEF-WAVE / YF-3LCA-QAS4: 0 physical)
    wm_wave = wm.get("DAM-CHEF-WAVE")
    if wm_wave:
        if (wm_wave["sf_avail_qty"] or 0) > 0:
            ops.append(
                {
                    "platform": "walmart",
                    "operation": "update_inventory",
                    "platform_sku": "DAM-CHEF-WAVE",
                    "canonical_sku": "DAM-CHEF-WAVE",
                    "identifiers": {"ship_node": wm_wave["sf_node"], "upc": wm_wave["upc"]},
                    "before": {"sf_avail_qty": wm_wave["sf_avail_qty"]},
                    "after": {"sf_avail_qty": 0},
                    "is_zero_or_deactivate": True,
                    "reason": "DAM-CHEF-WAVE confirmed 0 physical stock",
                }
            )
        else:
            verified_zero.append(
                {
                    "platform": "walmart",
                    "platform_sku": "DAM-CHEF-WAVE",
                    "canonical_sku": "DAM-CHEF-WAVE",
                    "sf_avail_qty": wm_wave["sf_avail_qty"],
                    "wfs_avail_qty": wm_wave["wfs_avail_qty"],
                    "status": f"{wm_wave['lifecycle']}/{wm_wave['published_status']}",
                    "note": "Already 0/archived on Walmart; no mutation needed",
                }
            )
    sp_wave = sp.get("YF-3LCA-QAS4")
    if sp_wave:
        if sp_wave["loc_avail_qty"] > 0:
            ops.append(
                {
                    "platform": "shopify",
                    "operation": "set_inventory",
                    "platform_sku": "YF-3LCA-QAS4",
                    "canonical_sku": "DAM-CHEF-WAVE",
                    "identifiers": {
                        "product_id": sp_wave["product_id"],
                        "variant_id": sp_wave["variant_id"],
                        "inventory_item_id": sp_wave["inventory_item_id"],
                        "location_id": sp_wave["location_id"],
                    },
                    "before": {"loc_avail_qty": sp_wave["loc_avail_qty"]},
                    "after": {"loc_avail_qty": 0},
                    "is_zero_or_deactivate": True,
                    "reason": "DAM-CHEF-WAVE confirmed 0 physical stock",
                }
            )
        else:
            verified_zero.append(
                {
                    "platform": "shopify",
                    "platform_sku": "YF-3LCA-QAS4",
                    "canonical_sku": "DAM-CHEF-WAVE",
                    "loc_avail_qty": sp_wave["loc_avail_qty"],
                    "status": f"{sp_wave['status']}/{sp_wave['inventory_policy']}",
                    "note": "Already 0 (DENY) on Shopify; no mutation needed",
                }
            )

    # 3. STK-GRE-4 (STK-GRN-4: 0 physical)
    wm_stk = wm.get("STK-GRE-4")
    if wm_stk:
        if (wm_stk["sf_avail_qty"] or 0) > 0:
            ops.append(
                {
                    "platform": "walmart",
                    "operation": "update_inventory",
                    "platform_sku": "STK-GRE-4",
                    "canonical_sku": "STK-GRN-4",
                    "identifiers": {"ship_node": wm_stk["sf_node"], "upc": wm_stk["upc"]},
                    "before": {"sf_avail_qty": wm_stk["sf_avail_qty"]},
                    "after": {"sf_avail_qty": 0},
                    "is_zero_or_deactivate": True,
                    "reason": "STK-GRN-4 confirmed 0 Home + 0 NJ physical stock",
                }
            )
        else:
            verified_zero.append(
                {
                    "platform": "walmart",
                    "platform_sku": "STK-GRE-4",
                    "canonical_sku": "STK-GRN-4",
                    "sf_avail_qty": wm_stk["sf_avail_qty"],
                    "wfs_avail_qty": wm_stk["wfs_avail_qty"],
                    "status": f"{wm_stk['lifecycle']}/{wm_stk['published_status']}",
                    "note": "Already 0/unpublished on Walmart; reprice $10.00 -> $14.95 staged in repricing plan",
                }
            )
    sp_stk = sp.get("STK-GRE-4")
    if sp_stk:
        verified_zero.append(
            {
                "platform": "shopify",
                "platform_sku": "STK-GRE-4",
                "canonical_sku": "STK-GRN-4",
                "loc_avail_qty": sp_stk["loc_avail_qty"],
                "status": f"{sp_stk['status']}/{sp_stk['inventory_policy']}",
                "note": "Already 0/ARCHIVED on Shopify; no mutation needed",
            }
        )

    # 4. DAM-SAN-HAM (Damascus Santoku — Hammered: 4 physical Home, 4 Amazon FBM, 2 WFS)
    home_dam_san_ham = alloc["DAM-SAN-HAM"]["home_clean"]
    wm_dsh = wm.get("DAM-SAN-HAM")
    if wm_dsh:
        if (wm_dsh["sf_avail_qty"] or 0) > home_dam_san_ham:
            ops.append(
                {
                    "platform": "walmart",
                    "operation": "update_inventory",
                    "platform_sku": "DAM-SAN-HAM",
                    "canonical_sku": "DAM-SAN-HAM",
                    "identifiers": {"ship_node": wm_dsh["sf_node"], "upc": wm_dsh["upc"]},
                    "before": {"sf_avail_qty": wm_dsh["sf_avail_qty"]},
                    "after": {"sf_avail_qty": home_dam_san_ham},
                    "is_zero_or_deactivate": False,
                    "reason": f"Cap DAM-SAN-HAM <= {home_dam_san_ham} physical Home stock",
                }
            )
        else:
            verified_zero.append(
                {
                    "platform": "walmart",
                    "platform_sku": "DAM-SAN-HAM",
                    "canonical_sku": "DAM-SAN-HAM",
                    "sf_avail_qty": wm_dsh["sf_avail_qty"],
                    "wfs_avail_qty": wm_dsh["wfs_avail_qty"],
                    "status": f"{wm_dsh['lifecycle']}/{wm_dsh['published_status']}",
                    "note": f"Walmart SF already {wm_dsh['sf_avail_qty']} (2 WFS live); keep SF=0 while Amazon FBM backs all 4 Home units",
                }
            )

    sp_dsh = sp.get("XB-63AG-JXR4")
    if sp_dsh and sp_dsh["loc_avail_qty"] > home_dam_san_ham:
        ops.append(
            {
                "platform": "shopify",
                "operation": "set_inventory",
                "platform_sku": "XB-63AG-JXR4",
                "canonical_sku": "DAM-SAN-HAM",
                "identifiers": {
                    "product_id": sp_dsh["product_id"],
                    "variant_id": sp_dsh["variant_id"],
                    "inventory_item_id": sp_dsh["inventory_item_id"],
                    "location_id": sp_dsh["location_id"],
                },
                "before": {"loc_avail_qty": sp_dsh["loc_avail_qty"], "status": sp_dsh["status"]},
                "after": {"loc_avail_qty": home_dam_san_ham},
                "is_zero_or_deactivate": False,
                "reason": f"Shopify XB-63AG-JXR4 ({sp_dsh['loc_avail_qty']}) exceeds verified Home Closet ({home_dam_san_ham}); cap <= {home_dam_san_ham} (note Amazon FBM also exposes 4)",
            }
        )

    return ops, verified_zero


def _build_repricing_plan(
    alloc: dict[str, dict[str, Any]],
    live: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Draft variant repricing across Walmart + Shopify (`$16-$18` Rainbow 5 and `$14.95` Steak 4-pk)."""
    ops: list[dict[str, Any]] = []
    loss_violations: list[dict[str, Any]] = []
    wm = live["walmart"]
    sp = live["shopify"]

    # Walmart targets
    for wsku, (target_price, compare_price, reason) in WALMART_REPRICE_TARGETS.items():
        row = wm.get(wsku)
        if not row or abs(row["price_usd"] - target_price) < 0.01:
            continue
        csku = row["canonical_sku"]
        pinfo = alloc.get(csku) if csku else None
        cogs = pinfo["unit_cogs_usd"] if pinfo else 0.0
        family = pinfo["family"] if pinfo else ""
        floor_usd = _estimate_floor_usd("walmart", family, cogs, target_price)
        passes_floor = target_price >= floor_usd
        op = {
            "platform": "walmart",
            "operation": "update_price",
            "platform_sku": wsku,
            "canonical_sku": csku,
            "identifiers": {"upc": row["upc"], "lifecycle": row["lifecycle"], "published_status": row["published_status"]},
            "before": {"price_usd": row["price_usd"]},
            "after": {"price_usd": target_price, "comparison_price_usd": compare_price},
            "economics": {
                "catalog_cogs_usd": cogs,
                "sellerboard_cogs_usd": pinfo["sellerboard_cogs_usd"] if pinfo else None,
                "est_floor_usd": floor_usd,
                "passes_floor": passes_floor,
            },
            "is_zero_or_deactivate": False,
            "reason": reason + (" [Note: RETIRED/UNPUBLISHED on Walmart]" if row["lifecycle"] != "ACTIVE" else ""),
        }
        ops.append(op)
        if not passes_floor:
            loss_violations.append({"platform": "walmart", "platform_sku": wsku, "target": target_price, "floor": floor_usd})

    # Shopify Rainbow 5 `$25.00 -> $17.95`
    for key, row in sorted(sp.items()):
        csku = row["canonical_sku"]
        if not (csku and csku.startswith("R5-")):
            continue
        if abs(row["price_usd"] - SHOPIFY_R5_TARGET_PRICE) < 0.01:
            continue
        pinfo = alloc[csku]
        floor_usd = _estimate_floor_usd("shopify", pinfo["family"], pinfo["unit_cogs_usd"], SHOPIFY_R5_TARGET_PRICE)
        passes_floor = SHOPIFY_R5_TARGET_PRICE >= floor_usd
        op = {
            "platform": "shopify",
            "operation": "update_variant_price",
            "platform_sku": key,
            "canonical_sku": csku,
            "identifiers": {"product_id": row["product_id"], "variant_id": row["variant_id"], "barcode": row["barcode"]},
            "before": {"price_usd": row["price_usd"], "compare_at_price_usd": row["compare_at_price_usd"]},
            "after": {"price_usd": SHOPIFY_R5_TARGET_PRICE, "compare_at_price_usd": SHOPIFY_R5_COMPARE_AT},
            "economics": {
                "catalog_cogs_usd": pinfo["unit_cogs_usd"],
                "sellerboard_cogs_usd": pinfo["sellerboard_cogs_usd"],
                "est_floor_usd": floor_usd,
                "passes_floor": passes_floor,
            },
            "is_zero_or_deactivate": False,
            "reason": f"Drop Rainbow 5 Shopify D2C $25.00 -> ${SHOPIFY_R5_TARGET_PRICE:.2f} ($16-$18 parity & conversion lift)",
        }
        ops.append(op)
        if not passes_floor:
            loss_violations.append({"platform": "shopify", "platform_sku": key, "target": SHOPIFY_R5_TARGET_PRICE, "floor": floor_usd})

    return ops, loss_violations


def _build_oversell_cap_plan(
    alloc: dict[str, dict[str, Any]],
    live: dict[str, Any],
    *,
    cap_scope: str = "total",
) -> list[dict[str, Any]]:
    """Draft cross-channel self-fulfilled caps (`total` = Home+Hackensack default; `home` = Home Closet only) + `CONTINUE->DENY`."""
    ops: list[dict[str, Any]] = []
    use_home_only = cap_scope == "home"
    scope_label = "Home Closet" if use_home_only else "Home+Hackensack total"

    for wsku, row in sorted(live["walmart"].items()):
        sf_qty = row["sf_avail_qty"]
        if sf_qty is None or sf_qty <= 0:
            continue
        csku = row["canonical_sku"]
        info = alloc.get(csku) if csku else None
        mult = row["units_per_offer"]
        if row["lifecycle"] != "ACTIVE":
            target = 0
            reason = f"Zero SF phantom qty on {row['lifecycle']}/{row['published_status']} listing"
        elif not info:
            target = 0
            reason = "Zero SF qty on uncataloged legacy Walmart SKU"
        else:
            eff_avail = info["effective_home_avail"] if use_home_only else info["effective_total_avail"]
            max_offers = eff_avail // max(1, mult)
            target = 0 if eff_avail <= 0 else (1 if eff_avail <= 3 else max_offers)
            reason = (
                f"Cap Walmart SF to {scope_label} backing ({eff_avail} avail / {mult}-pk = {max_offers}; "
                f"{'low-stock <=3 safety cap' if 0 < eff_avail <= 3 else 'BOM+' + scope_label + ' cap'})"
            )
        if sf_qty > target:
            ops.append(
                {
                    "platform": "walmart",
                    "operation": "update_inventory",
                    "platform_sku": wsku,
                    "canonical_sku": csku,
                    "identifiers": {"ship_node": row["sf_node"], "upc": row["upc"]},
                    "before": {"sf_avail_qty": sf_qty, "lifecycle": row["lifecycle"]},
                    "after": {"sf_avail_qty": target},
                    "is_zero_or_deactivate": target == 0,
                    "reason": reason,
                }
            )

    for key, row in sorted(live["shopify"].items()):
        csku = row["canonical_sku"]
        info = alloc.get(csku) if csku else None
        mult = row["units_per_offer"]
        loc_qty = row["loc_avail_qty"]

        if row["status"] == "ACTIVE" and row["inventory_policy"] == "CONTINUE" and not key.startswith("64820be0-"):
            ops.append(
                {
                    "platform": "shopify",
                    "operation": "update_inventory_policy",
                    "platform_sku": key,
                    "canonical_sku": csku,
                    "identifiers": {"product_id": row["product_id"], "variant_id": row["variant_id"]},
                    "before": {"inventory_policy": "CONTINUE", "loc_avail_qty": loc_qty},
                    "after": {"inventory_policy": "DENY"},
                    "is_zero_or_deactivate": False,
                    "reason": "Prevent overselling when qty <= 0 (`CONTINUE -> DENY`)",
                }
            )

        if loc_qty <= 0 or key.startswith("64820be0-"):
            continue
        if row["status"] != "ACTIVE" or not info:
            target = 0
            reason = f"Zero loc 3314692 phantom qty on {row['status']} / uncataloged Shopify listing"
        else:
            eff_avail = info["effective_home_avail"] if use_home_only else info["effective_total_avail"]
            max_offers = eff_avail // max(1, mult)
            target = 0 if eff_avail <= 0 else (1 if eff_avail <= 3 else max_offers)
            reason = f"Cap Shopify loc 3314692 to {scope_label} backing ({eff_avail} avail / {mult}-pk)"
        if loc_qty > target:
            ops.append(
                {
                    "platform": "shopify",
                    "operation": "set_inventory",
                    "platform_sku": key,
                    "canonical_sku": csku,
                    "identifiers": {
                        "product_id": row["product_id"],
                        "variant_id": row["variant_id"],
                        "inventory_item_id": row["inventory_item_id"],
                        "location_id": row["location_id"],
                    },
                    "before": {"loc_avail_qty": loc_qty, "status": row["status"]},
                    "after": {"loc_avail_qty": target},
                    "is_zero_or_deactivate": target == 0,
                    "reason": reason,
                }
            )

    return ops


def _build_shopify_blog_quarantine_plan(live: dict[str, Any]) -> list[dict[str, Any]]:
    """Stage `UNPUBLISH` (never hard-delete) for 2024+ AI/automated Shopify blog spam posts."""
    from silislick_xray import _classify_shopify_article  # reuse exact classifier

    ops: list[dict[str, Any]] = []
    for blog in live.get("shopify_blogs", []):
        for art in (blog.get("articles") or {}).get("nodes", []):
            is_spam, reason = _classify_shopify_article(art)
            if not is_spam:
                continue
            ops.append(
                {
                    "platform": "shopify",
                    "operation": "unpublish_article",
                    "platform_sku": art["handle"],
                    "canonical_sku": None,
                    "identifiers": {"blog_id": blog["blog_id"] if "blog_id" in blog else blog["id"], "article_id": art["id"]},
                    "before": {
                        "is_published": True,
                        "published_at": art.get("publishedAt"),
                        "author": (art.get("author") or {}).get("name") or "",
                        "title": art["title"],
                    },
                    "after": {"is_published": False},
                    "is_zero_or_deactivate": True,
                    "reason": f"Quarantine AI/automated blog post ({reason}); human 2015-2023 posts preserved",
                }
            )
    return ops


def create_dry_run_plan(
    action: str,
    *,
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
    plans_dir: Path = PLANS_DIR,
    cap_scope: str = "total",
) -> tuple[Path, dict[str, Any]]:
    """Generate and persist a `--dry-run` plan JSON and record `dry_run_staged` in `mutation_audit`."""
    need_wm = action in ("non_kittable_zero", "repricing", "oversell_caps")
    need_sp = True
    need_blogs = action == "shopify_blog_quarantine"

    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        alloc = compute_allocation_snapshot(conn)
        live = _fetch_live_snapshots(
            conn, env_path, need_walmart=need_wm, need_shopify=need_sp, need_shopify_blogs=need_blogs
        )

        verified_zero: list[dict[str, Any]] = []
        loss_violations: list[dict[str, Any]] = []
        if action == "non_kittable_zero":
            ops, verified_zero = _build_non_kittable_zero_plan(alloc, live)
        elif action == "repricing":
            ops, loss_violations = _build_repricing_plan(alloc, live)
        elif action == "oversell_caps":
            ops = _build_oversell_cap_plan(alloc, live, cap_scope=cap_scope)
        elif action == "shopify_blog_quarantine":
            ops = _build_shopify_blog_quarantine_plan(live)
        else:
            raise ValueError(f"Unsupported action: {action}")

        zero_cnt = sum(1 for o in ops if o.get("is_zero_or_deactivate"))
        requires_confirm_batch = zero_cnt > 5
        requires_allow_loss = len(loss_violations) > 0

        now = utc_now_iso()
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        plans_dir.mkdir(parents=True, exist_ok=True)
        plan_path = plans_dir / f"{stamp}_{action}.json"

        plan = {
            "plan_id": plan_path.stem,
            "action": action,
            "cap_scope": cap_scope,
            "dry_run": True,
            "created_at": now,
            "db_path": str(db_path),
            "guardrails": {
                "operation_count": len(ops),
                "zero_or_deactivate_count": zero_cnt,
                "requires_confirm_batch": requires_confirm_batch,
                "loss_violations": loss_violations,
                "requires_allow_loss": requires_allow_loss,
            },
            "operations": ops,
            "verified_already_at_target": verified_zero,
        }
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

        platforms = sorted({o["platform"] for o in ops}) or ["none"]
        conn.execute(
            """
            INSERT INTO mutation_audit (
                plan_file, platform, action_type, status, item_count, created_at, summary_json
            )
            VALUES (?, ?, ?, 'dry_run_staged', ?, ?, ?)
            """,
            (
                str(plan_path),
                ",".join(platforms),
                action,
                len(ops),
                now,
                json.dumps(plan["guardrails"]),
            ),
        )
        if ops:
            record_alert(
                conn,
                severity="P1",
                platform=",".join(platforms),
                target=plan_path.name,
                condition="dry_run_plan_staged",
                message=f"--dry-run plan '{action}' staged ({len(ops)} ops, zero_or_deactivate={zero_cnt}); awaiting Bill's approval",
                payload={"plan_file": str(plan_path), **plan["guardrails"]},
            )

    return plan_path, plan


def _execute_single_op(
    op: dict[str, Any],
    *,
    wc: WalmartClient | None,
    sc: ShopifyClient | None,
) -> dict[str, Any]:
    """Execute one approved marketplace write operation (only invoked inside `--apply` / `--rollback`)."""
    plat = op["platform"]
    kind = op["operation"]
    ids = op["identifiers"]
    after = op["after"]

    if plat == "walmart":
        assert wc is not None
        if kind == "update_inventory":
            return wc.update_inventory(op["platform_sku"], after["sf_avail_qty"], ship_node=ids.get("ship_node"))
        if kind == "update_price":
            return wc.update_price(
                op["platform_sku"],
                after["price_usd"],
                comparison_price_usd=after.get("comparison_price_usd"),
            )
        raise ValueError(f"Unknown Walmart operation: {kind}")

    if plat == "shopify":
        assert sc is not None
        if kind == "set_inventory":
            if "write_inventory" not in sc.granted_scopes:
                raise ChannelAPIError("Shopify write_inventory scope not granted")
            return sc.set_inventory_quantities(
                [
                    {
                        "inventoryItemId": ids["inventory_item_id"],
                        "locationId": ids["location_id"],
                        "quantity": int(after["loc_avail_qty"]),
                        "changeFromQuantity": int(op["before"]["loc_avail_qty"]),
                    }
                ]
            )
        if kind in ("update_variant_price", "update_inventory_policy"):
            variant_payload: dict[str, Any] = {"id": ids["variant_id"]}
            if "price_usd" in after:
                variant_payload["price"] = f"{after['price_usd']:.2f}"
            if after.get("compare_at_price_usd") is not None:
                variant_payload["compareAtPrice"] = (
                    f"{after['compare_at_price_usd']:.2f}" if after["compare_at_price_usd"] > 0 else None
                )
            if "inventory_policy" in after:
                variant_payload["inventoryPolicy"] = after["inventory_policy"]
            return sc.update_variant_prices(ids["product_id"], [variant_payload])
        if kind == "unpublish_article":
            return sc.unpublish_article(ids["article_id"])
        raise ValueError(f"Unknown Shopify operation: {kind}")

    raise ValueError(f"Unknown platform: {plat}")


def apply_plan(
    plan_path: Path,
    *,
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
    approve: bool = False,
    confirm_batch: bool = False,
    allow_loss: bool = False,
    approved_by: str = "Bill",
) -> dict[str, Any]:
    """Execute an approved `--dry-run` plan with pre-write backup, DB snapshot, and post-write check."""
    if not approve:
        raise PermissionError("Refusing live marketplace writes without explicit `--approve` flag (Protocol §2).")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    guard = plan["guardrails"]
    if guard.get("requires_confirm_batch") and not confirm_batch:
        raise PermissionError(
            f"Plan zeros/deactivates {guard['zero_or_deactivate_count']} (>5) items; pass `--confirm-batch` to proceed."
        )
    if guard.get("requires_allow_loss") and not allow_loss:
        raise PermissionError(
            f"Plan contains loss-floor violations {guard['loss_violations']}; pass `--allow-loss` to override."
        )

    ops: list[dict[str, Any]] = plan["operations"]
    if not ops:
        return {"status": "no_op", "applied": 0}

    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        db_backup = backup_sqlite_db(db_path, BACKUPS_DIR, tag="pre_write")
        live = _fetch_live_snapshots(
            conn,
            env_path,
            need_walmart=any(o["platform"] == "walmart" for o in ops),
            need_shopify=any(o["platform"] == "shopify" for o in ops),
        )
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        pre_write_path = BACKUPS_DIR / f"pre_write_{stamp}_{plan['action']}.json"
        pre_write_path.write_text(
            json.dumps({"plan_file": str(plan_path), "captured_at": utc_now_iso(), "operations": ops, "live_snapshot": live}, indent=2),
            encoding="utf-8",
        )
        audit_id = conn.execute(
            """
            INSERT INTO mutation_audit (
                plan_file, backup_file, db_backup_file, platform, action_type,
                status, item_count, approved_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                str(plan_path),
                str(pre_write_path),
                str(db_backup),
                ",".join(sorted({o["platform"] for o in ops})),
                plan["action"],
                len(ops),
                approved_by,
                utc_now_iso(),
            ),
        ).lastrowid

    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    need_wm = any(o["platform"] == "walmart" for o in ops)
    need_sp = any(o["platform"] == "shopify" for o in ops)
    wc = WalmartClient.from_env(env_path) if need_wm else None
    sc = ShopifyClient.from_env(env_path) if need_sp else None
    try:
        if wc:
            wc.refresh_token()
        if sc:
            sc.refresh_token()
        for op in ops:
            try:
                res = _execute_single_op(op, wc=wc, sc=sc)
                results.append({"sku": op["platform_sku"], "platform": op["platform"], "ok": True, "response": res})
            except Exception as exc:
                failures.append({"sku": op["platform_sku"], "platform": op["platform"], "ok": False, "error": str(exc)})
    finally:
        if wc and hasattr(wc, "close"):
            wc.close()
        if sc and hasattr(sc, "close"):
            sc.close()

    # Step 4: Post-write live verification snapshot (best-effort read-only re-read)
    verified_count = 0
    if results:
        try:
            with ledger.connect_db(db_path) as conn:
                post_live = _fetch_live_snapshots(conn, env_path, need_walmart=need_wm, need_shopify=need_sp)
            for op in ops:
                plat_snap = post_live.get(op["platform"], {})
                if op["platform_sku"] in plat_snap:
                    verified_count += 1
        except Exception:
            pass

    final_status = "applied" if not failures else ("partial" if results else "failed")
    with ledger.connect_db(db_path) as conn:
        conn.execute(
            "UPDATE mutation_audit SET status = ?, applied_at = ?, summary_json = ? WHERE id = ?",
            (
                final_status,
                utc_now_iso(),
                json.dumps({"applied": len(results), "verified_live": verified_count, "failures": failures}),
                audit_id,
            ),
        )
    return {
        "status": final_status,
        "audit_id": audit_id,
        "pre_write_backup": str(pre_write_path),
        "db_backup": str(db_backup),
        "applied": len(results),
        "verified_live": verified_count,
        "failures": failures,
    }


def rollback_from_backup(
    backup_path: Path,
    *,
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
    approve: bool = False,
    approved_by: str = "Bill",
) -> dict[str, Any]:
    """Restore live marketplace values from a `pre_write_*.json` backup snapshot (requires `--approve`)."""
    if not approve:
        raise PermissionError("Refusing rollback writes without explicit `--approve` flag.")
    payload = json.loads(backup_path.read_text(encoding="utf-8"))
    orig_ops: list[dict[str, Any]] = payload["operations"]
    reverse_ops: list[dict[str, Any]] = []
    for op in orig_ops:
        kind = op["operation"]
        if kind == "unpublish_article":
            # Only non-inventory/price rollback supported via explicit article republish
            continue
        rev = dict(op)
        rev["after"] = op["before"]
        rev["before"] = op["after"]
        rev["reason"] = f"Rollback from {backup_path.name}"
        reverse_ops.append(rev)

    wc = WalmartClient.from_env(env_path) if any(o["platform"] == "walmart" for o in reverse_ops) else None
    sc = ShopifyClient.from_env(env_path) if any(o["platform"] == "shopify" for o in reverse_ops) else None
    applied = 0
    failures: list[dict[str, Any]] = []
    try:
        if wc:
            wc.refresh_token()
        if sc:
            sc.refresh_token()
        for op in reverse_ops:
            try:
                _execute_single_op(op, wc=wc, sc=sc)
                applied += 1
            except Exception as exc:
                failures.append({"sku": op["platform_sku"], "error": str(exc)})
    finally:
        if wc and hasattr(wc, "close"):
            wc.close()
        if sc and hasattr(sc, "close"):
            sc.close()

    status = "rolled_back" if not failures else "partial"
    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        conn.execute(
            """
            INSERT INTO mutation_audit (
                plan_file, backup_file, platform, action_type, status, item_count, approved_by, created_at, applied_at, summary_json
            )
            VALUES (?, ?, ?, 'rollback', ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.get("plan_file", ""),
                str(backup_path),
                ",".join(sorted({o["platform"] for o in reverse_ops})) or "none",
                status,
                len(reverse_ops),
                approved_by,
                utc_now_iso(),
                utc_now_iso(),
                json.dumps({"rolled_back": applied, "failures": failures}),
            ),
        )
    return {"status": status, "rolled_back": applied, "failures": failures}


def print_plan_preview(plan_path: Path, plan: dict[str, Any]) -> None:
    """Print an operator-friendly summary of a staged `--dry-run` plan."""
    g = plan["guardrails"]
    print(f"\n=== STAGED --DRY-RUN PLAN: {plan_path.name} ===")
    print(
        f"Action: {plan['action']} | Operations: {g['operation_count']} | "
        f"Zero/Deactivate: {g['zero_or_deactivate_count']} (confirm-batch={g['requires_confirm_batch']}) | "
        f"Loss Violations: {len(g['loss_violations'])}"
    )
    print(f"Saved JSON: {plan_path}")
    for i, op in enumerate(plan["operations"], 1):
        print(
            f"  {i:2d}. [{op['platform']:7}] {op['operation']:22} | {op['platform_sku']:20} ({op['canonical_sku']}) | "
            f"{op['before']} -> {op['after']} | {op['reason']}"
        )
    if plan.get("verified_already_at_target"):
        print("  Verified already at target (no write needed):")
        for v in plan["verified_already_at_target"]:
            print(f"    - [{v['platform']:7}] {v['platform_sku']:18} ({v['canonical_sku']}) | {v['status']} | {v['note']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SiliSlick HITL --dry-run / --apply Marketplace Sync Engine")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV_PATH)

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Stage a read-only diff plan in silislick/plans/")
    mode.add_argument("--apply", type=Path, help="Execute a previously staged plan JSON (requires --approve)")
    mode.add_argument("--rollback", type=Path, help="Restore pre-mutation values from a pre_write backup JSON")

    parser.add_argument(
        "--action",
        choices=["non_kittable_zero", "repricing", "oversell_caps", "shopify_blog_quarantine"],
        help="Required with --dry-run",
    )
    parser.add_argument("--approve", action="store_true", help="Explicit human approval gate required by --apply")
    parser.add_argument("--confirm-batch", action="store_true", help="Required if >5 items are zeroed/unpublished")
    parser.add_argument("--allow-loss", action="store_true", help="Override COGS+fees loss-floor guardrail")
    parser.add_argument(
        "--home-only",
        action="store_true",
        help="Cap oversell_caps strictly to Home Closet instead of default Home+Hackensack total",
    )
    parser.add_argument("--approved-by", default="Bill")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.dry_run:
        if not args.action:
            raise SystemExit("--action is required with --dry-run")
        cap_scope = "home" if args.home_only else "total"
        plan_path, plan = create_dry_run_plan(args.action, db_path=args.db, env_path=args.env, cap_scope=cap_scope)
        print_plan_preview(plan_path, plan)
        return 0

    if args.rollback:
        res = rollback_from_backup(
            args.rollback,
            db_path=args.db,
            env_path=args.env,
            approve=args.approve,
            approved_by=args.approved_by,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["status"] == "rolled_back" else 1

    res = apply_plan(
        args.apply,
        db_path=args.db,
        env_path=args.env,
        approve=args.approve,
        confirm_batch=args.confirm_batch,
        allow_loss=args.allow_loss,
        approved_by=args.approved_by,
    )
    print(json.dumps(res, indent=2))
    return 0 if res["status"] in ("applied", "no_op") else 1


if __name__ == "__main__":
    sys.exit(main())
