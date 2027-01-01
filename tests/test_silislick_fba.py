"""Offline mocked unit tests for full-scope SP-API Reports/Inbound v2024, MR-BLK-1 BOM-only policy, and silislick_fba.py."""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SILISLICK_DIR = REPO_ROOT / "silislick"
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.sp_api import AmazonSPAPIClient  # noqa: E402
import ops_db  # noqa: E402
import silislick_fba as fba  # noqa: E402
import silislick_ledger as ledger  # noqa: E402
import silislick_sync as sync_mod  # noqa: E402


def _make_sp_client(handler) -> AmazonSPAPIClient:
    client = AmazonSPAPIClient("cid", "csec", "Atzr|ref", marketplace_id="ATVPDKIKX0DER")
    client._http = httpx.Client(transport=httpx.MockTransport(handler))
    client._access_token = "Atza|tok"
    client._token_expires_at = 9999999999.0
    return client


def test_fetch_report_rows_reuses_fresh_gzip_tsv() -> None:
    tsv_bytes = gzip.compress(
        "Merchant SKU\tASIN\tFNSKU\tRecommended replenishment qty\r\n"
        "\r\n"
        "RBMB_BND6\tB07YNYF3NR\tB07YNYF3NR\t11\r\n".encode("utf-8")
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/reports/2021-06-30/reports" and req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "reports": [
                        {
                            "reportId": "r1",
                            "marketplaceIds": ["ATVPDKIKX0DER"],
                            "processingStatus": "DONE",
                            "processingEndTime": "2099-01-01T00:00:00+00:00",
                            "reportDocumentId": "doc-1",
                        }
                    ]
                },
            )
        if req.url.path == "/reports/2021-06-30/documents/doc-1":
            return httpx.Response(
                200,
                json={"url": "https://s3.example.test/rep.tsv.gz", "compressionAlgorithm": "GZIP"},
            )
        return httpx.Response(404, json={"errors": [{"code": "NotFound"}]})

    def s3_get(url: str, timeout: float = 30.0) -> httpx.Response:
        assert url == "https://s3.example.test/rep.tsv.gz"
        return httpx.Response(200, content=tsv_bytes, request=httpx.Request("GET", url))

    client = _make_sp_client(handler)
    with patch("clients.sp_api.httpx.get", side_effect=s3_get):
        rows = client.fetch_report_rows("GET_RESTOCK_INVENTORY_RECOMMENDATIONS_REPORT", max_age_hours=12.0)

    assert len(rows) == 1
    assert rows[0]["Merchant SKU"] == "RBMB_BND6"
    assert rows[0]["Recommended replenishment qty"] == "11"


def test_resolve_inbound_item_owners_respects_amazon_constraints() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/inbound/fba/2024-03-20/items/prepDetails"
        return httpx.Response(
            200,
            json={
                "mskuPrepDetails": [
                    {
                        "msku": "B5-RBZY-1XTA",
                        "labelOwnerConstraint": "SELLER_ONLY",
                        "prepOwnerConstraint": "NONE_ONLY",
                        "prepCategory": "NONE",
                        "prepTypes": ["ITEM_LABELING"],
                    },
                    {
                        "msku": "83-4VIC-67XM",
                        "labelOwnerConstraint": "NONE_ONLY",
                        "prepOwnerConstraint": "SELLER_ONLY",
                        "prepCategory": "FC_PROVIDED",
                        "prepTypes": ["ITEM_POLYBAGGING"],
                    },
                    {
                        "msku": "RBMB_BND6",
                        "labelOwnerConstraint": "NONE_ONLY",
                        "prepOwnerConstraint": "NONE_ONLY",
                        "prepCategory": "NONE",
                        "prepTypes": [],
                    },
                ]
            },
        )

    client = _make_sp_client(handler)
    owners = client.resolve_inbound_item_owners(["B5-RBZY-1XTA", "83-4VIC-67XM", "RBMB_BND6"])
    assert owners["B5-RBZY-1XTA"]["labelOwner"] == "SELLER"
    assert owners["B5-RBZY-1XTA"]["prepOwner"] == "NONE"
    assert owners["83-4VIC-67XM"]["labelOwner"] == "NONE"
    assert owners["83-4VIC-67XM"]["prepOwner"] == "SELLER"
    assert owners["RBMB_BND6"]["labelOwner"] == "NONE"
    assert owners["RBMB_BND6"]["prepOwner"] == "NONE"


def test_mr_blk_1_bom_only_caps_standalone_at_zero_while_keeping_starter_sets(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    with ledger.connect_db(db_path) as conn:
        ops_db.ensure_ops_schema(conn)
        ledger.seed_products_and_physical_pools(conn, reset_stock=True)
        alloc = ops_db.compute_allocation_snapshot(conn)

    # Physical stock stays available for Starter Set BOM assembly
    assert alloc["MR-BLK-1"]["owned_clean"] == 230
    assert alloc["MR-BLK-1"]["bom_only_component"] is True
    assert alloc["MR-BLK-1"]["standalone_sellable_avail"] == 0
    assert alloc["SS-FBLK-BLK"]["buildable_owned"] == 159  # min(R5-FBLK=159, MR-BLK-1=230, SHARP-BLK-1=1830)
    assert alloc["SS-FBLK-BLK"]["standalone_sellable_avail"] == 159

    # Oversell cap plan must force any live standalone MR-BLK-1 listing to 0
    live = {
        "walmart": {
            "MR-BLK-1": {
                "platform_sku": "MR-BLK-1",
                "canonical_sku": "MR-BLK-1",
                "units_per_offer": 1,
                "upc": "707129312495",
                "lifecycle": "ACTIVE",
                "published_status": "PUBLISHED",
                "sf_node": "10001024505",
                "sf_avail_qty": 10,
            }
        },
        "shopify": {
            "CV-B0MC-JB2U": {
                "platform_sku": "CV-B0MC-JB2U",
                "canonical_sku": "MR-BLK-1",
                "units_per_offer": 1,
                "status": "ACTIVE",
                "inventory_policy": "DENY",
                "loc_avail_qty": 5,
                "product_id": "p1",
                "variant_id": "v1",
                "inventory_item_id": "ii1",
                "location_id": sync_mod.SHOPIFY_PRIMARY_LOCATION_ID,
            }
        },
    }
    ops = sync_mod._build_oversell_cap_plan(alloc, live)
    assert len(ops) == 2
    assert all(op["after"].get("sf_avail_qty", op["after"].get("loc_avail_qty")) == 0 for op in ops)
    assert all("BOM" in op["reason"] for op in ops)


def test_validate_box_item_totals_rejects_mismatch() -> None:
    plan_items = [{"msku": "RBMB_BND6", "quantity": 9}, {"msku": "STK-RED-4", "quantity": 4}]
    fba.validate_box_item_totals(
        plan_items,
        [
            {"quantity": 1, "items": [{"msku": "RBMB_BND6", "quantity": 5}, {"msku": "STK-RED-4", "quantity": 4}]},
            {"quantity": 1, "items": [{"msku": "RBMB_BND6", "quantity": 4}]},
        ],
    )
    with pytest.raises(ValueError, match="RBMB_BND6: expected=9, packed=8"):
        fba.validate_box_item_totals(
            plan_items,
            [{"quantity": 1, "items": [{"msku": "RBMB_BND6", "quantity": 8}, {"msku": "STK-RED-4", "quantity": 4}]}],
        )


def test_create_plan_dry_run_never_mutates_or_leaks_pii(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"name": "TEST-PLAN", "items": [{"msku": "RBMB_BND6", "quantity": 2}]}), encoding="utf-8")
    calls: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.path == "/inbound/fba/2024-03-20/items/prepDetails":
            return httpx.Response(200, json={"mskuPrepDetails": [{"msku": "RBMB_BND6", "labelOwnerConstraint": "NONE_ONLY", "prepOwnerConstraint": "NONE_ONLY", "prepCategory": "NONE", "prepTypes": []}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans" and req.method == "GET":
            return httpx.Response(200, json={"inboundPlans": [{"inboundPlanId": "wf-old"}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-old":
            return httpx.Response(200, json={"sourceAddress": {"name": "Secret", "addressLine1": "123 Private St", "city": "Fort Lee", "stateOrProvinceCode": "NJ", "postalCode": "07024", "countryCode": "US", "phoneNumber": "555-0100", "email": "x@example.com"}})
        raise AssertionError(f"Unexpected call: {req.method} {req.url.path}")

    monkeypatch.setattr(fba, "PLANS_DIR", tmp_path / "plans")
    monkeypatch.setattr(fba, "PICK_SHEETS_DIR", tmp_path / "pick_sheets")
    monkeypatch.setattr(fba.AmazonSPAPIClient, "from_env", classmethod(lambda cls, env_path=None: _make_sp_client(handler)))

    email_called = False

    def _fail_if_emailed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal email_called
        email_called = True
        raise AssertionError("Dry-run must never send email")

    monkeypatch.setattr(fba, "email_fba_pick_sheet_pdf", _fail_if_emailed)

    rc = fba.main(["create-plan", "--manifest", str(manifest), "--db", str(tmp_path / "missing.db"), "--no-pdf"])
    assert rc == 0
    assert not email_called
    assert ("POST", "/inbound/fba/2024-03-20/inboundPlans") not in calls
    written = list((tmp_path / "plans").glob("*_fba_plan_dry_run_*.json"))
    assert len(written) == 1
    body = written[0].read_text(encoding="utf-8")
    assert "123 Private St" not in body
    assert "555-0100" not in body
    assert "Fort Lee, NJ 07024" in body
    sheets = list((tmp_path / "pick_sheets").glob("FBA_Pick_Sheet_*.html"))
    assert len(sheets) == 1
    sheet_html = sheets[0].read_text(encoding="utf-8")
    assert "123 Private St" not in sheet_html
    assert "555-0100" not in sheet_html


def test_confirm_and_buy_enforces_max_cost_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/placementOptions"):
            return httpx.Response(
                200,
                json={"placementOptions": [{"placementOptionId": "po-1", "status": "OFFERED", "shipmentIds": ["shp-1"], "fees": [{"value": {"amount": 5.0}}]}]},
            )
        if req.url.path.endswith("/transportationOptions"):
            return httpx.Response(
                200,
                json={"transportationOptions": [{"shipmentId": "shp-1", "transportationOptionId": "to-1", "shippingSolution": "AMAZON_PARTNERED_CARRIER", "quote": {"cost": {"amount": 18.5}}}]},
            )
        raise AssertionError(f"Should not mutate when exceeding max-cost: {req.method} {req.url.path}")

    fake_client = _make_sp_client(handler)
    monkeypatch.setattr(fba.AmazonSPAPIClient, "from_env", classmethod(lambda cls, env_path=None: fake_client))
    with pytest.raises(ValueError, match="exceeds --max-cost"):
        fba.main(["confirm-and-buy", "--plan-id", "wf-1", "--placement-option-id", "po-1", "--max-cost", "20.0", "--approve"])


def test_pick_sheet_renders_exact_five_columns_and_plain_prep_rules(tmp_path: Path) -> None:
    import re

    db_path = tmp_path / "test.db"
    with ledger.connect_db(db_path) as conn:
        ops_db.ensure_ops_schema(conn)
        ledger.seed_products_and_physical_pools(conn, reset_stock=True)
        conn.execute(
            """
            INSERT INTO channel_orders (
                platform, order_id, order_date, ship_by_date, fulfillment_mode, status,
                line_count, total_units, subtotal_usd, shipping_usd, refunded_usd, total_usd,
                items_json, snapshot_date
            )
            VALUES ('walmart', 'WM-OPEN-1', '2026-12-30T10:00:00Z', '2027-01-04T17:00:00Z',
                    'SellerFulfilled', 'Acknowledged', 1, 1, 24.0, 0.0, 0.0, 24.0, ?, '2026-12-31')
            """,
            (json.dumps([{"line_id": "1", "sku": "STK-RED-6", "qty": 1, "status": "Acknowledged"}]),),
        )

    receipt = {
        "inboundPlanId": "wf-test-123",
        "name": "SILISLICK-TEST-10U",
        "status": "ACTIVE",
        "created_at": "2026-12-31T20:45:19+00:00",
        "origin": "Fort Lee, NJ 07024",
        "items": [
            {
                "msku": "B5-RBZY-1XTA",
                "quantity": 3,
                "fnsku": "X000P1KLS1",
                "labelOwner": "SELLER",
                "prepInstructions": [{"prepType": "ITEM_LABELING", "prepOwner": "SELLER"}],
            },
            {
                "msku": "83-4VIC-67XM",
                "quantity": 3,
                "fnsku": "B00WYDAW54",
                "labelOwner": "NONE",
                "prepInstructions": [{"prepType": "ITEM_POLYBAGGING", "prepOwner": "SELLER"}],
            },
            {
                "msku": "STK-RED-6",
                "quantity": 4,
                "fnsku": "B08YC357SK",
                "labelOwner": "NONE",
                "prepInstructions": [],
            },
        ],
        "packingOptions": [
            {
                "packingOptionId": "po-1",
                "packingGroups": [{"packingGroupId": "pg-1", "items": []}],
            }
        ],
    }
    rec_path = tmp_path / "receipt.json"
    rec_path.write_text(json.dumps(receipt), encoding="utf-8")
    out_html = tmp_path / "sheet.html"

    rc = fba.main(["pick-sheet", "--receipt", str(rec_path), "--db", str(db_path), "--out", str(out_html), "--no-pdf"])
    assert rc == 0
    doc = out_html.read_text(encoding="utf-8")
    headers = [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", doc, flags=re.S)]
    assert headers == ["Product Name", "Qty Needed", "SKU", "Prep Rule", "Total Inventory"]
    assert "X000P1KLS1" in doc
    assert "sealed polybag" in doc
    assert "Leave 1 extra unit on shelf for open Walmart order" in doc
    assert "1,687" in doc
    assert "- SiliSlick Agent" in doc
    assert "10 Units" in doc


def test_email_fba_pick_sheet_pdf_attaches_pdf_and_enforces_recipient_allowlist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import email as email_mod

    pdf_file = tmp_path / "FBA_Pick_Sheet_2026-12-31_TEST.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 fake pdf bytes")
    receipt = {
        "inboundPlanId": "wf-test-9",
        "name": "SILISLICK-TEST-9U",
        "created_at": "2026-12-31T20:00:00+00:00",
        "items": [{"msku": "RBMB_BND6", "quantity": 9}],
        "packingOptions": [{"packingGroups": [{"packingGroupId": "pg-1", "items": []}]}],
    }
    captured_raw: list[bytes] = []

    def _fake_send(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
        captured_raw.append(raw_bytes)
        return "williamvolodarsky@gmail.com", {"id": "msg-123", "threadId": "thr-123"}

    monkeypatch.setattr(fba, "_send_gmail_raw_message", _fake_send)
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="Disallowed pick sheet recipient"):
        fba.email_fba_pick_sheet_pdf(receipt, pdf_file, recipient="stranger@example.com", env_path=env_file)
    assert captured_raw == []

    res = fba.email_fba_pick_sheet_pdf(receipt, pdf_file, env_path=env_file)
    assert res["to"] == "silislickny@gmail.com"
    assert res["message_id"] == "msg-123"
    assert len(captured_raw) == 1

    parsed = email_mod.message_from_bytes(captured_raw[0])
    assert parsed["To"] == "silislickny@gmail.com"
    assert "SILISLICK-TEST-9U" in parsed["Subject"]
    plain_part = next(p for p in parsed.walk() if p.get_content_type() == "text/plain")
    body = plain_part.get_payload(decode=True).decode("utf-8")
    assert "this is SiliSlick Agent" in body
    assert "- SiliSlick Agent" in body
    pdf_part = next(p for p in parsed.walk() if p.get_content_type() == "application/pdf")
    assert pdf_part.get_filename() == pdf_file.name
    assert pdf_part.get_payload(decode=True) == b"%PDF-1.4 fake pdf bytes"


def test_create_plan_approve_auto_renders_pdf_and_emails_silislickny(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"name": "LIVE-TEST", "items": [{"msku": "RBMB_BND6", "quantity": 2}]}), encoding="utf-8")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/inbound/fba/2024-03-20/items/prepDetails":
            return httpx.Response(200, json={"mskuPrepDetails": [{"msku": "RBMB_BND6", "labelOwnerConstraint": "NONE_ONLY", "prepOwnerConstraint": "NONE_ONLY", "prepCategory": "NONE", "prepTypes": []}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans" and req.method == "GET":
            return httpx.Response(200, json={"inboundPlans": [{"inboundPlanId": "wf-old"}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-old":
            return httpx.Response(200, json={"sourceAddress": {"name": "S", "addressLine1": "1 Private", "city": "Fort Lee", "stateOrProvinceCode": "NJ", "postalCode": "07024", "countryCode": "US", "phoneNumber": "555-0100", "email": "x@example.com"}})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans" and req.method == "POST":
            return httpx.Response(200, json={"inboundPlanId": "wf-new", "operationId": "op-1"})
        if req.url.path == "/inbound/fba/2024-03-20/operations/op-1":
            return httpx.Response(200, json={"operationStatus": "SUCCESS"})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-new/packingOptions" and req.method == "POST":
            return httpx.Response(200, json={"operationId": "op-1"})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-new/packingOptions" and req.method == "GET":
            return httpx.Response(200, json={"packingOptions": [{"packingOptionId": "po-1", "status": "OFFERED", "packingGroups": ["pg-1"]}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-new/packingGroups/pg-1/items":
            return httpx.Response(200, json={"items": [{"msku": "RBMB_BND6", "quantity": 2, "labelOwner": "NONE", "prepOwner": "NONE"}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-new/items":
            return httpx.Response(200, json={"items": [{"msku": "RBMB_BND6", "quantity": 2, "labelOwner": "NONE", "prepOwner": "NONE"}]})
        raise AssertionError(f"Unexpected call: {req.method} {req.url.path}")

    monkeypatch.setattr(fba, "PLANS_DIR", tmp_path / "plans")
    monkeypatch.setattr(fba, "PICK_SHEETS_DIR", tmp_path / "pick_sheets")
    monkeypatch.setattr(fba.AmazonSPAPIClient, "from_env", classmethod(lambda cls, env_path=None: _make_sp_client(handler)))

    rendered_pdfs: list[Path] = []
    emailed: list[tuple[Path, str]] = []

    def _fake_pdf(html_path: Path, pdf_path: Path | None = None, *, env_path: Path = fba.DEFAULT_ENV_PATH) -> Path:
        target = pdf_path or html_path.with_suffix(".pdf")
        target.write_bytes(b"%PDF-1.4 mock")
        rendered_pdfs.append(target)
        return target

    def _fake_email(receipt: dict[str, Any], pdf_path: Path, *, recipient: str = "", env_path: Path = fba.DEFAULT_ENV_PATH) -> dict[str, Any]:
        emailed.append((pdf_path, recipient or "silislickny@gmail.com"))
        return {"to": recipient or "silislickny@gmail.com", "message_id": "m-1"}

    monkeypatch.setattr(fba, "render_pick_sheet_pdf", _fake_pdf)
    monkeypatch.setattr(fba, "email_fba_pick_sheet_pdf", _fake_email)

    rc = fba.main(["create-plan", "--manifest", str(manifest), "--db", str(tmp_path / "missing.db"), "--approve"])
    assert rc == 0
    assert len(rendered_pdfs) == 1
    assert rendered_pdfs[0].parent == tmp_path / "pick_sheets"
    assert emailed == [(rendered_pdfs[0], "silislickny@gmail.com")]

    emailed.clear()
    rc2 = fba.main(["create-plan", "--manifest", str(manifest), "--db", str(tmp_path / "missing.db"), "--approve", "--no-email"])
    assert rc2 == 0
    assert emailed == []


def _seed_planning_db(db_path: Path) -> None:
    """Seed `silislick.db` with representative FBA planning states for manifest/guardrail tests."""
    with ledger.connect_db(db_path) as conn:
        ops_db.ensure_ops_schema(conn)
        ledger.seed_products_and_physical_pools(conn, reset_stock=True)
        rows = [
            # Healthy + 51 DOS + $0.85/mo AIS + inflated rec=30 (MUST BLOCK)
            ("9Y-M81U-ERJM", "R5-BLK", 3, 30, 3, {
                "fba_planning": {
                    "health_status": "Healthy", "min_inventory_level": 3, "days_of_supply": "51", "days_of_supply_num": 51,
                    "units_shipped_t30": 3, "units_shipped_t90": 5, "estimated_ais_total_usd": 0.85,
                    "estimated_excess_qty": 0, "recommended_ship_in_qty": 30, "recommended_action": "SendToFBA",
                }
            }),
            # Healthy + 22 DOS + $0 AIS + rec=3 (MUST SHIP)
            ("B5-RBZY-1XTA", "R5-GRN", 1, 3, 2, {
                "fba_planning": {
                    "health_status": "Healthy", "min_inventory_level": 1, "days_of_supply": "22", "days_of_supply_num": 22,
                    "units_shipped_t30": 1, "units_shipped_t90": 2, "estimated_ais_total_usd": 0.0,
                    "estimated_excess_qty": 0, "recommended_ship_in_qty": 3, "recommended_action": "SendToFBA",
                }
            }),
            # Out of stock + rec=11 (MUST SHIP all 11; 8 sold/90d + min 7 must NOT get capped)
            ("RBMB_BND6", "SS-BLK-BLK", 0, 11, 1, {
                "fba_planning": {
                    "health_status": "Out of stock", "min_inventory_level": 7, "days_of_supply": "0", "days_of_supply_num": 0,
                    "units_shipped_t30": 1, "units_shipped_t90": 8, "estimated_ais_total_usd": 0.0,
                    "estimated_excess_qty": 0, "recommended_ship_in_qty": 11, "recommended_action": "SendToFBA",
                }
            }),
            # Out of stock + 0 prebuilt Starter Set (MUST SKIP_KITTING unless --include-kitted)
            ("SS-FBLU-BLK", "SS-FBLU-BLK", 0, 4, 0, {
                "fba_planning": {
                    "health_status": "Out of stock", "min_inventory_level": 3, "days_of_supply": "0", "days_of_supply_num": 0,
                    "units_shipped_t30": 0, "units_shipped_t90": 0, "estimated_ais_total_usd": 0.0,
                    "estimated_excess_qty": 0, "recommended_ship_in_qty": 4, "recommended_action": "SendToFBA",
                }
            }),
            # BOM-only standalone Black MagRack (MUST SKIP)
            ("CV-B0MC-JB2U", "MR-BLK-1", 0, 2, 0, {
                "fba_planning": {
                    "health_status": "Out of stock", "min_inventory_level": 1, "days_of_supply": "0", "days_of_supply_num": 0,
                    "units_shipped_t30": 0, "units_shipped_t90": 0, "estimated_ais_total_usd": 0.0,
                    "estimated_excess_qty": 0, "recommended_ship_in_qty": 2, "recommended_action": "SendToFBA",
                }
            }),
        ]
        for msku, csku, fba_qty, rec_qty, s30, meta in rows:
            conn.execute(
                """
                INSERT INTO channel_listings (
                    platform, platform_sku, canonical_sku, listed_qty, wfs_or_fba_qty,
                    recommended_restock_qty, sales_30d, status, published_status,
                    snapshot_date, raw_meta_json
                )
                VALUES ('amazon_fba', ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', '2027-01-01', ?)
                """,
                (msku, csku, fba_qty, fba_qty, rec_qty, s30, "in_stock" if fba_qty > 0 else "out_of_stock", json.dumps(meta)),
            )


def test_suggest_manifest_blocks_healthy_ais_and_unbuilt_kits_while_keeping_low_dos(tmp_path: Path) -> None:
    db_path = tmp_path / "plan.db"
    out_manifest = tmp_path / "suggested.json"
    _seed_planning_db(db_path)

    rc = fba.main(["suggest-manifest", "--db", str(db_path), "--out", str(out_manifest)])
    assert rc == 0
    payload = json.loads(out_manifest.read_text(encoding="utf-8"))
    assert payload["items"] == [
        {"msku": "RBMB_BND6", "quantity": 11},
        {"msku": "B5-RBZY-1XTA", "quantity": 3},
    ]

    res = fba.evaluate_fba_restock_candidates(db_path)
    excl = {r["msku"]: r for r in res["excluded"]}
    assert excl["9Y-M81U-ERJM"]["decision"] == "BLOCK"
    assert "aged inventory surcharge" in excl["9Y-M81U-ERJM"]["reason"]
    assert excl["SS-FBLU-BLK"]["decision"] == "SKIP_KITTING"
    assert excl["CV-B0MC-JB2U"]["decision"] == "SKIP"
    assert "BOM-only" in excl["CV-B0MC-JB2U"]["reason"]


def test_create_plan_approve_blocks_hard_planning_risks_without_allow_risky(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "plan.db"
    _seed_planning_db(db_path)
    manifest = tmp_path / "risky.json"
    manifest.write_text(
        json.dumps({"name": "RISKY-PLAN", "items": [{"msku": "9Y-M81U-ERJM", "quantity": 11}, {"msku": "RBMB_BND6", "quantity": 9}]}),
        encoding="utf-8",
    )
    calls: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.path == "/inbound/fba/2024-03-20/items/prepDetails":
            return httpx.Response(200, json={"mskuPrepDetails": [
                {"msku": "9Y-M81U-ERJM", "labelOwnerConstraint": "NONE_ONLY", "prepOwnerConstraint": "NONE_ONLY", "prepCategory": "NONE", "prepTypes": []},
                {"msku": "RBMB_BND6", "labelOwnerConstraint": "NONE_ONLY", "prepOwnerConstraint": "NONE_ONLY", "prepCategory": "NONE", "prepTypes": []},
            ]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans" and req.method == "GET":
            return httpx.Response(200, json={"inboundPlans": [{"inboundPlanId": "wf-old"}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-old":
            return httpx.Response(200, json={"sourceAddress": {"name": "S", "addressLine1": "1 Private", "city": "Fort Lee", "stateOrProvinceCode": "NJ", "postalCode": "07024", "countryCode": "US", "phoneNumber": "555-0100", "email": "x@example.com"}})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans" and req.method == "POST":
            return httpx.Response(200, json={"inboundPlanId": "wf-override", "operationId": "op-1"})
        if req.url.path == "/inbound/fba/2024-03-20/operations/op-1":
            return httpx.Response(200, json={"operationStatus": "SUCCESS"})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-override/packingOptions" and req.method == "POST":
            return httpx.Response(200, json={"operationId": "op-1"})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-override/packingOptions" and req.method == "GET":
            return httpx.Response(200, json={"packingOptions": [{"packingOptionId": "po-1", "status": "OFFERED", "packingGroups": ["pg-1"]}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-override/packingGroups/pg-1/items":
            return httpx.Response(200, json={"items": [{"msku": "9Y-M81U-ERJM", "quantity": 11}, {"msku": "RBMB_BND6", "quantity": 9}]})
        if req.url.path == "/inbound/fba/2024-03-20/inboundPlans/wf-override/items":
            return httpx.Response(200, json={"items": [{"msku": "9Y-M81U-ERJM", "quantity": 11}, {"msku": "RBMB_BND6", "quantity": 9}]})
        raise AssertionError(f"Unexpected call: {req.method} {req.url.path}")

    monkeypatch.setattr(fba, "PLANS_DIR", tmp_path / "plans")
    monkeypatch.setattr(fba, "PICK_SHEETS_DIR", tmp_path / "pick_sheets")
    monkeypatch.setattr(fba.AmazonSPAPIClient, "from_env", classmethod(lambda cls, env_path=None: _make_sp_client(handler)))

    # Dry-run succeeds and records both HARD (9Y-M81U-ERJM) and INFO (RBMB_BND6 9 < 11) warnings
    rc_dry = fba.main(["create-plan", "--manifest", str(manifest), "--db", str(db_path), "--no-pdf"])
    assert rc_dry == 0
    dry_json = json.loads(next((tmp_path / "plans").glob("*_fba_plan_dry_run_*.json")).read_text(encoding="utf-8"))
    codes = {w["code"] for w in dry_json["warnings"]}
    assert {"aged_surcharge", "healthy_high_dos", "below_amazon_rec"}.issubset(codes)

    # --approve without --allow-risky MUST block before hitting POST inboundPlans
    with pytest.raises(PermissionError, match="--allow-risky"):
        fba.main(["create-plan", "--manifest", str(manifest), "--db", str(db_path), "--no-pdf", "--approve"])
    assert ("POST", "/inbound/fba/2024-03-20/inboundPlans") not in calls

    # --approve --allow-risky explicitly overrides and proceeds
    rc_ov = fba.main(["create-plan", "--manifest", str(manifest), "--db", str(db_path), "--no-pdf", "--no-email", "--approve", "--allow-risky"])
    assert rc_ov == 0
    assert ("POST", "/inbound/fba/2024-03-20/inboundPlans") in calls
