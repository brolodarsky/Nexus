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
            last_seen_at TEXT NOT NULL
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
        """
    )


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
    """Compute Protocol §1.3 physical backing and BOM-kittable availability per canonical SKU."""
    products = conn.execute("SELECT * FROM products ORDER BY canonical_sku").fetchall()
    pools: dict[tuple[str, str], int] = {}
    for row in conn.execute(
        "SELECT canonical_sku, pool_name, disposition, SUM(qty) AS qty FROM stock_pools GROUP BY canonical_sku, pool_name, disposition"
    ).fetchall():
        key = (row["canonical_sku"], f"{row['pool_name']}:{row['disposition']}")
        pools[key] = int(row["qty"] or 0)

    bom_rows = conn.execute("SELECT parent_sku, component_sku, qty_per_kit FROM product_bom ORDER BY parent_sku, component_sku").fetchall()
    bom_by_parent: dict[str, list[tuple[str, int]]] = {}
    for r in bom_rows:
        bom_by_parent.setdefault(r["parent_sku"], []).append((r["component_sku"], int(r["qty_per_kit"] or 1)))

    snap: dict[str, dict[str, Any]] = {}
    for p in products:
        sku = p["canonical_sku"]
        home_clean = pools.get((sku, "home_closet:sellable_clean"), 0)
        home_quar = pools.get((sku, "home_returns_quarantine:return_uninspected"), 0)
        nj_clean = pools.get((sku, "hackensack_2244:sellable_clean"), 0)
        snap[sku] = {
            "canonical_sku": sku,
            "family": p["family"],
            "product_name": p["product_name"],
            "upc_ean": p["upc_ean"],
            "asin": p["asin"],
            "unit_cogs_usd": float(p["unit_cogs_usd"]),
            "sellerboard_cogs_usd": float(p["sellerboard_cogs_usd"]) if p["sellerboard_cogs_usd"] is not None else None,
            "is_kitted_bundle": bool(p["is_kitted_bundle"]),
            "home_clean": home_clean,
            "home_quarantine": home_quar,
            "nj_clean": nj_clean,
            "total_clean": home_clean + nj_clean,
            "prebuilt_home": home_clean,
            "buildable_home": 0,
            "buildable_total": 0,
            "effective_home_avail": home_clean,
            "effective_total_avail": home_clean + nj_clean,
            "bom_components": [],
        }

    for parent_sku, comps in bom_by_parent.items():
        if parent_sku not in snap:
            continue
        buildable_home = min(snap[c]["home_clean"] // max(1, q) for c, q in comps)
        buildable_total = min((snap[c]["home_clean"] + snap[c]["nj_clean"]) // max(1, q) for c, q in comps)
        snap[parent_sku]["buildable_home"] = buildable_home
        snap[parent_sku]["buildable_total"] = buildable_total
        snap[parent_sku]["effective_home_avail"] = snap[parent_sku]["home_clean"] + buildable_home
        snap[parent_sku]["effective_total_avail"] = snap[parent_sku]["total_clean"] + buildable_total
        snap[parent_sku]["bom_components"] = [
            {
                "component_sku": c,
                "qty_per_kit": q,
                "home_clean": snap[c]["home_clean"],
                "nj_clean": snap[c]["nj_clean"],
            }
            for c, q in comps
        ]

    return snap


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
