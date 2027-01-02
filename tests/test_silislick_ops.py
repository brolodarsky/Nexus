"""Unit and guardrail tests for SiliSlick unified `owned_local` pool, API clients, X-Ray, HITL sync, and ops poller."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from silislick import ops_db, silislick_ledger, silislick_ops, silislick_review, silislick_sync, silislick_xray
from silislick.clients.common import ChannelAuthError, execute_with_resilience
from silislick.clients.shippo import ShippoClient
from silislick.clients.shopify import ShopifyClient
from silislick.clients.sp_api import AmazonSPAPIClient
from silislick.clients.temu import TemuClient, compute_temu_signature
from silislick.clients.tiktok import TikTokShopClient, compute_tiktok_signature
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
                "SP_API_REFRESH_TOKEN=dummy_spapi_refresh",
                "SP_API_MARKETPLACE_ID=ATVPDKIKX0DER",
                "SHIPPO_API_TOKEN=dummy_shippo_token",
            ]
        ),
        encoding="utf-8",
    )
    return env_path


def test_allocation_excludes_quarantine_and_computes_unified_owned_bom(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)
    # Add uninspected return into quarantine; it must NOT inflate sellable owned_local availability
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

    # DAM-SAN-HAM has 4 clean owned_local, 3 quarantined (excluded)
    assert snap["DAM-SAN-HAM"]["owned_clean"] == 4
    assert snap["DAM-SAN-HAM"]["returns_quarantine"] == 3
    assert snap["DAM-SAN-HAM"]["effective_owned_avail"] == 4

    # STK-GRN-4 and DAM-ETCHED-5PC have 0 physical
    assert snap["STK-GRN-4"]["effective_owned_avail"] == 0
    assert snap["DAM-ETCHED-5PC"]["effective_owned_avail"] == 0

    # SS-BLK-BLK has 118 prebuilt (18 Home + 100 NJ) + min(1331 R5-BLK, 230 MR-BLK-1, 1830 SHARP-BLK-1) = 348
    assert snap["SS-BLK-BLK"]["prebuilt_owned"] == 118
    assert snap["SS-BLK-BLK"]["buildable_owned"] == 230
    assert snap["SS-BLK-BLK"]["effective_owned_avail"] == 348
    assert snap["R5-RED"]["effective_owned_avail"] == 1601


def test_migrate_legacy_split_pools_and_preserve_deductions_on_init(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    with silislick_ledger.connect_db(db_path) as conn:
        # Create base schema without running migration twice; insert legacy rows
        silislick_ledger.ensure_schema(conn)
        conn.execute(
            "INSERT INTO products (canonical_sku, family, product_name, upc_ean, asin, unit_cogs_usd) "
            "VALUES ('SS-BLK-BLK', 'Starter Sets', 'SS Black+Black', '680044620169', 'B07YNYF3NR', 7.95)"
        )
        conn.executemany(
            "INSERT INTO stock_pools (canonical_sku, pool_name, disposition, label_state, qty, is_approx, updated_at, notes) "
            "VALUES (?, ?, ?, ?, ?, 0, '2026-12-19T00:00:00+00:00', '')",
            [
                ("SS-BLK-BLK", "home_closet", "sellable_clean", "factory_upc", 18),
                ("SS-BLK-BLK", "hackensack_2244", "sellable_clean", "factory_upc", 100),
                ("SS-BLK-BLK", "home_returns_quarantine", "return_uninspected", "walmart_upc_relabeled", 2),
                ("SS-BLK-BLK", "walmart_wfs_inbound", "in_transit", "walmart_wfs_box", 5),
            ],
        )
        migrated = silislick_ledger.migrate_to_owned_local_pool(conn)
        assert migrated == {"owned_local_skus": 1, "quarantine_skus": 1}
        pools = {
            (r["pool_name"], r["disposition"]): r["qty"]
            for r in conn.execute("SELECT pool_name, disposition, qty FROM stock_pools").fetchall()
        }
        assert pools == {
            ("owned_local", "sellable_clean"): 118,
            ("returns_quarantine", "return_uninspected"): 2,
            ("walmart_wfs_inbound", "in_transit"): 5,
        }
        # Deduct 2 units then re-run seed_products_and_physical_pools(reset_stock=False)
        conn.execute(
            "UPDATE stock_pools SET qty = 116 WHERE canonical_sku = 'SS-BLK-BLK' AND pool_name = 'owned_local'"
        )
        silislick_ledger.seed_products_and_physical_pools(conn)
        after_reseed = conn.execute(
            "SELECT qty FROM stock_pools WHERE canonical_sku = 'SS-BLK-BLK' AND pool_name = 'owned_local'"
        ).fetchone()["qty"]
        assert after_reseed == 116


def test_apply_shipped_order_deductions_idempotent_and_bom_fallback(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)
    with silislick_ledger.connect_db(db_path) as conn:
        # 1. Pre-baseline order (must be ignored)
        silislick_xray._upsert_channel_order(
            conn,
            platform="amazon",
            order_id="AMZ-OLD",
            order_date="2026-12-12T10:00:00Z",
            ship_by_date="",
            fulfillment_mode="MFN",
            status="Shipped",
            items=[{"line_id": "1", "sku": "RBMB_BND6", "qty": 1, "qty_shipped": 1, "status": "Shipped"}],
            snapshot_date="2026-12-21",
        )
        # 2. Warehouse AFN order post-baseline (must be ignored — does not leave owned_local)
        silislick_xray._upsert_channel_order(
            conn,
            platform="amazon",
            order_id="AMZ-FBA",
            order_date="2026-12-19T10:00:00Z",
            ship_by_date="",
            fulfillment_mode="AFN",
            status="Shipped",
            items=[{"line_id": "1", "sku": "RBMB_BND6", "qty": 3, "qty_shipped": 3, "status": "Shipped"}],
            snapshot_date="2026-12-21",
        )
        # 3. Direct post-baseline Walmart SF order
        silislick_xray._upsert_channel_order(
            conn,
            platform="walmart",
            order_id="WM-SF-1",
            order_date="2026-12-15T19:38:23+00:00",
            ship_by_date="",
            fulfillment_mode="SellerFulfilled",
            status="Delivered",
            items=[{"line_id": "1", "sku": "SS-BLK-BLK", "qty": 1, "status": "Delivered"}],
            snapshot_date="2026-12-21",
        )
        # 4. Direct post-baseline Amazon MFN order
        silislick_xray._upsert_channel_order(
            conn,
            platform="amazon",
            order_id="AMZ-MFN-1",
            order_date="2026-12-19T15:51:18Z",
            ship_by_date="",
            fulfillment_mode="MFN",
            status="Shipped",
            items=[{"line_id": "L1", "sku": "RBMB_BND6", "qty": 1, "qty_shipped": 1, "status": "Shipped"}],
            snapshot_date="2026-12-21",
        )
        # 5. Zero-prebuilt Starter Set shipped on Temu -> auto-deducts BOM components!
        silislick_xray._upsert_channel_order(
            conn,
            platform="temu",
            order_id="TEMU-1",
            order_date="2026-12-20T12:00:00+00:00",
            ship_by_date="",
            fulfillment_mode="TEMU_SELF",
            status="Shipped",
            items=[{"line_id": "T1", "sku": "37533182370749", "qty": 1, "status": "Shipped"}],
            snapshot_date="2026-12-21",
        )

        first = ops_db.apply_shipped_order_deductions(conn)
        assert len(first) == 3
        modes = {d["order_id"]: d["resolution_mode"] for d in first}
        assert modes == {"WM-SF-1": "direct", "AMZ-MFN-1": "direct", "TEMU-1": "bom_auto_kit"}

        # Second pass must be 100% idempotent
        second = ops_db.apply_shipped_order_deductions(conn)
        assert second == []

        snap = ops_db.compute_allocation_snapshot(conn)
        assert snap["SS-BLK-BLK"]["owned_clean"] == 116  # 118 - 1 (WM) - 1 (AMZ)
        assert snap["R5-FBLK"]["owned_clean"] == 158  # 159 - 1 (BOM)
        assert snap["MR-BLK-1"]["owned_clean"] == 229  # 230 - 1 (BOM)
        assert snap["SHARP-BLK-1"]["owned_clean"] == 1829  # 1830 - 1 (BOM)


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


def test_temu_and_tiktok_signatures_and_shippo_client():
    # Temu MD5 uppercase sorted key+value wrapped by app_secret
    params = {"type": "bg.order.list.v2.get", "app_key": "k1", "timestamp": "1700000000", "nested": {"b": 2, "a": 1}, "sign": "IGNORED"}
    expected_temu_raw = 'sec1app_keyk1nested{"b":2,"a":1}timestamp1700000000typebg.order.list.v2.getsec1'
    assert compute_temu_signature(params, "sec1") == hashlib.md5(expected_temu_raw.encode("utf-8")).hexdigest().upper()

    # TikTok 202309 HMAC-SHA256 lowercase
    q = {"app_key": "tk", "shop_cipher": "ROW_1", "timestamp": "1700000000", "sign": "IGNORED", "access_token": "IGNORED"}
    body = {"page_size": 10}
    expected_tt_str = 'tsec/order/202309/orders/searchapp_keytkshop_cipherROW_1timestamp1700000000{"page_size":10}tsec'
    expected_tt_sig = hmac.new(b"tsec", expected_tt_str.encode("utf-8"), hashlib.sha256).hexdigest()
    assert compute_tiktok_signature("tsec", "/order/202309/orders/search", q, body) == expected_tt_sig

    # Shippo strips non-listed PII keys
    sc = ShippoClient("tok")
    fake_resp = httpx.Response(
        200,
        json={
            "results": [
                {
                    "object_id": "tx1",
                    "object_created": "2026-12-21T02:53:31Z",
                    "status": "SUCCESS",
                    "tracking_number": "1ZH86",
                    "tracking_status": "TRANSIT",
                    "eta": "2026-12-23T05:00:00Z",
                    "rate": {"amount": "7.45", "provider": "UPS"},
                    "metadata": "",
                    "address_to": {"name": "SECRET BUYER"},
                }
            ]
        },
    )
    with patch.object(sc._http, "get", return_value=fake_resp):
        txs = sc.list_transactions(5)
    assert txs == [
        {
            "object_id": "tx1",
            "object_created": "2026-12-21T02:53:31Z",
            "status": "SUCCESS",
            "tracking_number": "1ZH86",
            "tracking_status": "TRANSIT",
            "eta": "2026-12-23T05:00:00Z",
            "rate_usd": 7.45,
            "carrier": "UPS",
            "metadata": "",
        }
    ]
    assert "SECRET BUYER" not in json.dumps(txs)
    sc.close()


def test_amazon_sp_api_pure_lwa_and_pii_stripping():
    ac = AmazonSPAPIClient("cid", "csec", "ref")
    with patch.object(ac._http, "post", return_value=httpx.Response(200, json={"access_token": "Atza|tok", "expires_in": 3600})):
        assert ac.refresh_token() == "Atza|tok"

    captured_headers: list[dict] = []

    def fake_request(method, url, *, params=None, headers=None):
        captured_headers.append(headers or {})
        if url.endswith("/orders/v0/orders"):
            return httpx.Response(
                200,
                json={
                    "payload": {
                        "Orders": [
                            {
                                "AmazonOrderId": "114-123",
                                "PurchaseDate": "2026-12-19T15:51:18Z",
                                "FulfillmentChannel": "MFN",
                                "OrderStatus": "Shipped",
                                "BuyerInfo": {"BuyerEmail": "pii@example.com"},
                                "ShippingAddress": {"Name": "PII"},
                            }
                        ]
                    }
                },
            )
        return httpx.Response(200, json={"payload": {"inventorySummaries": [{"sellerSku": "RBMB_BND6", "asin": "B07YNYF3NR", "fnSku": "B07YNYF3NR", "inventoryDetails": {"fulfillableQuantity": 0}}]}})

    with patch.object(ac._http, "request", side_effect=fake_request):
        ords = ac.list_orders("2026-12-15T00:00:00Z")
        sums = ac.list_fba_inventory_summaries()

    assert captured_headers[0]["x-amz-access-token"] == "Atza|tok"
    assert "Authorization" not in captured_headers[0]
    assert "BuyerInfo" not in ords[0] and "ShippingAddress" not in ords[0]
    assert sums[0]["sellerSku"] == "RBMB_BND6"
    ac.close()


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


class _FakeAmazonClient:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def refresh_token(self):
        return "amz"

    def list_fba_inventory_summaries(self):
        return [{"sellerSku": "RBMB_BND6", "asin": "B07YNYF3NR", "fnSku": "B07YNYF3NR", "productName": "SS Black+Black", "inventoryDetails": {"fulfillableQuantity": 0}}]

    def fetch_report_rows(self, report_type: str, **kwargs):
        if report_type == "GET_FBA_INVENTORY_PLANNING_DATA":
            return [
                {
                    "sku": "RBMB_BND6",
                    "asin": "B07YNYF3NR",
                    "fnsku": "B07YNYF3NR",
                    "product-name": "SS Black+Black",
                    "available": "0",
                    "fba-inventory-level-health-status": "Out of stock",
                    "fba-minimum-inventory-level": "7",
                    "days-of-supply": "0",
                    "units-shipped-t30": "1",
                    "units-shipped-t90": "8",
                    "estimated-ais-331-365-days": "0.00",
                    "Recommended ship-in quantity": "11",
                    "recommended-action": "SendToFBA",
                }
            ]
        return [{"Merchant SKU": "RBMB_BND6", "ASIN": "B07YNYF3NR", "FNSKU": "B07YNYF3NR", "Price": "18.00", "Units Sold Last 30 Days": "1", "Recommended replenishment qty": "11", "Available": "0"}]

    def list_orders(self, *args, **kwargs):
        return [
            {
                "AmazonOrderId": "114-5723596-8381058",
                "PurchaseDate": "2026-12-19T15:51:18Z",
                "LatestShipDate": "2026-12-22T04:59:59Z",
                "FulfillmentChannel": "MFN",
                "OrderStatus": "Shipped",
            }
        ]

    def list_order_items(self, order_id):
        return [{"OrderItemId": "ITEM-1", "SellerSKU": "RBMB_BND6", "ASIN": "B07YNYF3NR", "QuantityOrdered": 1, "QuantityShipped": 1, "ItemPrice": {"Amount": "18.00"}}]


class _FakeShippoClient:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def list_transactions(self, results=25):
        return [
            {
                "object_id": "sh1",
                "object_created": "2026-12-21T02:53:31Z",
                "status": "SUCCESS",
                "tracking_number": "1ZH86",
                "tracking_status": "TRANSIT",
                "eta": "2026-12-23T05:00:00Z",
                "rate_usd": 7.50,
                "carrier": "UPS",
                "metadata": "",
            }
        ]


def test_xray_and_hitl_dry_run_guardrails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = _seed_temp_db(tmp_path)
    env_path = _write_dummy_env(tmp_path)
    plans_dir = tmp_path / "plans"
    backups_dir = tmp_path / "backups"
    monkeypatch.setattr(silislick_sync, "BACKUPS_DIR", backups_dir)

    with (
        patch.object(silislick_xray.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_xray.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
        patch.object(silislick_xray.AmazonSPAPIClient, "from_env", return_value=_FakeAmazonClient()),
        patch.object(silislick_xray.ShippoClient, "from_env", return_value=_FakeShippoClient()),
        patch.object(silislick_sync.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_sync.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
    ):
        report = silislick_xray.run_xray(db_path, env_path, json_out=tmp_path / "xray.json")
        assert report["status"] == "success"
        assert report["walmart"]["open_sf_orders"][0]["order_id"] == "PO-OPEN-1"
        assert report["shopify"]["spam_candidates_count"] == 1
        assert report["amazon"]["fba_summaries_count"] == 1
        assert report["shippo"]["labels_fetched"] == 1

        # Verify zero secret values leaked into report
        raw_dump = json.dumps(report)
        assert "dummy_wm_secret" not in raw_dump
        assert "dummy_sp_secret" not in raw_dump
        assert "dummy_spapi_secret" not in raw_dump
        assert "dummy_shippo_token" not in raw_dump

        # Unified owned_local oversell_caps flags only hard oversells / inactive phantoms
        _, cap_plan = silislick_sync.create_dry_run_plan(
            "oversell_caps", db_path=db_path, env_path=env_path, plans_dir=plans_dir
        )
        assert cap_plan["cap_scope"] == "owned_local"
        assert {(o["platform"], o["platform_sku"]): o["after"] for o in cap_plan["operations"]} == {
            ("walmart", "ced_10479236292"): {"sf_avail_qty": 0},
            ("shopify", "XB-63AG-JXR4"): {"loc_avail_qty": 4},
        }

        plan_path, plan = silislick_sync.create_dry_run_plan(
            "non_kittable_zero", db_path=db_path, env_path=env_path, plans_dir=plans_dir
        )
        assert plan["dry_run"] is True
        assert plan["guardrails"]["operation_count"] == 2

        with pytest.raises(PermissionError, match="--approve"):
            silislick_sync.apply_plan(plan_path, db_path=db_path, env_path=env_path, approve=False)

        res = silislick_sync.apply_plan(plan_path, db_path=db_path, env_path=env_path, approve=True)
        assert res["status"] == "applied"
        assert res["applied"] == 2
        assert Path(res["pre_write_backup"]).exists()
        assert Path(res["db_backup"]).exists()

        with pytest.raises(PermissionError, match="--approve"):
            silislick_sync.rollback_from_backup(Path(res["pre_write_backup"]), db_path=db_path, env_path=env_path, approve=False)
        rb = silislick_sync.rollback_from_backup(Path(res["pre_write_backup"]), db_path=db_path, env_path=env_path, approve=True)
        assert rb["status"] == "rolled_back"
        assert rb["rolled_back"] == 2

        reprice_path, reprice_plan = silislick_sync.create_dry_run_plan(
            "repricing", db_path=db_path, env_path=env_path, plans_dir=plans_dir
        )
        assert reprice_plan["guardrails"]["requires_allow_loss"] is False
        assert reprice_plan["guardrails"]["operation_count"] == 3
        reprice_plan["guardrails"]["requires_allow_loss"] = True
        reprice_plan["guardrails"]["loss_violations"] = [{"sku": "STK-GRE-4"}]
        reprice_path.write_text(json.dumps(reprice_plan), encoding="utf-8")
        with pytest.raises(PermissionError, match="--allow-loss"):
            silislick_sync.apply_plan(reprice_path, db_path=db_path, env_path=env_path, approve=True)


def test_ops_poller_promotes_daily_deducts_and_dedupes_telegram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = _seed_temp_db(tmp_path)
    env_path = _write_dummy_env(tmp_path)
    monkeypatch.setattr(silislick_ops, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(silislick_ops, "LATEST_POLL_PATH", tmp_path / "logs" / "latest_ops_poll.json")
    monkeypatch.setattr(silislick_ops, "BACKUPS_DIR", tmp_path / "backups")

    sent_messages: list[str] = []
    with (
        patch.object(silislick_xray.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_xray.ShopifyClient, "from_env", return_value=_FakeShopifyClient()),
        patch.object(silislick_xray.AmazonSPAPIClient, "from_env", return_value=_FakeAmazonClient()),
        patch.object(silislick_xray.ShippoClient, "from_env", return_value=_FakeShippoClient()),
        patch.object(silislick_ops.WalmartClient, "from_env", return_value=_FakeWalmartClient()),
        patch.object(silislick_ops, "send_operator_telegram", side_effect=lambda txt, **kw: sent_messages.append(txt) or True),
    ):
        r1 = silislick_ops.run_ops_job("poll_orders", db_path=db_path, env_path=env_path, notify=True, notify_now=True)
        assert r1["effective_job"] == "daily_ops_check"
        assert r1["deductions_count"] == 1  # Amazon MFN 114-5723596-8381058
        assert r1["telegram_notified"] is True
        assert "SiliSlick Agent" in sent_messages[0]
        assert "114-5723596-8381058" in sent_messages[0]

        # Second poll same day: must NOT re-promote, must NOT double-deduct, must NOT re-ping P0
        r2 = silislick_ops.run_ops_job("poll_orders", db_path=db_path, env_path=env_path, notify=True, notify_now=True)
        assert r2["effective_job"] == "poll_orders"
        assert r2["deductions_count"] == 0
        assert r2["telegram_notified"] is False
        assert len(sent_messages) == 1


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
        patch.object(silislick_xray.AmazonSPAPIClient, "from_env", return_value=_FakeAmazonClient()),
        patch.object(silislick_xray.ShippoClient, "from_env", return_value=_FakeShippoClient()),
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
    assert "SiliSlick Agent" in md_text
    assert "Damascus Santoku" in md_text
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
    query, vars_ = captured[0]
    assert "@idempotent(key: $idempotencyKey)" in query
    assert "quantityAfterChange" in query
    assert "quantityAfter\n" not in query
    assert vars_["idempotencyKey"] == "fixed-key-123"
    assert vars_["input"]["quantities"][0]["changeFromQuantity"] == 5
    client.close()


def test_log_transfer_moves_stock_from_owned_local_and_excludes_in_transit(tmp_path: Path):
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
        assert "Full Black Blade" in snap["STK-FBLK-4"]["product_name"]
        assert "Rainbow Blade" in snap["STK-BLK-4"]["product_name"]
        assert ops_db.resolve_canonical_sku(conn, platform_sku="STK-BLKBLK-4") == ("STK-FBLK-4", 1)
        assert ops_db.resolve_canonical_sku(conn, platform_sku="37533182370749") == ("SS-FBLK-BLK", 1)

    assert snap["STK-BLK-4"]["owned_clean"] == 131  # (4*30 + 18) - 7
    assert snap["STK-BLK-4"]["in_transit_qty"] == 7
    assert [(r["pool_name"], r["delta_qty"], r["source_ref"]) for r in txs] == [
        ("owned_local", -7, "6458364WFB"),
        ("walmart_wfs_inbound", 7, "6458364WFB"),
    ]

    with pytest.raises(ValueError, match="Insufficient stock"):
        silislick_ledger.cmd_log_transfer(
            db_path,
            canonical_sku="STK-BLK-4",
            qty=999,
            to_pool="walmart_wfs_inbound",
            source_ref="6458364WFB",
        )


class _FakePlanningAmazonClient(_FakeAmazonClient):
    """Amazon client returning Healthy+AIS (9Y-M81U-ERJM), Healthy low-DOS (B5-RBZY-1XTA), and OOS (RBMB_BND6)."""

    def list_fba_inventory_summaries(self):
        return [
            {"sellerSku": "9Y-M81U-ERJM", "asin": "B07TZ9JCCG", "fnSku": "B07TZ9JCCG", "productName": "Rainbow 5 Black", "inventoryDetails": {"fulfillableQuantity": 3}},
            {"sellerSku": "B5-RBZY-1XTA", "asin": "B00PTRJZBE", "fnSku": "X000P1KLS1", "productName": "Rainbow 5 Green", "inventoryDetails": {"fulfillableQuantity": 1}},
            {"sellerSku": "RBMB_BND6", "asin": "B07YNYF3NR", "fnSku": "B07YNYF3NR", "productName": "SS Black+Black", "inventoryDetails": {"fulfillableQuantity": 0}},
        ]

    def fetch_report_rows(self, report_type: str, **kwargs):
        if report_type == "GET_RESTOCK_INVENTORY_RECOMMENDATIONS_REPORT":
            return [
                {"Merchant SKU": "9Y-M81U-ERJM", "ASIN": "B07TZ9JCCG", "FNSKU": "B07TZ9JCCG", "Price": "16.00", "Units Sold Last 30 Days": "3", "Recommended replenishment qty": "30", "Available": "3", "Days of Supply at Amazon Fulfillment Network": "119", "Alert": ""},
                {"Merchant SKU": "B5-RBZY-1XTA", "ASIN": "B00PTRJZBE", "FNSKU": "X000P1KLS1", "Price": "24.80", "Units Sold Last 30 Days": "2", "Recommended replenishment qty": "3", "Available": "1", "Days of Supply at Amazon Fulfillment Network": "35", "Alert": ""},
                {"Merchant SKU": "RBMB_BND6", "ASIN": "B07YNYF3NR", "FNSKU": "B07YNYF3NR", "Price": "18.00", "Units Sold Last 30 Days": "1", "Recommended replenishment qty": "11", "Available": "0", "Alert": "out_of_stock"},
            ]
        if report_type == "GET_FBA_INVENTORY_PLANNING_DATA":
            return [
                {
                    "sku": "9Y-M81U-ERJM",
                    "asin": "B07TZ9JCCG",
                    "fnsku": "B07TZ9JCCG",
                    "available": "3",
                    "fba-inventory-level-health-status": "Healthy",
                    "fba-minimum-inventory-level": "3",
                    "days-of-supply": "51",
                    "units-shipped-t30": "3",
                    "units-shipped-t90": "5",
                    "inv-age-271-to-365-days": "3",
                    "inv-age-331-to-365-days": "3",
                    "quantity-to-be-charged-ais-331-365-days": "3",
                    "estimated-ais-331-365-days": "0.85",
                    "estimated-storage-cost-next-month": "0.82",
                    "Recommended ship-in quantity": "30",
                    "recommended-action": "SendToFBA",
                },
                {
                    "sku": "B5-RBZY-1XTA",
                    "asin": "B00PTRJZBE",
                    "fnsku": "X000P1KLS1",
                    "available": "1",
                    "fba-inventory-level-health-status": "Healthy",
                    "fba-minimum-inventory-level": "1",
                    "days-of-supply": "22",
                    "units-shipped-t30": "1",
                    "units-shipped-t90": "2",
                    "estimated-ais-331-365-days": "0.00",
                    "Recommended ship-in quantity": "3",
                    "recommended-action": "SendToFBA",
                },
                {
                    "sku": "RBMB_BND6",
                    "asin": "B07YNYF3NR",
                    "fnsku": "B07YNYF3NR",
                    "available": "0",
                    "pending-removal-quantity": "-1",
                    "fba-inventory-level-health-status": "Out of stock",
                    "fba-minimum-inventory-level": "7",
                    "days-of-supply": "0",
                    "units-shipped-t30": "1",
                    "units-shipped-t90": "8",
                    "estimated-ais-331-365-days": "0.00",
                    "Recommended ship-in quantity": "11",
                    "recommended-action": "SendToFBA",
                },
            ]
        return []


def test_amazon_xray_ingests_fba_planning_and_flags_ais_dos_anomalies(tmp_path: Path):
    db_path = _seed_temp_db(tmp_path)
    env_path = _write_dummy_env(tmp_path)

    with patch.object(silislick_xray.AmazonSPAPIClient, "from_env", return_value=_FakePlanningAmazonClient()):
        report = silislick_xray.run_xray(db_path, env_path, channel="amazon", json_out=tmp_path / "xray_amz.json")

    amz = report["amazon"]
    assert amz["planning_rows_count"] == 3
    assert amz["ais_skus_count"] == 1
    assert amz["ais_monthly_usd_total"] == 0.85
    # Only 9Y-M81U-ERJM should trigger anomalies; B5-RBZY-1XTA (22 DOS, $0 AIS) and RBMB_BND6 (OOS) stay clean
    assert [a["msku"] for a in amz["fba_restock_anomalies"]] == ["9Y-M81U-ERJM"]
    flags = amz["fba_restock_anomalies"][0]["reasons"]
    assert "active_ais_$0.85/mo" in flags
    assert "healthy_51_dos" in flags
    assert "rec_30_exceeds_2x_90d_sales_5" in flags

    with silislick_ledger.connect_db(db_path) as conn:
        row = conn.execute(
            "SELECT raw_meta_json FROM channel_listings WHERE platform = 'amazon_fba' AND platform_sku = '9Y-M81U-ERJM'"
        ).fetchone()
    planning = json.loads(row["raw_meta_json"])["fba_planning"]
    assert planning["health_status"] == "Healthy"
    assert planning["days_of_supply_num"] == 51
    assert planning["estimated_ais_total_usd"] == 0.85
    assert planning["units_shipped_t90"] == 5
    assert planning["aged_271_plus_units"] == 3


def test_register_scheduled_task_uses_pythonw_and_hidden_flag():
    captured_cmd: list[list[str]] = []

    def fake_run(cmd, *, capture_output=False, text=False, check=False):
        captured_cmd.append(list(cmd))
        return type("Proc", (), {"returncode": 0, "stdout": "SiliSlick-OpsPoller Ready", "stderr": ""})()

    pythonw_path = (silislick_ops.PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe").resolve()
    assert pythonw_path.exists(), "Expected .venv/Scripts/pythonw.exe to exist"

    with patch.object(silislick_ops.subprocess, "run", side_effect=fake_run):
        out = silislick_ops.register_scheduled_task()

    assert "SiliSlick-OpsPoller Ready" in out
    assert len(captured_cmd) == 1
    ps_script = captured_cmd[0][-1]
    assert str(pythonw_path) in ps_script
    assert "New-ScheduledTaskSettingsSet -Hidden " in ps_script
