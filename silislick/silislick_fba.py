"""
silislick_fba.py — End-to-End Amazon FBA Inbound v2024-03-20 (Send to Amazon) CLI.

Mirrors `silislick_wfs.py` with strict HITL safety gates (fail-closed `--approve` on every
marketplace write, hard `--max-cost` cap on carrier confirmation, zero personal street/phone/email
leakage in stdout or saved JSON files). Never mutates `silislick.db` physical stock automatically.

Workflow:
  1. `status`         (read-only): List recent plans or inspect a specific plan & packing/placement state.
  2. `prep-check`     (read-only): Verify live `labelOwner`/`prepOwner`/`prepTypes` constraints.
  3. `create-plan`    (HITL `--approve`): Create inbound plan + generate packing options/groups.
  4. `pack-boxes`     (HITL `--approve`): Validate exact SKU totals, submit boxes, generate placement options.
  5. `quote-carrier`  (read-only quote gen): Generate/list Amazon Partnered Carrier options for a placement.
  6. `confirm-and-buy`(HITL `--approve` + `--max-cost`): Confirm placement & carrier, download labels PDF.
  7. `cancel-plan`    (HITL `--approve`): Cancel an unshipped ACTIVE inbound plan.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from email.message import EmailMessage
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.common import ChannelAPIError, DEFAULT_ENV_PATH, load_silislick_env, safe_float, safe_int  # noqa: E402
from clients.sp_api import AmazonSPAPIClient  # noqa: E402
from ops_db import (  # noqa: E402
    DEFAULT_DB_PATH,
    SELF_FULFILLED_MODES,
    build_upc_lookup,
    compute_allocation_snapshot,
    ensure_ops_schema,
    resolve_canonical_sku,
)
import silislick_ledger as ledger  # noqa: E402

PLANS_DIR = SILISLICK_DIR / "plans"
LABELS_DIR = SILISLICK_DIR / "labels"
PICK_SHEETS_DIR = SILISLICK_DIR / "pick_sheets"

DEFAULT_PICK_SHEET_EMAIL = "silislickny@gmail.com"
ALLOWED_PICK_SHEET_RECIPIENTS: frozenset[str] = frozenset(
    {
        "silislickny@gmail.com",
        "info@silislick.com",
        "williamvolodarsky@gmail.com",
    }
)

_OPEN_ORDER_STATUSES = ("created", "acknowledged", "unshipped", "partiallyshipped", "pending")
_PREBOXED_STARTER_SET_MSKUS = frozenset({"RBMB_BND6", "RRMR_BND3"})


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")


def _safe_slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned.strip("_") or "fba"


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _load_open_holdbacks(
    conn: Any,
    upc_lookup: dict[str, tuple[str, int]],
) -> tuple[dict[str, int], dict[str, list[str]]]:
    """Sum units reserved by open unshipped self-fulfilled orders per canonical SKU."""
    holdbacks: dict[str, int] = {}
    holdback_sources: dict[str, list[str]] = {}
    mode_ph = ",".join("?" for _ in SELF_FULFILLED_MODES)
    stat_ph = ",".join("?" for _ in _OPEN_ORDER_STATUSES)
    open_rows = conn.execute(
        f"""
        SELECT platform, items_json
        FROM channel_orders
        WHERE fulfillment_mode IN ({mode_ph})
          AND lower(status) IN ({stat_ph})
        """,
        (*sorted(SELF_FULFILLED_MODES), *_OPEN_ORDER_STATUSES),
    ).fetchall()
    for row in open_rows:
        plat_label = str(row["platform"] or "").title()
        try:
            items = json.loads(row["items_json"] or "[]")
        except json.JSONDecodeError:
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            qty = safe_int(it.get("qty"))
            if qty <= 0:
                continue
            osku = str(it.get("sku") or "").strip()
            csku, mult = resolve_canonical_sku(conn, platform_sku=osku, upc_lookup=upc_lookup)
            if not csku:
                continue
            holdbacks[csku] = holdbacks.get(csku, 0) + qty * max(1, mult)
            srcs = holdback_sources.setdefault(csku, [])
            if plat_label and plat_label not in srcs:
                srcs.append(plat_label)
    return holdbacks, holdback_sources


def _parse_raw_meta(raw: str | None) -> dict[str, Any]:
    """Safely parse `channel_listings.raw_meta_json`, returning `{}` on missing or corrupt JSON."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _load_catalog_and_holdbacks(
    db_path: Path,
    mskus: list[str],
) -> tuple[dict[str, dict[str, Any]], dict[str, int], dict[str, list[str]]]:
    """Load plain product names, unified `owned_local` totals, and open self-ship holdbacks from `silislick.db`."""
    if not db_path.exists():
        return {}, {}, {}

    catalog: dict[str, dict[str, Any]] = {}
    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        upc_lookup = build_upc_lookup(conn)
        products = {
            r["canonical_sku"]: r
            for r in conn.execute("SELECT canonical_sku, product_name, asin FROM products").fetchall()
        }
        owned_map = {
            r["canonical_sku"]: int(r["qty"] or 0)
            for r in conn.execute(
                """
                SELECT canonical_sku, SUM(qty) AS qty
                FROM stock_pools
                WHERE pool_name = ? AND disposition = 'sellable_clean'
                GROUP BY canonical_sku
                """,
                (ledger.POOL_OWNED_LOCAL,),
            ).fetchall()
        }
        xwalk_map = {
            r["platform_sku"]: r
            for r in conn.execute(
                "SELECT platform_sku, canonical_sku, asin, fnsku FROM sku_crosswalk WHERE platform = 'amazon_fba'"
            ).fetchall()
        }

        for msku in mskus:
            canon_sku, _ = resolve_canonical_sku(conn, platform_sku=msku, upc_lookup=upc_lookup)
            xw = xwalk_map.get(msku)
            if not canon_sku and xw:
                canon_sku = xw["canonical_sku"]
            prod = products.get(canon_sku) if canon_sku else None
            catalog[msku] = {
                "canonical_sku": canon_sku or "",
                "product_name": prod["product_name"] if prod else msku,
                "owned_local_qty": owned_map.get(canon_sku, 0) if canon_sku else None,
                "fnsku": (xw["fnsku"] if xw else "") or "",
                "asin": (xw["asin"] if xw else (prod["asin"] if prod else "")) or "",
            }

        holdbacks, holdback_sources = _load_open_holdbacks(conn, upc_lookup)

    return catalog, holdbacks, holdback_sources


def evaluate_fba_restock_candidates(
    db_path: Path,
    *,
    max_healthy_dos: int = 30,
    max_cover_days: int = 90,
    include_kitted: bool = False,
) -> dict[str, Any]:
    """Evaluate `amazon_fba` listings in `silislick.db` using `fba_planning` health/DOS/AIS/velocity guards.

    Separates safe, ready-to-pick restock candidates from blocked/skipped SKUs (BOM-only components,
    excess stock, active Aged Inventory Surcharges, Healthy listings >= `max_healthy_dos`, or unbuilt kits).
    """
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    recommended: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        upc_lookup = build_upc_lookup(conn)
        alloc = compute_allocation_snapshot(conn)
        holdbacks, holdback_sources = _load_open_holdbacks(conn, upc_lookup)
        rows = conn.execute(
            """
            SELECT
                cl.platform_sku,
                cl.canonical_sku AS listing_canon,
                cl.wfs_or_fba_qty,
                cl.recommended_restock_qty,
                cl.sales_30d,
                cl.raw_meta_json,
                cw.canonical_sku AS xwalk_canon,
                cw.fnsku,
                cw.requires_x00_sticker,
                p.product_name,
                p.is_kitted_bundle
            FROM channel_listings cl
            LEFT JOIN sku_crosswalk cw ON cw.platform = cl.platform AND cw.platform_sku = cl.platform_sku
            LEFT JOIN products p ON p.canonical_sku = COALESCE(NULLIF(cl.canonical_sku, ''), cw.canonical_sku)
            WHERE cl.platform = 'amazon_fba'
            ORDER BY cl.recommended_restock_qty DESC, cl.platform_sku ASC
            """
        ).fetchall()

        for row in rows:
            msku = str(row["platform_sku"] or "").strip()
            if not msku or msku.startswith("amzn.gr."):
                continue
            meta = _parse_raw_meta(row["raw_meta_json"])
            planning = meta.get("fba_planning") if isinstance(meta.get("fba_planning"), dict) else {}
            health = str(planning.get("health_status") or "")
            rec_action = str(planning.get("recommended_action") or meta.get("restock_recommended_action") or "")
            amz_rec = max(
                safe_int(row["recommended_restock_qty"]),
                safe_int(planning.get("recommended_ship_in_qty")),
            )
            is_candidate = amz_rec > 0 or (health in ("Out of stock", "Low stock") and rec_action == "SendToFBA")
            if not is_candidate:
                continue

            canon_sku = str(row["listing_canon"] or row["xwalk_canon"] or "").strip()
            if not canon_sku:
                canon_sku, _ = resolve_canonical_sku(conn, platform_sku=msku, upc_lookup=upc_lookup)
            a_info = alloc.get(canon_sku) or {} if canon_sku else {}
            prod_name = str(row["product_name"] or a_info.get("product_name") or msku)
            is_kitted = bool(row["is_kitted_bundle"] or a_info.get("is_kitted"))
            fba_qty = max(0, safe_int(row["wfs_or_fba_qty"]))
            dos_raw = str(planning.get("days_of_supply") or meta.get("restock_days_of_supply") or "")
            dos_num = planning.get("days_of_supply_num")
            if dos_num is None and dos_raw:
                dos_num = int(dos_raw[:-1]) if (dos_raw.endswith("+") and dos_raw[:-1].isdigit()) else (
                    int(float(dos_raw)) if dos_raw.replace(".", "", 1).isdigit() else None
                )
            ais_usd = round(max(0.0, safe_float(planning.get("estimated_ais_total_usd"))), 2)
            excess_qty = max(0, safe_int(planning.get("estimated_excess_qty")))
            min_level = max(0, safe_int(planning.get("min_inventory_level")))
            t30 = max(0, safe_int(planning.get("units_shipped_t30") if planning else row["sales_30d"]))
            t90 = max(0, safe_int(planning.get("units_shipped_t90")))
            owned_clean = int(a_info.get("owned_clean", 0))
            prebuilt_owned = int(a_info.get("prebuilt_owned", owned_clean))
            buildable_owned = int(a_info.get("buildable_owned", 0))
            eff_owned = int(a_info.get("effective_owned_avail", owned_clean))
            holdback_qty = int(holdbacks.get(canon_sku, 0)) if canon_sku else 0
            holdback_src = "/".join(holdback_sources.get(canon_sku, [])) if holdback_qty > 0 else ""

            base_entry: dict[str, Any] = {
                "msku": msku,
                "canonical_sku": canon_sku,
                "product_name": prod_name,
                "health_status": health,
                "fba_qty": fba_qty,
                "days_of_supply": dos_raw,
                "ais_usd": ais_usd,
                "units_shipped_t30": t30,
                "units_shipped_t90": t90,
                "amazon_rec_qty": amz_rec,
                "owned_clean": owned_clean,
                "prebuilt_owned": prebuilt_owned,
                "buildable_owned": buildable_owned,
                "holdback_qty": holdback_qty,
                "holdback_sources": holdback_src,
                "requires_x00_sticker": bool(row["requires_x00_sticker"]),
                "fnsku": str(row["fnsku"] or ""),
                "suggested_qty": 0,
                "decision": "",
                "reason": "",
            }

            # Deterministic exclusion order: BOM policy -> excess -> active AIS -> Healthy high DOS -> local stock.
            if canon_sku in ledger.BOM_ONLY_COMPONENT_SKUS:
                base_entry["decision"] = "SKIP"
                base_entry["reason"] = "BOM-only component reserved for Starter Sets"
                excluded.append(base_entry)
                continue
            if health == "Excess" or excess_qty > 0:
                base_entry["decision"] = "BLOCK"
                base_entry["reason"] = f"Excess FBA stock ({fba_qty} on-hand, {excess_qty} excess)"
                excluded.append(base_entry)
                continue
            if ais_usd > 0:
                base_entry["decision"] = "BLOCK"
                base_entry["reason"] = f"Accruing ${ais_usd:.2f}/mo aged inventory surcharge ({dos_raw or '?'} DOS)"
                excluded.append(base_entry)
                continue
            if health == "Healthy" and dos_num is not None and dos_num >= max_healthy_dos:
                base_entry["decision"] = "BLOCK"
                base_entry["reason"] = f"Already Healthy ({fba_qty} on-hand, {dos_raw} DOS >= {max_healthy_dos}d)"
                excluded.append(base_entry)
                continue

            prebuilt_avail = max(0, prebuilt_owned - holdback_qty)
            if is_kitted and prebuilt_avail == 0:
                if not include_kitted:
                    base_entry["decision"] = "SKIP_KITTING"
                    base_entry["reason"] = (
                        f"0 pre-built boxes (buildable={buildable_owned}; pass --include-kitted to assemble)"
                    )
                    excluded.append(base_entry)
                    continue
                avail_stock = max(0, eff_owned - holdback_qty)
            else:
                avail_stock = prebuilt_avail if is_kitted else max(0, owned_clean - holdback_qty)

            if avail_stock <= 0:
                base_entry["decision"] = "SKIP_OOS"
                base_entry["reason"] = "0 owned_local stock available after holdbacks"
                excluded.append(base_entry)
                continue

            # Velocity sanity cap only triggers on extreme frequency inflation (> max(12, 2x ceiling)),
            # preserving normal low-volume recommendations like RBMB_BND6 (11 units on 8 sold/90d + min 7).
            target_qty = amz_rec if amz_rec > 0 else max(1, min_level - fba_qty)
            notes: list[str] = []
            if planning and (t30 > 0 or t90 > 0):
                vel_90d = max(t30 * 3, t90)
                velocity_ceiling = max(min_level, round(vel_90d * (max_cover_days / 90.0)), 3)
                if target_qty > max(12, velocity_ceiling * 2):
                    notes.append(f"capped from inflated Amazon rec {target_qty}->{velocity_ceiling} ({max_cover_days}d cover)")
                    target_qty = velocity_ceiling

            suggested_qty = min(target_qty, avail_stock)
            if suggested_qty < target_qty:
                notes.append(f"capped to available local stock ({avail_stock})")
            if holdback_qty > 0:
                notes.append(f"holds back {holdback_qty} for open {holdback_src or 'self-ship'} order")

            base_entry["suggested_qty"] = suggested_qty
            base_entry["decision"] = "SHIP"
            base_entry["reason"] = "; ".join(notes) if notes else "clean restock"
            recommended.append(base_entry)

    recommended.sort(key=lambda r: (-r["suggested_qty"], r["msku"]))
    return {
        "recommended": recommended,
        "excluded": excluded,
        "total_skus": len(recommended),
        "total_units": sum(r["suggested_qty"] for r in recommended),
    }


def audit_manifest_items(
    db_path: Path,
    items: list[dict[str, Any]],
    *,
    max_healthy_dos: int = 30,
) -> list[dict[str, Any]]:
    """Run pre-flight restock risk checks against `silislick.db` before creating an FBA plan.

    Returns `[]` when `db_path` does not exist so stateless/mocked CLI runs still work cleanly.
    `HARD` warnings fail-closed on `create-plan --approve` unless `--allow-risky` is explicitly passed.
    """
    if not db_path.exists():
        return []

    warnings: list[dict[str, Any]] = []
    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        upc_lookup = build_upc_lookup(conn)
        alloc = compute_allocation_snapshot(conn)
        holdbacks, _ = _load_open_holdbacks(conn, upc_lookup)
        listings = {
            r["platform_sku"]: r
            for r in conn.execute(
                """
                SELECT platform_sku, canonical_sku, wfs_or_fba_qty, recommended_restock_qty, raw_meta_json
                FROM channel_listings
                WHERE platform = 'amazon_fba'
                """
            ).fetchall()
        }

        for it in items:
            msku = str(it.get("msku") or "").strip()
            qty = safe_int(it.get("quantity"))
            if not msku or qty <= 0:
                continue
            row = listings.get(msku)
            canon_sku = str(row["canonical_sku"] or "").strip() if row else ""
            if not canon_sku:
                canon_sku, _ = resolve_canonical_sku(conn, platform_sku=msku, upc_lookup=upc_lookup)
            a_info = alloc.get(canon_sku) or {} if canon_sku else {}
            holdback_qty = int(holdbacks.get(canon_sku, 0)) if canon_sku else 0
            meta = _parse_raw_meta(row["raw_meta_json"]) if row else {}
            planning = meta.get("fba_planning") if isinstance(meta.get("fba_planning"), dict) else {}

            if canon_sku in ledger.BOM_ONLY_COMPONENT_SKUS:
                warnings.append({
                    "msku": msku, "severity": "HARD", "code": "bom_only",
                    "message": f"{msku}: BOM-only component ({canon_sku}) reserved strictly for Starter Sets.",
                })

            if a_info:
                eff_avail = max(0, int(a_info.get("effective_owned_avail", 0)) - holdback_qty)
                prebuilt_avail = max(0, int(a_info.get("prebuilt_owned", 0)) - holdback_qty)
                if qty > eff_avail:
                    warnings.append({
                        "msku": msku, "severity": "HARD", "code": "insufficient_stock",
                        "message": f"{msku}: manifest qty {qty} exceeds available owned_local stock ({eff_avail} after {holdback_qty} holdback).",
                    })
                elif a_info.get("is_kitted") and qty > prebuilt_avail:
                    warnings.append({
                        "msku": msku, "severity": "INFO", "code": "requires_manual_kitting",
                        "message": f"{msku}: manifest qty {qty} exceeds pre-built Starter Sets ({prebuilt_avail}); requires manual BOM kitting.",
                    })

            amz_rec = max(
                safe_int(row["recommended_restock_qty"]) if row else 0,
                safe_int(planning.get("recommended_ship_in_qty")),
            )
            if amz_rec > 0 and qty < amz_rec:
                warnings.append({
                    "msku": msku, "severity": "INFO", "code": "below_amazon_rec",
                    "message": f"{msku}: manifest qty {qty} is below Amazon recommended {amz_rec}.",
                })

            if planning:
                health = str(planning.get("health_status") or "")
                dos_raw = str(planning.get("days_of_supply") or "")
                dos_num = planning.get("days_of_supply_num")
                ais_usd = float(planning.get("estimated_ais_total_usd") or 0.0)
                excess_qty = int(planning.get("estimated_excess_qty") or 0)
                t30 = int(planning.get("units_shipped_t30") or 0)
                t90 = int(planning.get("units_shipped_t90") or 0)

                if health == "Excess" or excess_qty > 0:
                    warnings.append({
                        "msku": msku, "severity": "HARD", "code": "excess_inventory",
                        "message": f"{msku}: FBA status is Excess ({excess_qty} excess units).",
                    })
                if ais_usd > 0:
                    warnings.append({
                        "msku": msku, "severity": "HARD", "code": "aged_surcharge",
                        "message": f"{msku}: accruing ${ais_usd:.2f}/mo aged inventory surcharge ({dos_raw or '?'} DOS).",
                    })
                if health == "Healthy" and dos_num is not None and dos_num >= max_healthy_dos:
                    warnings.append({
                        "msku": msku, "severity": "HARD", "code": "healthy_high_dos",
                        "message": f"{msku}: already Healthy with {dos_raw} days of supply (>= {max_healthy_dos}d threshold).",
                    })
                if (t90 > 0 or t30 > 0) and qty > max(12, max(t30 * 3, t90) * 2):
                    warnings.append({
                        "msku": msku, "severity": "HARD", "code": "velocity_inflation",
                        "message": f"{msku}: manifest qty {qty} exceeds 2x 90d demand (30d={t30}, 90d={t90}).",
                    })

    return warnings


def _extract_prep_types(item: dict[str, Any], prep_details_map: dict[str, Any]) -> list[str]:
    types: list[str] = []
    for inst in item.get("prepInstructions") or []:
        if isinstance(inst, dict) and inst.get("prepType"):
            types.append(str(inst["prepType"]).strip().upper())
    detail = prep_details_map.get(str(item.get("msku") or "")) or {}
    for pt in detail.get("prepTypes") or []:
        pt_u = str(pt).strip().upper()
        if pt_u and pt_u not in types:
            types.append(pt_u)
    return types


def _plain_prep_rule(
    item: dict[str, Any],
    *,
    fnsku: str = "",
    prep_types: list[str] | None = None,
    holdback_qty: int = 0,
    holdback_sources: list[str] | None = None,
) -> tuple[str, str]:
    """Translate SP-API label/prep metadata into plain-English instructions and badge class."""
    msku = str(item.get("msku") or "")
    label_owner = str(item.get("labelOwner") or "").upper()
    fn = (fnsku or str(item.get("fnsku") or "")).strip()
    ptypes = [p.upper() for p in (prep_types or [])]

    if label_owner == "SELLER" or fn.startswith("X00") or "ITEM_LABELING" in ptypes:
        sticker_code = fn if fn else "FNSKU"
        text = f"STICKER REQUIRED: Cover box barcode with {sticker_code}"
        badge = "sticker"
    elif "ITEM_POLYBAGGING" in ptypes:
        text = "No sticker — must be in sealed polybag"
        badge = "polybag"
    elif "ITEM_BUBBLEWRAP" in ptypes:
        text = "No sticker — bubble-wrap required"
        badge = "polybag"
    elif msku in _PREBOXED_STARTER_SET_MSKUS:
        text = "No sticker needed (use pre-boxed Starter Set)"
        badge = "normal"
    else:
        text = "No sticker needed"
        badge = "normal"

    if holdback_qty > 0:
        src = "/".join(holdback_sources or ["customer"])
        unit_word = "unit" if holdback_qty == 1 else "units"
        text += f" — Leave {holdback_qty} extra {unit_word} on shelf for open {src} order"
    return text, badge


def _describe_packing_rule(receipt: dict[str, Any]) -> str:
    """Return the plain-English packing-group rule shown on both the pick sheet and email."""
    packing_opts = receipt.get("packingOptions") or []
    groups = (packing_opts[0].get("packingGroups") or []) if packing_opts else []
    if len(groups) > 1:
        parts = []
        for idx, g in enumerate(groups, 1):
            g_skus = ", ".join(str(x.get("msku") or "") for x in g.get("items") or [])
            parts.append(f"Group {idx}: {g_skus}")
        return "PACKING RULE: Amazon requires separate boxes by group — " + " | ".join(parts)
    return "PACKING RULE: All items below share 1 group — mix freely into 2 boxes. Keep every box UNDER 50 LBS."


def render_fba_pick_sheet_html(
    receipt: dict[str, Any],
    *,
    db_path: Path = DEFAULT_DB_PATH,
) -> str:
    """Render a large-print, 1-page US Letter HTML Pick & Pack Sheet with strictly 5 columns.

    Exact columns: `Product Name` | `Qty Needed` | `SKU` | `Prep Rule` | `Total Inventory`.
    Never includes street address, phone, email, or credentials.
    """
    items = list(receipt.get("items") or [])
    prep_details_map = receipt.get("prep_details") or {}
    mskus = [str(it.get("msku") or "").strip() for it in items if it.get("msku")]
    catalog, holdbacks, holdback_sources = _load_catalog_and_holdbacks(db_path, mskus)

    rows_data: list[dict[str, Any]] = []
    for it in items:
        msku = str(it.get("msku") or "").strip()
        qty = safe_int(it.get("quantity"))
        cat = catalog.get(msku) or {}
        csku = cat.get("canonical_sku") or ""
        prod_name = cat.get("product_name") or msku
        fnsku = str(it.get("fnsku") or cat.get("fnsku") or "").strip()
        ptypes = _extract_prep_types(it, prep_details_map)
        hb_qty = holdbacks.get(csku, 0) if csku else 0
        hb_src = holdback_sources.get(csku, []) if csku else []
        prep_text, badge_cls = _plain_prep_rule(
            it,
            fnsku=fnsku,
            prep_types=ptypes,
            holdback_qty=hb_qty,
            holdback_sources=hb_src,
        )
        owned_val = cat.get("owned_local_qty")
        total_inv_str = f"{owned_val:,}" if isinstance(owned_val, int) else "—"
        rows_data.append(
            {
                "product_name": prod_name,
                "qty": qty,
                "sku": msku,
                "prep_text": prep_text,
                "badge": badge_cls,
                "total_inv": total_inv_str,
            }
        )

    rows_data.sort(key=lambda r: (-r["qty"], r["product_name"].lower()))
    total_units = sum(r["qty"] for r in rows_data)
    sku_count = len(rows_data)
    ship_name = str(receipt.get("name") or receipt.get("inboundPlanId") or "FBA Shipment")
    plan_id = str(receipt.get("inboundPlanId") or "DRY-RUN PREVIEW")
    created_raw = str(receipt.get("created_at") or "")
    date_label = created_raw[:10] if len(created_raw) >= 10 else dt.date.today().isoformat()

    # Build plain-English packing group banner
    packing_rule = _describe_packing_rule(receipt)

    row_html_parts: list[str] = []
    for r in rows_data:
        badge_cls = html.escape(r["badge"])
        prep_inner = (
            f'<span class="prep-badge prep-{badge_cls}">{html.escape(r["prep_text"])}</span>'
            if r["badge"] != "normal" or "Leave " in r["prep_text"]
            else html.escape(r["prep_text"])
        )
        row_html_parts.append(
            "<tr>"
            f'<td class="col-name"><span class="chk">&#9744;</span> {html.escape(r["product_name"])}</td>'
            f'<td class="col-qty">{r["qty"]}</td>'
            f'<td class="col-sku">{html.escape(r["sku"])}</td>'
            f'<td class="col-prep">{prep_inner}</td>'
            f'<td class="col-inv">{html.escape(r["total_inv"])}</td>'
            "</tr>"
        )

    rows_joined = "\n".join(row_html_parts)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SiliSlick FBA Pick Sheet — {html.escape(ship_name)}</title>
  <style>
    @page {{
      size: letter portrait;
      margin: 0.2in 0.28in;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
      color: #111;
      background: #f3f4f6;
      margin: 0;
      padding: 16px;
      line-height: 1.2;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
    .toolbar {{
      max-width: 8.5in;
      margin: 0 auto 12px auto;
      background: #111827;
      color: #fff;
      padding: 12px 16px;
      border-radius: 6px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }}
    .toolbar button {{
      background: #2563eb;
      color: #fff;
      border: none;
      padding: 10px 18px;
      border-radius: 6px;
      font-size: 12pt;
      font-weight: 700;
      cursor: pointer;
    }}
    .sheet {{
      max-width: 8.5in;
      margin: 0 auto;
      background: #fff;
      padding: 0.22in 0.28in;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.12);
    }}
    .header {{
      border-bottom: 3px solid #111;
      padding-bottom: 5px;
      margin-bottom: 6px;
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      gap: 12px;
    }}
    .header h1 {{
      font-size: 17.5pt;
      margin: 0 0 2px 0;
      letter-spacing: -0.2px;
    }}
    .header .sub {{
      font-size: 10.5pt;
      color: #222;
      margin: 0;
    }}
    .summary-pill {{
      border: 2.5px solid #111;
      padding: 4px 10px;
      text-align: right;
      font-size: 11pt;
      font-weight: 700;
      white-space: nowrap;
      background: #f9fafb;
    }}
    .summary-pill .big {{
      font-size: 16pt;
      display: block;
      line-height: 1.1;
    }}
    .packing-rule {{
      border: 2.5px solid #111;
      background: #f3f4f6;
      padding: 5px 10px;
      font-size: 11pt;
      font-weight: 700;
      margin-bottom: 7px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      table-layout: fixed;
      margin-bottom: 8px;
    }}
    thead th {{
      background: #111827;
      color: #fff;
      font-size: 11pt;
      font-weight: 700;
      text-align: left;
      padding: 5px 7px;
      border: 1.5px solid #111;
    }}
    th.col-qty, th.col-inv {{
      text-align: center;
    }}
    tbody tr {{
      break-inside: avoid;
      page-break-inside: avoid;
    }}
    tbody tr:nth-child(even) {{
      background: #f9fafb;
    }}
    td {{
      border: 1.5px solid #222;
      padding: 4px 6px;
      vertical-align: middle;
    }}
    td.col-name {{
      width: 39%;
      font-size: 11.5pt;
      font-weight: 700;
      line-height: 1.15;
    }}
    .chk {{
      font-size: 14pt;
      vertical-align: -1px;
      margin-right: 4px;
    }}
    td.col-qty {{
      width: 10%;
      text-align: center;
      font-size: 16.5pt;
      font-weight: 800;
    }}
    td.col-sku {{
      width: 14%;
      font-family: Consolas, "Courier New", monospace;
      font-size: 9.8pt;
      font-weight: 700;
      word-break: break-word;
    }}
    td.col-prep {{
      width: 26%;
      font-size: 9.8pt;
      line-height: 1.14;
    }}
    td.col-inv {{
      width: 11%;
      text-align: center;
      font-size: 11.5pt;
      font-weight: 700;
    }}
    .prep-badge {{
      display: inline-block;
      padding: 2px 5px;
      font-weight: 700;
      border-radius: 4px;
    }}
    .prep-sticker {{
      border: 2.5px solid #111;
      background: #fef3c7;
    }}
    .prep-polybag {{
      border: 2px dashed #111;
      background: #e0f2fe;
    }}
    .prep-normal {{
      border: 1.5px solid #444;
      background: #f3f4f6;
    }}
    tfoot td {{
      background: #e5e7eb;
      border: 2px solid #111;
      font-size: 12pt;
      font-weight: 800;
      padding: 5px 7px;
    }}
    tfoot td.col-qty {{
      font-size: 16.5pt;
      text-align: center;
    }}
    .boxes-card {{
      border: 2px solid #111;
      padding: 6px 10px;
      break-inside: avoid;
      page-break-inside: avoid;
    }}
    .boxes-card h2 {{
      font-size: 11pt;
      margin: 0 0 5px 0;
      text-transform: uppercase;
      letter-spacing: 0.3px;
    }}
    .box-line {{
      display: flex;
      align-items: baseline;
      gap: 8px;
      font-size: 10pt;
      margin: 7px 0;
      font-weight: 600;
      white-space: nowrap;
    }}
    .write-line {{
      display: inline-block;
      border-bottom: 1.5px solid #111;
      height: 13px;
      vertical-align: bottom;
    }}
    .write-grow {{
      flex: 1;
      min-width: 120px;
    }}
    .footer {{
      margin-top: 5px;
      font-size: 9pt;
      color: #333;
      display: flex;
      justify-content: space-between;
    }}
    @media print {{
      body {{
        background: #fff;
        padding: 0;
      }}
      .no-print {{
        display: none !important;
      }}
      .sheet {{
        box-shadow: none;
        padding: 0;
        max-width: none;
      }}
    }}
  </style>
</head>
<body>
  <div class="toolbar no-print">
    <div><strong>{html.escape(ship_name)}</strong> — Large-Print Pick &amp; Pack Sheet ({total_units} units)</div>
    <button onclick="window.print()">Print Pick Sheet</button>
  </div>

  <div class="sheet">
    <div class="header">
      <div>
        <h1>SiliSlick Amazon FBA Pick &amp; Pack Sheet</h1>
        <p class="sub"><strong>Shipment:</strong> {html.escape(ship_name)} &nbsp;|&nbsp; <strong>Date:</strong> {html.escape(date_label)} &nbsp;|&nbsp; <strong>Plan ID:</strong> {html.escape(plan_id)}</p>
      </div>
      <div class="summary-pill">
        <span class="big">{total_units} Units</span>
        {sku_count} Items
      </div>
    </div>

    <div class="packing-rule">{html.escape(packing_rule)}</div>

    <table>
      <thead>
        <tr>
          <th class="col-name">Product Name</th>
          <th class="col-qty">Qty Needed</th>
          <th class="col-sku">SKU</th>
          <th class="col-prep">Prep Rule</th>
          <th class="col-inv">Total Inventory</th>
        </tr>
      </thead>
      <tbody>
        {rows_joined}
      </tbody>
      <tfoot>
        <tr>
          <td>TOTAL</td>
          <td class="col-qty">{total_units}</td>
          <td colspan="3">Check off every item with a pen as it goes into the box.</td>
        </tr>
      </tfoot>
    </table>

    <div class="boxes-card">
      <h2>Packed Box Measurements (Fill In By Pen After Packing)</h2>
      <div class="box-line">
        <strong>Box 1:</strong>
        <span>Size (L&times;W&times;H in):</span><span class="write-line" style="width:110px"></span>
        <span>Weight (lbs, max 50):</span><span class="write-line" style="width:65px"></span>
        <span>Items:</span><span class="write-line write-grow"></span>
      </div>
      <div class="box-line">
        <strong>Box 2:</strong>
        <span>Size (L&times;W&times;H in):</span><span class="write-line" style="width:110px"></span>
        <span>Weight (lbs, max 50):</span><span class="write-line" style="width:65px"></span>
        <span>Items:</span><span class="write-line write-grow"></span>
      </div>
      <div class="box-line">
        <strong>Box 3 (if used):</strong>
        <span>Size:</span><span class="write-line" style="width:95px"></span>
        <span>Weight:</span><span class="write-line" style="width:60px"></span>
        <span>Items:</span><span class="write-line write-grow"></span>
      </div>
    </div>

    <div class="footer">
      <span>Total Inventory shows combined owned stock (Home + Hackensack).</span>
      <span>- SiliSlick Agent</span>
    </div>
  </div>
</body>
</html>
"""


def generate_fba_pick_sheet(
    receipt: dict[str, Any],
    *,
    db_path: Path = DEFAULT_DB_PATH,
    out_path: Path | None = None,
) -> Path:
    """Write the standardized large-print 5-column HTML Pick & Pack Sheet to `silislick/pick_sheets/`."""
    created_raw = str(receipt.get("created_at") or "")
    date_str = created_raw[:10] if len(created_raw) >= 10 else dt.date.today().isoformat()
    slug = _safe_slug(str(receipt.get("name") or receipt.get("inboundPlanId") or "shipment"))
    target = out_path or (PICK_SHEETS_DIR / f"FBA_Pick_Sheet_{date_str}_{slug}.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_fba_pick_sheet_html(receipt, db_path=db_path), encoding="utf-8")
    return target


def _resolve_chromium_binary(env_path: Path = DEFAULT_ENV_PATH) -> Path:
    """Locate a local Chrome or Edge executable for headless HTML-to-PDF rendering."""
    env_map = load_silislick_env(env_path) if env_path.exists() else {}
    override = env_map.get("SILISLICK_BROWSER_BIN", "").strip()
    candidates: list[str | Path] = []
    if override:
        candidates.append(override)
    candidates.extend(
        [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    )
    for cand in candidates:
        p = Path(cand)
        if p.is_file():
            return p
    for cmd_name in ("chrome", "google-chrome", "chromium", "msedge"):
        found = shutil.which(cmd_name)
        if found:
            return Path(found)
    raise RuntimeError("No local Chrome/Edge binary found for PDF rendering (set SILISLICK_BROWSER_BIN or pass --no-pdf).")


def render_pick_sheet_pdf(
    html_path: Path,
    pdf_path: Path | None = None,
    *,
    env_path: Path = DEFAULT_ENV_PATH,
) -> Path:
    """Render an HTML Pick & Pack Sheet to a US Letter PDF using headless Chrome/Edge."""
    browser = _resolve_chromium_binary(env_path)
    target = pdf_path or html_path.with_suffix(".pdf")
    target.parent.mkdir(parents=True, exist_ok=True)

    # Use an isolated temporary profile so headless rendering never collides with open browser sessions.
    with tempfile.TemporaryDirectory() as tmp_profile:
        cmd = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={tmp_profile}",
            "--no-pdf-header-footer",
            f"--print-to-pdf={target.resolve()}",
            html_path.resolve().as_uri(),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)

    if not target.exists() or target.stat().st_size == 0 or not target.read_bytes()[:5].startswith(b"%PDF-"):
        detail = (res.stderr or res.stdout or "").strip()[:300]
        raise RuntimeError(f"Headless PDF render failed (exit {res.returncode}): {detail}")
    return target


def _resolve_pick_sheet_recipient(recipient: str = "", env_path: Path = DEFAULT_ENV_PATH) -> str:
    """Resolve and strictly allowlist the recipient mailbox for FBA pick sheet PDFs."""
    env_map = load_silislick_env(env_path) if env_path.exists() else {}
    target = (recipient or env_map.get("SILISLICK_PICK_SHEET_EMAIL") or DEFAULT_PICK_SHEET_EMAIL).strip().lower()
    if target not in ALLOWED_PICK_SHEET_RECIPIENTS:
        allowed = ", ".join(sorted(ALLOWED_PICK_SHEET_RECIPIENTS))
        raise ValueError(f"Disallowed pick sheet recipient {target!r}; allowed mailboxes: {allowed}")
    return target


def _build_pick_sheet_email_message(
    receipt: dict[str, Any],
    pdf_path: Path,
    *,
    recipient: str,
    sender: str = "",
) -> EmailMessage:
    """Compose a plain-English `SiliSlick Agent` email with the PDF pick sheet attached (zero PII/jargon)."""
    items = list(receipt.get("items") or [])
    total_units = sum(safe_int(it.get("quantity")) for it in items)
    sku_count = len(items)
    ship_name = str(receipt.get("name") or receipt.get("inboundPlanId") or "FBA Shipment")
    created_raw = str(receipt.get("created_at") or "")
    date_label = created_raw[:10] if len(created_raw) >= 10 else dt.date.today().isoformat()
    packing_rule = _describe_packing_rule(receipt)

    subject = f"SiliSlick FBA Pick & Pack Sheet — {ship_name} ({total_units} Units, {sku_count} Items)"
    body = (
        "Hi Leonard & Bill — this is SiliSlick Agent.\n\n"
        "Attached is the printable 1-page PDF Pick & Pack Sheet for the Amazon FBA shipment.\n\n"
        f"- Shipment: {ship_name}\n"
        f"- Date: {date_label}\n"
        f"- Total: {total_units} units across {sku_count} items\n"
        f"- {packing_rule}\n\n"
        "Please print the attached PDF, check off each item as it goes into a box, and follow any sticker, "
        "polybag, or shelf-holdback note shown in the Prep Rule column.\n\n"
        "When packed, write each box's size (L x W x H in inches), weight (lbs, max 50 lbs), and items inside "
        "at the bottom of the page, then share those details with Bill so we can finalize the shipping labels.\n\n"
        "- SiliSlick Agent\n"
    )

    mime = EmailMessage()
    if sender:
        mime["From"] = sender
    mime["To"] = recipient
    mime["Subject"] = subject
    mime.set_content(body)
    mime.add_attachment(
        pdf_path.read_bytes(),
        maintype="application",
        subtype="pdf",
        filename=pdf_path.name,
    )
    return mime


def _send_gmail_raw_message(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    """Send an RFC 822 message through Nexus's authenticated default Gmail OAuth token."""
    src_dir = str(SILISLICK_DIR.parent / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    from nexus.shared_tools import gmail_engine  # noqa: E402

    service = gmail_engine.get_gmail_service(account="default")
    sender = gmail_engine.resolve_account_display_name("default", gmail_engine.get_token_filename("default"))
    if "@" not in sender:
        profile = service.users().getProfile(userId="me").execute()
        sender = str(profile.get("emailAddress") or "").strip()
    sent = service.users().messages().send(
        userId="me",
        body={"raw": base64.urlsafe_b64encode(raw_bytes).decode()},
    ).execute()
    return sender, sent


def email_fba_pick_sheet_pdf(
    receipt: dict[str, Any],
    pdf_path: Path,
    *,
    recipient: str = "",
    env_path: Path = DEFAULT_ENV_PATH,
) -> dict[str, Any]:
    """Email the rendered FBA Pick & Pack Sheet PDF to an allowlisted SiliSlick/operator mailbox."""
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Pick sheet PDF not found: {pdf_path}")
    target = _resolve_pick_sheet_recipient(recipient, env_path=env_path)
    mime = _build_pick_sheet_email_message(receipt, pdf_path, recipient=target)
    sender, sent = _send_gmail_raw_message(mime.as_bytes())
    return {
        "from": sender,
        "to": target,
        "subject": str(mime["Subject"]),
        "message_id": sent.get("id"),
        "thread_id": sent.get("threadId"),
        "pdf_path": str(pdf_path),
    }


def _redact_address(addr: dict[str, Any] | None) -> str:
    """Format only non-PII `City, ST ZIP` for console/log display (never print street/phone/email)."""
    if not isinstance(addr, dict):
        return "unknown"
    city = str(addr.get("city") or "").strip()
    state = str(addr.get("stateOrProvinceCode") or "").strip()
    postal = str(addr.get("postalCode") or "").strip()
    return f"{city}, {state} {postal}".strip(", ")


def parse_box_spec(spec: str) -> dict[str, Any]:
    """Parse `LxWxH@WEIGHT` (inches, pounds) into SP-API v2024 `dimensions` + `weight` dicts."""
    match = re.fullmatch(
        r"\s*(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)\s*@\s*(\d+(?:\.\d+)?)\s*",
        spec,
    )
    if not match:
        raise ValueError(f"Invalid box spec {spec!r}; expected LxWxH@WEIGHT (e.g. 19x13x12@26.4)")
    length, width, height, weight = (float(g) for g in match.groups())
    if min(length, width, height, weight) <= 0:
        raise ValueError(f"Box dimensions and weight must be positive: {spec!r}")
    return {
        "dimensions": {
            "length": length,
            "width": width,
            "height": height,
            "unitOfMeasurement": "IN",
        },
        "weight": {
            "value": weight,
            "unit": "LB",
        },
    }


def _load_manifest(manifest_path: Path) -> tuple[str, list[dict[str, Any]]]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    name = str(raw.get("name") or "").strip() or f"SILISLICK-FBA-{_utc_stamp()}"
    items = raw.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError(f"Manifest {manifest_path} missing non-empty 'items' list")
    cleaned: list[dict[str, Any]] = []
    for entry in items:
        msku = str(entry.get("msku") or entry.get("sku") or "").strip()
        qty = safe_int(entry.get("quantity"))
        if not msku or qty <= 0:
            raise ValueError(f"Invalid manifest item {entry!r}; require non-empty 'msku' and positive 'quantity'")
        item: dict[str, Any] = {"msku": msku, "quantity": qty}
        for key in ("labelOwner", "prepOwner", "expiration", "manufacturingLotCode"):
            if entry.get(key):
                item[key] = str(entry[key]).strip()
        cleaned.append(item)
    return name, cleaned


def _resolve_plan_items(ac: AmazonSPAPIClient, raw_items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Attach live `labelOwner` and `prepOwner` to manifest items unless explicitly overridden."""
    mskus = [it["msku"] for it in raw_items]
    owners_map = ac.resolve_inbound_item_owners(mskus)
    resolved_items: list[dict[str, Any]] = []
    for it in raw_items:
        meta = owners_map.get(it["msku"]) or {}
        resolved = {
            "msku": it["msku"],
            "quantity": it["quantity"],
            "labelOwner": it.get("labelOwner") or meta.get("labelOwner") or "NONE",
            "prepOwner": it.get("prepOwner") or meta.get("prepOwner") or "NONE",
        }
        if it.get("expiration"):
            resolved["expiration"] = it["expiration"]
        if it.get("manufacturingLotCode"):
            resolved["manufacturingLotCode"] = it["manufacturingLotCode"]
        resolved_items.append(resolved)
    return resolved_items, owners_map


def validate_box_item_totals(plan_items: list[dict[str, Any]], boxes: list[dict[str, Any]]) -> None:
    """Ensure the sum of packed SKU quantities across all boxes equals the inbound plan exactly."""
    expected: Counter[str] = Counter()
    for it in plan_items:
        expected[str(it["msku"])] += safe_int(it["quantity"])

    packed: Counter[str] = Counter()
    for box in boxes:
        box_qty = max(1, safe_int(box.get("quantity"), 1))
        for it in box.get("items") or []:
            packed[str(it["msku"])] += safe_int(it["quantity"]) * box_qty

    if packed != expected:
        diffs: list[str] = []
        for sku in sorted(set(expected) | set(packed)):
            if expected[sku] != packed[sku]:
                diffs.append(f"{sku}: expected={expected[sku]}, packed={packed[sku]}")
        raise ValueError(f"Box item totals do not match inbound plan: {'; '.join(diffs)}")


def _sum_placement_fee(placement_option: dict[str, Any]) -> float:
    total = 0.0
    for fee in placement_option.get("fees") or []:
        val = (fee.get("value") or {}).get("amount")
        total += safe_float(val)
    return round(total, 2)


def _format_placement_summary(opt: dict[str, Any]) -> dict[str, Any]:
    fees_total = _sum_placement_fee(opt)
    return {
        "placementOptionId": opt.get("placementOptionId"),
        "status": opt.get("status"),
        "shipmentIds": list(opt.get("shipmentIds") or []),
        "fees_usd": fees_total,
        "fees": opt.get("fees") or [],
        "discounts": opt.get("discounts") or [],
    }


def _collect_packing_groups_detail(ac: AmazonSPAPIClient, plan_id: str) -> list[dict[str, Any]]:
    opts = ac.list_packing_options(plan_id)
    out: list[dict[str, Any]] = []
    for opt in opts:
        groups_info: list[dict[str, Any]] = []
        for pgid in opt.get("packingGroups") or []:
            g_items = ac.list_packing_group_items(plan_id, pgid)
            groups_info.append(
                {
                    "packingGroupId": pgid,
                    "items": [
                        {
                            "msku": it.get("msku"),
                            "quantity": safe_int(it.get("quantity")),
                            "labelOwner": it.get("labelOwner"),
                            "prepOwner": it.get("prepOwner"),
                            "asin": it.get("asin"),
                            "fnsku": it.get("fnsku"),
                        }
                        for it in g_items
                    ],
                }
            )
        out.append(
            {
                "packingOptionId": opt.get("packingOptionId"),
                "status": opt.get("status"),
                "fees": opt.get("fees") or [],
                "discounts": opt.get("discounts") or [],
                "packingGroups": groups_info,
            }
        )
    return out


def cmd_status(args: argparse.Namespace) -> int:
    with AmazonSPAPIClient.from_env(args.env) as ac:
        if not args.plan_id:
            plans = ac.list_inbound_plans(status=args.status, page_size=args.limit)
            if args.json:
                safe_plans = [
                    {**{k: v for k, v in p.items() if k != "sourceAddress"}, "origin": _redact_address(p.get("sourceAddress"))}
                    for p in plans
                ]
                print(json.dumps(safe_plans, indent=2))
                return 0
            print(f"=== FBA INBOUND PLANS ({len(plans)}) ===")
            for p in plans:
                print(
                    f"  {p.get('inboundPlanId')} | {p.get('status'):10} | "
                    f"{p.get('createdAt', '')[:10]} | name={p.get('name', '')!r} | origin={_redact_address(p.get('sourceAddress'))}"
                )
            return 0

        plan = ac.get_inbound_plan(args.plan_id)
        items = ac.list_inbound_plan_items(args.plan_id)
        packing_opts = _collect_packing_groups_detail(ac, args.plan_id) if plan.get("packingOptions") else []
        placement_opts = [_format_placement_summary(o) for o in ac.list_placement_options(args.plan_id)] if plan.get("placementOptions") else []
        shipments = ac.list_inbound_plan_shipments(args.plan_id) if plan.get("shipments") else []
        receipt = {
            "inboundPlanId": plan.get("inboundPlanId"),
            "name": plan.get("name"),
            "status": plan.get("status"),
            "createdAt": plan.get("createdAt"),
            "lastUpdatedAt": plan.get("lastUpdatedAt"),
            "origin": _redact_address(plan.get("sourceAddress")),
            "items": items,
            "packingOptions": packing_opts,
            "placementOptions": placement_opts,
            "shipments": shipments,
        }
        if args.json:
            print(json.dumps(receipt, indent=2))
            return 0
        print(f"=== FBA PLAN {receipt['inboundPlanId']} ({receipt['status']}) ===")
        print(f"  Name   : {receipt['name']}")
        print(f"  Origin : {receipt['origin']} | Updated: {receipt['lastUpdatedAt']}")
        print(f"  Items ({len(items)} SKUs, {sum(safe_int(i.get('quantity')) for i in items)} units):")
        for it in items:
            print(
                f"    - {it.get('msku', '?'):15} | qty={safe_int(it.get('quantity')):2d} | "
                f"fnsku={it.get('fnsku', ''):11} | label={it.get('labelOwner')} | prep={it.get('prepOwner')}"
            )
        if packing_opts:
            print(f"  Packing Options ({len(packing_opts)}):")
            for opt in packing_opts:
                print(f"    - {opt['packingOptionId']} ({opt['status']}) -> {len(opt['packingGroups'])} group(s)")
                for g in opt["packingGroups"]:
                    skus = ", ".join(f"{i['msku']}({i['quantity']})" for i in g["items"])
                    print(f"        * {g['packingGroupId']}: {skus}")
        if placement_opts:
            print(f"  Placement Options ({len(placement_opts)}):")
            for po in placement_opts:
                print(f"    - {po['placementOptionId']} ({po['status']}) | shipments={po['shipmentIds']} | fees=${po['fees_usd']:.2f}")
        return 0


def cmd_prep_check(args: argparse.Namespace) -> int:
    if args.manifest:
        _, raw_items = _load_manifest(args.manifest)
        mskus = [it["msku"] for it in raw_items]
    elif args.mskus:
        mskus = [m.strip() for m in args.mskus.split(",") if m.strip()]
    else:
        raise ValueError("Pass either --manifest or --mskus")

    with AmazonSPAPIClient.from_env(args.env) as ac:
        owners = ac.resolve_inbound_item_owners(mskus)
    print(f"{'MSKU':15} | {'labelOwner':10} | {'prepOwner':9} | {'prepCategory':12} | prepTypes")
    print("-" * 78)
    for m in mskus:
        info = owners.get(m) or {}
        print(
            f"{m:15} | {str(info.get('labelOwner', '?')):10} | {str(info.get('prepOwner', '?')):9} | "
            f"{str(info.get('prepCategory', '')):12} | {info.get('prepTypes', [])}"
        )
    return 0


def cmd_suggest_manifest(args: argparse.Namespace) -> int:
    result = evaluate_fba_restock_candidates(
        args.db,
        max_healthy_dos=args.max_healthy_dos,
        max_cover_days=args.max_cover_days,
        include_kitted=args.include_kitted,
    )
    date_tag = dt.date.today().strftime("%Y%m%d")
    manifest_name = args.name or f"SILISLICK-FBA-{date_tag}-{result['total_units']}U"
    manifest_payload = {
        "name": manifest_name,
        "items": [{"msku": r["msku"], "quantity": r["suggested_qty"]} for r in result["recommended"]],
    }
    if args.out:
        _write_json(args.out, manifest_payload)

    if args.json:
        print(json.dumps({**result, "manifest": manifest_payload}, indent=2))
        return 0

    print(f"=== FBA SUGGESTED MANIFEST: {manifest_name} ({result['total_skus']} SKUs / {result['total_units']} Units) ===")
    if result["recommended"]:
        print("\nRECOMMENDED TO SHIP:")
        print(f"  {'Product':34} | {'MSKU':14} | {'Health':12} | {'FBA(DOS)':9} | {'AIS':6} | {'30/90':6} | {'Rec':3} | {'Sug':3} | {'Own':5} | Note")
        print("  " + "-" * 124)
        for r in result["recommended"]:
            fba_dos = f"{r['fba_qty']}({r['days_of_supply'] or '-'})"
            print(
                f"  {r['product_name'][:34]:34} | {r['msku']:14} | {(r['health_status'] or '-')[:12]:12} | "
                f"{fba_dos:9} | ${r['ais_usd']:4.2f} | {r['units_shipped_t30']:2d}/{r['units_shipped_t90']:<3d} | "
                f"{r['amazon_rec_qty']:3d} | {r['suggested_qty']:3d} | {r['owned_clean']:5d} | {r['reason']}"
            )
    else:
        print("\nNo clean SKUs recommended to ship.")

    if result["excluded"]:
        print("\nBLOCKED / SKIPPED:")
        for r in result["excluded"]:
            fba_dos = f"{r['fba_qty']}({r['days_of_supply'] or '-'})"
            print(
                f"  [{r['decision']:12}] {r['product_name'][:32]:32} | {r['msku']:14} | "
                f"FBA={fba_dos:9} | AIS=${r['ais_usd']:.2f} | 30/90={r['units_shipped_t30']}/{r['units_shipped_t90']} | "
                f"Rec={r['amazon_rec_qty']:2d} | {r['reason']}"
            )
    if args.out:
        print(f"\nWrote manifest JSON: {args.out}")
    return 0


def cmd_create_plan(args: argparse.Namespace) -> int:
    name, raw_items = _load_manifest(args.manifest)
    warnings = audit_manifest_items(args.db, raw_items)
    hard_warnings = [w for w in warnings if w["severity"] == "HARD"]
    if warnings:
        print(f"=== PRE-FLIGHT MANIFEST AUDIT ({len(hard_warnings)} HARD, {len(warnings) - len(hard_warnings)} INFO) ===")
        for w in warnings:
            print(f"  [{w['severity']:4}] {w['message']}")

    # Fail-closed before any Amazon write so aged/Healthy/oversized SKUs never slip through unnoticed.
    if args.approve and hard_warnings and not args.allow_risky:
        summary = "; ".join(w["message"] for w in hard_warnings)
        raise PermissionError(
            f"Blocked live FBA plan creation by {len(hard_warnings)} HARD risk check(s): {summary}. "
            "Run `suggest-manifest` to fix the manifest, or re-run with --allow-risky if intentional."
        )

    with AmazonSPAPIClient.from_env(args.env) as ac:
        items, owners_map = _resolve_plan_items(ac, raw_items)
        origin_preview = _redact_address(ac.discover_source_address(args.env))
        total_units = sum(it["quantity"] for it in items)

        if not args.approve:
            preview = {
                "mode": "dry_run",
                "name": name,
                "origin": origin_preview,
                "total_skus": len(items),
                "total_units": total_units,
                "items": items,
                "prep_details": owners_map,
                "warnings": warnings,
            }
            out_path = _write_json(PLANS_DIR / f"{_utc_stamp()}_fba_plan_dry_run_{_safe_slug(name)}.json", preview)
            sheet_path = generate_fba_pick_sheet(preview, db_path=args.db)
            pdf_path = None if args.no_pdf else render_pick_sheet_pdf(sheet_path, env_path=args.env)
            print(f"[DRY-RUN] Staged FBA plan preview (no Amazon write, no email sent): {out_path}")
            print(f"  Name: {name} | Origin: {origin_preview} | {len(items)} SKUs / {total_units} units")
            print(f"  Pick Sheet HTML: {sheet_path}")
            if pdf_path:
                print(f"  Pick Sheet PDF : {pdf_path}")
            for it in items:
                pt = (owners_map.get(it["msku"]) or {}).get("prepTypes") or []
                print(f"    - {it['msku']:15} qty={it['quantity']:2d} | label={it['labelOwner']:6} | prep={it['prepOwner']:6} | {pt}")
            print("Re-run with --approve to create the live Send-to-Amazon Inbound Plan.")
            return 0

        source_address = ac.discover_source_address(args.env)
        created = ac.create_inbound_plan(name, items, source_address)
        plan_id = str(created.get("inboundPlanId") or "").strip()
        op_id = str(created.get("operationId") or "").strip()
        if not plan_id or not op_id:
            raise ChannelAPIError(f"createInboundPlan missing inboundPlanId/operationId: {created}")
        ac.wait_for_inbound_operation(op_id)

        # Immediately generate packing options so Bill knows packing-group rules BEFORE packing boxes
        gen_pack = ac.generate_packing_options(plan_id)
        if gen_pack.get("operationId"):
            ac.wait_for_inbound_operation(str(gen_pack["operationId"]))
        packing_opts = _collect_packing_groups_detail(ac, plan_id)
        plan_items = ac.list_inbound_plan_items(plan_id)

        receipt = {
            "inboundPlanId": plan_id,
            "name": name,
            "status": "ACTIVE",
            "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            "origin": _redact_address(source_address),
            "total_skus": len(plan_items),
            "total_units": sum(safe_int(i.get("quantity")) for i in plan_items),
            "items": plan_items,
            "packingOptions": packing_opts,
            "warnings": warnings,
        }
        out_path = _write_json(PLANS_DIR / f"fba_active_{_safe_slug(plan_id)}.json", receipt)
        sheet_path = generate_fba_pick_sheet(receipt, db_path=args.db)
        pdf_path = None if args.no_pdf else render_pick_sheet_pdf(sheet_path, env_path=args.env)
        print(f"CREATED FBA Inbound Plan: {plan_id} ({name})")
        print(f"  Origin         : {receipt['origin']} | {receipt['total_skus']} SKUs / {receipt['total_units']} units")
        print(f"  Receipt        : {out_path}")
        print(f"  Pick Sheet HTML: {sheet_path}")
        if pdf_path:
            print(f"  Pick Sheet PDF : {pdf_path}")
            if not args.no_email:
                mail_res = email_fba_pick_sheet_pdf(receipt, pdf_path, recipient=args.email_to, env_path=args.env)
                print(f"  Email Sent     : to={mail_res['to']} | message_id={mail_res['message_id']}")
        print(f"  Packing Options ({len(packing_opts)}):")
        for opt in packing_opts:
            print(f"    - {opt['packingOptionId']} ({opt['status']}) -> {len(opt['packingGroups'])} packing group(s)")
            for g in opt["packingGroups"]:
                g_str = ", ".join(f"{i['msku']}({i['quantity']})" for i in g["items"])
                print(f"        * {g['packingGroupId']}: {g_str}")
        return 0


def _build_package_groupings(
    plan_items: list[dict[str, Any]],
    packing_opt: dict[str, Any],
    *,
    box_spec: str | None,
    boxes_file: Path | None,
) -> list[dict[str, Any]]:
    groups = packing_opt.get("packingGroups") or []
    if not groups:
        raise ValueError(f"Packing option {packing_opt.get('packingOptionId')} has zero packingGroups")

    item_owner_map = {
        str(it["msku"]): {
            "labelOwner": str(it.get("labelOwner") or "NONE"),
            "prepOwner": str(it.get("prepOwner") or "NONE"),
        }
        for it in plan_items
    }

    if box_spec:
        if len(groups) != 1:
            raise ValueError(
                f"Plan has {len(groups)} packing groups; use --boxes-file to assign SKUs per packingGroupId."
            )
        parsed = parse_box_spec(box_spec)
        box_items = [
            {
                "msku": str(it["msku"]),
                "quantity": safe_int(it["quantity"]),
                **item_owner_map[str(it["msku"])],
            }
            for it in groups[0]["items"]
        ]
        validate_box_item_totals(plan_items, [{"quantity": 1, "items": box_items}])
        return [
            {
                "packingGroupId": groups[0]["packingGroupId"],
                "boxes": [
                    {
                        "contentInformationSource": "BOX_CONTENT_PROVIDED",
                        "quantity": 1,
                        **parsed,
                        "items": box_items,
                    }
                ],
            }
        ]

    if not boxes_file:
        raise ValueError("Provide either --box LxWxH@WEIGHT or --boxes-file <json>")

    raw = json.loads(boxes_file.read_text(encoding="utf-8"))
    raw_groups = raw.get("packageGroupings")
    if raw_groups is None:
        pgid = str(raw.get("packingGroupId") or (groups[0]["packingGroupId"] if len(groups) == 1 else "")).strip()
        if not pgid:
            raise ValueError("boxes-file must specify 'packingGroupId' or 'packageGroupings'")
        raw_groups = [{"packingGroupId": pgid, "boxes": raw.get("boxes") or []}]

    groupings: list[dict[str, Any]] = []
    all_boxes: list[dict[str, Any]] = []
    for rg in raw_groups:
        pgid = str(rg.get("packingGroupId") or "").strip()
        built_boxes: list[dict[str, Any]] = []
        for b in rg.get("boxes") or []:
            parsed = parse_box_spec(str(b["spec"])) if b.get("spec") else {
                "dimensions": b["dimensions"],
                "weight": b["weight"],
            }
            box_items: list[dict[str, Any]] = []
            for it in b.get("items") or []:
                msku = str(it["msku"]).strip()
                if msku not in item_owner_map:
                    raise ValueError(f"Unknown MSKU {msku!r} in boxes-file (not in inbound plan)")
                box_items.append(
                    {
                        "msku": msku,
                        "quantity": safe_int(it["quantity"]),
                        **item_owner_map[msku],
                    }
                )
            built_box = {
                "contentInformationSource": "BOX_CONTENT_PROVIDED",
                "quantity": max(1, safe_int(b.get("quantity"), 1)),
                **parsed,
                "items": box_items,
            }
            built_boxes.append(built_box)
            all_boxes.append(built_box)
        groupings.append({"packingGroupId": pgid, "boxes": built_boxes})

    validate_box_item_totals(plan_items, all_boxes)
    return groupings


def cmd_pack_boxes(args: argparse.Namespace) -> int:
    with AmazonSPAPIClient.from_env(args.env) as ac:
        plan_items = ac.list_inbound_plan_items(args.plan_id)
        packing_opts = _collect_packing_groups_detail(ac, args.plan_id)
        if not packing_opts:
            gen = ac.generate_packing_options(args.plan_id)
            if gen.get("operationId"):
                ac.wait_for_inbound_operation(str(gen["operationId"]))
            packing_opts = _collect_packing_groups_detail(ac, args.plan_id)

        if args.packing_option_id:
            chosen = next((o for o in packing_opts if o["packingOptionId"] == args.packing_option_id), None)
            if not chosen:
                raise ValueError(f"packingOptionId {args.packing_option_id} not found on plan {args.plan_id}")
        else:
            chosen = next((o for o in packing_opts if o["status"] == "ACCEPTED"), packing_opts[0])

        groupings = _build_package_groupings(
            plan_items,
            chosen,
            box_spec=args.box,
            boxes_file=args.boxes_file,
        )
        if not args.approve:
            preview = {
                "mode": "dry_run",
                "inboundPlanId": args.plan_id,
                "packingOptionId": chosen["packingOptionId"],
                "packageGroupings": groupings,
            }
            out_path = _write_json(PLANS_DIR / f"{_utc_stamp()}_fba_pack_dry_run_{_safe_slug(args.plan_id)}.json", preview)
            print(f"[DRY-RUN] Box totals validated (no Amazon write): {out_path}")
            return 0

        if chosen["status"] != "ACCEPTED":
            conf = ac.confirm_packing_option(args.plan_id, chosen["packingOptionId"])
            if conf.get("operationId"):
                ac.wait_for_inbound_operation(str(conf["operationId"]))

        pack_res = ac.set_packing_information(args.plan_id, groupings)
        if pack_res.get("operationId"):
            ac.wait_for_inbound_operation(str(pack_res["operationId"]))

        gen_place = ac.generate_placement_options(args.plan_id)
        if gen_place.get("operationId"):
            ac.wait_for_inbound_operation(str(gen_place["operationId"]))
        placements = [_format_placement_summary(o) for o in ac.list_placement_options(args.plan_id)]

        out_path = _write_json(
            PLANS_DIR / f"fba_packed_{_safe_slug(args.plan_id)}.json",
            {
                "inboundPlanId": args.plan_id,
                "packingOptionId": chosen["packingOptionId"],
                "packageGroupings": groupings,
                "placementOptions": placements,
            },
        )
        print(f"PACKING SAVED & PLACEMENT GENERATED for {args.plan_id}: {out_path}")
        for po in placements:
            print(
                f"  - {po['placementOptionId']} | shipments={len(po['shipmentIds'])} {po['shipmentIds']} | "
                f"placement_fees=${po['fees_usd']:.2f}"
            )
        return 0


def cmd_quote_carrier(args: argparse.Namespace) -> int:
    with AmazonSPAPIClient.from_env(args.env) as ac:
        placements = ac.list_placement_options(args.plan_id)
        po = next((o for o in placements if o.get("placementOptionId") == args.placement_option_id), None)
        if not po:
            raise ValueError(f"placementOptionId {args.placement_option_id} not found on plan {args.plan_id}")
        sa = ac.discover_source_address(args.env)
        contact = {
            "name": str(sa.get("name") or ""),
            "phoneNumber": str(sa.get("phoneNumber") or ""),
            "email": str(sa.get("email") or ""),
        }
        configs = [
            {
                "shipmentId": sid,
                "readyToShipWindow": {"start": f"{args.ready_to_ship}T00:00:00Z"},
                "contactInformation": contact,
            }
            for sid in po.get("shipmentIds") or []
        ]
        gen = ac.generate_transportation_options(args.plan_id, args.placement_option_id, configs)
        if gen.get("operationId"):
            ac.wait_for_inbound_operation(str(gen["operationId"]))
        opts = ac.list_transportation_options(args.plan_id, placement_option_id=args.placement_option_id)
        print(f"=== TRANSPORTATION OPTIONS ({len(opts)}) for {args.placement_option_id} ===")
        for opt in opts:
            quote = opt.get("quote") or {}
            cost = (quote.get("cost") or {}).get("amount")
            carrier = (opt.get("carrier") or {}).get("name") or (opt.get("carrier") or {}).get("alphaCode") or ""
            print(
                f"  {opt.get('shipmentId')} | {opt.get('transportationOptionId')} | "
                f"{opt.get('shippingSolution')} / {opt.get('shippingMode')} | {carrier} | "
                f"cost=${safe_float(cost):.2f}"
            )
        return 0


def cmd_confirm_and_buy(args: argparse.Namespace) -> int:
    with AmazonSPAPIClient.from_env(args.env) as ac:
        placements = ac.list_placement_options(args.plan_id)
        po = next((o for o in placements if o.get("placementOptionId") == args.placement_option_id), None)
        if not po:
            raise ValueError(f"placementOptionId {args.placement_option_id} not found on plan {args.plan_id}")
        placement_fee = _sum_placement_fee(po)

        t_opts = ac.list_transportation_options(args.plan_id, placement_option_id=args.placement_option_id)
        selected_map: dict[str, str] = {}
        for pair in args.transportation_option_id or []:
            sid, tid = pair.split(":", 1)
            selected_map[sid.strip()] = tid.strip()

        selections: list[dict[str, Any]] = []
        carrier_total = 0.0
        for sid in po.get("shipmentIds") or []:
            cand_opts = [o for o in t_opts if o.get("shipmentId") == sid]
            if sid in selected_map:
                chosen_t = next((o for o in cand_opts if o.get("transportationOptionId") == selected_map[sid]), None)
            else:
                partnered = [o for o in cand_opts if o.get("shippingSolution") == "AMAZON_PARTNERED_CARRIER"]
                pool = partnered or cand_opts
                chosen_t = min(pool, key=lambda o: safe_float(((o.get("quote") or {}).get("cost") or {}).get("amount"))) if pool else None
            if not chosen_t:
                raise ValueError(f"No matching transportation option found for shipment {sid}")
            carrier_total += safe_float(((chosen_t.get("quote") or {}).get("cost") or {}).get("amount"))
            selections.append(
                {
                    "shipmentId": sid,
                    "transportationOptionId": chosen_t["transportationOptionId"],
                }
            )

        total_cost = round(placement_fee + carrier_total, 2)
        if total_cost > args.max_cost:
            raise ValueError(
                f"Total quoted cost ${total_cost:.2f} (placement=${placement_fee:.2f} + carrier=${carrier_total:.2f}) "
                f"exceeds --max-cost ${args.max_cost:.2f}"
            )

        if not args.approve:
            print(
                f"[DRY-RUN] Would confirm {args.placement_option_id} + {len(selections)} carrier option(s): "
                f"placement=${placement_fee:.2f} + carrier=${carrier_total:.2f} = ${total_cost:.2f} (<= ${args.max_cost:.2f})."
            )
            print("Re-run with --approve to confirm charges and download labels.")
            return 0

        if po.get("status") != "ACCEPTED":
            cp = ac.confirm_placement_option(args.plan_id, args.placement_option_id)
            if cp.get("operationId"):
                ac.wait_for_inbound_operation(str(cp["operationId"]))

        ct = ac.confirm_transportation_options(args.plan_id, selections)
        if ct.get("operationId"):
            ac.wait_for_inbound_operation(str(ct["operationId"]))

        for sel in selections:
            sid = sel["shipmentId"]
            out_file = LABELS_DIR / f"fba_{_safe_slug(sid)}_labels.pdf"
            try:
                ac.download_fba_shipment_labels(sid, out_file)
                print(f"Downloaded labels: {out_file}")
            except ChannelAPIError as exc:
                print(f"Label download warning for {sid}: {exc}")
        return 0


def cmd_pick_sheet(args: argparse.Namespace) -> int:
    if args.receipt:
        receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    elif args.plan_id:
        with AmazonSPAPIClient.from_env(args.env) as ac:
            plan = ac.get_inbound_plan(args.plan_id)
            items = ac.list_inbound_plan_items(args.plan_id)
            packing_opts = _collect_packing_groups_detail(ac, args.plan_id) if plan.get("packingOptions") else []
        receipt = {
            "inboundPlanId": plan.get("inboundPlanId") or args.plan_id,
            "name": plan.get("name") or args.plan_id,
            "status": plan.get("status") or "ACTIVE",
            "created_at": plan.get("createdAt") or dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            "origin": _redact_address(plan.get("sourceAddress")),
            "items": items,
            "packingOptions": packing_opts,
        }
    else:
        raise ValueError("Pass either --receipt <json> or --plan-id <ID>")

    sheet_path = generate_fba_pick_sheet(receipt, db_path=args.db, out_path=args.out)
    print(f"Generated FBA Pick Sheet HTML: {sheet_path}")
    if not args.no_pdf:
        pdf_path = render_pick_sheet_pdf(sheet_path, env_path=args.env)
        print(f"Generated FBA Pick Sheet PDF : {pdf_path}")
        if args.email:
            mail_res = email_fba_pick_sheet_pdf(receipt, pdf_path, recipient=args.email_to, env_path=args.env)
            print(f"Emailed Pick Sheet PDF       : to={mail_res['to']} | message_id={mail_res['message_id']}")
    elif args.email:
        raise ValueError("Cannot pass --email with --no-pdf (PDF attachment is required).")
    return 0


def cmd_cancel_plan(args: argparse.Namespace) -> int:
    if not args.approve:
        print(f"[DRY-RUN] Would cancel FBA Inbound Plan {args.plan_id}. Re-run with --approve to execute.")
        return 0
    with AmazonSPAPIClient.from_env(args.env) as ac:
        res = ac.cancel_inbound_plan(args.plan_id)
        if res.get("operationId"):
            ac.wait_for_inbound_operation(str(res["operationId"]))
    print(f"Cancelled FBA Inbound Plan {args.plan_id}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SiliSlick Amazon FBA Inbound v2024-03-20 CLI")
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV_PATH, help="Path to silislick/.env")
    sub = parser.add_subparsers(dest="command", required=True)

    p_st = sub.add_parser("status", help="List recent plans or inspect a specific plan")
    p_st.add_argument("--plan-id", default="", help="Specific inboundPlanId")
    p_st.add_argument("--status", default=None, help="Filter list by status (ACTIVE/VOIDED/SHIPPED)")
    p_st.add_argument("--limit", type=int, default=10)
    p_st.add_argument("--json", action="store_true")

    p_pr = sub.add_parser("prep-check", help="Check live Amazon labelOwner/prepOwner rules")
    p_pr.add_argument("--manifest", type=Path, default=None)
    p_pr.add_argument("--mskus", default="")

    p_sm = sub.add_parser("suggest-manifest", help="Generate a health/DOS/AIS-guarded FBA manifest from silislick.db")
    p_sm.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to silislick.db")
    p_sm.add_argument("--name", default="", help="Optional manifest name override")
    p_sm.add_argument("--max-healthy-dos", type=int, default=30, help="Block Healthy SKUs at/above this days-of-supply")
    p_sm.add_argument("--max-cover-days", type=int, default=90, help="Target days of cover for velocity inflation cap")
    p_sm.add_argument("--include-kitted", action="store_true", help="Include 0-prebuilt Starter Sets that need manual kitting")
    p_sm.add_argument("--out", type=Path, default=None, help="Optional output manifest JSON path")
    p_sm.add_argument("--json", action="store_true")

    p_cr = sub.add_parser("create-plan", help="Create Inbound Plan + generate pick sheet PDF & email (HITL --approve)")
    p_cr.add_argument("--manifest", type=Path, required=True)
    p_cr.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to silislick.db")
    p_cr.add_argument("--no-pdf", action="store_true", help="Skip headless Chrome PDF rendering")
    p_cr.add_argument("--no-email", action="store_true", help="Skip automatic PDF email delivery on --approve")
    p_cr.add_argument("--email-to", default="", help=f"Allowlisted recipient override (default: {DEFAULT_PICK_SHEET_EMAIL})")
    p_cr.add_argument("--allow-risky", action="store_true", help="Override HARD pre-flight planning risk checks")
    p_cr.add_argument("--approve", action="store_true")

    p_ps = sub.add_parser("pick-sheet", help="Render standardized large-print 5-column HTML/PDF Pick & Pack Sheet")
    p_ps.add_argument("--plan-id", default="", help="Live inboundPlanId to fetch")
    p_ps.add_argument("--receipt", type=Path, default=None, help="Offline saved fba_active_*.json receipt")
    p_ps.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to silislick.db")
    p_ps.add_argument("--out", type=Path, default=None, help="Optional output HTML path")
    p_ps.add_argument("--no-pdf", action="store_true", help="Skip headless Chrome PDF rendering")
    p_ps.add_argument("--email", action="store_true", help=f"Email rendered PDF to {DEFAULT_PICK_SHEET_EMAIL}")
    p_ps.add_argument("--email-to", default="", help=f"Allowlisted recipient override (default: {DEFAULT_PICK_SHEET_EMAIL})")

    p_pk = sub.add_parser("pack-boxes", help="Submit exact box dimensions/weights/contents (HITL --approve)")
    p_pk.add_argument("--plan-id", required=True)
    p_pk.add_argument("--box", default="", help="Single-box spec LxWxH@WEIGHT")
    p_pk.add_argument("--boxes-file", type=Path, default=None, help="Multi-box JSON manifest")
    p_pk.add_argument("--packing-option-id", default="")
    p_pk.add_argument("--approve", action="store_true")

    p_qt = sub.add_parser("quote-carrier", help="Generate/list carrier quotes for a placement option")
    p_qt.add_argument("--plan-id", required=True)
    p_qt.add_argument("--placement-option-id", required=True)
    p_qt.add_argument("--ready-to-ship", required=True, help="YYYY-MM-DD")

    p_cb = sub.add_parser("confirm-and-buy", help="Confirm placement & carrier <= --max-cost (HITL --approve)")
    p_cb.add_argument("--plan-id", required=True)
    p_cb.add_argument("--placement-option-id", required=True)
    p_cb.add_argument("--max-cost", type=float, required=True)
    p_cb.add_argument("--transportation-option-id", action="append", default=[], help="SHIPMENT_ID:TRANSPORT_OPT_ID")
    p_cb.add_argument("--approve", action="store_true")

    p_cn = sub.add_parser("cancel-plan", help="Cancel an unshipped ACTIVE inbound plan (HITL --approve)")
    p_cn.add_argument("--plan-id", required=True)
    p_cn.add_argument("--approve", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    dispatch = {
        "status": cmd_status,
        "prep-check": cmd_prep_check,
        "suggest-manifest": cmd_suggest_manifest,
        "create-plan": cmd_create_plan,
        "pick-sheet": cmd_pick_sheet,
        "pack-boxes": cmd_pack_boxes,
        "quote-carrier": cmd_quote_carrier,
        "confirm-and-buy": cmd_confirm_and_buy,
        "cancel-plan": cmd_cancel_plan,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
