"""
silislick_ledger.py — Transactional SQLite Master Inventory Ledger & Cross-Platform Drift Engine.

Implements the three-layer SiliSlick inventory architecture (Physical Stock Pools -> Canonical SKU Crosswalk ->
Per-Platform Channel Listings) backed by `silislick/silislick.db` using pure Python 3.12 standard library.

Design principles:
- Physical stock pools (`home_closet`, `hackensack_2244`, `home_returns_quarantine`) are mutated only by
  verified physical counts, pull/pack commits, or explicit return-quarantine intake/promotion.
- Uninspected or relabeled returns (e.g., Walmart UPC-relabeled return boxes or Amazon automated removal
  shipments) land in `home_returns_quarantine` so they never pollute clean FBA-ready `home_closet` stock.
- Layer B (`sku_crosswalk`) & Layer C (`channel_listings`) ingest Seller Central / Sellerboard exports
  read-only to detect cross-channel oversell risk and generate zero-Hackensack Home-Closet FBA pick plans.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

# Resolve workspace paths cleanly whether invoked from project root or `silislick/`
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_DB_PATH = SCRIPT_DIR / "silislick.db"
EXPORTS_DIR = (
    PROJECT_ROOT
    / "Vault"
    / "3. Operations"
    / "3.3. Infrastructure & Logistics"
    / "3.3.2. Family & Care"
    / "Campaign - SiliSlick Turnaround"
    / "Silislick Laptop Harvester"
    / "Staging_Exports"
    / "SiliSlick_Business_Exports"
)

# Canonical 38-SKU Product Master (`Catalog.xlsx` + `Damascus Etched 5-Pc` + legacy Walmart SKU support).
# Tuple layout: (canonical_sku, family, product_name, upc_ean, asin, catalog_cogs_usd,
#                units_per_inner, units_per_master, single_weight_lbs, master_dims_in, master_weight_lbs,
#                nj_boxes, old_catalog_home_qty, verified_home_qty, is_approx, notes)
PRODUCTS_SEED: list[tuple[Any, ...]] = [
    # --- 1. Rainbow 5 (5-Pc Kitchen Knife Sets) ---
    ("R5-BLK", "Rainbow 5", "Rainbow 5 Black (Rainbow Blade + Black Handle)", "707129312525", "B07TZ9JCCG", 5.00, 6, 30, 1.25, "23.0x15.0x9.0", 42.0, 44.0, 0, 11, 0, ""),
    ("R5-GRN", "Rainbow 5", "Rainbow 5 Green", "820103141048", "B00PTRJZBE", 5.00, 6, 30, 1.25, "23.0x15.0x9.0", 42.0, 56.0, 0, 7, 0, "Requires X000P1KLS1 FNSKU sticker for FBA"),
    ("R5-RED", "Rainbow 5", "Rainbow 5 Red", "8526849984766", "B012UHOELQ", 5.00, 6, 30, 1.25, "23.0x15.0x9.0", 42.0, 53.0, 0, 11, 0, "Requires X000TTLCK5 FNSKU sticker for FBA"),
    ("R5-BLU", "Rainbow 5", "Rainbow 5 Blue (Rainbow Blade + Blue Handle)", "680044622019", "B08YBX3324", 5.00, 6, 30, 1.25, "23.0x15.0x9.0", 42.0, 11.0, 0, 3, 0, ""),
    ("R5-FBLK", "Rainbow 5", "Rainbow 5 Full Black (Full Black Blade + Black Handle)", "680044620251", "B09N22RJH6", 5.00, 6, 30, 1.25, "23.0x15.0x9.0", 42.0, 5.0, 0, 9, 0, ""),
    ("R5-FBLU", "Rainbow 5", "Rainbow 5 Full Blue (Full Blue Blade + Blue Handle)", "680044620268", "B09N23CR1X", 5.00, 6, 30, 1.25, "23.0x15.0x9.0", 42.0, 5.0, 0, 8, 0, ""),
    # --- 2. Starter Sets (5-Pc Knife Set + Magnetic Rack) ---
    ("SS-BLK-BLK", "Starter Sets", "SS Black Handle + Black Rack (Rainbow Blade)", "680044620169", "B07YNYF3NR", 7.95, 5, 20, 2.00, "17.0x14.0x10.0", 41.0, 5.0, 0, 18, 0, "Urgent FBA restock (Rec 12, 0 FBA)"),
    ("SS-RED-RED", "Starter Sets", "SS Red Handle + Red Rack", "680044620145", "B07MNTKB9T", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 49, 4, 0, "Confirmed 4 clean sellable units on 2026-12-15 (down from 49 unverified removal count)"),
    ("SS-BLK-RED", "Starter Sets", "SS Black Handle + Red Rack (Rainbow Blade)", "707129312617", "B07YNVPTS3", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, ""),
    ("SS-RED-BLK", "Starter Sets", "SS Red Handle + Black Rack", "680044620152", "B07MGZ6PCJ", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, ""),
    ("SS-GRN-BLK", "Starter Sets", "SS Green Handle + Black Rack", "680044620138", "B07MNM2D3N", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, ""),
    ("SS-GRN-RED", "Starter Sets", "SS Green Handle + Red Rack", "680044620121", "B07MNJVZ2N", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, ""),
    ("SS-BLU-BLK", "Starter Sets", "SS Blue Handle + Black Rack (Rainbow Blade)", "680044620206", "B095Z6KZ9Z", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, ""),
    ("SS-FBLK-BLK", "Starter Sets", "SS Full Black + Black Rack (Full Black Blade + Black Handle)", "680044620459", "B0BZGR9C52", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, "11 units live at FBA"),
    ("SS-FBLK-RED", "Starter Sets", "SS Full Black + Red Rack (Full Black Blade + Black Handle)", "680044620466", "B0BZGSBM64", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, "9 units live at FBA"),
    ("SS-FBLU-BLK", "Starter Sets", "SS Full Blue + Black Rack (Full Blue Blade + Blue Handle)", "680044620435", "B0BZGX4B6D", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, ""),
    ("SS-FBLU-RED", "Starter Sets", "SS Full Blue + Red Rack (Full Blue Blade + Blue Handle)", "680044620442", "B0BZGV198B", 7.95, 5, 20, 2.00, "23.0x15.0x9.0", 42.0, 0.0, 0, 0, 0, "1 unit live at FBA"),
    # --- 3. Steak Knife Sets (4-Pack & 6-Pack) ---
    ("STK-BLK-4", "Steak Sets", "STK Black 4-Pk (Rainbow Blade + Black Handle)", "680044621975", "B08YC6H1PS", 4.25, 15, 30, 0.70, "13.0x12.5x11.0", 21.5, 4.0, 0, 18, 0, ""),
    ("STK-BLK-6", "Steak Sets", "STK Black 6-Pk (Rainbow Blade + Black Handle)", "680044621982", "B08YC2WQ6S", 5.95, 15, 30, 1.00, "18.0x12.5x11.0", 31.5, 0.5, 0, 8, 0, ""),
    ("STK-RED-4", "Steak Sets", "STK Red 4-Pk", "680044621999", "B08YBSPFPS", 4.25, 15, 30, 0.70, "13.0x12.5x11.0", 21.5, 7.0, 2, 18, 0, ""),
    ("STK-RED-6", "Steak Sets", "STK Red 6-Pk", "680044622002", "B08YC357SK", 5.95, 15, 30, 1.00, "18.0x12.5x11.0", 31.5, 7.0, 50, 40, 0, ""),
    ("STK-BLU-4", "Steak Sets", "STK Blue 4-Pk (Rainbow Blade + Blue Handle)", "680044620213", "B09DKFJQTB", 4.25, 15, 30, 0.70, "13.0x12.5x11.0", 21.5, 4.5, 0, 11, 0, ""),
    ("STK-BLU-6", "Steak Sets", "STK Blue 6-Pk (Rainbow Blade + Blue Handle)", "680044620220", "B09DK2T1CX", 5.95, 15, 30, 1.00, "18.0x12.5x11.0", 31.5, 3.5, 0, 10, 0, ""),
    ("STK-GRN-4", "Steak Sets", "STK Green 4-Pk", "680044620237", "B09KW49818", 4.25, 15, 30, 0.70, "13.0x12.5x11.0", 21.5, 0.0, 0, 0, 0, "Confirmed SOLD OUT physically (0); Walmart YTD lost -$7.65 @ $10"),
    ("STK-GRN-6", "Steak Sets", "STK Green 6-Pk", "680044620244", "B09KWQWJ2M", 5.95, 15, 30, 1.00, "18.0x12.5x11.0", 31.5, 2.0, 0, 20, 1, "Approximate home closet count ('appr 20' on 2026-12-15 sheet)"),
    ("STK-FBLK-4", "Steak Sets", "STK Full Black 4-Pk (Full Black Blade + Black Handle)", "680044620275", "B09N8T9FMN", 4.25, 15, 30, 0.70, "13.0x12.5x11.0", 21.5, 3.0, 0, 5, 0, ""),
    ("STK-FBLK-6", "Steak Sets", "STK Full Black 6-Pk (Full Black Blade + Black Handle)", "680044620299", "B09N8RG5BF", 5.95, 15, 30, 1.00, "18.0x12.5x11.0", 31.5, 3.5, 0, 6, 0, ""),
    ("STK-FBLU-4", "Steak Sets", "STK Full Blue 4-Pk (Full Blue Blade + Blue Handle)", "680044620282", "B09N8V1H97", 4.25, 15, 30, 0.70, "13.0x12.5x11.0", 21.5, 4.5, 0, 4, 0, ""),
    ("STK-FBLU-6", "Steak Sets", "STK Full Blue 6-Pk (Full Blue Blade + Blue Handle)", "680044620305", "B09N8PPGWT", 5.95, 15, 30, 1.00, "18.0x12.5x11.0", 31.5, 4.5, 0, 15, 0, ""),
    # --- 4. 12" Magnetic Knife Bars ---
    ("MR-BLK-1", "Magnetic Bars", '12" Magnetic Bar — Black', "707129312495", "B074WNB6Q5", 1.95, 25, 50, 0.75, "13.0x9.0x9.0", 30.0, 3.0, 0, 80, 0, "0 FBA available; 15.76% historical conversion"),
    ("MR-RED-1", "Magnetic Bars", '12" Magnetic Bar — Red', "8526849984452", "B0116ALQ3M", 1.95, 25, 50, 0.75, "13.0x9.0x9.0", 30.0, 9.0, 0, 65, 0, "0 FBA available"),
    # --- 5. Damascus Single Knives & Etched 5-Pc ---
    ("DAM-CHEF-WAVE", "Damascus", "Damascus Chef — Wave", "8526849984834", "B01MDQWA72", 12.00, 1, 1, 1.00, "", 1.0, 0.0, 0, 0, 0, "Confirmed SOLD OUT; Amazon FBM YF-3LCA-QAS4 zeroed 2026-12-13"),
    ("DAM-CHEF-HAM", "Damascus", "Damascus Chef — Hammered", "7143439783458", "B01N1U5CPC", 12.00, 1, 1, 1.00, "", 1.0, 0.0, 24, 28, 0, "Safe vs. 10 live Amazon FBM"),
    ("DAM-SAN-WAVE", "Damascus", "Damascus Santoku — Wave", "8526849984902", "B01M5FUUAC", 12.00, 1, 1, 1.00, "", 1.0, 0.0, 22, 20, 0, "Safe vs. 10 live Amazon FBM"),
    ("DAM-SAN-HAM", "Damascus", "Damascus Santoku — Hammered", "7143439783526", "B01N4FTSW7", 12.00, 1, 1, 1.00, "", 1.0, 0.0, 5, 4, 0, "Amazon FBM XB-63AG-JXR4 reconciled from 5 -> 4 on 2026-12-15"),
    ("DAM-ETCHED-5PC", "Damascus", "Damascus Etched 5-Pc Set", "8526849984520", "B07MGNNWHZ", 10.00, 1, 12, 1.50, "7.0x14.0x7.0", 17.0, 0.0, 0, 0, 0, "Confirmed SOLD OUT (0); zero off-Amazon DAMAS-5-WAL"),
    # --- 6. Knife Sharpeners ---
    ("SHARP-BLK-1", "Sharpeners", "Sharpener — Black", "680044620367", "B0BTLKHKHQ", 1.00, 25, 200, 0.08, "", 18.0, 9.0, 0, 30, 0, "0 single FBA; backs FBM 2-pk/4-pk"),
    ("SHARP-ORG-1", "Sharpeners", "Sharpener — Orange", "8526849984216", "B00WYDAW54", 1.00, 25, 200, 0.08, "", 18.0, 5.0, 0, 50, 0, "Backs FBM BT-FEOS-PAC2/PAC4"),
]

# Deterministic ASIN -> (canonical_sku, units_per_offer) lookup covering singles + multi-packs
ASIN_TO_CANONICAL: dict[str, tuple[str, int]] = {
    **{row[4]: (row[0], 1) for row in PRODUCTS_SEED},
    # Magnetic bar multi-packs (Black)
    "B06ZYSL9GR": ("MR-BLK-1", 2),
    "B06ZYSTD4D": ("MR-BLK-1", 3),
    "B06ZYSKQPJ": ("MR-BLK-1", 4),
    "B06ZYSS3CZ": ("MR-BLK-1", 5),
    "B06ZZ3M1LC": ("MR-BLK-1", 6),
    # Magnetic bar multi-packs (Red)
    "B076VJGVFN": ("MR-RED-1", 2),
    "B076V72S3F": ("MR-RED-1", 3),
    "B076V2CCWP": ("MR-RED-1", 4),
    "B076V3LNJQ": ("MR-RED-1", 5),
    "B076V2G12Y": ("MR-RED-1", 6),
    # Sharpener multi-packs (Black)
    "B0BTLNGBMW": ("SHARP-BLK-1", 2),
    "B0BTLNWTG7": ("SHARP-BLK-1", 3),
    "B0BTLNB4JR": ("SHARP-BLK-1", 4),
    "B0BTLRMSYM": ("SHARP-BLK-1", 5),
    "B0BTLN5WYZ": ("SHARP-BLK-1", 6),
    # Sharpener multi-packs (Orange)
    "B06XF7SNZ1": ("SHARP-ORG-1", 2),
    "B06XFBCTH8": ("SHARP-ORG-1", 3),
    "B06XFB6MNK": ("SHARP-ORG-1", 4),
    "B0719RDXDS": ("SHARP-ORG-1", 5),
    "B072C4CMKD": ("SHARP-ORG-1", 6),
}

# Explicit Walmart Sellerboard SKU -> (canonical_sku, units_per_offer) crosswalk (41 SKUs)
WALMART_SKU_MAP: dict[str, tuple[str, int]] = {
    "STK-RED-4": ("STK-RED-4", 1),
    "STK-BLK-4": ("STK-BLK-4", 1),
    "RAIN5-RED": ("R5-RED", 1),
    "STK-GRE-4": ("STK-GRN-4", 1),
    "STK-BLKBLK-4": ("STK-FBLK-4", 1),
    "STK-BLUBLU-4": ("STK-FBLU-4", 1),
    "SS-BLK-BLK": ("SS-BLK-BLK", 1),
    "STK-BLU-4": ("STK-BLU-4", 1),
    "STK-RED-6": ("STK-RED-6", 1),
    "STK-BLKBLK-6": ("STK-FBLK-6", 1),
    "RAIN5-BLU": ("R5-BLU", 1),
    "SS-FBLK-BLK": ("SS-FBLK-BLK", 1),
    "STK-GRE-6": ("STK-GRN-6", 1),
    "RAIN5-BLK": ("R5-BLK", 1),
    "STK-BLK-6": ("STK-BLK-6", 1),
    "STK-BLU-6": ("STK-BLU-6", 1),
    "STK-BLUBLU-6": ("STK-FBLU-6", 1),
    "MG-8SG9-FBM": ("MR-RED-1", 2),
    "RAIN5-GRE": ("R5-GRN", 1),
    "SS-BLU-BLK": ("SS-BLU-BLK", 1),
    "RAIN5-BLU-BLU": ("R5-FBLU", 1),
    "KW-2Q4U-FBM": ("MR-RED-1", 3),
    "SS-GRE-BLK": ("SS-GRN-BLK", 1),
    "SS-BLK-RED": ("SS-BLK-RED", 1),
    "DAMAS-5-WAL": ("DAM-ETCHED-5PC", 1),
    "BT-FEOS-PAC2": ("SHARP-ORG-1", 2),
    "T6-4E2I-FBM": ("MR-BLK-1", 3),
    "SS-RED-RED": ("SS-RED-RED", 1),
    "SS-GRE-RED": ("SS-GRN-RED", 1),
    "DAM-SAN WAVE": ("DAM-SAN-WAVE", 1),
    "MR-BLK-1": ("MR-BLK-1", 1),
    "SS-FBLK-RED": ("SS-FBLK-RED", 1),
    "DAM-SAN-HAM": ("DAM-SAN-HAM", 1),
    "Q9-8SG9-FBM": ("MR-RED-1", 2),
    "PX-Q64O-FBM": ("MR-BLK-1", 5),
    "0T-CRAJ-FBM": ("MR-RED-1", 4),
    "DAM-CHEF-HAM": ("DAM-CHEF-HAM", 1),
    "RAIN5-BLK-BLK": ("R5-FBLK", 1),
    "SS-RED-BLK": ("SS-RED-BLK", 1),
    "SS-FBLU-BLK": ("SS-FBLU-BLK", 1),
}

# Verified Dec 13 & Dec 15 human FBM adjustments overlaid onto the Dec 11 Inventory+Report snapshot
VERIFIED_FBM_QTY_OVERRIDES: dict[str, tuple[int, str]] = {
    "YF-3LCA-QAS4": (0, "Zeroed on Amazon FBM 2026-12-13 (confirmed OOS)"),
    "XB-63AG-JXR4": (4, "Reconciled on Amazon FBM 2026-12-15 (5 -> 4 matching home closet)"),
    "PF-10HU-1G0V": (10, "Verified backed by 28 home closet units on 2026-12-15"),
    "PX-PSGB-8PFK": (10, "Verified backed by 20 home closet units on 2026-12-15"),
}

# Starter Set Bill of Materials (BOM): 1 x Rainbow 5 ($5.00) + 1 x 12" Magnetic Bar ($1.95) + 1 x Black Sharpener ($1.00) = $7.95 COGS
STARTER_SET_BOM: dict[str, tuple[tuple[str, int], ...]] = {
    "SS-BLK-BLK": (("R5-BLK", 1), ("MR-BLK-1", 1), ("SHARP-BLK-1", 1)),
    "SS-RED-RED": (("R5-RED", 1), ("MR-RED-1", 1), ("SHARP-BLK-1", 1)),
    "SS-BLK-RED": (("R5-BLK", 1), ("MR-RED-1", 1), ("SHARP-BLK-1", 1)),
    "SS-RED-BLK": (("R5-RED", 1), ("MR-BLK-1", 1), ("SHARP-BLK-1", 1)),
    "SS-GRN-BLK": (("R5-GRN", 1), ("MR-BLK-1", 1), ("SHARP-BLK-1", 1)),
    "SS-GRN-RED": (("R5-GRN", 1), ("MR-RED-1", 1), ("SHARP-BLK-1", 1)),
    "SS-BLU-BLK": (("R5-BLU", 1), ("MR-BLK-1", 1), ("SHARP-BLK-1", 1)),
    "SS-FBLK-BLK": (("R5-FBLK", 1), ("MR-BLK-1", 1), ("SHARP-BLK-1", 1)),
    "SS-FBLK-RED": (("R5-FBLK", 1), ("MR-RED-1", 1), ("SHARP-BLK-1", 1)),
    "SS-FBLU-BLK": (("R5-FBLU", 1), ("MR-BLK-1", 1), ("SHARP-BLK-1", 1)),
    "SS-FBLU-RED": (("R5-FBLU", 1), ("MR-RED-1", 1), ("SHARP-BLK-1", 1)),
}


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp truncated to seconds."""
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def parse_eu_float(raw: str | None) -> float:
    """Parse Sellerboard numeric strings that may use comma decimals or spaces."""
    cleaned = (raw or "").strip().replace(",", ".")
    if not cleaned:
        return 0.0
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def parse_int(raw: str | None) -> int:
    """Parse integer strings safely, defaulting blanks to 0."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return 0
    try:
        return int(float(cleaned.replace(",", ".")))
    except ValueError:
        return 0


def connect_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a WAL-mode SQLite connection with foreign keys enabled."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the three-layer SiliSlick schema idempotently."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS products (
            canonical_sku TEXT PRIMARY KEY,
            family TEXT NOT NULL,
            product_name TEXT NOT NULL,
            upc_ean TEXT UNIQUE NOT NULL,
            asin TEXT NOT NULL,
            unit_cogs_usd REAL NOT NULL,
            sellerboard_cogs_usd REAL,
            units_per_inner INTEGER NOT NULL DEFAULT 1,
            units_per_master INTEGER NOT NULL DEFAULT 1,
            single_weight_lbs REAL NOT NULL DEFAULT 0.0,
            master_dims_in TEXT NOT NULL DEFAULT '',
            master_weight_lbs REAL NOT NULL DEFAULT 0.0,
            is_kitted_bundle INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT ''
        );

        -- Bill of Materials (BOM) for on-demand kitted bundles (e.g., Starter Sets)
        CREATE TABLE IF NOT EXISTS product_bom (
            parent_sku TEXT NOT NULL REFERENCES products(canonical_sku) ON DELETE CASCADE,
            component_sku TEXT NOT NULL REFERENCES products(canonical_sku) ON DELETE CASCADE,
            qty_per_kit INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (parent_sku, component_sku)
        );

        -- Layer A: Physical Stock Pools (Ground Truth)
        CREATE TABLE IF NOT EXISTS stock_pools (
            canonical_sku TEXT NOT NULL REFERENCES products(canonical_sku) ON DELETE CASCADE,
            pool_name TEXT NOT NULL,
            disposition TEXT NOT NULL DEFAULT 'sellable_clean',
            label_state TEXT NOT NULL DEFAULT 'factory_upc',
            qty INTEGER NOT NULL,
            is_approx INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (canonical_sku, pool_name, disposition, label_state)
        );

        -- Immutable transaction log for cycle counts, pulls, returns, and promotions
        CREATE TABLE IF NOT EXISTS inventory_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_sku TEXT NOT NULL REFERENCES products(canonical_sku) ON DELETE CASCADE,
            pool_name TEXT NOT NULL,
            disposition TEXT NOT NULL DEFAULT 'sellable_clean',
            label_state TEXT NOT NULL DEFAULT 'factory_upc',
            old_qty INTEGER NOT NULL,
            new_qty INTEGER NOT NULL,
            delta_qty INTEGER NOT NULL,
            reason TEXT NOT NULL,
            actor TEXT NOT NULL,
            source_ref TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        -- Layer B: Canonical Cross-Platform SKU Crosswalk
        CREATE TABLE IF NOT EXISTS sku_crosswalk (
            platform TEXT NOT NULL,
            platform_sku TEXT NOT NULL,
            canonical_sku TEXT NOT NULL REFERENCES products(canonical_sku) ON DELETE CASCADE,
            units_per_offer INTEGER NOT NULL DEFAULT 1,
            asin TEXT NOT NULL DEFAULT '',
            fnsku TEXT NOT NULL DEFAULT '',
            requires_x00_sticker INTEGER NOT NULL DEFAULT 0,
            fulfillment_mode TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (platform, platform_sku)
        );

        -- Layer C: Per-Platform Listed Qty & Velocity Snapshot
        CREATE TABLE IF NOT EXISTS channel_listings (
            platform TEXT NOT NULL,
            platform_sku TEXT NOT NULL,
            canonical_sku TEXT NOT NULL REFERENCES products(canonical_sku) ON DELETE CASCADE,
            listed_qty INTEGER NOT NULL DEFAULT 0,
            price_usd REAL NOT NULL DEFAULT 0.0,
            recommended_restock_qty INTEGER NOT NULL DEFAULT 0,
            sales_30d INTEGER NOT NULL DEFAULT 0,
            ytd_units INTEGER NOT NULL DEFAULT 0,
            ytd_refunds INTEGER NOT NULL DEFAULT 0,
            ytd_sales_usd REAL NOT NULL DEFAULT 0.0,
            status TEXT NOT NULL DEFAULT 'active',
            snapshot_date TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (platform, platform_sku)
        );
        """
    )
    # Safe in-place migration for existing silislick.db instances created before `is_kitted_bundle`
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    if "is_kitted_bundle" not in cols:
        conn.execute("ALTER TABLE products ADD COLUMN is_kitted_bundle INTEGER NOT NULL DEFAULT 0")


def seed_products_and_physical_pools(conn: sqlite3.Connection) -> None:
    """Seed the 38 catalog SKUs, Hackensack NJ stock, and 2026-12-15 verified Home Closet stock."""
    now = utc_now_iso()
    has_prior_home_tx = (
        conn.execute(
            "SELECT COUNT(*) FROM inventory_transactions WHERE reason = '2026-12-15 Home Closet physical tally sheet'"
        ).fetchone()[0]
        > 0
    )

    for row in PRODUCTS_SEED:
        (
            sku,
            family,
            name,
            upc_ean,
            asin,
            cogs,
            per_inner,
            per_master,
            single_wt,
            master_dims,
            master_wt,
            nj_boxes,
            old_hm,
            new_hm,
            is_approx,
            notes,
        ) = row

        is_kitted = 1 if sku in STARTER_SET_BOM else 0
        conn.execute(
            """
            INSERT INTO products (
                canonical_sku, family, product_name, upc_ean, asin, unit_cogs_usd,
                units_per_inner, units_per_master, single_weight_lbs, master_dims_in, master_weight_lbs,
                is_kitted_bundle, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(canonical_sku) DO UPDATE SET
                family = excluded.family,
                product_name = excluded.product_name,
                upc_ean = excluded.upc_ean,
                asin = excluded.asin,
                unit_cogs_usd = excluded.unit_cogs_usd,
                units_per_inner = excluded.units_per_inner,
                units_per_master = excluded.units_per_master,
                single_weight_lbs = excluded.single_weight_lbs,
                master_dims_in = excluded.master_dims_in,
                master_weight_lbs = excluded.master_weight_lbs,
                is_kitted_bundle = excluded.is_kitted_bundle,
                notes = excluded.notes
            """,
            (sku, family, name, upc_ean, asin, cogs, per_inner, per_master, single_wt, master_dims, master_wt, is_kitted, notes),
        )

        if is_kitted:
            pass  # Inserted after all products exist so PRAGMA foreign_keys=ON succeeds on fresh DBs

        nj_units = int(round(nj_boxes * per_master))
        conn.execute(
            """
            INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
            VALUES (?, 'hackensack_2244', 'sellable_clean', 'factory_upc', ?, 0, ?, ?)
            ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
                qty = excluded.qty,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (sku, nj_units, now, f"Catalog.xlsx baseline ({nj_boxes} boxes x {per_master}/bx)"),
        )

        # Upsert verified 2026-12-15 Home Closet stock; only append baseline audit tx once per DB
        home_note = "Verified 2026-12-15 physical sheet (Leonard + Bill)" + (" [approx]" if is_approx else "")
        conn.execute(
            """
            INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
            VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, ?, ?, ?)
            ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
                qty = excluded.qty,
                is_approx = excluded.is_approx,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (sku, new_hm, is_approx, now, home_note),
        )

        if not has_prior_home_tx:
            conn.execute(
                """
                INSERT INTO inventory_transactions (
                    canonical_sku, pool_name, disposition, label_state,
                    old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
                )
                VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sku,
                    old_hm,
                    new_hm,
                    new_hm - old_hm,
                    "2026-12-15 Home Closet physical tally sheet",
                    "Leonard & Bill",
                    "Printable - SiliSlick Inventory Tally Sheet (3 photos)",
                    now,
                ),
            )

    for parent_sku, bom_items in STARTER_SET_BOM.items():
        for comp_sku, qty_per_kit in bom_items:
            conn.execute(
                """
                INSERT INTO product_bom (parent_sku, component_sku, qty_per_kit)
                VALUES (?, ?, ?)
                ON CONFLICT(parent_sku, component_sku) DO UPDATE SET
                    qty_per_kit = excluded.qty_per_kit
                """,
                (parent_sku, comp_sku, qty_per_kit),
            )


def _upsert_crosswalk_and_listing(
    conn: sqlite3.Connection,
    *,
    platform: str,
    platform_sku: str,
    canonical_sku: str,
    units_per_offer: int = 1,
    asin: str = "",
    fnsku: str = "",
    requires_x00: int = 0,
    fulfillment_mode: str = "",
    listed_qty: int = 0,
    price_usd: float = 0.0,
    rec_restock: int = 0,
    sales_30d: int = 0,
    ytd_units: int = 0,
    ytd_refunds: int = 0,
    ytd_sales_usd: float = 0.0,
    status: str = "active",
    snapshot_date: str = "",
    notes: str = "",
) -> None:
    """Idempotently populate Layer B (`sku_crosswalk`) and Layer C (`channel_listings`)."""
    conn.execute(
        """
        INSERT INTO sku_crosswalk (
            platform, platform_sku, canonical_sku, units_per_offer, asin, fnsku,
            requires_x00_sticker, fulfillment_mode, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(platform, platform_sku) DO UPDATE SET
            canonical_sku = excluded.canonical_sku,
            units_per_offer = excluded.units_per_offer,
            asin = excluded.asin,
            fnsku = excluded.fnsku,
            requires_x00_sticker = excluded.requires_x00_sticker,
            fulfillment_mode = excluded.fulfillment_mode,
            notes = excluded.notes
        """,
        (platform, platform_sku, canonical_sku, units_per_offer, asin, fnsku, requires_x00, fulfillment_mode, notes),
    )

    conn.execute(
        """
        INSERT INTO channel_listings (
            platform, platform_sku, canonical_sku, listed_qty, price_usd,
            recommended_restock_qty, sales_30d, ytd_units, ytd_refunds, ytd_sales_usd,
            status, snapshot_date, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(platform, platform_sku) DO UPDATE SET
            canonical_sku = excluded.canonical_sku,
            listed_qty = excluded.listed_qty,
            price_usd = excluded.price_usd,
            recommended_restock_qty = excluded.recommended_restock_qty,
            sales_30d = excluded.sales_30d,
            ytd_units = excluded.ytd_units,
            ytd_refunds = excluded.ytd_refunds,
            ytd_sales_usd = excluded.ytd_sales_usd,
            status = excluded.status,
            snapshot_date = excluded.snapshot_date,
            notes = excluded.notes
        """,
        (
            platform,
            platform_sku,
            canonical_sku,
            listed_qty,
            price_usd,
            rec_restock,
            sales_30d,
            ytd_units,
            ytd_refunds,
            ytd_sales_usd,
            status,
            snapshot_date,
            notes,
        ),
    )


def ingest_exports(conn: sqlite3.Connection, exports_dir: Path = EXPORTS_DIR) -> dict[str, int]:
    """Read staged marketplace exports read-only and populate Layer B crosswalk + Layer C listings."""
    counts = {"amazon_fba": 0, "amazon_fbm": 0, "walmart": 0, "sellerboard_cogs": 0}
    if not exports_dir.exists():
        return counts

    # 1. Sellerboard Products COGS (updates `sellerboard_cogs_usd` on matching catalog ASINs)
    sb_cogs_path = exports_dir / "SiliSlick_Products_COGS_12-13-2026_sellerboard.csv"
    if sb_cogs_path.exists():
        with sb_cogs_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
            for row in csv.DictReader(f, delimiter=";"):
                asin = (row.get("ASIN") or "").strip()
                cost = parse_eu_float(row.get("Cost"))
                if asin in ASIN_TO_CANONICAL and cost > 0:
                    canonical_sku, units_per_offer = ASIN_TO_CANONICAL[asin]
                    if units_per_offer == 1:
                        conn.execute(
                            "UPDATE products SET sellerboard_cogs_usd = ? WHERE canonical_sku = ?",
                            (round(cost, 2), canonical_sku),
                        )
                        counts["sellerboard_cogs"] += 1

    # 2. Amazon Restock Inventory CSV (42 New FBA SKUs; skip `amzn.gr.*` Grade & Resell)
    restock_path = exports_dir / "Restock_Inventory_12-13-2026.csv"
    if restock_path.exists():
        with restock_path.open("r", encoding="cp1252", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                msku = (row.get("Merchant SKU") or "").strip()
                if not msku or msku.startswith("amzn.gr."):
                    continue
                asin = (row.get("ASIN") or "").strip()
                fnsku = (row.get("FNSKU") or "").strip()
                if asin not in ASIN_TO_CANONICAL:
                    continue
                canonical_sku, units_per_offer = ASIN_TO_CANONICAL[asin]
                requires_x00 = 1 if fnsku.startswith("X00") else 0
                avail = parse_int(row.get("Available"))
                rec = parse_int(row.get("Recommended replenishment qty"))
                sales_30d = parse_int(row.get("Units Sold Last 30 Days"))
                price = parse_eu_float(row.get("Price"))
                _upsert_crosswalk_and_listing(
                    conn,
                    platform="amazon_fba",
                    platform_sku=msku,
                    canonical_sku=canonical_sku,
                    units_per_offer=units_per_offer,
                    asin=asin,
                    fnsku=fnsku,
                    requires_x00=requires_x00,
                    fulfillment_mode="FBA",
                    listed_qty=avail,
                    price_usd=price,
                    rec_restock=rec,
                    sales_30d=sales_30d,
                    status="in_stock" if avail > 0 else "out_of_stock",
                    snapshot_date="2026-12-13",
                    notes=f"Stickering: {'X00 label' if requires_x00 else 'B0 manufacturer UPC'}",
                )
                counts["amazon_fba"] += 1

    # 3. Amazon Seller-Fulfilled (FBM) Inventory+Report (overlaid with verified Dec 13 & Dec 15 counts)
    inv_report_path = exports_dir / "Inventory+Report_12-11-2026.txt"
    if inv_report_path.exists():
        with inv_report_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                msku = (row.get("sku") or "").strip()
                raw_qty = (row.get("quantity") or "").strip()
                if not msku or raw_qty == "":
                    # Empty quantity in Inventory+Report indicates an FBA offer
                    continue
                asin = (row.get("asin") or "").strip()
                if asin not in ASIN_TO_CANONICAL:
                    continue
                canonical_sku, units_per_offer = ASIN_TO_CANONICAL[asin]
                qty = parse_int(raw_qty)
                note = "From Inventory+Report_12-11-2026.txt"
                if msku in VERIFIED_FBM_QTY_OVERRIDES:
                    qty, note = VERIFIED_FBM_QTY_OVERRIDES[msku]
                _upsert_crosswalk_and_listing(
                    conn,
                    platform="amazon_fbm",
                    platform_sku=msku,
                    canonical_sku=canonical_sku,
                    units_per_offer=units_per_offer,
                    asin=asin,
                    fulfillment_mode="FBM",
                    listed_qty=qty,
                    price_usd=parse_eu_float(row.get("price")),
                    status="active" if qty > 0 else "zeroed",
                    snapshot_date="2026-12-15" if msku in VERIFIED_FBM_QTY_OVERRIDES else "2026-12-11",
                    notes=note,
                )
                counts["amazon_fbm"] += 1

    # 4. Walmart 2026 YTD Sellerboard Product Summary
    walmart_path = exports_dir / "Walmart_Summary_Products_2026_YTD_12-13-2026_sellerboard.csv"
    if walmart_path.exists():
        with walmart_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
            for row in csv.DictReader(f, delimiter=";"):
                wsku = (row.get("SKU") or "").strip()
                if wsku not in WALMART_SKU_MAP:
                    continue
                canonical_sku, units_per_offer = WALMART_SKU_MAP[wsku]
                ytd_units = parse_int(row.get("Units"))
                ytd_refunds = parse_int(row.get("Refunds"))
                ytd_sales = parse_eu_float(row.get("Sales"))
                _upsert_crosswalk_and_listing(
                    conn,
                    platform="walmart",
                    platform_sku=wsku,
                    canonical_sku=canonical_sku,
                    units_per_offer=units_per_offer,
                    fulfillment_mode="WFS/FBM (verify in portal)",
                    listed_qty=0,
                    ytd_units=ytd_units,
                    ytd_refunds=ytd_refunds,
                    ytd_sales_usd=ytd_sales,
                    status="check_portal_qty",
                    snapshot_date="2026-12-13",
                    notes="YTD P&L ingested; verify WFS vs. Seller-Fulfilled qty in Seller Center",
                )
                counts["walmart"] += 1

    return counts


def cmd_init(db_path: Path) -> None:
    """Initialize or refresh `silislick.db` from verified physical counts and staged CSVs."""
    with connect_db(db_path) as conn:
        ensure_schema(conn)
        seed_products_and_physical_pools(conn)
        counts = ingest_exports(conn)
    print(f"Initialized {db_path}")
    print(f"Ingested crosswalk/listings: {counts}")


def cmd_summary(db_path: Path) -> None:
    """Print family-by-family physical stock, FBA live qty, and COGS valuation."""
    with connect_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                p.family,
                SUM(COALESCE(nj.qty, 0)) AS nj_units,
                SUM(COALESCE(hm.qty, 0)) AS hm_units,
                SUM(COALESCE(qr.qty, 0)) AS qr_units,
                SUM(COALESCE(nj.qty, 0) + COALESCE(hm.qty, 0)) AS total_clean_physical,
                SUM((COALESCE(nj.qty, 0) + COALESCE(hm.qty, 0)) * p.unit_cogs_usd) AS total_cogs_usd,
                SUM(COALESCE(hm.qty, 0) * p.unit_cogs_usd) AS hm_cogs_usd
            FROM products p
            LEFT JOIN stock_pools nj
                ON nj.canonical_sku = p.canonical_sku AND nj.pool_name = 'hackensack_2244'
                AND nj.disposition = 'sellable_clean'
            LEFT JOIN stock_pools hm
                ON hm.canonical_sku = p.canonical_sku AND hm.pool_name = 'home_closet'
                AND hm.disposition = 'sellable_clean'
            LEFT JOIN (
                SELECT canonical_sku, SUM(qty) AS qty
                FROM stock_pools
                WHERE pool_name = 'home_returns_quarantine'
                GROUP BY canonical_sku
            ) qr ON qr.canonical_sku = p.canonical_sku
            GROUP BY p.family
            ORDER BY CASE p.family
                WHEN 'Rainbow 5' THEN 1
                WHEN 'Starter Sets' THEN 2
                WHEN 'Steak Sets' THEN 3
                WHEN 'Magnetic Bars' THEN 4
                WHEN 'Damascus' THEN 5
                WHEN 'Sharpeners' THEN 6
                ELSE 7 END
            """
        ).fetchall()

        fba_total = conn.execute(
            "SELECT COALESCE(SUM(listed_qty), 0) FROM channel_listings WHERE platform = 'amazon_fba'"
        ).fetchone()[0]
        in_transit_rows = conn.execute(
            """
            SELECT pool_name, SUM(qty) AS qty
            FROM stock_pools
            WHERE disposition = 'in_transit' AND qty > 0
            GROUP BY pool_name
            ORDER BY pool_name
            """
        ).fetchall()

    print(f"{'Family':15} | {'NJ':>6} | {'Home':>5} | {'Quar':>4} | {'Total Phys':>10} | {'Home COGS':>10} | {'Total COGS':>11}")
    print("-" * 78)
    tot_nj = tot_hm = tot_qr = tot_phys = 0
    tot_hm_cogs = tot_cogs = 0.0
    for r in rows:
        print(
            f"{r['family']:15} | {r['nj_units']:6d} | {r['hm_units']:5d} | {r['qr_units']:4d} | "
            f"{r['total_clean_physical']:10d} | ${r['hm_cogs_usd']:9.2f} | ${r['total_cogs_usd']:10.2f}"
        )
        tot_nj += r["nj_units"]
        tot_hm += r["hm_units"]
        tot_qr += r["qr_units"]
        tot_phys += r["total_clean_physical"]
        tot_hm_cogs += r["hm_cogs_usd"]
        tot_cogs += r["total_cogs_usd"]
    print("-" * 78)
    print(
        f"{'GRAND TOTAL':15} | {tot_nj:6d} | {tot_hm:5d} | {tot_qr:4d} | "
        f"{tot_phys:10d} | ${tot_hm_cogs:9.2f} | ${tot_cogs:10.2f}"
    )
    print(f"Live Amazon FBA New Available Units (2026-12-13 snapshot): {fba_total}")
    if in_transit_rows:
        summary_str = ", ".join(f"{r['pool_name']}={r['qty']} units" for r in in_transit_rows)
        print(f"In-Transit Outbound Pools: {summary_str}")


def get_buildable_at_home_map(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """Compute max kittable units at Home Closet for every BOM parent SKU without mutating stock."""
    rows = conn.execute(
        """
        SELECT
            b.parent_sku,
            b.component_sku,
            b.qty_per_kit,
            COALESCE(hm.qty, 0) AS comp_home_qty
        FROM product_bom b
        LEFT JOIN stock_pools hm
            ON hm.canonical_sku = b.component_sku AND hm.pool_name = 'home_closet'
            AND hm.disposition = 'sellable_clean'
        ORDER BY b.parent_sku, b.component_sku
        """
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        grouped.setdefault(r["parent_sku"], []).append(r)

    result: dict[str, tuple[int, str]] = {}
    for parent_sku, comps in grouped.items():
        max_kits = min(c["comp_home_qty"] // max(1, c["qty_per_kit"]) for c in comps)
        recipe = " + ".join(f"{c['component_sku']}({c['comp_home_qty']})" for c in comps)
        result[parent_sku] = (max_kits, recipe)
    return result


def cmd_drift(db_path: Path) -> None:
    """Audit Amazon FBM backing and separate true non-kittable 0/low stock from BOM-buildable Starter Sets."""
    with connect_db(db_path) as conn:
        buildable_map = get_buildable_at_home_map(conn)
        fbm_rows = conn.execute(
            """
            SELECT
                c.canonical_sku,
                p.product_name,
                COALESCE(hm.qty, 0) AS home_qty,
                GROUP_CONCAT(c.platform_sku || '=' || c.listed_qty || '(x' || x.units_per_offer || ')', ', ') AS offers,
                SUM(c.listed_qty * x.units_per_offer) AS physical_units_exposed
            FROM channel_listings c
            JOIN sku_crosswalk x ON x.platform = c.platform AND x.platform_sku = c.platform_sku
            JOIN products p ON p.canonical_sku = c.canonical_sku
            LEFT JOIN stock_pools hm
                ON hm.canonical_sku = c.canonical_sku AND hm.pool_name = 'home_closet'
                AND hm.disposition = 'sellable_clean'
            WHERE c.platform = 'amazon_fbm' AND c.listed_qty > 0
            GROUP BY c.canonical_sku
            ORDER BY p.family, c.canonical_sku
            """
        ).fetchall()

        walmart_rows = conn.execute(
            """
            SELECT
                c.platform_sku,
                c.canonical_sku,
                p.product_name,
                p.is_kitted_bundle,
                c.ytd_units,
                c.ytd_refunds,
                COALESCE(hm.qty, 0) AS home_qty,
                COALESCE(nj.qty, 0) AS nj_qty,
                COALESCE(fba.fba_qty, 0) AS fba_qty
            FROM channel_listings c
            JOIN products p ON p.canonical_sku = c.canonical_sku
            LEFT JOIN stock_pools hm
                ON hm.canonical_sku = c.canonical_sku AND hm.pool_name = 'home_closet'
                AND hm.disposition = 'sellable_clean'
            LEFT JOIN stock_pools nj
                ON nj.canonical_sku = c.canonical_sku AND nj.pool_name = 'hackensack_2244'
                AND nj.disposition = 'sellable_clean'
            LEFT JOIN (
                SELECT canonical_sku, SUM(listed_qty) AS fba_qty
                FROM channel_listings
                WHERE platform = 'amazon_fba'
                GROUP BY canonical_sku
            ) fba ON fba.canonical_sku = c.canonical_sku
            WHERE c.platform = 'walmart'
              AND (COALESCE(hm.qty, 0) + COALESCE(nj.qty, 0)) <= 5
            ORDER BY p.is_kitted_bundle ASC, (COALESCE(hm.qty, 0) + COALESCE(nj.qty, 0)) ASC, c.ytd_units DESC
            """
        ).fetchall()

    print("=== 1. AMAZON FBM PHYSICAL BACKING AUDIT (Home Closet vs. Exposed Units) ===")
    oversell_count = 0
    for r in fbm_rows:
        buffer_left = r["home_qty"] - r["physical_units_exposed"]
        flag = "OVERSELL" if buffer_left < 0 else "OK"
        if buffer_left < 0:
            oversell_count += 1
        print(
            f"[{flag:8}] {r['canonical_sku']:14} | Home={r['home_qty']:2d} | Exposed={r['physical_units_exposed']:2d} | "
            f"Buffer={buffer_left:+3d} | Offers: {r['offers']}"
        )
    print(f"Total Amazon FBM oversell conflicts: {oversell_count}\n")

    non_kitted = [r for r in walmart_rows if not r["is_kitted_bundle"]]
    kitted = [r for r in walmart_rows if r["is_kitted_bundle"]]

    print("=== 2A. TRUE NON-KITTABLE ZERO / LOW STOCK (API Zero/Cap Candidates) ===")
    for r in non_kitted:
        total_phys = r["home_qty"] + r["nj_qty"]
        print(
            f"{r['platform_sku']:14} -> {r['canonical_sku']:14} | Phys(Hm+NJ)={total_phys:2d} "
            f"(FBA={r['fba_qty']:2d}) | WM YTD={r['ytd_units']:2d} | {r['product_name']}"
        )

    print("\n=== 2B. KITTED-ON-DEMAND STARTER SETS (NOT True OOS — Buildable From Components) ===")
    for r in kitted:
        total_phys = r["home_qty"] + r["nj_qty"]
        buildable, recipe = buildable_map.get(r["canonical_sku"], (0, ""))
        print(
            f"{r['platform_sku']:14} -> {r['canonical_sku']:14} | PreBuilt={total_phys:2d} | "
            f"BuildableAtHome={buildable:2d} (FBA={r['fba_qty']:2d}) | {recipe}"
        )


def cmd_restock_plan(db_path: Path) -> None:
    """Generate Tier 1 Ready-to-Pick vs. Tier 2 Optional Kitted Home-Closet FBA Plan."""
    with connect_db(db_path) as conn:
        buildable_map = get_buildable_at_home_map(conn)
        rec_rows = conn.execute(
            """
            SELECT
                c.platform_sku AS fba_msku,
                c.canonical_sku,
                p.product_name,
                p.is_kitted_bundle,
                x.asin,
                x.fnsku,
                x.requires_x00_sticker,
                c.listed_qty AS fba_avail,
                c.recommended_restock_qty AS rec_qty,
                c.sales_30d,
                c.price_usd,
                COALESCE(hm.qty, 0) AS home_qty,
                COALESCE(nj.qty, 0) AS nj_qty,
                p.single_weight_lbs
            FROM channel_listings c
            JOIN sku_crosswalk x ON x.platform = c.platform AND x.platform_sku = c.platform_sku
            JOIN products p ON p.canonical_sku = c.canonical_sku
            LEFT JOIN stock_pools hm
                ON hm.canonical_sku = c.canonical_sku AND hm.pool_name = 'home_closet'
                AND hm.disposition = 'sellable_clean'
            LEFT JOIN stock_pools nj
                ON nj.canonical_sku = c.canonical_sku AND nj.pool_name = 'hackensack_2244'
                AND nj.disposition = 'sellable_clean'
            WHERE c.platform = 'amazon_fba' AND c.recommended_restock_qty > 0
            ORDER BY c.recommended_restock_qty DESC, c.sales_30d DESC
            """
        ).fetchall()

        zero_fba_home_bars = conn.execute(
            """
            SELECT
                c.platform_sku AS fba_msku,
                p.canonical_sku,
                p.product_name,
                x.asin,
                x.fnsku,
                x.requires_x00_sticker,
                COALESCE(hm.qty, 0) AS home_qty,
                p.single_weight_lbs
            FROM channel_listings c
            JOIN sku_crosswalk x ON x.platform = c.platform AND x.platform_sku = c.platform_sku
            JOIN products p ON p.canonical_sku = c.canonical_sku
            JOIN stock_pools hm
                ON hm.canonical_sku = p.canonical_sku AND hm.pool_name = 'home_closet'
                AND hm.disposition = 'sellable_clean'
            WHERE c.platform = 'amazon_fba'
              AND p.family = 'Magnetic Bars'
              AND x.units_per_offer = 1
              AND c.listed_qty = 0
              AND hm.qty > 0
            ORDER BY hm.qty DESC
            """
        ).fetchall()

    print("=== WAVE 1 HOME-CLOSET FBA REPLENISHMENT PICK / LABEL / PACK PLAN ===")
    print("Source: Dad's Home Closet ONLY (0 Hackensack Room 2244 pulls required)\n")
    print("--- TIER 1: Ready-to-Pick (Pre-Built / Zero Kitting Required) ---")
    total_rec_shipped = 0
    total_weight = 0.0
    tier2_kitted: list[sqlite3.Row] = []
    for r in rec_rows:
        pick_qty = min(r["rec_qty"], r["home_qty"])
        if pick_qty == 0 and r["is_kitted_bundle"]:
            tier2_kitted.append(r)
            continue
        label = f"X00 STICKER ({r['fnsku']})" if r["requires_x00_sticker"] else "NO STICKER (B0 UPC)"
        left_at_home = r["home_qty"] - pick_qty
        total_rec_shipped += pick_qty
        total_weight += pick_qty * r["single_weight_lbs"]
        print(
            f"{r['fba_msku']:14} | {r['asin']} | Rec:{r['rec_qty']:2d} | Home:{r['home_qty']:2d} | "
            f"Pick:{pick_qty:2d} (Leave:{left_at_home:2d}) | {label:24} | {r['product_name']}"
        )
    print(f"\nTier 1 Ready-to-Pick Units: {total_rec_shipped} (Est. product weight: {total_weight:.1f} lbs)")

    if tier2_kitted:
        print("\n--- TIER 2: Optional Kitted Starter Sets (Manual Assembly Required — Skip Unless Needed) ---")
        for r in tier2_kitted:
            buildable, recipe = buildable_map.get(r["canonical_sku"], (0, ""))
            print(
                f"{r['fba_msku']:14} | {r['asin']} | Rec:{r['rec_qty']:2d} | PreBuilt:0 | "
                f"BuildableAtHome:{buildable:2d} | Components: {recipe}"
            )

    print("\n--- High-ROI 0-FBA Home Closet Add-Ons (12\" Magnetic Knife Bars) ---")
    for r in zero_fba_home_bars:
        label = f"X00 STICKER ({r['fnsku']})" if r["requires_x00_sticker"] else "NO STICKER (B0 UPC)"
        print(
            f"{r['fba_msku']:14} | {r['asin']} | FBA:0 | Home:{r['home_qty']:2d} | {label:24} | {r['product_name']}"
        )


def cmd_kit(
    db_path: Path,
    *,
    canonical_sku: str,
    qty: int,
    actor: str,
    notes: str,
) -> None:
    """Assemble `qty` Starter Sets in `home_closet` by atomically consuming BOM components."""
    if qty <= 0:
        raise ValueError("--qty must be positive")
    now = utc_now_iso()
    with connect_db(db_path) as conn:
        bom_rows = conn.execute(
            "SELECT component_sku, qty_per_kit FROM product_bom WHERE parent_sku = ? ORDER BY component_sku",
            (canonical_sku,),
        ).fetchall()
        if not bom_rows:
            raise ValueError(f"{canonical_sku} has no BOM defined in product_bom")

        comp_updates: list[tuple[str, int, int]] = []
        for b in bom_rows:
            needed = qty * b["qty_per_kit"]
            row = conn.execute(
                """
                SELECT qty FROM stock_pools
                WHERE canonical_sku = ? AND pool_name = 'home_closet'
                  AND disposition = 'sellable_clean' AND label_state = 'factory_upc'
                """,
                (b["component_sku"],),
            ).fetchone()
            have = row["qty"] if row else 0
            if have < needed:
                raise ValueError(f"Insufficient home_closet {b['component_sku']}: have {have}, need {needed}")
            comp_updates.append((b["component_sku"], have, have - needed))

        p_row = conn.execute(
            """
            SELECT qty FROM stock_pools
            WHERE canonical_sku = ? AND pool_name = 'home_closet'
              AND disposition = 'sellable_clean' AND label_state = 'factory_upc'
            """,
            (canonical_sku,),
        ).fetchone()
        p_old = p_row["qty"] if p_row else 0
        p_new = p_old + qty

        for comp_sku, c_old, c_new in comp_updates:
            conn.execute(
                """
                UPDATE stock_pools SET qty = ?, updated_at = ?
                WHERE canonical_sku = ? AND pool_name = 'home_closet'
                  AND disposition = 'sellable_clean' AND label_state = 'factory_upc'
                """,
                (c_new, now, comp_sku),
            )
            conn.execute(
                """
                INSERT INTO inventory_transactions (
                    canonical_sku, pool_name, disposition, label_state,
                    old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
                )
                VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, ?, ?, ?, ?, ?, ?)
                """,
                (comp_sku, c_old, c_new, c_new - c_old, f"Consumed for kitting {qty}x {canonical_sku}", actor, notes, now),
            )

        conn.execute(
            """
            INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
            VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, 0, ?, ?)
            ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
                qty = excluded.qty,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (canonical_sku, p_new, now, notes or f"Kitted +{qty} from BOM components"),
        )
        conn.execute(
            """
            INSERT INTO inventory_transactions (
                canonical_sku, pool_name, disposition, label_state,
                old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
            )
            VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, ?, ?, ?, ?, ?, ?)
            """,
            (canonical_sku, p_old, p_new, qty, "Kitted from BOM components", actor, notes, now),
        )
    print(f"Kitted +{qty} {canonical_sku} in home_closet ({p_old}->{p_new}); consumed BOM components.")


def cmd_log_return(
    db_path: Path,
    *,
    canonical_sku: str,
    qty: int,
    source: str,
    label_state: str,
    notes: str,
    actor: str,
) -> None:
    """Log incoming uninspected returns (e.g., Walmart UPC-relabeled box) into quarantine."""
    if qty <= 0:
        raise ValueError("--qty must be positive")
    now = utc_now_iso()
    with connect_db(db_path) as conn:
        exists = conn.execute("SELECT 1 FROM products WHERE canonical_sku = ?", (canonical_sku,)).fetchone()
        if not exists:
            raise ValueError(f"Unknown canonical_sku: {canonical_sku}")
        cur = conn.execute(
            """
            SELECT qty FROM stock_pools
            WHERE canonical_sku = ? AND pool_name = 'home_returns_quarantine'
              AND disposition = 'return_uninspected' AND label_state = ?
            """,
            (canonical_sku, label_state),
        ).fetchone()
        old_qty = cur["qty"] if cur else 0
        new_qty = old_qty + qty
        conn.execute(
            """
            INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
            VALUES (?, 'home_returns_quarantine', 'return_uninspected', ?, ?, 0, ?, ?)
            ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
                qty = excluded.qty,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (canonical_sku, label_state, new_qty, now, notes),
        )
        conn.execute(
            """
            INSERT INTO inventory_transactions (
                canonical_sku, pool_name, disposition, label_state,
                old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
            )
            VALUES (?, 'home_returns_quarantine', 'return_uninspected', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (canonical_sku, label_state, old_qty, new_qty, qty, f"Return intake ({source})", actor, notes, now),
        )
    print(f"Logged +{qty} {canonical_sku} into home_returns_quarantine ({label_state}); total={new_qty}")


def cmd_promote_return(
    db_path: Path,
    *,
    canonical_sku: str,
    qty: int,
    label_state: str,
    actor: str,
    notes: str,
) -> None:
    """Promote inspected clean units from `home_returns_quarantine` into sellable `home_closet`."""
    if qty <= 0:
        raise ValueError("--qty must be positive")
    now = utc_now_iso()
    with connect_db(db_path) as conn:
        q_row = conn.execute(
            """
            SELECT qty FROM stock_pools
            WHERE canonical_sku = ? AND pool_name = 'home_returns_quarantine'
              AND disposition = 'return_uninspected' AND label_state = ?
            """,
            (canonical_sku, label_state),
        ).fetchone()
        q_old = q_row["qty"] if q_row else 0
        if q_old < qty:
            raise ValueError(f"Insufficient quarantine qty for {canonical_sku} ({label_state}): have {q_old}, need {qty}")

        h_row = conn.execute(
            """
            SELECT qty FROM stock_pools
            WHERE canonical_sku = ? AND pool_name = 'home_closet'
              AND disposition = 'sellable_clean' AND label_state = 'factory_upc'
            """,
            (canonical_sku,),
        ).fetchone()
        h_old = h_row["qty"] if h_row else 0
        q_new = q_old - qty
        h_new = h_old + qty

        conn.execute(
            """
            UPDATE stock_pools SET qty = ?, updated_at = ?
            WHERE canonical_sku = ? AND pool_name = 'home_returns_quarantine'
              AND disposition = 'return_uninspected' AND label_state = ?
            """,
            (q_new, now, canonical_sku, label_state),
        )
        conn.execute(
            """
            INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
            VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, 0, ?, ?)
            ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
                qty = excluded.qty,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (canonical_sku, h_new, now, notes or "Promoted from inspected return quarantine"),
        )
        conn.execute(
            """
            INSERT INTO inventory_transactions (
                canonical_sku, pool_name, disposition, label_state,
                old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
            )
            VALUES (?, 'home_returns_quarantine', 'return_uninspected', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (canonical_sku, label_state, q_old, q_new, -qty, "Promoted to clean home_closet", actor, notes, now),
        )
        conn.execute(
            """
            INSERT INTO inventory_transactions (
                canonical_sku, pool_name, disposition, label_state,
                old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
            )
            VALUES (?, 'home_closet', 'sellable_clean', 'factory_upc', ?, ?, ?, ?, ?, ?, ?)
            """,
            (canonical_sku, h_old, h_new, qty, "Promoted from inspected return quarantine", actor, notes, now),
        )
    print(f"Promoted {qty} {canonical_sku} from quarantine ({q_old}->{q_new}) to clean home_closet ({h_old}->{h_new})")


def cmd_log_transfer(
    db_path: Path,
    *,
    canonical_sku: str,
    qty: int,
    from_pool: str = "home_closet",
    from_disposition: str = "sellable_clean",
    from_label_state: str = "factory_upc",
    to_pool: str = "walmart_wfs_inbound",
    to_disposition: str = "in_transit",
    to_label_state: str = "walmart_wfs_box",
    reason: str = "Outbound shipment / pool transfer",
    actor: str = "Bill & Leonard",
    source_ref: str = "",
    notes: str = "",
) -> None:
    """Atomically transfer `qty` units between stock pools (e.g., `home_closet` -> `walmart_wfs_inbound`)."""
    if qty <= 0:
        raise ValueError("--qty must be positive")
    now = utc_now_iso()
    with connect_db(db_path) as conn:
        exists = conn.execute("SELECT 1 FROM products WHERE canonical_sku = ?", (canonical_sku,)).fetchone()
        if not exists:
            raise ValueError(f"Unknown canonical_sku: {canonical_sku}")

        src_row = conn.execute(
            """
            SELECT qty FROM stock_pools
            WHERE canonical_sku = ? AND pool_name = ?
              AND disposition = ? AND label_state = ?
            """,
            (canonical_sku, from_pool, from_disposition, from_label_state),
        ).fetchone()
        src_old = src_row["qty"] if src_row else 0
        if src_old < qty:
            raise ValueError(
                f"Insufficient stock for {canonical_sku} in {from_pool} "
                f"({from_disposition}/{from_label_state}): have {src_old}, need {qty}"
            )

        dst_row = conn.execute(
            """
            SELECT qty FROM stock_pools
            WHERE canonical_sku = ? AND pool_name = ?
              AND disposition = ? AND label_state = ?
            """,
            (canonical_sku, to_pool, to_disposition, to_label_state),
        ).fetchone()
        dst_old = dst_row["qty"] if dst_row else 0

        src_new = src_old - qty
        dst_new = dst_old + qty

        conn.execute(
            """
            UPDATE stock_pools SET qty = ?, updated_at = ?
            WHERE canonical_sku = ? AND pool_name = ?
              AND disposition = ? AND label_state = ?
            """,
            (src_new, now, canonical_sku, from_pool, from_disposition, from_label_state),
        )
        conn.execute(
            """
            INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(canonical_sku, pool_name, disposition, label_state) DO UPDATE SET
                qty = excluded.qty,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (canonical_sku, to_pool, to_disposition, to_label_state, dst_new, now, notes or reason),
        )
        conn.execute(
            """
            INSERT INTO inventory_transactions (
                canonical_sku, pool_name, disposition, label_state,
                old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                canonical_sku,
                from_pool,
                from_disposition,
                from_label_state,
                src_old,
                src_new,
                -qty,
                f"{reason} -> {to_pool}",
                actor,
                source_ref,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO inventory_transactions (
                canonical_sku, pool_name, disposition, label_state,
                old_qty, new_qty, delta_qty, reason, actor, source_ref, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                canonical_sku,
                to_pool,
                to_disposition,
                to_label_state,
                dst_old,
                dst_new,
                qty,
                f"{reason} <- {from_pool}",
                actor,
                source_ref,
                now,
            ),
        )
    print(f"Transferred {qty} {canonical_sku}: {from_pool} ({src_old}->{src_new}) -> {to_pool} ({dst_old}->{dst_new})")


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for `silislick_ledger.py`."""
    parser = argparse.ArgumentParser(description="SiliSlick SQLite Master Inventory Ledger CLI")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to silislick.db")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Initialize/refresh silislick.db with verified counts and export crosswalk")
    sub.add_parser("summary", help="Print physical stock & COGS summary across NJ, Home, and Quarantine")
    sub.add_parser("drift", help="Audit Amazon FBM physical backing and flag Walmart 0/low-stock SKUs")
    sub.add_parser("restock-plan", help="Generate Wave 1 Home-Closet FBA replenishment pick/label/pack plan")

    p_ret = sub.add_parser("log-return", help="Log uninspected return units into home_returns_quarantine")
    p_ret.add_argument("--sku", required=True, help="Canonical SKU (e.g. R5-BLK, STK-RED-4)")
    p_ret.add_argument("--qty", required=True, type=int, help="Unit count")
    p_ret.add_argument("--source", default="walmart", choices=["walmart", "amazon", "shopify", "other"])
    p_ret.add_argument("--label-state", default="walmart_upc_relabeled", help="e.g. walmart_upc_relabeled, amazon_removal")
    p_ret.add_argument("--actor", default="Bill & Leonard")
    p_ret.add_argument("--notes", default="")

    p_prom = sub.add_parser("promote-return", help="Promote inspected/clean units from quarantine to home_closet")
    p_prom.add_argument("--sku", required=True, help="Canonical SKU")
    p_prom.add_argument("--qty", required=True, type=int, help="Clean unit count to promote")
    p_prom.add_argument("--label-state", default="walmart_upc_relabeled")
    p_prom.add_argument("--actor", default="Bill & Leonard")
    p_prom.add_argument("--notes", default="")

    p_kit = sub.add_parser("kit", help="Assemble kitted Starter Sets in home_closet from BOM components")
    p_kit.add_argument("--sku", required=True, help="Starter Set canonical SKU (e.g. SS-FBLU-BLK)")
    p_kit.add_argument("--qty", required=True, type=int, help="Number of Starter Sets to kit")
    p_kit.add_argument("--actor", default="Leonard")
    p_kit.add_argument("--notes", default="")

    p_tr = sub.add_parser("log-transfer", help="Atomically transfer stock between pools (e.g., outbound WFS/FBA shipment)")
    p_tr.add_argument("--sku", required=True, help="Canonical SKU")
    p_tr.add_argument("--qty", required=True, type=int, help="Unit count to transfer")
    p_tr.add_argument("--from-pool", default="home_closet")
    p_tr.add_argument("--from-disposition", default="sellable_clean")
    p_tr.add_argument("--from-label-state", default="factory_upc")
    p_tr.add_argument("--to-pool", default="walmart_wfs_inbound")
    p_tr.add_argument("--to-disposition", default="in_transit")
    p_tr.add_argument("--to-label-state", default="walmart_wfs_box")
    p_tr.add_argument("--reason", default="Outbound shipment / pool transfer")
    p_tr.add_argument("--actor", default="Bill & Leonard")
    p_tr.add_argument("--source-ref", default="")
    p_tr.add_argument("--notes", default="")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint."""
    args = build_parser().parse_args(argv)
    if args.command == "init":
        cmd_init(args.db)
    elif args.command == "summary":
        cmd_summary(args.db)
    elif args.command == "drift":
        cmd_drift(args.db)
    elif args.command == "restock-plan":
        cmd_restock_plan(args.db)
    elif args.command == "log-return":
        cmd_log_return(
            args.db,
            canonical_sku=args.sku,
            qty=args.qty,
            source=args.source,
            label_state=args.label_state,
            notes=args.notes,
            actor=args.actor,
        )
    elif args.command == "promote-return":
        cmd_promote_return(
            args.db,
            canonical_sku=args.sku,
            qty=args.qty,
            label_state=args.label_state,
            actor=args.actor,
            notes=args.notes,
        )
    elif args.command == "kit":
        cmd_kit(
            args.db,
            canonical_sku=args.sku,
            qty=args.qty,
            actor=args.actor,
            notes=args.notes,
        )
    elif args.command == "log-transfer":
        cmd_log_transfer(
            args.db,
            canonical_sku=args.sku,
            qty=args.qty,
            from_pool=args.from_pool,
            from_disposition=args.from_disposition,
            from_label_state=args.from_label_state,
            to_pool=args.to_pool,
            to_disposition=args.to_disposition,
            to_label_state=args.to_label_state,
            reason=args.reason,
            actor=args.actor,
            source_ref=args.source_ref,
            notes=args.notes,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
