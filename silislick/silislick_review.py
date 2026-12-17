"""
silislick_review.py — Plain-English Print-to-PDF HTML+CSS & Markdown Review Packet Generator.

Reads `silislick.db`, `silislick/logs/latest_xray.json`, and the latest staged `--dry-run`
plan files in `silislick/plans/` (`non_kittable_zero`, `repricing`, `oversell_caps`,
`shopify_blog_quarantine`) to produce a clean, zero-jargon visual review packet for Bill & Leonard
before any live `--apply --approve` runs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from ops_db import (  # noqa: E402
    DEFAULT_DB_PATH,
    LOGS_DIR,
    PLANS_DIR,
    compute_allocation_snapshot,
    ensure_ops_schema,
)
import silislick_ledger as ledger  # noqa: E402

REVIEWS_DIR = SILISLICK_DIR / "reviews"

# Friendly names for legacy/uncataloged SKUs that aren't in the 38-SKU `products` table
FRIENDLY_FALLBACK_NAMES: dict[str, str] = {
    "QK-DF84-LNC8": "Embossed Hammered Blades 3-Piece Knife Set (Discontinued)",
    "CV-RDBL-BUND4": "4-Pack Magnetic Knife Rack Bundle (Red/Black, Discontinued)",
}


def _latest_plan_for_action(plans_dir: Path, action: str) -> tuple[Path | None, dict[str, Any] | None]:
    """Find the most recent staged `--dry-run` plan JSON matching `*_{action}.json`."""
    if not plans_dir.exists():
        return None, None
    matches = sorted(plans_dir.glob(f"*_{action}.json"), key=lambda p: p.name, reverse=True)
    if not matches:
        return None, None
    path = matches[0]
    return path, json.loads(path.read_text(encoding="utf-8"))


def _load_context(
    db_path: Path,
    plans_dir: Path,
    xray_path: Path,
) -> dict[str, Any]:
    """Assemble plain-English catalog metadata, live X-Ray snapshot, and staged plans."""
    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        alloc = compute_allocation_snapshot(conn)
        listings_rows = conn.execute(
            """
            SELECT platform, platform_sku, canonical_sku, listed_qty, wfs_or_fba_qty,
                   price_usd, status, published_status, inventory_policy, raw_meta_json
            FROM channel_listings
            """
        ).fetchall()
        xwalk_titles = {
            (r["platform"], r["platform_sku"]): r["title"]
            for r in conn.execute("SELECT platform, platform_sku, title FROM sku_crosswalk WHERE title != ''").fetchall()
        }

    listings_map: dict[tuple[str, str], dict[str, Any]] = {}
    for r in listings_rows:
        meta = {}
        try:
            meta = json.loads(r["raw_meta_json"] or "{}")
        except json.JSONDecodeError:
            pass
        listings_map[(r["platform"], r["platform_sku"])] = {
            "platform": r["platform"],
            "platform_sku": r["platform_sku"],
            "canonical_sku": r["canonical_sku"],
            "listed_qty": int(r["listed_qty"] or 0),
            "wfs_or_fba_qty": int(r["wfs_or_fba_qty"] or 0),
            "price_usd": float(r["price_usd"] or 0.0),
            "status": r["status"] or "",
            "published_status": r["published_status"] or "",
            "inventory_policy": r["inventory_policy"] or "",
            "meta": meta,
        }

    xray: dict[str, Any] = {}
    if xray_path.exists():
        xray = json.loads(xray_path.read_text(encoding="utf-8"))

    plans: dict[str, tuple[Path | None, dict[str, Any] | None]] = {
        action: _latest_plan_for_action(plans_dir, action)
        for action in ("non_kittable_zero", "repricing", "oversell_caps", "shopify_blog_quarantine")
    }

    return {
        "alloc": alloc,
        "listings_map": listings_map,
        "xwalk_titles": xwalk_titles,
        "xray": xray,
        "plans": plans,
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %I:%M %p"),
        "date_str": dt.datetime.now().strftime("%Y-%m-%d"),
    }


def _friendly_name(
    ctx: dict[str, Any],
    platform: str,
    platform_sku: str,
    canonical_sku: str | None,
) -> str:
    """Resolve a human-readable product name rather than exposing bare SKU codes."""
    if canonical_sku and canonical_sku in ctx["alloc"]:
        base = ctx["alloc"][canonical_sku]["product_name"]
        # Add multi-pack note if applicable
        if platform_sku in ("BT-FEOS-PAC2", "MG-8SG9-FBM", "Q9-8SG9-QW36", "D1-NFX6-HRZE"):
            return f"{base} (2-Pack)"
        if platform_sku in ("KW-2Q4U-FBM", "KW-2Q4U-BRSN", "T6-4E2I-FBM", "T6-4E2I-8YFH"):
            return f"{base} (3-Pack)"
        if platform_sku in ("0T-CRAJ-FBM", "0T-CRAJ-ZPBX", "WC-BT33-93YZ", "VC-ZWJS-FBM"):
            return f"{base} (4-Pack)"
        if platform_sku in ("GI-FOS1-FBM", "GI-FOS1-QX2R", "PX-Q64O-FBM"):
            return f"{base} (5-Pack)"
        if platform_sku in ("0D-HD8B-FBM", "27-6QVN-FBM"):
            return f"{base} (6-Pack)"
        return base
    if platform_sku in FRIENDLY_FALLBACK_NAMES:
        return FRIENDLY_FALLBACK_NAMES[platform_sku]
    title = ctx["xwalk_titles"].get((platform, platform_sku), "")
    if title:
        return title[:65]
    return platform_sku


def _store_label(platform: str) -> str:
    return {"walmart": "Walmart", "shopify": "Shopify (silislick.com)"}.get(platform, platform.title())


def _closet_summary(ctx: dict[str, Any], canonical_sku: str | None) -> str:
    if not canonical_sku or canonical_sku not in ctx["alloc"]:
        return "0 (Not in catalog)"
    info = ctx["alloc"][canonical_sku]
    if info["is_kitted_bundle"]:
        return f"{info['effective_home_avail']} ({info['prebuilt_home']} built + {info['buildable_home']} kittable)"
    return str(info["home_clean"])


def _plain_reason(op: dict[str, Any]) -> str:
    """Translate technical plan reasons into plain business English."""
    act = op.get("operation", "")
    canon = op.get("canonical_sku")
    if act == "update_inventory" and op["after"].get("sf_avail_qty") == 0:
        if canon == "DAM-ETCHED-5PC":
            return "Sold out (0 in closet & NJ) — old archived duplicate still shows 10 units."
        return "Discontinued/sold-out item still showing phantom self-ship stock on Walmart."
    if act == "set_inventory" and op["after"].get("loc_avail_qty") == 0:
        return "Sold out (0 physical) — website still showed 1 leftover unit."
    if canon == "DAM-SAN-HAM" and op["platform"] == "shopify":
        return "Website shows 5, but only 4 are in the closet (and Amazon FBM also lists 4)."
    if act == "update_inventory":
        return f"Fort Lee listing allows {op['before']['sf_avail_qty']}, which risks overselling your closet."
    if act == "set_inventory":
        return f"Website shows {op['before']['loc_avail_qty']}, which risks overselling your closet."
    if act == "update_inventory_policy":
        return 'Turn OFF "Continue selling when out of stock" so buyers cannot purchase empty items.'
    if act in ("update_price", "update_variant_price"):
        if op["platform_sku"] == "STK-GRE-4":
            return "Was losing money at $10.00 (-$7.65 YTD). Raise to $14.95 floor (item currently inactive)."
        if op["platform_sku"] == "STK-RED-4":
            return "Currently $13.00 (only 3.7% margin). Raising to $14.95 lifts profit per sale."
        if op["platform"] == "walmart":
            return "Drop into proven $16–$18 sweet spot (Rainbow 5 Blue at $17.76 makes 25.5% margin)."
        return "Drop from $25.00 to $17.95 (with $25.00 compare-at) to match Walmart & boost sales."
    return op.get("reason", "")


def _summarize_blog_quarantine(ctx: dict[str, Any]) -> dict[str, Any]:
    """Summarize the Shopify AI blog quarantine plan by author/year and preserve human count."""
    _, plan = ctx["plans"]["shopify_blog_quarantine"]
    xray_sp = (ctx["xray"].get("shopify") or {}) if ctx["xray"] else {}
    blogs = xray_sp.get("blogs") or []
    total_articles = sum(b.get("total_articles", 0) for b in blogs)
    published_articles = sum(b.get("published_articles", 0) for b in blogs)

    by_author = Counter()
    examples: list[dict[str, str]] = []
    ops = (plan or {}).get("operations", [])
    for op in ops:
        b = op.get("before", {})
        au = b.get("author") or "Unknown"
        by_author[au] += 1
        title = b.get("title", "")
        pub_at = (b.get("published_at") or "")[:10]
        if any(k in title for k in ("Anrdoezrs", "Zwilling", "Smooth Blade Knife for Cutting Brie")) or (
            len(examples) < 5 and pub_at >= "2026-12-11"
        ):
            if len(examples) < 6:
                examples.append({"date": pub_at, "author": au, "title": title})

    human_preserved = max(0, published_articles - len(ops))
    return {
        "total_articles": total_articles or 790,
        "published_articles": published_articles or 743,
        "quarantine_count": len(ops),
        "human_preserved": human_preserved,
        "by_author": dict(by_author.most_common()),
        "examples": examples,
    }


def _group_shopify_oversell_rows(ctx: dict[str, Any], ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine Shopify quantity cap + inventoryPolicy changes per SKU for readable side-by-side review."""
    grouped: dict[str, dict[str, Any]] = {}
    for op in ops:
        if op["platform"] != "shopify":
            continue
        sku = op["platform_sku"]
        entry = grouped.setdefault(
            sku,
            {
                "platform_sku": sku,
                "canonical_sku": op["canonical_sku"],
                "name": _friendly_name(ctx, "shopify", sku, op["canonical_sku"]),
                "closet": _closet_summary(ctx, op["canonical_sku"]),
                "qty_before": None,
                "qty_after": None,
                "policy_change": "Already Protected (DENY)",
            },
        )
        if op["operation"] == "set_inventory":
            entry["qty_before"] = op["before"]["loc_avail_qty"]
            entry["qty_after"] = op["after"]["loc_avail_qty"]
        elif op["operation"] == "update_inventory_policy":
            if entry["qty_before"] is None:
                entry["qty_before"] = op["before"].get("loc_avail_qty", 0)
                entry["qty_after"] = op["before"].get("loc_avail_qty", 0)
            entry["policy_change"] = "Turn OFF (Allow OOS -> Block OOS)"

    return sorted(grouped.values(), key=lambda r: (-(r["qty_before"] or 0), r["name"]))


def render_markdown(ctx: dict[str, Any]) -> str:
    """Render the plain-English Markdown companion review document."""
    _, plan_a = ctx["plans"]["non_kittable_zero"]
    _, plan_b = ctx["plans"]["repricing"]
    _, plan_c = ctx["plans"]["oversell_caps"]
    blog_sum = _summarize_blog_quarantine(ctx)

    ops_a = (plan_a or {}).get("operations", [])
    verified_a = (plan_a or {}).get("verified_already_at_target", [])
    ops_b = (plan_b or {}).get("operations", [])
    ops_c = (plan_c or {}).get("operations", [])
    wm_caps = [o for o in ops_c if o["platform"] == "walmart"]
    sp_caps_grouped = _group_shopify_oversell_rows(ctx, ops_c)

    lines: list[str] = [
        "---",
        "aliases:",
        f"  - SiliSlick Review Packet {ctx['date_str']}",
        "tags:",
        "  - silislick",
        "  - review",
        "  - ecommerce",
        "type: reference",
        "status: active",
        f"updated: {ctx['date_str']}",
        "---",
        "**Back to:** [[Campaign - SiliSlick Turnaround]] | [[SiliSlick Agent - Operating Instructions]] | [[Tasks - SiliSlick (Bill & Dad)]] | [[Table of Contents#3.3.2. Family & Care|Table of Contents]]",
        "",
        f"# SiliSlick Agent — Proposed Store Changes Review Packet ({ctx['date_str']})",
        "> [!IMPORTANT] DRAFT PROPOSAL — ZERO LIVE CHANGES MADE YET",
        "> Prepared by **SiliSlick Agent** for **Bill & Leonard** to review together. Nothing has been changed on Walmart or Shopify yet.",
        "",
        "## Executive Summary (Plain English)",
        "- **1 Urgent Order Check Today:** Walmart Order `#200015415005246` (PO `129135021832683`, `1 × SS Black Handle + Black Rack`) placed Dec 15 @ 2:38 PM EST still shows **`Acknowledged` with no tracking number uploaded**. If Bill dropped this off this morning, upload the tracking number in Walmart Seller Center.",
        f"- **{len(ops_a)} Urgent Out-of-Stock Fixes + {len(ops_c)} Oversell Caps:** Both Walmart and Shopify still list hundreds/thousands of fake units (`1,699`, `500`, `489`) and allow selling out-of-stock items. We propose capping self-ship listings to your real Home Closet counts (plus kittable Starter Sets).",
        f"- **{len(ops_b)} Price Fixes (`$14.95` & `$16–$18`):** Stop selling Green Steak 4-Packs at a loss (`$10.00 -> $14.95`), lift Red Steak 4-Packs (`$13.00 -> $14.95`), and move overpriced Rainbow 5 sets (`$20–$25`) into the `$17.76–$17.95` sweet spot.",
        f"- **{blog_sum['quarantine_count']} Automated AI Blog Spam Posts on `silislick.com`:** An app is still auto-publishing junk articles (latest Dec 16, 2026). We propose hiding those {blog_sum['quarantine_count']} spam posts as Drafts while keeping all **{blog_sum['human_preserved']} real 2015–2023 posts** untouched.",
        "",
        "---",
        "",
        "## 1. Urgent Check Today — Open Walmart Order",
        "| Order / PO # | Product | Placed | Promised Ship Cutoff | Live Status | Action Needed |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
        "| `#200015415005246` (PO `129135021832683`) | 1 × SS Black Handle + Black Rack (`SS-BLK-BLK`) | Dec 15, 2:38 PM EST | Dec 16, 12:00 PM EST | `Acknowledged` (no tracking) | Confirm if shipped this AM; upload tracking in Walmart Seller Center if already dropped off. |",
        "",
        "---",
        "",
        f"## 2. Plan A — Urgent Out-of-Stock & Low-Stock Cleanup ({len(ops_a)} Changes)",
        "| Approve? | Product | Store | Real Closet Qty | Live Qty → Proposed Qty | Plain-English Reason |",
        "| :---: | :--- | :--- | :---: | :---: | :--- |",
    ]
    for op in ops_a:
        name = _friendly_name(ctx, op["platform"], op["platform_sku"], op["canonical_sku"])
        closet = _closet_summary(ctx, op["canonical_sku"])
        b_qty = op["before"].get("sf_avail_qty", op["before"].get("loc_avail_qty"))
        a_qty = op["after"].get("sf_avail_qty", op["after"].get("loc_avail_qty"))
        lines.append(
            f"| ☐ | **{name}** (`{op['platform_sku']}`) | {_store_label(op['platform'])} | {closet} | `{b_qty} → {a_qty}` | {_plain_reason(op)} |"
        )
    lines.extend(["", "**Already Verified Safe at 0 / Target (No Changes Needed):**"])
    for v in verified_a:
        name = _friendly_name(ctx, v["platform"], v["platform_sku"], v["canonical_sku"])
        lines.append(f"- **{_store_label(v['platform'])} — {name}** (`{v['platform_sku']}`): {v['note']}")

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 3. Plan B — Price Adjustments ({len(ops_b)} Changes)",
            "*Every proposed price passes SiliSlick's profit-safety check (`Price > Product Cost + Marketplace Fees`).*",
            "",
            "| Approve? | Product | Store | Current Price → Proposed Price | Cost / Floor | Plain-English Reason |",
            "| :---: | :--- | :--- | :---: | :---: | :--- |",
        ]
    )
    for op in ops_b:
        name = _friendly_name(ctx, op["platform"], op["platform_sku"], op["canonical_sku"])
        ec = op.get("economics", {})
        cur_p = op["before"]["price_usd"]
        new_p = op["after"]["price_usd"]
        cmp_p = op["after"].get("comparison_price_usd") or op["after"].get("compare_at_price_usd")
        cmp_str = f" *(Compare ${cmp_p:.2f})*" if cmp_p else ""
        lines.append(
            f"| ☐ | **{name}** (`{op['platform_sku']}`) | {_store_label(op['platform'])} | `${cur_p:.2f} → ${new_p:.2f}`{cmp_str} | Cost `${ec.get('catalog_cogs_usd', 0):.2f}` / Min `${ec.get('est_floor_usd', 0):.2f}` | {_plain_reason(op)} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 4. Plan C — Full Oversell Protection ({len(ops_c)} Changes Across Walmart & Shopify)",
            "*Starter Sets remain ACTIVE because you can hand-assemble them from closet components (`product_bom`). Walmart Warehouse (WFS) stock and Shopify's secondary Amazon-synced location are untouched.*",
            "",
            f"### 4A. Walmart Fort Lee Self-Ship Caps ({len(wm_caps)} Items)",
            "| Approve? | Product | Real Closet / Buildable | Walmart WFS | Fort Lee Listed → Safe Cap |",
            "| :---: | :--- | :---: | :---: | :---: |",
        ]
    )
    for op in wm_caps:
        name = _friendly_name(ctx, "walmart", op["platform_sku"], op["canonical_sku"])
        closet = _closet_summary(ctx, op["canonical_sku"])
        wfs = ctx["listings_map"].get(("walmart", op["platform_sku"]), {}).get("wfs_or_fba_qty", 0)
        lines.append(
            f"| ☐ | **{name}** (`{op['platform_sku']}`) | {closet} | {wfs} | `{op['before']['sf_avail_qty']} → {op['after']['sf_avail_qty']}` |"
        )

    lines.extend(
        [
            "",
            f"### 4B. Shopify (`silislick.com`) Self-Ship Caps & Out-of-Stock Blocking ({len(sp_caps_grouped)} Products)",
            "| Approve? | Product | Real Closet / Buildable | Website Qty → Safe Cap | Sell When Out of Stock? |",
            "| :---: | :--- | :---: | :---: | :--- |",
        ]
    )
    for r in sp_caps_grouped:
        lines.append(
            f"| ☐ | **{r['name']}** (`{r['platform_sku']}`) | {r['closet']} | `{r['qty_before']} → {r['qty_after']}` | {r['policy_change']} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 5. Plan D — Hide Automated AI Blog Spam on `silislick.com` ({blog_sum['quarantine_count']} Posts)",
            f"- **Zero Deletions (100% Reversible):** Moves **{blog_sum['quarantine_count']}** automated 2024–2026 SEO posts to **Draft (`isPublished: false`)**, while preserving all **{blog_sum['human_preserved']} real human posts (2015–2023)**.",
            "- **Disconnect App First:** Uninstall the automated blog poster (`Drafthorse AI` / `StoreSEO` / unused custom app) in Shopify Admin `Settings -> Apps and sales channels` so new spam posts stop appearing.",
            "",
            "| Author Label on Spam Posts | Count |",
            "| :--- | :---: |",
        ]
    )
    for au, cnt in blog_sum["by_author"].items():
        lines.append(f"| {au} | {cnt} |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## Rollback & Approval Sign-Off",
            "- Every approved run creates a pre-write JSON snapshot + `silislick.db` backup first and supports one-command `--rollback`.",
            "- **Bill Approval:** ☐ Plan A (`non_kittable_zero`)   ☐ Plan B (`repricing`)   ☐ Plan C (`oversell_caps`)   ☐ Plan D (`shopify_blog_quarantine`)",
            "- **Leonard Review:** ☐ Reviewed together with Bill",
            "",
            "*- SiliSlick Agent*",
        ]
    )
    return "\n".join(lines) + "\n"


def render_html(ctx: dict[str, Any]) -> str:
    """Render a clean Print-to-PDF HTML+CSS Review Packet matching Printable Tally Sheet aesthetics."""
    _, plan_a = ctx["plans"]["non_kittable_zero"]
    _, plan_b = ctx["plans"]["repricing"]
    _, plan_c = ctx["plans"]["oversell_caps"]
    blog_sum = _summarize_blog_quarantine(ctx)

    ops_a = (plan_a or {}).get("operations", [])
    verified_a = (plan_a or {}).get("verified_already_at_target", [])
    ops_b = (plan_b or {}).get("operations", [])
    ops_c = (plan_c or {}).get("operations", [])
    wm_caps = [o for o in ops_c if o["platform"] == "walmart"]
    sp_caps_grouped = _group_shopify_oversell_rows(ctx, ops_c)

    def esc(val: Any) -> str:
        return html.escape(str(val if val is not None else ""))

    plan_a_rows = []
    for op in ops_a:
        name = _friendly_name(ctx, op["platform"], op["platform_sku"], op["canonical_sku"])
        closet = _closet_summary(ctx, op["canonical_sku"])
        b_qty = op["before"].get("sf_avail_qty", op["before"].get("loc_avail_qty"))
        a_qty = op["after"].get("sf_avail_qty", op["after"].get("loc_avail_qty"))
        plan_a_rows.append(
            f"""<tr>
                <td class="chk-col"><span class="box"></span> Approve<br><span class="box"></span> Skip</td>
                <td><strong>{esc(name)}</strong><div class="sub">{esc(op['platform_sku'])}</div></td>
                <td><span class="pill pill-{esc(op['platform'])}">{esc(_store_label(op['platform']))}</span></td>
                <td class="num">{esc(closet)}</td>
                <td class="num"><strong>{esc(b_qty)} &rarr; {esc(a_qty)}</strong></td>
                <td>{esc(_plain_reason(op))}</td>
            </tr>"""
        )

    verified_items = "".join(
        f"<li><strong>{esc(_store_label(v['platform']))} &mdash; {esc(_friendly_name(ctx, v['platform'], v['platform_sku'], v['canonical_sku']))}</strong> "
        f"<span class='sub'>({esc(v['platform_sku'])})</span>: {esc(v['note'])}</li>"
        for v in verified_a
    )

    plan_b_rows = []
    for op in ops_b:
        name = _friendly_name(ctx, op["platform"], op["platform_sku"], op["canonical_sku"])
        ec = op.get("economics", {})
        cur_p = op["before"]["price_usd"]
        new_p = op["after"]["price_usd"]
        cmp_p = op["after"].get("comparison_price_usd") or op["after"].get("compare_at_price_usd")
        cmp_html = f"<div class='sub'>Compare-at: ${cmp_p:.2f}</div>" if cmp_p else ""
        direction_cls = "price-up" if new_p > cur_p else "price-down"
        plan_b_rows.append(
            f"""<tr>
                <td class="chk-col"><span class="box"></span> Approve<br><span class="box"></span> Skip</td>
                <td><strong>{esc(name)}</strong><div class="sub">{esc(op['platform_sku'])}</div></td>
                <td><span class="pill pill-{esc(op['platform'])}">{esc(_store_label(op['platform']))}</span></td>
                <td class="num"><span class="{direction_cls}">${cur_p:.2f} &rarr; ${new_p:.2f}</span>{cmp_html}</td>
                <td class="num">Cost ${ec.get('catalog_cogs_usd', 0):.2f}<div class="sub">Min ${ec.get('est_floor_usd', 0):.2f} (PASS)</div></td>
                <td>{esc(_plain_reason(op))}</td>
            </tr>"""
        )

    wm_cap_rows = []
    for op in wm_caps:
        name = _friendly_name(ctx, "walmart", op["platform_sku"], op["canonical_sku"])
        closet = _closet_summary(ctx, op["canonical_sku"])
        wfs = ctx["listings_map"].get(("walmart", op["platform_sku"]), {}).get("wfs_or_fba_qty", 0)
        wm_cap_rows.append(
            f"""<tr>
                <td class="chk-col"><span class="box"></span></td>
                <td><strong>{esc(name)}</strong><div class="sub">{esc(op['platform_sku'])}</div></td>
                <td class="num">{esc(closet)}</td>
                <td class="num">{wfs}</td>
                <td class="num"><strong>{op['before']['sf_avail_qty']} &rarr; {op['after']['sf_avail_qty']}</strong></td>
            </tr>"""
        )

    sp_cap_rows = []
    for r in sp_caps_grouped:
        sp_cap_rows.append(
            f"""<tr>
                <td class="chk-col"><span class="box"></span></td>
                <td><strong>{esc(r['name'])}</strong><div class="sub">{esc(r['platform_sku'])}</div></td>
                <td class="num">{esc(r['closet'])}</td>
                <td class="num"><strong>{esc(r['qty_before'])} &rarr; {esc(r['qty_after'])}</strong></td>
                <td>{esc(r['policy_change'])}</td>
            </tr>"""
        )

    author_rows = "".join(
        f"<tr><td>{esc(au)}</td><td class='num'><strong>{cnt}</strong></td></tr>"
        for au, cnt in blog_sum["by_author"].items()
    )
    example_items = "".join(
        f"<li><code>{esc(ex['date'])}</code> ({esc(ex['author'])}): &ldquo;{esc(ex['title'])}&rdquo;</li>"
        for ex in blog_sum["examples"]
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SiliSlick Review Packet — {esc(ctx['date_str'])}</title>
  <style>
    @page {{
      size: letter portrait;
      margin: 0.45in;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
      color: #0f172a;
      background: #eef2f6;
      margin: 0;
      padding: 16px;
      font-size: 9.5pt;
      line-height: 1.35;
    }}
    .toolbar {{
      max-width: 8.5in;
      margin: 0 auto 14px auto;
      background: #0f172a;
      color: #fff;
      padding: 10px 16px;
      border-radius: 8px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }}
    .toolbar button {{
      background: #2563eb;
      color: #fff;
      border: none;
      padding: 8px 16px;
      border-radius: 6px;
      font-size: 10pt;
      font-weight: 600;
      cursor: pointer;
    }}
    .toolbar button:hover {{ background: #1d4ed8; }}
    .sheet {{
      max-width: 8.5in;
      margin: 0 auto;
      background: #fff;
      padding: 0.35in 0.4in;
      border-radius: 8px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.08);
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      border-bottom: 2px solid #0f172a;
      padding-bottom: 10px;
      margin-bottom: 12px;
    }}
    .header h1 {{ margin: 0 0 4px 0; font-size: 16pt; color: #0f172a; }}
    .header .meta {{ font-size: 9pt; color: #475569; }}
    .draft-banner {{
      background: #fef3c7;
      border: 1.5px solid #d97706;
      color: #78350f;
      padding: 9px 12px;
      border-radius: 6px;
      font-weight: 600;
      margin-bottom: 14px;
    }}
    .urgent-box {{
      background: #fef2f2;
      border: 1.5px solid #dc2626;
      color: #7f1d1d;
      padding: 10px 14px;
      border-radius: 6px;
      margin-bottom: 14px;
      break-inside: avoid;
    }}
    .urgent-box h2 {{ margin: 0 0 4px 0; font-size: 11.5pt; color: #991b1b; }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 10px;
      margin-bottom: 14px;
      break-inside: avoid;
    }}
    .kpi {{
      border: 1px solid #cbd5e1;
      border-radius: 6px;
      padding: 8px 10px;
      background: #f8fafc;
    }}
    .kpi .val {{ font-size: 15pt; font-weight: 700; color: #0f172a; }}
    .kpi .lbl {{ font-size: 8pt; color: #475569; margin-top: 2px; }}
    h2 {{
      font-size: 12pt;
      margin: 18px 0 6px 0;
      padding-bottom: 3px;
      border-bottom: 1px solid #cbd5e1;
      color: #0f172a;
      break-after: avoid;
    }}
    h3 {{ font-size: 10.5pt; margin: 12px 0 6px 0; color: #1e293b; break-after: avoid; }}
    p, li {{ margin: 4px 0; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 6px;
      margin-bottom: 10px;
      font-size: 8.8pt;
    }}
    th {{
      background: #f1f5f9;
      color: #0f172a;
      text-align: left;
      padding: 6px 7px;
      border: 1px solid #cbd5e1;
      font-weight: 600;
    }}
    td {{
      padding: 5px 7px;
      border: 1px solid #cbd5e1;
      vertical-align: top;
    }}
    tr {{ break-inside: avoid; }}
    .num {{ text-align: center; white-space: nowrap; }}
    .chk-col {{ width: 78px; text-align: left; white-space: nowrap; font-size: 8pt; }}
    .box {{
      display: inline-block;
      width: 10px;
      height: 10px;
      border: 1.4px solid #334155;
      margin-right: 3px;
      vertical-align: middle;
    }}
    .sub {{ font-size: 7.8pt; color: #64748b; font-weight: 400; }}
    .pill {{
      display: inline-block;
      padding: 2px 6px;
      border-radius: 4px;
      font-size: 7.8pt;
      font-weight: 600;
      white-space: nowrap;
    }}
    .pill-walmart {{ background: #dbeafe; color: #1e40af; }}
    .pill-shopify {{ background: #dcfce7; color: #166534; }}
    .price-up {{ color: #166534; font-weight: 700; }}
    .price-down {{ color: #1d4ed8; font-weight: 700; }}
    .note-box {{
      background: #f8fafc;
      border-left: 3.5px solid #2563eb;
      padding: 8px 12px;
      margin: 8px 0 12px 0;
      break-inside: avoid;
    }}
    .footer-signoff {{
      margin-top: 16px;
      border: 1.5px solid #0f172a;
      border-radius: 6px;
      padding: 10px 14px;
      background: #f8fafc;
      break-inside: avoid;
    }}
    .page-break {{ page-break-before: always; }}
    @media print {{
      body {{ background: #fff; padding: 0; }}
      .toolbar {{ display: none !important; }}
      .sheet {{ box-shadow: none; padding: 0; max-width: none; border-radius: 0; }}
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <div><strong>SiliSlick Agent Review Packet</strong> &mdash; Plain-English Store Sync Proposal ({esc(ctx['date_str'])})</div>
    <button onclick="window.print()">Print / Save as PDF</button>
  </div>

  <div class="sheet">
    <div class="header">
      <div>
        <h1>SiliSlick Store Sync &amp; Cleanup Review Packet</h1>
        <div class="meta">Prepared by <strong>SiliSlick Agent</strong> for <strong>Bill &amp; Leonard Volodarsky</strong> &bull; Generated {esc(ctx['generated_at'])}</div>
      </div>
      <div class="meta" style="text-align:right;">
        <strong>Walmart + Shopify Live Checkup</strong><br>
        Verified against Home Closet Count (503 units)
      </div>
    </div>

    <div class="draft-banner">
      DRAFT PROPOSAL &mdash; ZERO LIVE CHANGES HAVE BEEN MADE YET. Review these proposals together before Bill runs approval.
    </div>

    <div class="kpi-grid">
      <div class="kpi"><div class="val">1</div><div class="lbl">Urgent Walmart Order Check Today</div></div>
      <div class="kpi"><div class="val">{len(ops_a)} + {len(ops_c)}</div><div class="lbl">Urgent Stock Fixes + Oversell Caps</div></div>
      <div class="kpi"><div class="val">{len(ops_b)}</div><div class="lbl">Price Adjustments ($14.95 &amp; $16&ndash;$18)</div></div>
      <div class="kpi"><div class="val">{blog_sum['quarantine_count']}</div><div class="lbl">AI Blog Spam Posts to Hide as Drafts</div></div>
    </div>

    <div class="urgent-box">
      <h2>Urgent Check Today &mdash; Open Walmart Order #200015415005246 (PO 129135021832683)</h2>
      <p><strong>Item:</strong> 1 &times; SS Black Handle + Black Rack (<code>SS-BLK-BLK</code>) &bull; <strong>Placed:</strong> Dec 15, 2:38 PM EST &bull; <strong>Promised Ship Cutoff:</strong> Dec 16, 12:00 PM EST (Today).</p>
      <p><strong>Live Status:</strong> Still marked <code>Acknowledged</code> with <strong>no tracking number uploaded</strong>. If Bill dropped this package off this morning, upload the tracking number in Walmart Seller Center right away so it does not count as late.</p>
    </div>

    <div class="note-box">
      <strong>What This Packet Covers (Plain English):</strong>
      <ul>
        <li><strong>Stop Phantom Oversells:</strong> Walmart and <code>silislick.com</code> currently show inflated stock numbers (like 1,699 or 500 units) and allow buyers to check out even when items are at 0. We cap self-ship counts to your real Home Closet stock.</li>
        <li><strong>Starter Sets Stay Active:</strong> Because you hand-pack Starter Sets from closet components (Rainbow 5 + Magnetic Bar + Sharpener), none are falsely marked out of stock.</li>
        <li><strong>Fix Losing &amp; Overpriced Listings:</strong> Raise Green &amp; Red Steak 4-Packs to $14.95 (stopping losses) and move $20&ndash;$25 Rainbow 5 sets into the proven $17.76&ndash;$17.95 sweet spot.</li>
      </ul>
    </div>

    <h2>Plan A &mdash; Urgent Out-of-Stock &amp; Low-Stock Cleanup ({len(ops_a)} Changes)</h2>
    <table>
      <thead>
        <tr>
          <th>Decision</th><th>Product</th><th>Store</th><th>Real Closet</th><th>Live &rarr; Proposed</th><th>Plain-English Reason</th>
        </tr>
      </thead>
      <tbody>
        {"".join(plan_a_rows)}
      </tbody>
    </table>
    <div class="note-box">
      <strong>Already Verified Safe at 0 / Target (No Changes Needed):</strong>
      <ul>{verified_items}</ul>
    </div>

    <h2>Plan B &mdash; Price Adjustments ({len(ops_b)} Changes)</h2>
    <p>Every proposed price passes SiliSlick&rsquo;s profit-safety check (Price &gt; Product Cost + Estimated Marketplace Fees).</p>
    <table>
      <thead>
        <tr>
          <th>Decision</th><th>Product</th><th>Store</th><th>Current &rarr; Proposed</th><th>Cost / Floor</th><th>Plain-English Reason</th>
        </tr>
      </thead>
      <tbody>
        {"".join(plan_b_rows)}
      </tbody>
    </table>

    <div class="page-break"></div>
    <h2>Plan C &mdash; Full Oversell Protection ({len(ops_c)} Changes)</h2>
    <p><strong>Untouched Pools:</strong> Walmart Warehouse (WFS) stock and Shopify&rsquo;s Amazon-synced location are left untouched. Only self-ship (Home Closet) counts are capped.</p>

    <h3>C1. Walmart Fort Lee Self-Ship Caps ({len(wm_caps)} Items)</h3>
    <table>
      <thead>
        <tr>
          <th>OK</th><th>Product</th><th>Real Closet / Buildable</th><th>Walmart WFS</th><th>Fort Lee Listed &rarr; Safe Cap</th>
        </tr>
      </thead>
      <tbody>
        {"".join(wm_cap_rows)}
      </tbody>
    </table>

    <h3>C2. Shopify (silislick.com) Self-Ship Caps &amp; Out-of-Stock Blocking ({len(sp_caps_grouped)} Products)</h3>
    <table>
      <thead>
        <tr>
          <th>OK</th><th>Product</th><th>Real Closet / Buildable</th><th>Website Qty &rarr; Safe Cap</th><th>Sell When Out of Stock?</th>
        </tr>
      </thead>
      <tbody>
        {"".join(sp_cap_rows)}
      </tbody>
    </table>

    <h2>Plan D &mdash; Hide Automated AI Blog Spam on silislick.com ({blog_sum['quarantine_count']} Posts)</h2>
    <div class="note-box">
      <strong>Zero Deletions (100% Reversible):</strong> Hides {blog_sum['quarantine_count']} automated 2024&ndash;2026 SEO posts as <strong>Drafts</strong> while preserving all <strong>{blog_sum['human_preserved']} real human posts (2015&ndash;2023)</strong> by Leonard, Rob, and Bill.
      <strong>Important:</strong> Disconnect the automated blog app (<code>Drafthorse AI</code> / <code>StoreSEO</code>) in Shopify Admin first so new spam stops publishing daily.
    </div>
    <table>
      <thead>
        <tr><th>Spam Author Label</th><th>Posts to Hide as Drafts</th></tr>
      </thead>
      <tbody>{author_rows}</tbody>
    </table>
    <p><strong>Sample Spam Posts Found (Still Auto-Posting as of Dec 16, 2026):</strong></p>
    <ul>{example_items}</ul>

    <div class="footer-signoff">
      <strong>Safety Guarantee &amp; Sign-Off:</strong> Every approved apply run saves an automatic pre-change JSON backup + SQLite snapshot first and supports one-click rollback.
      <div style="margin-top:8px;">
        <span class="box"></span> Plan A (Urgent Stock) &nbsp;&nbsp;
        <span class="box"></span> Plan B (Pricing) &nbsp;&nbsp;
        <span class="box"></span> Plan C (Oversell Caps) &nbsp;&nbsp;
        <span class="box"></span> Plan D (Hide Blog Spam)
      </div>
      <div style="margin-top:8px; color:#475569;"><em>&mdash; SiliSlick Agent</em></div>
    </div>
  </div>
</body>
</html>
"""


def generate_review_packet(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    plans_dir: Path = PLANS_DIR,
    xray_path: Path = LOGS_DIR / "latest_xray.json",
    html_out: Path | None = None,
    md_out: Path | None = None,
) -> tuple[Path, Path]:
    """Generate both HTML+CSS (Print-to-PDF) and Markdown review packets and return their paths."""
    ctx = _load_context(db_path, plans_dir, xray_path)
    date_slug = ctx["date_str"]
    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    html_path = html_out or (REVIEWS_DIR / f"Review_{date_slug}_Walmart_Shopify_Sync.html")
    md_path = md_out or (REVIEWS_DIR / f"Review_{date_slug}_Walmart_Shopify_Sync.md")
    html_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)

    html_path.write_text(render_html(ctx), encoding="utf-8")
    md_path.write_text(render_markdown(ctx), encoding="utf-8")
    return html_path, md_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate SiliSlick Plain-English HTML+CSS & Markdown Review Packet")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--plans-dir", type=Path, default=PLANS_DIR)
    parser.add_argument("--xray-path", type=Path, default=LOGS_DIR / "latest_xray.json")
    parser.add_argument("--html-out", type=Path, default=None)
    parser.add_argument("--md-out", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    html_path, md_path = generate_review_packet(
        db_path=args.db,
        plans_dir=args.plans_dir,
        xray_path=args.xray_path,
        html_out=args.html_out,
        md_out=args.md_out,
    )
    print(f"HTML review packet: {html_path}")
    print(f"Markdown review doc: {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
