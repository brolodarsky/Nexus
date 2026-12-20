"""
silislick_xray.py — Stage 1 strictly read-only Walmart + Shopify live X-Ray.

Audits live Walmart Marketplace API v3 and Shopify Admin GraphQL (`2026-10`) listings,
inventory, pricing, orders, returns, and storefront blog/webhook clutter, cross-checks
everything against `silislick.db` (`home_closet` physical stock & `product_bom` Starter Sets),
updates Layer B/C (`sku_crosswalk`, `channel_listings`) + ops audit tables, and records
P0/P1/P2 alerts per `Protocol - SiliSlick API Ops, Schedules & Alerts.md`.

Zero live marketplace writes are performed by this module.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.common import ChannelAPIError, ChannelAuthError, DEFAULT_ENV_PATH, load_silislick_env, safe_float, safe_int  # noqa: E402
from clients.shopify import SHOPIFY_API_VERSION, ShopifyClient  # noqa: E402
from clients.walmart import WalmartClient  # noqa: E402
from ops_db import (  # noqa: E402
    DEFAULT_DB_PATH,
    LOGS_DIR,
    build_upc_lookup,
    compute_allocation_snapshot,
    ensure_ops_schema,
    record_alert,
    resolve_canonical_sku,
    utc_now_iso,
)
import silislick_ledger as ledger  # noqa: E402

TARGET_NON_KITTABLE_SKUS = {"DAM-ETCHED-5PC", "DAM-CHEF-WAVE", "STK-GRN-4", "DAM-SAN-HAM"}


def _ms_to_iso(ms_val: Any) -> str:
    if not ms_val:
        return ""
    try:
        return dt.datetime.fromtimestamp(int(ms_val) / 1000.0, tz=dt.timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError):
        return str(ms_val)


def _refresh_credentials_meta(
    conn: sqlite3.Connection,
    env_path: Path,
    *,
    walmart_ok: bool | None = None,
    shopify_scopes: list[str] | None = None,
) -> dict[str, str]:
    """Record credential presence and rotation metadata without ever reading/storing secret values."""
    env = load_silislick_env(env_path)
    now = utc_now_iso()
    presence = {k: bool(v) for k, v in env.items()}

    wm_ready = presence.get("WALMART_CLIENT_ID") and presence.get("WALMART_CLIENT_SECRET")
    wm_status = "live" if walmart_ok else ("auth_failed" if walmart_ok is False else ("configured" if wm_ready else "pending"))

    sp_ready = presence.get("SHOPIFY_STORE_DOMAIN") and presence.get("SHOPIFY_CLIENT_ID") and presence.get("SHOPIFY_CLIENT_SECRET")
    sp_status = "live" if shopify_scopes is not None else ("configured" if sp_ready else "pending")

    amz_keys = sum(bool(presence.get(k)) for k in ("SP_API_CLIENT_ID", "SP_API_CLIENT_SECRET", "SP_API_REFRESH_TOKEN"))
    amz_status = "live" if amz_keys == 3 else ("partial" if amz_keys > 0 else "pending")

    rows = [
        ("walmart", wm_status, "client_credentials_15m", "v3", "items,inventory,price,wfs,orders,returns", "", "", now if walmart_ok else "", "Walmart Marketplace API v3"),
        ("shopify", sp_status, "dev_dashboard_client_credentials_24h", SHOPIFY_API_VERSION, ",".join(shopify_scopes or []), "", "", now if shopify_scopes is not None else "", env.get("SHOPIFY_STORE_DOMAIN", "")),
        ("amazon_sp_api", amz_status, "lwa_oauth_refresh_1h", "SP-API", "7 non-PII Seller roles (SiliSlick Ops)", "2026-12-16", "2027-06-14", "", f"{amz_keys}/3 LWA keys set; awaiting Primary Authorize click for refresh token"),
        ("shippo", "configured" if presence.get("SHIPPO_API_TOKEN") else "pending", "static_live_token", "v1", "", "", "", "", "Optional GoShippo postage audit"),
        ("sellerboard_mcp", "available", "remote_oauth_mcp", "mcp", "read_only", "", "", "", "https://mcp.sellerboard.com/mcp"),
    ]
    for row in rows:
        conn.execute(
            """
            INSERT INTO api_credentials_meta (
                service, status, auth_type, api_version, scopes,
                secret_rotated_at, rotation_due_at, last_verified_at, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(service) DO UPDATE SET
                status = excluded.status,
                api_version = excluded.api_version,
                scopes = CASE WHEN excluded.scopes != '' THEN excluded.scopes ELSE api_credentials_meta.scopes END,
                secret_rotated_at = CASE WHEN excluded.secret_rotated_at != '' THEN excluded.secret_rotated_at ELSE api_credentials_meta.secret_rotated_at END,
                rotation_due_at = CASE WHEN excluded.rotation_due_at != '' THEN excluded.rotation_due_at ELSE api_credentials_meta.rotation_due_at END,
                last_verified_at = CASE WHEN excluded.last_verified_at != '' THEN excluded.last_verified_at ELSE api_credentials_meta.last_verified_at END,
                notes = excluded.notes
            """,
            row,
        )
    return {r[0]: r[1] for r in rows}


def _upsert_live_listing(
    conn: sqlite3.Connection,
    *,
    platform: str,
    platform_sku: str,
    canonical_sku: str | None,
    units_per_offer: int,
    upc_ean: str,
    title: str,
    external_id: str,
    external_variant_id: str,
    inventory_item_id: str,
    fulfillment_mode: str,
    listed_qty: int,
    wfs_or_fba_qty: int,
    price_usd: float,
    compare_at_price_usd: float,
    status: str,
    published_status: str,
    inventory_policy: str,
    snapshot_date: str,
    raw_meta: dict[str, Any],
) -> None:
    """Persist live channel state into Layer B (`sku_crosswalk`, if mapped) and Layer C (`channel_listings`)."""
    if canonical_sku:
        conn.execute(
            """
            INSERT INTO sku_crosswalk (
                platform, platform_sku, canonical_sku, units_per_offer,
                asin, fnsku, requires_x00_sticker, fulfillment_mode, notes,
                external_id, external_variant_id, inventory_item_id, upc_ean, title
            )
            VALUES (?, ?, ?, ?, '', '', 0, ?, '', ?, ?, ?, ?, ?)
            ON CONFLICT(platform, platform_sku) DO UPDATE SET
                canonical_sku = excluded.canonical_sku,
                units_per_offer = excluded.units_per_offer,
                fulfillment_mode = excluded.fulfillment_mode,
                external_id = excluded.external_id,
                external_variant_id = excluded.external_variant_id,
                inventory_item_id = excluded.inventory_item_id,
                upc_ean = excluded.upc_ean,
                title = excluded.title
            """,
            (
                platform,
                platform_sku,
                canonical_sku,
                units_per_offer,
                fulfillment_mode,
                external_id,
                external_variant_id,
                inventory_item_id,
                upc_ean,
                title,
            ),
        )

    conn.execute(
        """
        INSERT INTO channel_listings (
            platform, platform_sku, canonical_sku, listed_qty, price_usd, compare_at_price_usd,
            recommended_restock_qty, sales_30d, ytd_units, ytd_refunds, ytd_sales_usd,
            status, published_status, inventory_policy, wfs_or_fba_qty, snapshot_date, notes, raw_meta_json
        )
        VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0.0, ?, ?, ?, ?, ?, '', ?)
        ON CONFLICT(platform, platform_sku) DO UPDATE SET
            canonical_sku = COALESCE(excluded.canonical_sku, channel_listings.canonical_sku),
            listed_qty = excluded.listed_qty,
            price_usd = excluded.price_usd,
            compare_at_price_usd = excluded.compare_at_price_usd,
            status = excluded.status,
            published_status = excluded.published_status,
            inventory_policy = excluded.inventory_policy,
            wfs_or_fba_qty = excluded.wfs_or_fba_qty,
            snapshot_date = excluded.snapshot_date,
            raw_meta_json = excluded.raw_meta_json
        """,
        (
            platform,
            platform_sku,
            canonical_sku,
            listed_qty,
            price_usd,
            compare_at_price_usd,
            status,
            published_status,
            inventory_policy,
            wfs_or_fba_qty,
            snapshot_date,
            json.dumps(raw_meta),
        ),
    )


def pull_walmart_xray(
    conn: sqlite3.Connection,
    env_path: Path,
    upc_lookup: dict[str, tuple[str, int]],
    snapshot_date: str,
) -> dict[str, Any]:
    """Execute read-only Walmart Marketplace API v3 X-Ray and return structured findings."""
    with WalmartClient.from_env(env_path) as wc:
        wc.refresh_token()
        ship_nodes = wc.get_ship_nodes()
        items = wc.list_items(limit=50)
        inventories = wc.list_inventories(limit=50)
        wfs_invs = wc.list_wfs_inventory(limit=200)

        # SellerFulfilled + WFSFulfilled orders across 2026 YTD (Walmart limits single window ~180d)
        orders_sf = wc.list_orders("2026-01-01", limit=100)
        orders_wfs_h1 = wc.list_orders("2026-01-01", created_end_date="2026-06-20", ship_node_type="WFSFulfilled", limit=100)
        orders_wfs_h2 = wc.list_orders("2026-06-20", ship_node_type="WFSFulfilled", limit=100)
        returns = wc.list_returns("2026-01-01T00:00:00Z", limit=100)

    active_sf_nodes = [n for n in ship_nodes if (n.get("status") or "").upper() == "ACTIVE"]
    primary_sf_node = active_sf_nodes[0]["shipNode"] if active_sf_nodes else "10001024505"

    inv_by_sku = {r["sku"]: r for r in inventories if r.get("sku")}
    wfs_by_sku = {r["sku"]: r for r in wfs_invs if r.get("sku")}

    listing_records: list[dict[str, Any]] = []
    for it in sorted(items, key=lambda x: x.get("sku") or ""):
        wsku = (it.get("sku") or "").strip()
        upc = (it.get("upc") or it.get("gtin") or "").strip()
        canon_sku, units_per_offer = resolve_canonical_sku(
            conn, platform_sku=wsku, upc_or_barcode=upc, upc_lookup=upc_lookup
        )

        sf_nodes = inv_by_sku.get(wsku, {}).get("nodes", [])
        sf_avail = 0
        sf_input = 0
        sf_node_present = False
        for n in sf_nodes:
            if n.get("shipNode") == primary_sf_node:
                sf_node_present = True
                sf_avail = safe_int((n.get("availToSellQty") or {}).get("amount"))
                sf_input = safe_int((n.get("inputQty") or {}).get("amount"))
                break

        wfs_entry = wfs_by_sku.get(wsku, {})
        wfs_nodes = wfs_entry.get("shipNodes") or []
        wfs_avail = sum(safe_int(n.get("availToSellQty")) for n in wfs_nodes)
        wfs_onhand = sum(safe_int(n.get("onHandQty")) for n in wfs_nodes)

        mode_parts = []
        if wfs_onhand > 0 or wfs_avail > 0:
            mode_parts.append("WFS")
        if sf_avail > 0 or sf_node_present:
            mode_parts.append("SF")
        fulfillment_mode = "+".join(mode_parts) if mode_parts else "UNASSIGNED"

        price_usd = safe_float((it.get("price") or {}).get("amount"))
        lifecycle = (it.get("lifecycleStatus") or "").upper()
        pub_status = (it.get("publishedStatus") or "").upper()
        availability = it.get("availability") or ""
        reasons = (it.get("unpublishedReasons") or {}).get("reason") or []
        title = (it.get("productName") or "").strip()

        raw_meta = {
            "wpid": it.get("wpid") or "",
            "item_id": it.get("itemId") or "",
            "offer_id": wfs_entry.get("offerId") or "",
            "upc": upc,
            "lifecycle": lifecycle,
            "availability": availability,
            "primary_sf_node": primary_sf_node,
            "sf_node_present": sf_node_present,
            "sf_input_qty": sf_input,
            "sf_avail_qty": sf_avail,
            "wfs_avail_qty": wfs_avail,
            "wfs_onhand_qty": wfs_onhand,
            "unpublished_reasons": reasons,
        }

        _upsert_live_listing(
            conn,
            platform="walmart",
            platform_sku=wsku,
            canonical_sku=canon_sku,
            units_per_offer=units_per_offer,
            upc_ean=upc,
            title=title,
            external_id=str(it.get("wpid") or ""),
            external_variant_id=str(it.get("itemId") or ""),
            inventory_item_id=str(wfs_entry.get("offerId") or ""),
            fulfillment_mode=fulfillment_mode,
            listed_qty=sf_avail,
            wfs_or_fba_qty=wfs_avail,
            price_usd=price_usd,
            compare_at_price_usd=0.0,
            status=lifecycle.lower() or "unknown",
            published_status=pub_status,
            inventory_policy=availability,
            snapshot_date=snapshot_date,
            raw_meta=raw_meta,
        )

        listing_records.append(
            {
                "platform_sku": wsku,
                "canonical_sku": canon_sku,
                "units_per_offer": units_per_offer,
                "upc": upc,
                "title": title,
                "lifecycle": lifecycle,
                "published_status": pub_status,
                "availability": availability,
                "price_usd": price_usd,
                "sf_node_present": sf_node_present,
                "sf_avail_qty": sf_avail,
                "sf_input_qty": sf_input,
                "wfs_avail_qty": wfs_avail,
                "wfs_onhand_qty": wfs_onhand,
                "fulfillment_mode": fulfillment_mode,
                "unpublished_reasons": reasons,
            }
        )

    # Persist non-PII orders
    all_orders: dict[str, dict[str, Any]] = {}
    for o in orders_sf + orders_wfs_h1 + orders_wfs_h2:
        oid = str(o.get("purchaseOrderId") or "")
        if oid:
            all_orders[oid] = o

    open_sf_orders: list[dict[str, Any]] = []
    for oid, o in all_orders.items():
        ship_info = o.get("shippingInfo") or {}
        ship_node_type = (o.get("shipNode") or {}).get("type") or "SellerFulfilled"
        order_date = _ms_to_iso(o.get("orderDate"))
        ship_by = _ms_to_iso(ship_info.get("estimatedShipDate"))
        lines = (o.get("orderLines") or {}).get("orderLine") or []
        if isinstance(lines, dict):
            lines = [lines]

        items_summary = []
        statuses: list[str] = []
        subtotal = 0.0
        shipping = 0.0
        total_units = 0
        for ln in lines:
            sku = (ln.get("item") or {}).get("sku") or ""
            qty = safe_int((ln.get("orderLineQuantity") or {}).get("amount"))
            total_units += qty
            line_statuses = (ln.get("orderLineStatuses") or {}).get("orderLineStatus") or []
            st = (line_statuses[0].get("status") if line_statuses else "") or "Unknown"
            statuses.append(st)
            charges = (ln.get("charges") or {}).get("charge") or []
            if isinstance(charges, dict):
                charges = [charges]
            for ch in charges:
                amt = safe_float((ch.get("chargeAmount") or {}).get("amount"))
                if (ch.get("chargeType") or "").upper() == "SHIPPING":
                    shipping += amt
                else:
                    subtotal += amt
            items_summary.append({"sku": sku, "qty": qty, "status": st})

        agg_status = statuses[0] if len(set(statuses)) == 1 and statuses else ",".join(sorted(set(statuses)))
        conn.execute(
            """
            INSERT INTO channel_orders (
                platform, order_id, order_date, ship_by_date, fulfillment_mode, status,
                line_count, total_units, subtotal_usd, shipping_usd, refunded_usd, total_usd,
                items_json, snapshot_date
            )
            VALUES ('walmart', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?)
            ON CONFLICT(platform, order_id) DO UPDATE SET
                status = excluded.status,
                ship_by_date = excluded.ship_by_date,
                fulfillment_mode = excluded.fulfillment_mode,
                items_json = excluded.items_json,
                snapshot_date = excluded.snapshot_date
            """,
            (
                oid,
                order_date,
                ship_by,
                ship_node_type,
                agg_status,
                len(lines),
                total_units,
                round(subtotal, 2),
                round(shipping, 2),
                round(subtotal + shipping, 2),
                json.dumps(items_summary),
                snapshot_date,
            ),
        )
        if ship_node_type == "SellerFulfilled" and any(s in ("Created", "Acknowledged") for s in statuses):
            open_sf_orders.append(
                {
                    "order_id": oid,
                    "order_date": order_date,
                    "ship_by_date": ship_by,
                    "status": agg_status,
                    "items": items_summary,
                }
            )

    # Persist non-PII returns
    returns_summary: list[dict[str, Any]] = []
    for ro in returns:
        rid = str(ro.get("returnOrderId") or "")
        oid = str(ro.get("customerOrderId") or "")
        rdate = ro.get("returnOrderDate") or ""
        for rl in ro.get("returnOrderLines") or []:
            rsku = ((rl.get("item") or {}).get("sku") or "").strip()
            canon_sku, _ = resolve_canonical_sku(conn, platform_sku=rsku, upc_lookup=upc_lookup)
            qty = safe_int((rl.get("quantity") or {}).get("measurementValue"), 1)
            refund_usd = safe_float((rl.get("refundedAmount") or {}).get("currencyAmount") or (rl.get("unitPrice") or {}).get("currencyAmount"))
            reason = rl.get("returnReason") or ""
            rstatus = rl.get("status") or ro.get("status") or ""
            conn.execute(
                """
                INSERT INTO channel_returns (
                    platform, return_id, order_id, return_date, platform_sku, canonical_sku,
                    qty, refund_usd, reason, status, snapshot_date
                )
                VALUES ('walmart', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, return_id, platform_sku) DO UPDATE SET
                    canonical_sku = excluded.canonical_sku,
                    qty = excluded.qty,
                    refund_usd = excluded.refund_usd,
                    reason = excluded.reason,
                    status = excluded.status,
                    snapshot_date = excluded.snapshot_date
                """,
                (rid, oid, rdate, rsku, canon_sku or "", qty, round(refund_usd, 2), reason, rstatus, snapshot_date),
            )
            returns_summary.append(
                {"return_id": rid, "return_date": rdate, "sku": rsku, "canonical_sku": canon_sku, "reason": reason, "qty": qty}
            )

    return {
        "ship_nodes": ship_nodes,
        "primary_sf_node": primary_sf_node,
        "listings": listing_records,
        "orders_total": len(all_orders),
        "orders_sf": len(orders_sf),
        "orders_wfs": len(orders_wfs_h1) + len(orders_wfs_h2),
        "open_sf_orders": open_sf_orders,
        "returns": returns_summary,
    }


def _classify_shopify_article(article: dict[str, Any]) -> tuple[bool, str]:
    """Heuristically flag 2024+ AI SEO spam articles while preserving 2015–2023 human posts."""
    pub_at = article.get("publishedAt") or ""
    author = ((article.get("author") or {}).get("name") or "").strip()
    title = article.get("title") or ""
    year = safe_int(pub_at[:4], 0)

    if not article.get("isPublished"):
        return False, "already_draft"
    if year and year <= 2023:
        return False, "human_era_pre_2024"
    if author in {"StoreSEO AI", "SiliSlick stuff", "Silislick.com Staff", "Silislick.com Mitarbeiter", "Editorial Team"}:
        return True, f"ai_author:{author}"
    if year >= 2024 and author in {"Leonard Volodarsky", "Leonard V", "Leonard"}:
        return True, f"2024+_auto_post:{author}"
    if "Anrdoezrs" in title:
        return True, "hallucinated_keyword"
    return False, "manual_review"


def pull_shopify_xray(
    conn: sqlite3.Connection,
    env_path: Path,
    upc_lookup: dict[str, tuple[str, int]],
    snapshot_date: str,
) -> dict[str, Any]:
    """Execute read-only Shopify Admin GraphQL X-Ray and return structured findings."""
    with ShopifyClient.from_env(env_path) as sc:
        sc.refresh_token()
        scopes = list(sc.granted_scopes)
        shop_meta = sc.get_shop_and_locations()
        products = sc.list_products()
        content_audit = sc.list_content_audit()
        orders_note = ""
        orders: list[dict[str, Any]] = []
        try:
            orders = sc.list_orders("2026-01-01T00:00:00Z")
        except ChannelAPIError as exc:
            orders_note = str(exc)

    listing_records: list[dict[str, Any]] = []
    location_ids: set[str] = set()
    for p in products:
        pid = p["id"]
        prod_status = (p.get("status") or "").upper()
        title = (p.get("title") or "").strip()
        for v in (p.get("variants") or {}).get("nodes", []):
            vsku = (v.get("sku") or "").strip()
            barcode = (v.get("barcode") or "").strip()
            # Deterministic platform key even when Shopify variant SKU is blank
            storage_sku = vsku or f"SHOPIFY_BARCODE:{barcode or v['id'].split('/')[-1]}"
            canon_sku, units_per_offer = resolve_canonical_sku(
                conn, platform_sku=vsku, upc_or_barcode=barcode, upc_lookup=upc_lookup
            )

            inv_item = v.get("inventoryItem") or {}
            levels = (inv_item.get("inventoryLevels") or {}).get("nodes", [])
            loc_map: dict[str, dict[str, int]] = {}
            for lvl in levels:
                loc_id = lvl["location"]["id"].split("/")[-1]
                location_ids.add(loc_id)
                qdict = {q["name"]: safe_int(q["quantity"]) for q in lvl.get("quantities", [])}
                loc_map[loc_id] = qdict

            primary_loc_qty = (loc_map.get("3314692") or {}).get("available", safe_int(v.get("inventoryQuantity")))
            secondary_loc_qty = (loc_map.get("67442016303") or {}).get("available", 0)
            price_usd = safe_float(v.get("price"))
            compare_usd = safe_float(v.get("compareAtPrice"))
            inv_policy = (v.get("inventoryPolicy") or "").upper()

            raw_meta = {
                "product_id": pid,
                "variant_id": v["id"],
                "inventory_item_id": inv_item.get("id") or "",
                "handle": p.get("handle") or "",
                "vendor": p.get("vendor") or "",
                "product_type": p.get("productType") or "",
                "barcode": barcode,
                "variant_sku": vsku,
                "tracked": bool(inv_item.get("tracked")),
                "total_inventory": safe_int(v.get("totalInventory")),
                "locations": loc_map,
            }

            _upsert_live_listing(
                conn,
                platform="shopify",
                platform_sku=storage_sku,
                canonical_sku=canon_sku,
                units_per_offer=units_per_offer,
                upc_ean=barcode,
                title=title,
                external_id=pid,
                external_variant_id=v["id"],
                inventory_item_id=inv_item.get("id") or "",
                fulfillment_mode="SHOPIFY_LOC_3314692",
                listed_qty=primary_loc_qty,
                wfs_or_fba_qty=secondary_loc_qty,
                price_usd=price_usd,
                compare_at_price_usd=compare_usd,
                status=prod_status.lower(),
                published_status=prod_status,
                inventory_policy=inv_policy,
                snapshot_date=snapshot_date,
                raw_meta=raw_meta,
            )

            listing_records.append(
                {
                    "platform_sku": storage_sku,
                    "variant_sku": vsku,
                    "canonical_sku": canon_sku,
                    "units_per_offer": units_per_offer,
                    "barcode": barcode,
                    "title": title,
                    "handle": p.get("handle") or "",
                    "vendor": p.get("vendor") or "",
                    "status": prod_status,
                    "price_usd": price_usd,
                    "compare_at_price_usd": compare_usd,
                    "inventory_policy": inv_policy,
                    "total_inventory": safe_int(v.get("totalInventory")),
                    "primary_loc_id": "gid://shopify/Location/3314692",
                    "primary_loc_qty": primary_loc_qty,
                    "secondary_loc_qty": secondary_loc_qty,
                    "locations": loc_map,
                    "product_id": pid,
                    "variant_id": v["id"],
                    "inventory_item_id": inv_item.get("id") or "",
                }
            )

    blog_summary: list[dict[str, Any]] = []
    spam_candidates: list[dict[str, Any]] = []
    for b in content_audit.get("blogs", []):
        arts = (b.get("articles") or {}).get("nodes", [])
        pub_count = sum(1 for a in arts if a.get("isPublished"))
        authors = Counter(((a.get("author") or {}).get("name") or "Unknown") for a in arts)
        blog_spam = 0
        for a in arts:
            is_spam, reason = _classify_shopify_article(a)
            if is_spam:
                blog_spam += 1
                spam_candidates.append(
                    {
                        "blog_title": b["title"],
                        "article_id": a["id"],
                        "title": a["title"],
                        "handle": a["handle"],
                        "author": ((a.get("author") or {}).get("name") or ""),
                        "published_at": a.get("publishedAt") or "",
                        "reason": reason,
                    }
                )
        blog_summary.append(
            {
                "blog_id": b["id"],
                "title": b["title"],
                "handle": b["handle"],
                "total_articles": len(arts),
                "published_articles": pub_count,
                "draft_articles": len(arts) - pub_count,
                "spam_candidates": blog_spam,
                "authors": dict(authors),
            }
        )

    return {
        "scopes": scopes,
        "shop": shop_meta.get("shop") or {},
        "locations_warning": shop_meta.get("locations_warning") or "",
        "location_ids_seen": sorted(location_ids),
        "listings": listing_records,
        "orders_count": len(orders),
        "orders_note": orders_note,
        "blogs": blog_summary,
        "spam_candidates_count": len(spam_candidates),
        "spam_candidates": spam_candidates,
        "pages": content_audit.get("pages") or [],
        "url_redirects": content_audit.get("url_redirects") or [],
        "webhooks": content_audit.get("webhooks") or [],
        "content_warnings": content_audit.get("warnings") or [],
    }


def build_crosscheck_report(
    conn: sqlite3.Connection,
    walmart_data: dict[str, Any] | None,
    shopify_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Cross-check live Walmart + Shopify snapshots against `silislick.db` 2-tier stock (`Home` vs. `Home + Hackensack`)."""
    alloc = compute_allocation_snapshot(conn)
    oversells: list[dict[str, Any]] = []
    hackensack_pickup_notices: list[dict[str, Any]] = []
    target_flags: list[dict[str, Any]] = []
    starter_bom_rows: list[dict[str, Any]] = []
    continue_policy_risks: list[dict[str, Any]] = []
    pricing_flags: list[dict[str, Any]] = []

    # Index Sellerboard Walmart YTD for net-profit context
    sb_ytd_map = {
        r["platform_sku"]: {
            "ytd_units": r["ytd_units"],
            "ytd_refunds": r["ytd_refunds"],
            "ytd_sales_usd": r["ytd_sales_usd"],
        }
        for r in conn.execute(
            "SELECT platform_sku, ytd_units, ytd_refunds, ytd_sales_usd FROM channel_listings WHERE platform = 'walmart'"
        ).fetchall()
    }

    if walmart_data:
        for rec in walmart_data["listings"]:
            csku = rec["canonical_sku"]
            wsku = rec["platform_sku"]
            info = alloc.get(csku) if csku else None
            mult = rec["units_per_offer"]
            sf_qty = rec["sf_avail_qty"]
            wfs_qty = rec["wfs_avail_qty"]
            eff_home = info["effective_home_avail"] if info else 0
            eff_total = info["effective_total_avail"] if info else 0
            nj_clean = info["nj_clean"] if info else 0
            is_active = rec["lifecycle"] == "ACTIVE"
            max_total_offers = eff_total // max(1, mult)
            safe_cap = 0 if (not info or not is_active or eff_total <= 0) else (1 if eff_total <= 3 else max_total_offers)

            if csku in TARGET_NON_KITTABLE_SKUS or wsku in ("DAMAS-5-WAL", "ced_10479236292", "DAM-CHEF-WAVE", "STK-GRE-4", "DAM-SAN-HAM"):
                target_flags.append(
                    {
                        "platform": "walmart",
                        "platform_sku": wsku,
                        "canonical_sku": csku,
                        "home_clean": info["home_clean"] if info else 0,
                        "nj_clean": nj_clean,
                        "sf_avail": sf_qty,
                        "wfs_avail": wfs_qty,
                        "price_usd": rec["price_usd"],
                        "lifecycle": rec["lifecycle"],
                        "published_status": rec["published_status"],
                    }
                )

            exposed = sf_qty * mult
            if sf_qty > 0 and (not info or not is_active or exposed > eff_total):
                oversells.append(
                    {
                        "platform": "walmart",
                        "platform_sku": wsku,
                        "canonical_sku": csku,
                        "lifecycle": rec["lifecycle"],
                        "published_status": rec["published_status"],
                        "listed_qty": sf_qty,
                        "units_per_offer": mult,
                        "exposed_units": exposed,
                        "effective_home_avail": eff_home,
                        "effective_total_avail": eff_total,
                        "nj_clean": nj_clean,
                        "recommended_cap": safe_cap,
                        "is_kitted": bool(info["is_kitted_bundle"]) if info else False,
                    }
                )
            elif sf_qty > 0 and info and is_active and exposed > eff_home:
                hackensack_pickup_notices.append(
                    {
                        "platform": "walmart",
                        "platform_sku": wsku,
                        "canonical_sku": csku,
                        "listed_qty": sf_qty,
                        "units_per_offer": mult,
                        "exposed_units": exposed,
                        "effective_home_avail": eff_home,
                        "effective_total_avail": eff_total,
                        "nj_clean": nj_clean,
                        "home_shortfall": exposed - eff_home,
                        "is_kitted": bool(info["is_kitted_bundle"]),
                    }
                )

            # Repricing flags on Walmart
            price = rec["price_usd"]
            if csku and csku.startswith("R5-") and price > 18.0:
                pricing_flags.append(
                    {
                        "platform": "walmart",
                        "platform_sku": wsku,
                        "canonical_sku": csku,
                        "current_price": price,
                        "target_price": 17.76,
                        "reason": "Rainbow 5 >$18 ceiling; align to RAIN5-BLU $17.76 winner (25.46% margin)",
                        "ytd": sb_ytd_map.get(wsku, {}),
                    }
                )
            elif wsku in ("STK-GRE-4", "STK-RED-4") and price < 14.95:
                pricing_flags.append(
                    {
                        "platform": "walmart",
                        "platform_sku": wsku,
                        "canonical_sku": csku,
                        "current_price": price,
                        "target_price": 14.95,
                        "reason": "Steak 4-Pk below $14.95 floor (STK-GRE-4 lost -$7.65 @ $10; STK-RED-4 3.71% mgn @ $13)",
                        "ytd": sb_ytd_map.get(wsku, {}),
                    }
                )

            if info and info["is_kitted_bundle"]:
                starter_bom_rows.append(
                    {
                        "platform": "walmart",
                        "platform_sku": wsku,
                        "canonical_sku": csku,
                        "prebuilt_home": info["prebuilt_home"],
                        "buildable_home": info["buildable_home"],
                        "effective_home_avail": eff_home,
                        "sf_avail": sf_qty,
                        "wfs_avail": wfs_qty,
                        "price_usd": price,
                        "published_status": rec["published_status"],
                    }
                )

    if shopify_data:
        for rec in shopify_data["listings"]:
            csku = rec["canonical_sku"]
            ssku = rec["platform_sku"]
            info = alloc.get(csku) if csku else None
            mult = rec["units_per_offer"]
            loc_qty = rec["primary_loc_qty"]
            eff_home = info["effective_home_avail"] if info else 0
            eff_total = info["effective_total_avail"] if info else 0
            nj_clean = info["nj_clean"] if info else 0
            is_active = rec["status"] == "ACTIVE"
            max_total_offers = eff_total // max(1, mult)
            safe_cap = 0 if (not info or not is_active or eff_total <= 0) else (1 if eff_total <= 3 else max_total_offers)

            if csku in TARGET_NON_KITTABLE_SKUS:
                target_flags.append(
                    {
                        "platform": "shopify",
                        "platform_sku": ssku,
                        "canonical_sku": csku,
                        "home_clean": info["home_clean"] if info else 0,
                        "nj_clean": nj_clean,
                        "primary_loc_qty": loc_qty,
                        "secondary_loc_qty": rec["secondary_loc_qty"],
                        "price_usd": rec["price_usd"],
                        "status": rec["status"],
                        "inventory_policy": rec["inventory_policy"],
                    }
                )

            exposed = loc_qty * mult
            if loc_qty > 0 and (not info or not is_active or exposed > eff_total):
                oversells.append(
                    {
                        "platform": "shopify",
                        "platform_sku": ssku,
                        "canonical_sku": csku,
                        "lifecycle": rec["status"],
                        "published_status": rec["inventory_policy"],
                        "listed_qty": loc_qty,
                        "units_per_offer": mult,
                        "exposed_units": exposed,
                        "effective_home_avail": eff_home,
                        "effective_total_avail": eff_total,
                        "nj_clean": nj_clean,
                        "recommended_cap": safe_cap,
                        "is_kitted": bool(info["is_kitted_bundle"]) if info else False,
                    }
                )
            elif loc_qty > 0 and info and is_active and exposed > eff_home:
                hackensack_pickup_notices.append(
                    {
                        "platform": "shopify",
                        "platform_sku": ssku,
                        "canonical_sku": csku,
                        "listed_qty": loc_qty,
                        "units_per_offer": mult,
                        "exposed_units": exposed,
                        "effective_home_avail": eff_home,
                        "effective_total_avail": eff_total,
                        "nj_clean": nj_clean,
                        "home_shortfall": exposed - eff_home,
                        "is_kitted": bool(info["is_kitted_bundle"]),
                    }
                )

            if rec["inventory_policy"] == "CONTINUE" and rec["status"] == "ACTIVE":
                continue_policy_risks.append(
                    {
                        "platform_sku": ssku,
                        "canonical_sku": csku,
                        "title": rec["title"],
                        "primary_loc_qty": loc_qty,
                        "effective_home_avail": eff_home,
                    }
                )

            price = rec["price_usd"]
            if csku and csku.startswith("R5-") and price > 18.0:
                pricing_flags.append(
                    {
                        "platform": "shopify",
                        "platform_sku": ssku,
                        "canonical_sku": csku,
                        "current_price": price,
                        "target_price": 17.95,
                        "reason": "Rainbow 5 at $25.00 (> $16-$18 target parity)",
                    }
                )

            if info and info["is_kitted_bundle"]:
                starter_bom_rows.append(
                    {
                        "platform": "shopify",
                        "platform_sku": ssku,
                        "canonical_sku": csku,
                        "prebuilt_home": info["prebuilt_home"],
                        "buildable_home": info["buildable_home"],
                        "effective_home_avail": eff_home,
                        "primary_loc_qty": loc_qty,
                        "secondary_loc_qty": rec["secondary_loc_qty"],
                        "price_usd": price,
                        "status": rec["status"],
                    }
                )

    return {
        "target_flags": target_flags,
        "oversells": oversells,
        "hackensack_pickup_notices": hackensack_pickup_notices,
        "starter_bom_rows": starter_bom_rows,
        "continue_policy_risks": continue_policy_risks,
        "pricing_flags": pricing_flags,
    }


def _record_xray_alerts(
    conn: sqlite3.Connection,
    walmart_data: dict[str, Any] | None,
    shopify_data: dict[str, Any] | None,
    crosscheck: dict[str, Any],
) -> dict[str, int]:
    """Write P0/P1/P2 findings into `alert_events` with deterministic deduplication."""
    counts = {"P0": 0, "P1": 0, "P2": 0}

    if walmart_data:
        for oo in walmart_data["open_sf_orders"]:
            record_alert(
                conn,
                severity="P0",
                platform="walmart",
                target=oo["order_id"],
                condition="open_sf_dispatch_sla",
                message=f"Open Walmart SF order {oo['order_id']} ({oo['items']}) status={oo['status']} ship_by={oo['ship_by_date']}",
                payload=oo,
            )
            counts["P0"] += 1

    for ov in crosscheck["oversells"]:
        sev = "P0" if ov["lifecycle"] == "ACTIVE" else "P1"
        record_alert(
            conn,
            severity=sev,
            platform=ov["platform"],
            target=ov["platform_sku"],
            condition="oversell_vs_total_physical",
            message=(
                f"{ov['platform']} {ov['platform_sku']} ({ov['canonical_sku']}) exposes {ov['exposed_units']} units "
                f"vs {ov['effective_total_avail']} Total Phys (Home+NJ) [status={ov['lifecycle']}] (cap -> {ov['recommended_cap']})"
            ),
            payload=ov,
        )
        counts[sev] += 1

    for pn in crosscheck.get("hackensack_pickup_notices", []):
        record_alert(
            conn,
            severity="P2",
            platform=pn["platform"],
            target=pn["platform_sku"],
            condition="exceeds_home_closet_nj_backed",
            message=(
                f"{pn['platform']} {pn['platform_sku']} ({pn['canonical_sku']}) listed {pn['exposed_units']} "
                f"> Home Closet {pn['effective_home_avail']} (NJ-backed; Total={pn['effective_total_avail']}; "
                f"15-min Hackensack pickup covers shortfall of {pn['home_shortfall']})"
            ),
            payload=pn,
        )
        counts["P2"] += 1

    for pf in crosscheck["pricing_flags"]:
        record_alert(
            conn,
            severity="P1",
            platform=pf["platform"],
            target=pf["platform_sku"],
            condition="reprice_candidate",
            message=f"{pf['platform']} {pf['platform_sku']} ${pf['current_price']:.2f} -> ${pf['target_price']:.2f}: {pf['reason']}",
            payload=pf,
        )
        counts["P1"] += 1

    if shopify_data and shopify_data["spam_candidates_count"] > 0:
        record_alert(
            conn,
            severity="P1",
            platform="shopify",
            target="blogs",
            condition="ai_blog_spam_detected",
            message=f"Shopify stores {shopify_data['spam_candidates_count']} 2024+ AI/automated blog candidates for quarantine (UNPUBLISH)",
            payload={"count": shopify_data["spam_candidates_count"]},
        )
        counts["P1"] += 1

    if shopify_data and shopify_data["orders_note"]:
        record_alert(
            conn,
            severity="P2",
            platform="shopify",
            target="orders_scope",
            condition="pcd_approval_required",
            message="Shopify GraphQL `orders` blocked by Protected Customer Data (PCD) approval gate; catalog/content unaffected",
        )
        counts["P2"] += 1

    return counts


def run_xray(
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
    *,
    channel: str = "all",
    json_out: Path | None = None,
) -> dict[str, Any]:
    """Run the read-only Walmart + Shopify API X-Ray and persist snapshots into `silislick.db`."""
    started_at = utc_now_iso()
    snapshot_date = started_at[:10]

    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        run_id = conn.execute(
            "INSERT INTO sync_runs (job_name, platform, mode, status, started_at) VALUES (?, ?, 'read_only', 'running', ?)",
            ("xray_walmart_shopify", channel, started_at),
        ).lastrowid
        upc_lookup = build_upc_lookup(conn)

        walmart_data = None
        shopify_data = None
        walmart_ok: bool | None = None
        shopify_scopes: list[str] | None = None
        errors: list[str] = []

        if channel in ("all", "walmart"):
            try:
                walmart_data = pull_walmart_xray(conn, env_path, upc_lookup, snapshot_date)
                walmart_ok = True
            except ChannelAuthError as exc:
                walmart_ok = False
                errors.append(f"Walmart P0 AuthError: {exc}")
                record_alert(conn, severity="P0", platform="walmart", target="oauth", condition="auth_failure", message=str(exc))
            except ChannelAPIError as exc:
                errors.append(f"Walmart API error: {exc}")

        if channel in ("all", "shopify"):
            try:
                shopify_data = pull_shopify_xray(conn, env_path, upc_lookup, snapshot_date)
                shopify_scopes = shopify_data["scopes"]
            except ChannelAuthError as exc:
                errors.append(f"Shopify P0 AuthError: {exc}")
                record_alert(conn, severity="P0", platform="shopify", target="oauth", condition="auth_failure", message=str(exc))
            except ChannelAPIError as exc:
                errors.append(f"Shopify API error: {exc}")

        creds_meta = _refresh_credentials_meta(
            conn, env_path, walmart_ok=walmart_ok, shopify_scopes=shopify_scopes
        )
        crosscheck = build_crosscheck_report(conn, walmart_data, shopify_data)
        alert_counts = _record_xray_alerts(conn, walmart_data, shopify_data, crosscheck)

        finished_at = utc_now_iso()
        status = "success" if not errors else ("partial" if (walmart_data or shopify_data) else "failed")
        summary = {
            "credentials_status": creds_meta,
            "walmart_items": len(walmart_data["listings"]) if walmart_data else 0,
            "walmart_orders": walmart_data["orders_total"] if walmart_data else 0,
            "walmart_returns": len(walmart_data["returns"]) if walmart_data else 0,
            "shopify_variants": len(shopify_data["listings"]) if shopify_data else 0,
            "shopify_spam_blog_candidates": shopify_data["spam_candidates_count"] if shopify_data else 0,
            "oversells_flagged": len(crosscheck["oversells"]),
            "hackensack_pickup_notices": len(crosscheck["hackensack_pickup_notices"]),
            "pricing_flags": len(crosscheck["pricing_flags"]),
            "alerts_recorded": alert_counts,
            "errors": errors,
        }
        conn.execute(
            "UPDATE sync_runs SET status = ?, finished_at = ?, summary_json = ?, error_message = ? WHERE id = ?",
            (status, finished_at, json.dumps(summary), "\n".join(errors), run_id),
        )

    report = {
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "status": status,
        "credentials_status": creds_meta,
        "walmart": walmart_data,
        "shopify": shopify_data,
        "crosscheck": crosscheck,
        "alerts_recorded": alert_counts,
        "errors": errors,
    }
    if json_out:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def print_xray_report(report: dict[str, Any]) -> None:
    """Print a concise, Path-A clean human-readable X-Ray readout."""
    print(f"=== SILISLICK READ-ONLY MARKETPLACE X-RAY ({report['finished_at']}) ===")
    print(f"Status: {report['status'].upper()} | Credentials: {report['credentials_status']}")
    if report["errors"]:
        print(f"Errors: {report['errors']}")

    wm = report.get("walmart")
    if wm:
        active_cnt = sum(1 for r in wm["listings"] if r["lifecycle"] == "ACTIVE" and r["published_status"] == "PUBLISHED")
        wfs_units = sum(r["wfs_avail_qty"] for r in wm["listings"])
        sf_units = sum(r["sf_avail_qty"] for r in wm["listings"] if r["lifecycle"] == "ACTIVE")
        print(
            f"\n[WALMART] Items={len(wm['listings'])} (Active+Pub={active_cnt}) | Primary SF Node={wm['primary_sf_node']} | "
            f"SF Exposed Units={sf_units} | WFS Avail={wfs_units} | 2026 Orders={wm['orders_total']} (SF={wm['orders_sf']}, WFS={wm['orders_wfs']}) | "
            f"2026 Returns={len(wm['returns'])}"
        )
        if wm["open_sf_orders"]:
            print("  *** P0 OPEN WALMART SELLER-FULFILLED ORDERS ***")
            for oo in wm["open_sf_orders"]:
                print(f"    - Order {oo['order_id']} | Status={oo['status']} | EstShip={oo['ship_by_date']} | Items={oo['items']}")

    sp = report.get("shopify")
    if sp:
        active_sp = sum(1 for r in sp["listings"] if r["status"] == "ACTIVE")
        loc1_units = sum(max(0, r["primary_loc_qty"]) for r in sp["listings"] if r["status"] == "ACTIVE")
        loc2_units = sum(max(0, r["secondary_loc_qty"]) for r in sp["listings"] if r["status"] == "ACTIVE")
        print(
            f"\n[SHOPIFY] Store={sp['shop'].get('myshopifyDomain')} ({sp['shop'].get('primaryDomain', {}).get('host')}) | "
            f"Scopes={sp['scopes']}\n"
            f"          Variants={len(sp['listings'])} (Active={active_sp}) | Loc3314692 Active Units={loc1_units} | "
            f"Loc67442016303 Units={loc2_units} | Webhooks={len(sp['webhooks'])} | Pages={len(sp['pages'])}"
        )
        for b in sp["blogs"]:
            print(
                f"          Blog '{b['title']}' ({b['handle']}): total={b['total_articles']}, "
                f"published={b['published_articles']}, AI/2024+ spam candidates={b['spam_candidates']}"
            )
        if sp["orders_note"]:
            print(f"          Orders note: PCD approval gate active ({len(sp['orders_note'])} chars err; non-blocking)")

    cc = report["crosscheck"]
    print("\n=== 1. TARGETED NON-KITTABLE 0 / LOW-STOCK CHECK (Prompt Targets) ===")
    for tf in cc["target_flags"]:
        qty_str = f"SF={tf['sf_avail']} WFS={tf['wfs_avail']}" if tf["platform"] == "walmart" else f"Loc3314692={tf['primary_loc_qty']} Loc6744={tf['secondary_loc_qty']}"
        st = f"{tf.get('lifecycle')}/{tf.get('published_status')}" if tf["platform"] == "walmart" else f"{tf.get('status')}/{tf.get('inventory_policy')}"
        print(
            f"  [{tf['platform']:7}] {tf['platform_sku']:18} -> {str(tf['canonical_sku']):14} | "
            f"Home={tf['home_clean']:2d} NJ={tf['nj_clean']:2d} | {qty_str:24} | ${tf['price_usd']:6.2f} | {st}"
        )

    print(f"\n=== 2A. HARD OVERSELLS (Exceeds Home + Hackensack Total Stock) ({len(cc['oversells'])} flagged) ===")
    for ov in sorted(cc["oversells"], key=lambda x: (x["platform"], -x["exposed_units"])):
        ktag = " [BOM-KIT]" if ov["is_kitted"] else ""
        print(
            f"  [{ov['platform']:7}] {ov['platform_sku']:20} ({str(ov['canonical_sku']):14}{ktag}) | "
            f"Listed={ov['listed_qty']:4d} (x{ov['units_per_offer']}={ov['exposed_units']:4d}) > TotalAvail={ov['effective_total_avail']:4d} "
            f"(Home={ov['effective_home_avail']:2d}, NJ={ov['nj_clean']:4d}) -> Cap={ov['recommended_cap']:2d} | {ov['lifecycle']}/{ov['published_status']}"
        )

    notices = cc.get("hackensack_pickup_notices", [])
    print(f"\n=== 2B. HACKENSACK PICKUP HEADS-UP (Backed by Home + NJ, > Home Closet) ({len(notices)} notices) ===")
    for pn in sorted(notices, key=lambda x: (x["platform"], -x["home_shortfall"])):
        ktag = " [BOM-KIT]" if pn["is_kitted"] else ""
        print(
            f"  [{pn['platform']:7}] {pn['platform_sku']:20} ({str(pn['canonical_sku']):14}{ktag}) | "
            f"Listed={pn['listed_qty']:4d} (x{pn['units_per_offer']}={pn['exposed_units']:4d}) > Home={pn['effective_home_avail']:2d} "
            f"(Shortfall={pn['home_shortfall']:2d}; TotalAvail={pn['effective_total_avail']:4d}, NJ-backed)"
        )

    print(f"\n=== 3. SHOPIFY `inventoryPolicy=CONTINUE` ACTIVE RISKS ({len(cc['continue_policy_risks'])}) ===")
    for cr in cc["continue_policy_risks"]:
        print(
            f"  {cr['platform_sku']:26} ({str(cr['canonical_sku']):14}) | Loc3314692={cr['primary_loc_qty']:3d} | "
            f"HomeAvail={cr['effective_home_avail']:2d} | {cr['title'][:48]}"
        )

    print(f"\n=== 4. BOM-KITTABLE STARTER SETS (NOT True OOS — Home + WFS Backing) ===")
    for sb in sorted(cc["starter_bom_rows"], key=lambda x: (x["platform"], x["canonical_sku"])):
        ch_qty = f"SF={sb['sf_avail']:3d} WFS={sb['wfs_avail']:2d}" if sb["platform"] == "walmart" else f"Loc1={sb['primary_loc_qty']:3d} Loc2={sb['secondary_loc_qty']:2d}"
        print(
            f"  [{sb['platform']:7}] {sb['platform_sku']:14} | PreBuilt={sb['prebuilt_home']:2d} + Buildable={sb['buildable_home']:2d} "
            f"(EffHome={sb['effective_home_avail']:2d}) | {ch_qty} | ${sb['price_usd']:5.2f}"
        )

    print(f"\n=== 5. VARIANT REPRICING CANDIDATES ({len(cc['pricing_flags'])}) ===")
    for pf in cc["pricing_flags"]:
        print(
            f"  [{pf['platform']:7}] {pf['platform_sku']:16} ({pf['canonical_sku']:14}) | "
            f"${pf['current_price']:6.2f} -> ${pf['target_price']:6.2f} | {pf['reason']}"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SiliSlick Read-Only Walmart + Shopify API X-Ray")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--channel", choices=["all", "walmart", "shopify"], default="all")
    parser.add_argument("--json-out", type=Path, default=LOGS_DIR / "latest_xray.json")
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_xray(args.db, args.env, channel=args.channel, json_out=args.json_out)
    if not args.quiet:
        print_xray_report(report)
    return 0 if report["status"] in ("success", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
