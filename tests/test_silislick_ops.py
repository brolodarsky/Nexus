"""Unit and guardrail tests for SiliSlick API clients, X-Ray ledger sync, and HITL dry-run engine."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from silislick import ops_db, silislick_ledger, silislick_review, silislick_sync, silislick_xray
from silislick.clients.common import ChannelAuthError, execute_with_resilience
from silislick.clients.shopify import ShopifyClient
from silislick.clients.walmart import WalmartClient


def _seed_temp_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "test_silislick.db"
    with silislick_ledger.connect_db(db_path) as conn:
        silislick_ledger.ensure_schema(conn)
        silislick_ledger.seed_products_and_physical_pools(conn)
        ops_db.ensure_ops_schema(conn)
    return db_path


def _write_dummy_env(tmp_path: Path) -> Path:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                "WALMART_CLIENT_ID=dummy_wm_id",
                "WALMART_CLIENT_SECRET=dummy_wm_secret",
                "SHOPIFY_STORE_DOMAIN=silislick.myshopify.com",
                "SHOPIFY_CLIENT_ID=dummy_sp_id",
                "SHOPIFY_CLIENT_SECRET=dummy_sp_secret",
                "SP_API_CLIENT_ID=dummy_spapi_id",
                "SP_API_CLIENT_SECRET=dummy_spapi_secret",
                "SP_API_REFRESH_TOKEN=",
            ]
        ),
        encoding="utf-8",
    )
    return env_path


def test_allocation_excludes_quarantine_and_nj_and_computes_bom(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)
    # Add uninspected return into quarantine; it must NOT inflate sellable home availability
    silislick_ledger.cmd_log_return(
        db_path,
        canonical_sku="DAM-SAN-HAM",
        qty=3,
        source="walmart",
        label_state="walmart_upc_relabeled",
        notes="test box",
        actor="Bill",
    )
    with silislick_ledger.connect_db(db_path) as conn:
        snap = ops_db.compute_allocation_snapshot(conn)

    # DAM-SAN-HAM has 4 clean home, 3 quarantined (excluded), 0 NJ
    assert snap["DAM-SAN-HAM"]["home_clean"] == 4
    assert snap["DAM-SAN-HAM"]["home_quarantine"] == 3
    assert snap["DAM-SAN-HAM"]["effective_home_avail"] == 4

    # STK-GRN-4 has 0 physical
    assert snap["STK-GRN-4"]["effective_home_avail"] == 0
    assert snap["DAM-ETCHED-5PC"]["effective_home_avail"] == 0

    # SS-BLK-BLK has 18 pre-built Home + 11 buildable (min of R5-BLK=11, MR-BLK-1=80, SHARP-BLK-1=30) = 29
    # NJ pre-built (100) must NOT leak into self-fulfilled effective_home_avail
    assert snap["SS-BLK-BLK"]["prebuilt_home"] == 18
    assert snap["SS-BLK-BLK"]["buildable_home"] == 11
    assert snap["SS-BLK-BLK"]["effective_home_avail"] == 29
    assert snap["SS-BLK-BLK"]["nj_clean"] == 100


def test_auth_circuit_breaker_refreshes_once_then_halts():
    calls = {"req": 0, "refresh": 0}

    def fake_request() -> httpx.Response:
        calls["req"] += 1
        return httpx.Response(401, text="Unauthorized")

    def fake_refresh() -> None:
        calls["refresh"] += 1

    with pytest.raises(ChannelAuthError):
        execute_with_resilience(fake_request, refresh_auth_fn=fake_refresh, service="TestSvc")

    assert calls["refresh"] == 1
    assert calls["req"] == 2


class _FakeWalmartClient:
    def __init__(self, *args, **kwargs):
        self.updated_inv = []
        self.updated_price = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def refresh_token(self):
        return "tok"

    def get_ship_nodes(self):
        return [{"shipNode": "10001024505", "status": "ACTIVE"}]

    def list_items(self, limit=50):
        return [
            {
                "sku": "ced_10479236292",
                "upc": "8526849984520",
                "productName": "Damascus Etched 5-Pc",
                "lifecycleStatus": "ARCHIVED",
                "publishedStatus": "UNPUBLISHED",
                "availability": "In_stock",
                "price": {"amount": 29.95},
                "wpid": "WP1",
                "itemId": "IT1",
            },
            {
                "sku": "STK-GRE-4",
                "upc": "680044620237",
                "productName": "STK Green 4",
                "lifecycleStatus": "RETIRED",
                "publishedStatus": "UNPUBLISHED",
                "availability": "Out_of_stock",
                "price": {"amount": 10.00},
                "wpid": "WP2",
                "itemId": "IT2",
            },
            {
                "sku": "RAIN5-RED",
                "upc": "8526849984766",
                "productName": "Rainbow 5 Red",
                "lifecycleStatus": "ACTIVE",
                "publishedStatus": "PUBLISHED",
                "availability": "In_stock",
                "price": {"amount": 20.00},
                "wpid": "WP3",
                "itemId": "IT3",
            },
        ]

    def list_inventories(self, limit=50):
        return [
            {"sku": "ced_10479236292", "nodes": [{"shipNode": "10001024505", "availToSellQty": {"amount": 10}, "inputQty": {"amount": 10}}]},
            {"sku": "RAIN5-RED", "nodes": [{"shipNode": "10001024505", "availToSellQty": {"amount": 489}, "inputQty": {"amount": 489}}]},
        ]

    def list_wfs_inventory(self, limit=200):
        return []

    def list_orders(self, *args, **kwargs):
        if kwargs.get("ship_node_type") == "WFSFulfilled":
            return []
        return [
            {
                "purchaseOrderId": "PO-OPEN-1",
                "orderDate": 1765900000000,
                "shipNode": {"type": "SellerFulfilled"},
                "shippingInfo": {"estimatedShipDate": 1765905000000},
                "orderLines": {
                    "orderLine": [
                        {
                            "item": {"sku": "SS-BLK-BLK"},
                            "orderLineQuantity": {"amount": 1},
                            "orderLineStatuses": {"orderLineStatus": [{"status": "Acknowledged"}]},
                            "charges": {"charge": [{"chargeType": "PRODUCT", "chargeAmount": {"amount": 22.0}}]},
                        }
                    ]
                },
            }
        ]

    def list_returns(self, *args, **kwargs):
        return []

    def update_inventory(self, sku, amount, ship_node=None):
        self.updated_inv.append((sku, amount, ship_node))
        return {"ok": True}

    def update_price(self, sku, amount_usd, comparison_price_usd=None):
        self.updated_price.append((sku, amount_usd, comparison_price_usd))
        return {"ok": True}


class _FakeShopifyClient:
    def __init__(self, *args, **kwargs):
        self.granted_scopes = ["write_products", "write_inventory", "write_content"]
        self.price_updates = []
        self.inv_updates = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def refresh_token(self):
        return "sptok"

    def get_shop_and_locations(self):
        return {"shop": {"myshopifyDomain": "silislick.myshopify.com", "primaryDomain": {"host": "www.silislick.com"}}, "locations": {"nodes": []}}

    def list_products(self):
        return [
            {
                "id": "gid://shopify/Product/1",
                "title": "Damascus Santoku Hammered",
                "handle": "dam-san-ham",
                "status": "ACTIVE",
                "productType": "Knives",
                "vendor": "SiliSlick",
                "totalInventory": 5,
                "variants": {
                    "nodes": [
                        {
                            "id": "gid://shopify/ProductVariant/11",
                            "sku": "XB-63AG-JXR4",
                            "barcode": "7143439783526",
                            "price": "79.00",
                            "compareAtPrice": "89.00",
                            "inventoryPolicy": "DENY",
                            "inventoryQuantity": 5,
                            "inventoryItem": {
                                "id": "gid://shopify/InventoryItem/111",
                                "tracked": True,
                                "inventoryLevels": {
                                    "nodes": [
                                        {
                                            "location": {"id": "gid://shopify/Location/3314692"},
                                            "quantities": [{"name": "available", "quantity": 5}],
                                        }
                                    ]
                                },
                            },
                        }
                    ]
                },
            },
            {
                "id": "gid://shopify/Product/2",
                "title": "Rainbow 5 Red",
                "handle": "r5-red",
                "status": "ACTIVE",
                "productType": "Knives",
                "vendor": "SiliSlick",
                "totalInventory": 1600,
                "variants": {
                    "nodes": [
                        {
                            "id": "gid://shopify/ProductVariant/22",
                            "sku": "P7-FHA8-YCXU",
                            "barcode": "8526849984766",
                            "price": "25.00",
                            "compareAtPrice": "25.00",
                            "inventoryPolicy": "DENY",
                            "inventoryQuantity": 1600,
                            "inventoryItem": {
                                "id": "gid://shopify/InventoryItem/222",
                                "tracked": True,
                                "inventoryLevels": {
                                    "nodes": [
                                        {
                                            "location": {"id": "gid://shopify/Location/3314692"},
                                            "quantities": [{"name": "available", "quantity": 1600}],
                                        }
                                    ]
                                },
                            },
                        }
                    ]
                },
            },
        ]

    def list_content_audit(self):
        return {
            "blogs": [
                {
                    "id": "gid://shopify/Blog/1",
                    "title": "Blog",
                    "handle": "news",
                    "articles": {
                        "nodes": [
                            {"id": "a1", "title": "2016 Human", "handle": "h1", "isPublished": True, "publishedAt": "2016-06-01T00:00:00Z", "author": {"name": "William V"}},
                            {"id": "a2", "title": "Anrdoezrs Spam", "handle": "s1", "isPublished": True, "publishedAt": "2024-11-28T02:00:01Z", "author": {"name": "SiliSlick stuff"}},
                        ]
                    },
                }
            ],
            "pages": [],
            "url_redirects": [],
            "webhooks": [],
            "warnings": [],
        }

    def list_orders(self, *args, **kwargs):
        raise silislick_xray.ChannelAPIError("PCD denied")

    def set_inventory_quantities(self, quantities, **kwargs):
        self.inv_updates.extend(quantities)
        return {"ok": True}

    def update_variant_prices(self, product_id, variants):
        self.price_updates.append((product_id, variants))
        return {"ok": True}


def test_xray_and_hitl_dry_run_guardrails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = _seed_temp_db(tmp_path)
    env_path = _write_dummy_env(tmp_path)
    plans_dir = tmp_path / "plans"
    backups_dir = tmp_path / "backups"
    monkeypatch.setattr(silislick_sync, "BACKUPS_DIR", backups_dir)

    with (
        patch.object(silislick_xray.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_xray.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
        patch.object(silislick_sync.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_sync.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
    ):
        report = silislick_xray.run_xray(db_path, env_path, json_out=tmp_path / "xray.json")
        assert report["status"] == "success"
        assert report["walmart"]["open_sf_orders"][0]["order_id"] == "PO-OPEN-1"
        assert report["shopify"]["spam_candidates_count"] == 1

        # Verify zero secret values leaked into DB
        raw_db_dump = json.dumps(report)
        assert "dummy_wm_secret" not in raw_db_dump
        assert "dummy_sp_secret" not in raw_db_dump

        # Draft non_kittable_zero plan
        plan_path, plan = silislick_sync.create_dry_run_plan(
            "non_kittable_zero", db_path=db_path, env_path=env_path, plans_dir=plans_dir
        )
        assert plan["dry_run"] is True
        assert plan["guardrails"]["operation_count"] == 2  # ced_10479236292 10->0 + XB-63AG-JXR4 5->4
        assert plan["guardrails"]["requires_confirm_batch"] is False

        # --apply without --approve must fail closed
        with pytest.raises(PermissionError, match="--approve"):
            silislick_sync.apply_plan(plan_path, db_path=db_path, env_path=env_path, approve=False)

        # --apply with --approve creates DB backup + pre_write JSON and marks applied
        res = silislick_sync.apply_plan(plan_path, db_path=db_path, env_path=env_path, approve=True)
        assert res["status"] == "applied"
        assert res["applied"] == 2
        assert Path(res["pre_write_backup"]).exists()
        assert Path(res["db_backup"]).exists()

        # --rollback restores pre-mutation values and requires --approve
        with pytest.raises(PermissionError, match="--approve"):
            silislick_sync.rollback_from_backup(Path(res["pre_write_backup"]), db_path=db_path, env_path=env_path, approve=False)
        rb = silislick_sync.rollback_from_backup(Path(res["pre_write_backup"]), db_path=db_path, env_path=env_path, approve=True)
        assert rb["status"] == "rolled_back"
        assert rb["rolled_back"] == 2

        # Draft repricing plan and check loss-floor enforcement
        reprice_path, reprice_plan = silislick_sync.create_dry_run_plan(
            "repricing", db_path=db_path, env_path=env_path, plans_dir=plans_dir
        )
        assert reprice_plan["guardrails"]["requires_allow_loss"] is False
        assert reprice_plan["guardrails"]["operation_count"] == 3  # STK-GRE-4, RAIN5-RED (WM), P7-FHA8-YCXU (SP)

        # Inject a loss-making op into plan and verify --apply blocks without --allow-loss
        reprice_plan["guardrails"]["requires_allow_loss"] = True
        reprice_plan["guardrails"]["loss_violations"] = [{"sku": "STK-GRE-4"}]
        reprice_path.write_text(json.dumps(reprice_plan), encoding="utf-8")
        with pytest.raises(PermissionError, match="--allow-loss"):
            silislick_sync.apply_plan(reprice_path, db_path=db_path, env_path=env_path, approve=True)


def test_review_packet_generation_html_and_md(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)
    env_path = _write_dummy_env(tmp_path)
    plans_dir = tmp_path / "plans"
    xray_path = tmp_path / "latest_xray.json"
    html_out = tmp_path / "review.html"
    md_out = tmp_path / "review.md"

    with (
        patch.object(silislick_xray.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_xray.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
        patch.object(silislick_sync.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_sync.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
    ):
        silislick_xray.run_xray(db_path, env_path, json_out=xray_path)
        for action in ("non_kittable_zero", "repricing", "oversell_caps", "shopify_blog_quarantine"):
            silislick_sync.create_dry_run_plan(action, db_path=db_path, env_path=env_path, plans_dir=plans_dir)

    gen_html, gen_md = silislick_review.generate_review_packet(
        db_path=db_path,
        plans_dir=plans_dir,
        xray_path=xray_path,
        html_out=html_out,
        md_out=md_out,
    )
    html_text = gen_html.read_text(encoding="utf-8")
    md_text = gen_md.read_text(encoding="utf-8")

    assert "Print / Save as PDF" in html_text
    assert "SiliSlick Agent" in html_text
    assert "Damascus Santoku" in html_text
    assert "dummy_wm_secret" not in html_text
    assert "dummy_sp_secret" not in html_text

    assert "SiliSlick Agent" in md_text
    assert "Damascus Santoku" in md_text
    assert "dummy_wm_secret" not in md_text
    assert "dummy_sp_secret" not in md_text


def test_walmart_update_inventory_multinode_payload():
    client = WalmartClient("id", "secret")
    captured: list[tuple[str, str, dict]] = []

    def fake_request(method: str, path: str, *, params=None, json_body=None):
        captured.append((method, path, json_body))
        return {"ok": True}

    with patch.object(client, "_request", side_effect=fake_request):
        res = client.update_inventory("SKU 1", 7, ship_node="10001024505")

    assert res == {"ok": True}
    assert captured == [
        (
            "PUT",
            "/v3/inventories/SKU%201",
            {
                "inventories": {
                    "nodes": [
                        {
                            "shipNode": "10001024505",
                            "inputQty": {"unit": "EACH", "amount": 7},
                        }
                    ]
                }
            },
        )
    ]
    client.close()


def test_shopify_set_inventory_quantities_uses_2026_10_schema():
    client = ShopifyClient("silislick.myshopify.com", "cid", "csec")
    captured: list[tuple[str, dict]] = []

    def fake_graphql(query: str, variables: dict | None = None):
        captured.append((query, variables or {}))
        return {"inventorySetQuantities": {"inventoryAdjustmentGroup": {"changes": []}, "userErrors": []}}

    with patch.object(client, "graphql", side_effect=fake_graphql):
        res = client.set_inventory_quantities(
            [
                {
                    "inventoryItemId": "gid://shopify/InventoryItem/1",
                    "locationId": "gid://shopify/Location/3314692",
                    "quantity": 4,
                    "changeFromQuantity": 5,
                }
            ],
            idempotency_key="fixed-key-123",
        )

    assert res["userErrors"] == []
    assert len(captured) == 1
    query, vars_ = captured[0]
    assert "@idempotent(key: $idempotencyKey)" in query
    assert "quantityAfterChange" in query
    assert "quantityAfter\n" not in query
    assert vars_["idempotencyKey"] == "fixed-key-123"
    assert vars_["input"]["quantities"][0]["changeFromQuantity"] == 5
    client.close()


def test_log_transfer_moves_stock_and_excludes_in_transit_from_home_avail(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)

    silislick_ledger.cmd_log_transfer(
        db_path,
        canonical_sku="STK-BLK-4",
        qty=7,
        to_pool="walmart_wfs_inbound",
        source_ref="6458364WFB",
    )

    with silislick_ledger.connect_db(db_path) as conn:
        snap = ops_db.compute_allocation_snapshot(conn)
        txs = conn.execute(
            "SELECT pool_name, delta_qty, source_ref FROM inventory_transactions WHERE source_ref = ? ORDER BY id",
            ("6458364WFB",),
        ).fetchall()
        in_transit = conn.execute(
            "SELECT qty FROM stock_pools WHERE canonical_sku = ? AND pool_name = 'walmart_wfs_inbound' AND disposition = 'in_transit'",
            ("STK-BLK-4",),
        ).fetchone()
        # Verify blade+handle variant naming distinguishes Full Black Blade vs Rainbow Blade
        assert "Full Black Blade" in snap["STK-FBLK-4"]["product_name"]
        assert "Rainbow Blade" in snap["STK-BLK-4"]["product_name"]
        assert "Full Black Blade" in snap["SS-FBLK-BLK"]["product_name"]
        assert "Rainbow Blade" in snap["SS-BLK-BLK"]["product_name"]
        assert ops_db.resolve_canonical_sku(conn, platform_sku="STK-BLKBLK-4") == ("STK-FBLK-4", 1)
        assert ops_db.resolve_canonical_sku(conn, platform_sku="37533182370749") == ("SS-FBLK-BLK", 1)

    assert snap["STK-BLK-4"]["home_clean"] == 11
    assert snap["STK-BLK-4"]["effective_home_avail"] == 11
    assert in_transit["qty"] == 7
    assert [(r["pool_name"], r["delta_qty"], r["source_ref"]) for r in txs] == [
        ("home_closet", -7, "6458364WFB"),
        ("walmart_wfs_inbound", 7, "6458364WFB"),
    ]

    with pytest.raises(ValueError, match="Insufficient stock"):
        silislick_ledger.cmd_log_transfer(
            db_path,
            canonical_sku="STK-BLK-4",
            qty=99,
            to_pool="walmart_wfs_inbound",
            source_ref="6458364WFB",
        )


def test_two_tier_inventory_model_separates_hard_oversells_from_hackensack_notices(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)
    env_path = _write_dummy_env(tmp_path)
    plans_dir = tmp_path / "plans"

    with silislick_ledger.connect_db(db_path) as conn:
        snap = ops_db.compute_allocation_snapshot(conn)

    # Verify Home-only values stay intact while Home+NJ totals compute accurately
    assert snap["R5-RED"]["effective_home_avail"] == 11
    assert snap["R5-RED"]["effective_total_avail"] == 1601
    assert snap["SS-BLK-BLK"]["effective_home_avail"] == 29
    assert snap["SS-BLK-BLK"]["effective_total_avail"] == 348  # 118 prebuilt + min(1331, 230, 1830)
    assert snap["DAM-SAN-HAM"]["effective_home_avail"] == 4
    assert snap["DAM-SAN-HAM"]["effective_total_avail"] == 4

    with (
        patch.object(silislick_xray.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_xray.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
        patch.object(silislick_sync.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_sync.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
    ):
        report = silislick_xray.run_xray(db_path, env_path, json_out=tmp_path / "xray.json")
        cc = report["crosscheck"]

        hard_skus = {(o["platform"], o["platform_sku"]) for o in cc["oversells"]}
        pickup_skus = {(p["platform"], p["platform_sku"]) for p in cc["hackensack_pickup_notices"]}

        assert hard_skus == {("walmart", "ced_10479236292"), ("shopify", "XB-63AG-JXR4")}
        assert pickup_skus == {("walmart", "RAIN5-RED"), ("shopify", "P7-FHA8-YCXU")}

        # Default cap_scope="total" caps only hard oversells / inactive phantoms
        _, total_plan = silislick_sync.create_dry_run_plan(
            "oversell_caps", db_path=db_path, env_path=env_path, plans_dir=plans_dir
        )
        assert total_plan["cap_scope"] == "total"
        total_ops = {(o["platform"], o["platform_sku"]): o["after"] for o in total_plan["operations"]}
        assert total_ops == {
            ("walmart", "ced_10479236292"): {"sf_avail_qty": 0},
            ("shopify", "XB-63AG-JXR4"): {"loc_avail_qty": 4},
        }

        # Opt-in cap_scope="home" also trims NJ-backed active listings down to Home Closet
        _, home_plan = silislick_sync.create_dry_run_plan(
            "oversell_caps", db_path=db_path, env_path=env_path, plans_dir=plans_dir, cap_scope="home"
        )
        assert home_plan["cap_scope"] == "home"
        home_ops = {(o["platform"], o["platform_sku"]): o["after"] for o in home_plan["operations"]}
        assert home_ops == {
            ("walmart", "ced_10479236292"): {"sf_avail_qty": 0},
            ("walmart", "RAIN5-RED"): {"sf_avail_qty": 11},
            ("shopify", "XB-63AG-JXR4"): {"loc_avail_qty": 4},
            ("shopify", "P7-FHA8-YCXU"): {"loc_avail_qty": 11},
        }
