"""Shared SQLite operational schema, canonical SKU resolver, BOM allocation math, alerts, and backups."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

import silislick_ledger as ledger  # noqa: E402

DEFAULT_DB_PATH = ledger.DEFAULT_DB_PATH
BACKUPS_DIR = SILISLICK_DIR / "backups"
PLANS_DIR = SILISLICK_DIR / "plans"
LOGS_DIR = SILISLICK_DIR / "logs"

# Post-Dec-15 physical tally cutoff: only self-fulfilled shipped orders at/after this UTC timestamp
# auto-deduct from `owned_local` (prevents double-counting orders already reflected in the baseline count).
OWNED_LOCAL_BASELINE_UTC = "2026-12-15T19:00:00+00:00"

# Self-fulfilled channel modes whose shipped orders leave our `owned_local` possession.
# Warehouse modes (`AFN`, `FBA`, `WFSFulfilled`, `WFS`, `FBT`) are strictly excluded.
SELF_FULFILLED_MODES: frozenset[str] = frozenset(
    {"SellerFulfilled", "MFN", "FBM", "SHOPIFY_SELF", "TEMU_SELF", "TIKTOK_SELF", "SELF"}
)
SHIPPED_ORDER_STATUSES: frozenset[str] = frozenset(
    {"shipped", "delivered", "fulfilled", "receipted", "completed", "in_transit", "partiallyshipped"}
)

# Re-export canonical BOM-only policy from `silislick_ledger` (single source of truth).
# `MR-BLK-1` stays available inside `owned_clean` for Starter Set `buildable_owned` math,
# while `standalone_sellable_avail` is forced to 0 so agents never expose standalone black MagRacks.
BOM_ONLY_COMPONENT_SKUS: frozenset[str] = ledger.BOM_ONLY_COMPONENT_SKUS

# Multi-pack UPC/EAN -> (canonical_sku, units_per_offer) verified from Inventory+Report + Shopify/Walmart catalogs.
# Note: 6-pack Magnetic Bar titles on Shopify swapped Black/Red vs UPC series; UPC series matches Amazon catalog packs.
MULTIPACK_UPC_MAP: dict[str, tuple[str, int]] = {
    "707129312389": ("MR-BLK-1", 2),
    "707129312396": ("MR-BLK-1", 3),
    "707129312402": ("MR-BLK-1", 4),
    "707129312419": ("MR-BLK-1", 5),
    "707129312426": ("MR-BLK-1", 6),
    "680044620022": ("MR-RED-1", 2),
    "680044620039": ("MR-RED-1", 3),
    "680044620046": ("MR-RED-1", 4),
    "680044620053": ("MR-RED-1", 5),
    "680044620060": ("MR-RED-1", 6),
    # Truncated UPC/EAN variants observed in live Shopify / Walmart payloads
    "714343978345": ("DAM-CHEF-HAM", 1),
    "852684998452": ("DAM-ETCHED-5PC", 1),
}

# Explicit SKU alias map bridging Shopify/Walmart/Temu historical SKU strings to canonical_sku.
# Blade+handle convention: `STK-BLKBLK-*` -> `STK-FBLK-*` (full black blade + black handle) vs.
# `STK-BLK-*` (rainbow blade + black handle); `SS-FBLK-BLK` (full black blade + black handle) vs.
# `SS-BLK-BLK` (rainbow blade + black handle). Same rule for `BLU` (rainbow) vs. `FBLU` (full blue).
EXTRA_SKU_MAP: dict[str, tuple[str, int]] = {
    **ledger.WALMART_SKU_MAP,
    "37533182370749": ("SS-FBLK-BLK", 1),
    "35456565694973": ("SS-FBLK-BLK", 1),
    "9Y-M81U-ERJM": ("R5-BLK", 1),
    "B5-RBZY-1XTA": ("R5-GRN", 1),
    "P7-FHA8-YCXU": ("R5-RED", 1),
    "BLU-RAIN-US": ("R5-BLU", 1),
    "R5-BLK-BLK": ("R5-FBLK", 1),
    "R5-BLU-BLU": ("R5-FBLU", 1),
    "SBLU4": ("STK-BLU-4", 1),
    "S6BLU": ("STK-BLU-6", 1),
    "STK-BLK-BLK4": ("STK-FBLK-4", 1),
    "STK-BLK-BLK6": ("STK-FBLK-6", 1),
    "STK-BLU-BLU4": ("STK-FBLU-4", 1),
    "STK-BLU-BLU6": ("STK-FBLU-6", 1),
    "STK-GRE-4": ("STK-GRN-4", 1),
    "STK-GRE-6": ("STK-GRN-6", 1),
    "RBMB_BND6": ("SS-BLK-BLK", 1),
    "RRMR_BND3": ("SS-RED-RED", 1),
    "RGMB_BND2": ("SS-GRN-BLK", 1),
    "RGMR_BND1": ("SS-GRN-RED", 1),
    "RRMB_BND4": ("SS-RED-BLK", 1),
    "B07YNVPTS3": ("SS-BLK-RED", 1),
    "US-SHARP-BLK": ("SHARP-BLK-1", 1),
    "83-4VIC-67XM": ("SHARP-ORG-1", 1),
    "US-SHARP-BLK2-FBM": ("SHARP-BLK-1", 2),
    "US-SHARP-BLK4-FBM": ("SHARP-BLK-1", 4),
    "BT-FEOS-PAC4": ("SHARP-ORG-1", 4),
    "PF-10HU-1G0V": ("DAM-CHEF-HAM", 1),
    "PX-PSGB-8PFK": ("DAM-SAN-WAVE", 1),
    "XB-63AG-JXR4": ("DAM-SAN-HAM", 1),
    "YF-3LCA-QAS4": ("DAM-CHEF-WAVE", 1),
    "DAM-CHEF-WAVE": ("DAM-CHEF-WAVE", 1),
    "CV-B0MC-JB2U": ("MR-BLK-1", 1),
    "CX-ZFI1-ORVK": ("MR-RED-1", 1),
    "MR-RED-1": ("MR-RED-1", 1),
    "Q9-8SG9-QW36": ("MR-BLK-1", 2),
    "KW-2Q4U-BRSN": ("MR-BLK-1", 3),
    "0T-CRAJ-ZPBX": ("MR-BLK-1", 4),
    "GI-FOS1-QX2R": ("MR-BLK-1", 5),
    "27-6QVN-FBM": ("MR-BLK-1", 6),
    "D1-NFX6-HRZE": ("MR-RED-1", 2),
    "T6-4E2I-8YFH": ("MR-RED-1", 3),
    "WC-BT33-93YZ": ("MR-RED-1", 4),
    "GI-FOS1-FBM": ("MR-RED-1", 5),
    "0D-HD8B-FBM": ("MR-RED-1", 6),
    "VC-ZWJS-FBM": ("MR-BLK-1", 4),
    "ced_10479236292": ("DAM-ETCHED-5PC", 1),
}


def utc_now_iso() -> str:
    """Return UTC ISO-8601 timestamp truncated to seconds."""
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, ddl_tail: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_tail}")


def _migrate_nullable_channel_listings(conn: sqlite3.Connection) -> None:
    """Allow `channel_listings.canonical_sku` to be NULL so uncataloged/legacy items persist cleanly."""
    info = conn.execute("PRAGMA table_info(channel_listings)").fetchall()
    col = next((r for r in info if r["name"] == "canonical_sku"), None)
    if not col or col["notnull"] == 0:
        return

    conn.execute("PRAGMA foreign_keys=OFF;")
    try:
        conn.executescript(
            """
            CREATE TABLE channel_listings_new (
                platform TEXT NOT NULL,
                platform_sku TEXT NOT NULL,
                canonical_sku TEXT REFERENCES products(canonical_sku) ON DELETE SET NULL,
                listed_qty INTEGER NOT NULL DEFAULT 0,
                price_usd REAL NOT NULL DEFAULT 0.0,
                compare_at_price_usd REAL NOT NULL DEFAULT 0.0,
                recommended_restock_qty INTEGER NOT NULL DEFAULT 0,
                sales_30d INTEGER NOT NULL DEFAULT 0,
                ytd_units INTEGER NOT NULL DEFAULT 0,
                ytd_refunds INTEGER NOT NULL DEFAULT 0,
                ytd_sales_usd REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'active',
                published_status TEXT NOT NULL DEFAULT '',
                inventory_policy TEXT NOT NULL DEFAULT '',
                wfs_or_fba_qty INTEGER NOT NULL DEFAULT 0,
                snapshot_date TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                raw_meta_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (platform, platform_sku)
            );
            INSERT INTO channel_listings_new (
                platform, platform_sku, canonical_sku, listed_qty, price_usd,
                recommended_restock_qty, sales_30d, ytd_units, ytd_refunds, ytd_sales_usd,
                status, snapshot_date, notes
            )
            SELECT
                platform, platform_sku, canonical_sku, listed_qty, price_usd,
                recommended_restock_qty, sales_30d, ytd_units, ytd_refunds, ytd_sales_usd,
                status, snapshot_date, notes
            FROM channel_listings;
            DROP TABLE channel_listings;
            ALTER TABLE channel_listings_new RENAME TO channel_listings;
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys=ON;")


def ensure_ops_schema(conn: sqlite3.Connection) -> None:
    """Apply Stage 1 + Stage 2 operational tables and additive Layer B/C enrichments idempotently."""
    ledger.ensure_schema(conn)
    _migrate_nullable_channel_listings(conn)

    # Additive Layer B (`sku_crosswalk`) enrichment columns
    for col, ddl in (
        ("external_id", "TEXT NOT NULL DEFAULT ''"),
        ("external_variant_id", "TEXT NOT NULL DEFAULT ''"),
        ("inventory_item_id", "TEXT NOT NULL DEFAULT ''"),
        ("upc_ean", "TEXT NOT NULL DEFAULT ''"),
        ("title", "TEXT NOT NULL DEFAULT ''"),
    ):
        _add_column_if_missing(conn, "sku_crosswalk", col, ddl)

    # Additive Layer C (`channel_listings`) columns
    for col, ddl in (
        ("compare_at_price_usd", "REAL NOT NULL DEFAULT 0.0"),
        ("published_status", "TEXT NOT NULL DEFAULT ''"),
        ("inventory_policy", "TEXT NOT NULL DEFAULT ''"),
        ("wfs_or_fba_qty", "INTEGER NOT NULL DEFAULT 0"),
        ("raw_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ):
        _add_column_if_missing(conn, "channel_listings", col, ddl)

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_name TEXT NOT NULL,
            platform TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'read_only',
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL DEFAULT '',
            summary_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS mutation_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_file TEXT NOT NULL,
            backup_file TEXT NOT NULL DEFAULT '',
            db_backup_file TEXT NOT NULL DEFAULT '',
            platform TEXT NOT NULL,
            action_type TEXT NOT NULL,
            status TEXT NOT NULL,
            item_count INTEGER NOT NULL DEFAULT 0,
            approved_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT '',
            summary_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS alert_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dedupe_key TEXT UNIQUE NOT NULL,
            severity TEXT NOT NULL,
            platform TEXT NOT NULL,
            target TEXT NOT NULL,
            condition TEXT NOT NULL,
            message TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            resolved INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_notified_at TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS api_credentials_meta (
            service TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            auth_type TEXT NOT NULL,
            api_version TEXT NOT NULL DEFAULT '',
            scopes TEXT NOT NULL DEFAULT '',
            secret_rotated_at TEXT NOT NULL DEFAULT '',
            rotation_due_at TEXT NOT NULL DEFAULT '',
            last_verified_at TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS channel_orders (
            platform TEXT NOT NULL,
            order_id TEXT NOT NULL,
            order_date TEXT NOT NULL,
            ship_by_date TEXT NOT NULL DEFAULT '',
            fulfillment_mode TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            line_count INTEGER NOT NULL DEFAULT 0,
            total_units INTEGER NOT NULL DEFAULT 0,
            subtotal_usd REAL NOT NULL DEFAULT 0.0,
            shipping_usd REAL NOT NULL DEFAULT 0.0,
            refunded_usd REAL NOT NULL DEFAULT 0.0,
            total_usd REAL NOT NULL DEFAULT 0.0,
            items_json TEXT NOT NULL DEFAULT '[]',
            snapshot_date TEXT NOT NULL,
            PRIMARY KEY (platform, order_id)
        );

        CREATE TABLE IF NOT EXISTS channel_returns (
            platform TEXT NOT NULL,
            return_id TEXT NOT NULL,
            order_id TEXT NOT NULL DEFAULT '',
            return_date TEXT NOT NULL,
            platform_sku TEXT NOT NULL DEFAULT '',
            canonical_sku TEXT NOT NULL DEFAULT '',
            qty INTEGER NOT NULL DEFAULT 0,
            refund_usd REAL NOT NULL DEFAULT 0.0,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            snapshot_date TEXT NOT NULL,
            PRIMARY KEY (platform, return_id, platform_sku)
        );

        -- Idempotency ledger guaranteeing each shipped self-fulfilled order line deducts `owned_local` at most once
        CREATE TABLE IF NOT EXISTS order_inventory_deductions (
            platform TEXT NOT NULL,
            order_id TEXT NOT NULL,
            line_key TEXT NOT NULL,
            platform_sku TEXT NOT NULL,
            canonical_sku TEXT NOT NULL,
            units_deducted INTEGER NOT NULL,
            resolution_mode TEXT NOT NULL,
            order_date TEXT NOT NULL,
            deducted_at TEXT NOT NULL,
            PRIMARY KEY (platform, order_id, line_key)
        );

        -- Non-PII GoShippo shipping label tracker (cross-checks self-ship dispatches without storing buyer addresses)
        CREATE TABLE IF NOT EXISTS shippo_labels (
            object_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '',
            tracking_number TEXT NOT NULL DEFAULT '',
            tracking_status TEXT NOT NULL DEFAULT '',
            eta TEXT NOT NULL DEFAULT '',
            rate_usd REAL NOT NULL DEFAULT 0.0,
            carrier TEXT NOT NULL DEFAULT '',
            metadata TEXT NOT NULL DEFAULT '',
            snapshot_date TEXT NOT NULL
        );
        """
    )
    # Safe in-place migration for existing silislick.db instances created before `last_notified_at`
    _add_column_if_missing(conn, "alert_events", "last_notified_at", "TEXT NOT NULL DEFAULT ''")


def build_upc_lookup(conn: sqlite3.Connection) -> dict[str, tuple[str, int]]:
    """Build normalized UPC/EAN -> (canonical_sku, units_per_offer) lookup from `products` + multi-packs."""
    lookup: dict[str, tuple[str, int]] = dict(MULTIPACK_UPC_MAP)
    for row in conn.execute("SELECT canonical_sku, upc_ean FROM products").fetchall():
        upc = (row["upc_ean"] or "").strip()
        if upc:
            lookup[upc] = (row["canonical_sku"], 1)
            lookup[upc.lstrip("0")] = (row["canonical_sku"], 1)
    return lookup


def resolve_canonical_sku(
    conn: sqlite3.Connection,
    *,
    platform_sku: str,
    upc_or_barcode: str = "",
    upc_lookup: dict[str, tuple[str, int]] | None = None,
) -> tuple[str | None, int]:
    """Deterministically resolve a marketplace SKU or UPC/barcode to `(canonical_sku, units_per_offer)`."""
    sku = (platform_sku or "").strip()
    if sku in EXTRA_SKU_MAP:
        return EXTRA_SKU_MAP[sku]

    if sku:
        row = conn.execute(
            "SELECT canonical_sku, units_per_offer FROM sku_crosswalk WHERE platform_sku = ? LIMIT 1",
            (sku,),
        ).fetchone()
        if row:
            return row["canonical_sku"], int(row["units_per_offer"] or 1)

    bc = (upc_or_barcode or "").strip()
    if bc:
        table = upc_lookup if upc_lookup is not None else build_upc_lookup(conn)
        for cand in (bc, bc.lstrip("0"), bc.zfill(12), bc.zfill(13)):
            if cand in table:
                return table[cand]
    return None, 1


def compute_allocation_snapshot(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Compute Protocol §1.3 unified `owned_local` backing and BOM-kittable availability per canonical SKU."""
    products = conn.execute("SELECT * FROM products ORDER BY canonical_sku").fetchall()
    pools: dict[tuple[str, str], int] = {}
    in_transit_by_sku: dict[str, int] = {}
    for row in conn.execute(
        "SELECT canonical_sku, pool_name, disposition, SUM(qty) AS qty FROM stock_pools GROUP BY canonical_sku, pool_name, disposition"
    ).fetchall():
        key = (row["canonical_sku"], f"{row['pool_name']}:{row['disposition']}")
        qty = int(row["qty"] or 0)
        pools[key] = qty
        if row["disposition"] == "in_transit" and qty > 0:
            in_transit_by_sku[row["canonical_sku"]] = in_transit_by_sku.get(row["canonical_sku"], 0) + qty

    bom_rows = conn.execute("SELECT parent_sku, component_sku, qty_per_kit FROM product_bom ORDER BY parent_sku, component_sku").fetchall()
    bom_by_parent: dict[str, list[tuple[str, int]]] = {}
    for r in bom_rows:
        bom_by_parent.setdefault(r["parent_sku"], []).append((r["component_sku"], int(r["qty_per_kit"] or 1)))

    snap: dict[str, dict[str, Any]] = {}
    for p in products:
        sku = p["canonical_sku"]
        owned_clean = pools.get((sku, f"{ledger.POOL_OWNED_LOCAL}:sellable_clean"), 0)
        returns_quar = pools.get((sku, f"{ledger.POOL_RETURNS_QUARANTINE}:return_uninspected"), 0)
        in_transit_qty = in_transit_by_sku.get(sku, 0)
        snap[sku] = {
            "canonical_sku": sku,
            "family": p["family"],
            "product_name": p["product_name"],
            "upc_ean": p["upc_ean"],
            "asin": p["asin"],
            "unit_cogs_usd": float(p["unit_cogs_usd"]),
            "sellerboard_cogs_usd": float(p["sellerboard_cogs_usd"]) if p["sellerboard_cogs_usd"] is not None else None,
            "is_kitted_bundle": bool(p["is_kitted_bundle"]),
            "owned_clean": owned_clean,
            "returns_quarantine": returns_quar,
            "in_transit_qty": in_transit_qty,
            "prebuilt_owned": owned_clean,
            "buildable_owned": 0,
            "effective_owned_avail": owned_clean,
            "bom_only_component": sku in BOM_ONLY_COMPONENT_SKUS,
            "standalone_sellable_avail": 0 if sku in BOM_ONLY_COMPONENT_SKUS else owned_clean,
            "bom_components": [],
        }

    for parent_sku, comps in bom_by_parent.items():
        if parent_sku not in snap:
            continue
        # Integer floor division guarantees only complete Starter Sets count as kittable
        buildable_owned = min(snap[c]["owned_clean"] // max(1, q) for c, q in comps)
        snap[parent_sku]["buildable_owned"] = buildable_owned
        snap[parent_sku]["effective_owned_avail"] = snap[parent_sku]["owned_clean"] + buildable_owned
        snap[parent_sku]["standalone_sellable_avail"] = (
            0 if parent_sku in BOM_ONLY_COMPONENT_SKUS else snap[parent_sku]["effective_owned_avail"]
        )
        snap[parent_sku]["bom_components"] = [
            {
                "component_sku": c,
                "qty_per_kit": q,
                "owned_clean": snap[c]["owned_clean"],
            }
            for c, q in comps
        ]

    return snap


# Helper to decrement a single SKU from `owned_local` and append an immutable audit row.
def _deduct_owned_local_unit(
    conn: sqlite3.Connection,
    *,
    canonical_sku: str,
    requested_qty: int,
    reason: str,
    source_ref: str,
    now: str,
) -> tuple[int, int, bool]:
    """Subtract up to `requested_qty` from `owned_local` (clamped at 0); returns `(actual_deducted, new_qty, went_short)`."""
    row = conn.execute(
        """
        SELECT qty FROM stock_pools
        WHERE canonical_sku = ? AND pool_name = ?
          AND disposition = 'sellable_clean' AND label_state = 'factory_upc'
        """,
        (canonical_sku, ledger.POOL_OWNED_LOCAL),
    ).fetchone()
    old_qty = int(row["qty"]) if row else 0
    went_short = old_qty < requested_qty
    new_qty = max(0, old_qty - requested_qty)
    actual_deducted = old_qty - new_qty

    conn.execute(
        """
        INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
        VALUES (?, ?, 'sellable_clean', 'factory_upc', ?, 0, ?, ?)
        ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
            qty = excluded.qty,
            updated_at = excluded.updated_at
        """,
        (canonical_sku, ledger.POOL_OWNED_LOCAL, new_qty, now, reason),
    )
    conn.execute(
        """
        INSERT INTO inventory_transactions (
            canonical_sku, pool_name, disposition, label_state,
            old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
        )
        VALUES (?, ?, 'sellable_clean', 'factory_upc', ?, ?, ?, ?, 'silislick_ops', ?, ?)
        """,
        (canonical_sku, ledger.POOL_OWNED_LOCAL, old_qty, new_qty, -actual_deducted, reason, source_ref, now),
    )
    return actual_deducted, new_qty, went_short


# Idempotent possession-boundary order deduction engine.
# Only self-fulfilled orders placed at/after `baseline_utc` that have transitioned to a shipped status
# deduct from `owned_local`; each `(platform, order_id, line_key)` is processed at most once.
def apply_shipped_order_deductions(
    conn: sqlite3.Connection,
    *,
    baseline_utc: str = OWNED_LOCAL_BASELINE_UTC,
) -> list[dict[str, Any]]:
    """Auto-deduct newly shipped self-fulfilled orders from `owned_local` (with BOM auto-kit fallback)."""
    now = utc_now_iso()
    upc_lookup = build_upc_lookup(conn)
    applied: list[dict[str, Any]] = []

    placeholders = ",".join("?" for _ in SELF_FULFILLED_MODES)
    orders = conn.execute(
        f"""
        SELECT platform, order_id, order_date, fulfillment_mode, status, items_json
        FROM channel_orders
        WHERE fulfillment_mode IN ({placeholders})
          AND order_date >= ?
        ORDER BY order_date ASC, order_id ASC
        """,
        (*sorted(SELF_FULFILLED_MODES), baseline_utc),
    ).fetchall()

    for order in orders:
        platform = order["platform"]
        order_id = order["order_id"]
        order_date = order["order_date"]
        order_status = (order["status"] or "").strip().lower()
        try:
            items = json.loads(order["items_json"] or "[]")
        except json.JSONDecodeError:
            items = []

        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            item_status = (item.get("status") or order_status).strip().lower()
            is_partial = item_status == "partiallyshipped" or order_status == "partiallyshipped"
            if item_status not in SHIPPED_ORDER_STATUSES and order_status not in SHIPPED_ORDER_STATUSES:
                continue

            # Prefer explicit shipped quantity when present (e.g., Amazon MFN `QuantityShipped`)
            if item.get("qty_shipped") is not None:
                shipped_qty = int(item.get("qty_shipped") or 0)
            elif is_partial and item_status not in ("shipped", "delivered", "fulfilled", "receipted", "completed"):
                shipped_qty = 0
            else:
                shipped_qty = int(item.get("qty") or 0)

            if shipped_qty <= 0:
                continue

            psku = (item.get("sku") or "").strip()
            line_key = str(item.get("line_id") or f"{idx}:{psku}")
            already = conn.execute(
                "SELECT 1 FROM order_inventory_deductions WHERE platform = ? AND order_id = ? AND line_key = ?",
                (platform, order_id, line_key),
            ).fetchone()
            if already:
                continue

            canon_sku, mult = resolve_canonical_sku(conn, platform_sku=psku, upc_lookup=upc_lookup)
            if not canon_sku:
                record_alert(
                    conn,
                    severity="P1",
                    platform=platform,
                    target=f"{order_id}:{psku}",
                    condition="unmapped_shipped_order_sku",
                    message=f"Shipped {platform} order {order_id} references unmapped SKU '{psku}' (qty={shipped_qty}); cannot auto-deduct owned_local",
                    payload={"order_id": order_id, "platform_sku": psku, "qty": shipped_qty},
                )
                continue

            needed = shipped_qty * max(1, int(mult))
            reason = f"Auto-deducted shipped {platform} order {order_id} ({psku})"
            source_ref = f"{platform}:{order_id}"

            cur_row = conn.execute(
                """
                SELECT qty FROM stock_pools
                WHERE canonical_sku = ? AND pool_name = ?
                  AND disposition = 'sellable_clean' AND label_state = 'factory_upc'
                """,
                (canon_sku, ledger.POOL_OWNED_LOCAL),
            ).fetchone()
            cur_qty = int(cur_row["qty"]) if cur_row else 0
            bom_rows = conn.execute(
                "SELECT component_sku, qty_per_kit FROM product_bom WHERE parent_sku = ? ORDER BY component_sku",
                (canon_sku,),
            ).fetchall()

            affected_skus: list[tuple[str, int, bool]] = []
            direct_take = min(cur_qty, needed)
            remainder = needed - direct_take

            if remainder > 0 and bom_rows:
                # Consume any pre-built kits first, then deduct remaining kits straight from BOM components
                resolution_mode = "bom_auto_kit" if direct_take == 0 else "hybrid_prebuilt_plus_bom"
                if direct_take > 0:
                    _, new_p_qty, p_short = _deduct_owned_local_unit(
                        conn,
                        canonical_sku=canon_sku,
                        requested_qty=direct_take,
                        reason=f"{reason} [prebuilt]",
                        source_ref=source_ref,
                        now=now,
                    )
                    affected_skus.append((canon_sku, new_p_qty, p_short))
                for b in bom_rows:
                    comp_need = remainder * int(b["qty_per_kit"] or 1)
                    _, new_c_qty, c_short = _deduct_owned_local_unit(
                        conn,
                        canonical_sku=b["component_sku"],
                        requested_qty=comp_need,
                        reason=f"{reason} [BOM x{remainder} for {canon_sku}]",
                        source_ref=source_ref,
                        now=now,
                    )
                    affected_skus.append((b["component_sku"], new_c_qty, c_short))
            else:
                resolution_mode = "direct"
                _, new_p_qty, p_short = _deduct_owned_local_unit(
                    conn,
                    canonical_sku=canon_sku,
                    requested_qty=needed,
                    reason=reason,
                    source_ref=source_ref,
                    now=now,
                )
                affected_skus.append((canon_sku, new_p_qty, p_short))

            for sku_hit, new_qty, went_short in affected_skus:
                if went_short:
                    record_alert(
                        conn,
                        severity="P0",
                        platform=platform,
                        target=sku_hit,
                        condition="negative_stock_drift",
                        message=f"Shipped {platform} order {order_id} exhausted owned_local for {sku_hit} (clamped to 0); physical recount needed",
                        payload={"order_id": order_id, "platform_sku": psku, "needed": needed},
                    )
                elif new_qty <= 2:
                    record_alert(
                        conn,
                        severity="P0",
                        platform=platform,
                        target=sku_hit,
                        condition="low_owned_stock",
                        message=f"Low owned_local stock for {sku_hit}: {new_qty} units left after {platform} order {order_id}",
                        payload={"order_id": order_id, "new_qty": new_qty},
                    )

            conn.execute(
                """
                INSERT INTO order_inventory_deductions (
                    platform, order_id, line_key, platform_sku, canonical_sku,
                    units_deducted, resolution_mode, order_date, deducted_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (platform, order_id, line_key, psku, canon_sku, needed, resolution_mode, order_date, now),
            )
            applied.append(
                {
                    "platform": platform,
                    "order_id": order_id,
                    "platform_sku": psku,
                    "canonical_sku": canon_sku,
                    "units_deducted": needed,
                    "resolution_mode": resolution_mode,
                    "affected": [{"sku": s, "new_qty": q, "short": sh} for s, q, sh in affected_skus],
                }
            )

    return applied


def record_alert(
    conn: sqlite3.Connection,
    *,
    severity: str,
    platform: str,
    target: str,
    condition: str,
    message: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Idempotently upsert a deduplicated alert event (`<severity>:<platform>:<target>:<condition>`)."""
    now = utc_now_iso()
    dedupe_key = f"{severity}:{platform}:{target}:{condition}"
    conn.execute(
        """
        INSERT INTO alert_events (
            dedupe_key, severity, platform, target, condition, message,
            payload_json, resolved, created_at, last_seen_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
        ON CONFLICT(dedupe_key) DO UPDATE SET
            message = excluded.message,
            payload_json = excluded.payload_json,
            resolved = 0,
            last_seen_at = excluded.last_seen_at
        """,
        (dedupe_key, severity, platform, target, condition, message, json.dumps(payload or {}), now, now),
    )


def backup_sqlite_db(
    db_path: Path = DEFAULT_DB_PATH,
    backups_dir: Path = BACKUPS_DIR,
    *,
    tag: str = "daily",
) -> Path:
    """Create a consistent online SQLite backup (`sqlite3.Connection.backup`) and enforce retention."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backups_dir / f"silislick_{tag}_{stamp}.db"
    src_conn = sqlite3.connect(str(db_path))
    try:
        dst_conn = sqlite3.connect(str(dest))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    # Retention per Protocol §3.2: 14 daily / 8 weekly / 20 pre_write
    limits = {"daily": 14, "weekly": 8, "pre_write": 20}
    keep = limits.get(tag, 14)
    matches = sorted(backups_dir.glob(f"silislick_{tag}_*.db"), key=lambda p: p.name, reverse=True)
    for stale in matches[keep:]:
        stale.unlink(missing_ok=True)
    return dest
