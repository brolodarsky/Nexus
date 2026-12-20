"""100% mocked unit and guardrail tests for Walmart WFS inbound API & `silislick_wfs.py` CLI."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from silislick import silislick_wfs
from silislick.clients.common import ChannelAPIError
from silislick.clients.walmart import (
    WFS_GLOBAL_HEADERS,
    WalmartClient,
    format_wfs_timestamp,
    load_wfs_origin_from_env,
    validate_wfs_parcel_packages,
)

SAMPLE_ORIGIN = {
    "location_name": "Example Warehouse",
    "address_line1": "100 Test Ave",
    "address_line2": "Suite 2",
    "city": "FORT LEE",
    "state_code": "NJ",
    "postal_code": "07024",
    "country_code": "US",
    "phone": "5550100100",
}

SAMPLE_ORDER_ITEMS = [
    {
        "productId": "08526849984766",
        "productType": "GTIN",
        "sku": "RAIN5-RED",
        "itemDesc": "Test Knife Set",
        "itemQty": 1,
        "vendorPackQty": 1,
        "innerPackQty": 1,
        "expectedDeliveryDate": "2026-12-30T00:00:00Z",
    }
]


def _write_test_env(tmp_path: Path, *, include_origin: bool = True, include_optional: bool = True) -> Path:
    lines = [
        "WALMART_CLIENT_ID=dummy_wm_id",
        "WALMART_CLIENT_SECRET=dummy_wm_secret",
    ]
    if include_origin:
        lines.extend(
            [
                "WFS_RETURN_NAME=Example Warehouse",
                "WFS_RETURN_ADDRESS1=100 Test Ave",
                "WFS_RETURN_CITY=FORT LEE",
                "WFS_RETURN_STATE=NJ",
                "WFS_RETURN_POSTAL_CODE=07024",
                "WFS_RETURN_COUNTRY=US",
            ]
        )
        if include_optional:
            lines.extend(
                [
                    "WFS_RETURN_ADDRESS2=Suite 2",
                    "WFS_RETURN_PHONE=5550100100",
                ]
            )
    env_path = tmp_path / ".env"
    env_path.write_text("\n".join(lines), encoding="utf-8")
    return env_path


def _write_manifest(tmp_path: Path, *, include_addr: bool = False) -> Path:
    data: dict = {
        "inboundOrderId": "SILISLICK-TEST-01",
        "orderItems": SAMPLE_ORDER_ITEMS,
    }
    if include_addr:
        data["returnAddress"] = {
            "addressLine1": "100 Test Ave",
            "city": "FORT LEE",
            "stateCode": "NJ",
            "countryCode": "US",
            "postalCode": "07024",
        }
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    return manifest


def _sample_quote_response(quote_id: str = "1583941130444083200", net_charge: float = 10.27) -> dict:
    return {
        "payload": {
            "quoteId": quote_id,
            "shipmentId": "6458364WFB",
            "carrier": {"carrierId": "FEDEX"},
            "destinationLocation": {"locationName": "MCO1"},
            "estimatedDeliveryDateTime": "2026-12-24T23:59:00.000Z",
            "shipmentPackages": [
                {
                    "packageSequenceNumber": 1,
                    "length": 19.0,
                    "width": 13.0,
                    "height": 12.0,
                    "weight": 31.2,
                    "lengthUOM": "IN",
                    "weightUOM": "LB",
                    "billingWeight": 31.2,
                    "netCharge": net_charge,
                }
            ],
            "rateQuote": {
                "quoteId": quote_id,
                "netCharge": net_charge,
                "totalBillingWeight": 31.2,
                "status": "ACTIVE",
                "estimatedDeliveryDateTime": "2026-12-24T23:59:00.000Z",
            },
        }
    }


def test_format_wfs_timestamp_variants():
    assert format_wfs_timestamp("2026-12-19") == "2026-12-19T00:00:00.000Z"
    assert format_wfs_timestamp("2026-12-19T15:30:45Z") == "2026-12-19T15:30:45.000Z"
    assert format_wfs_timestamp("2026-12-19T10:30:45.123456-05:00") == "2026-12-19T15:30:45.123Z"
    aware = dt.datetime(2026, 12, 19, 20, 18, 25, 953000, tzinfo=dt.timezone.utc)
    assert format_wfs_timestamp(aware) == "2026-12-19T20:18:25.953Z"
    naive = dt.datetime(2026, 12, 19, 20, 18, 25)
    assert format_wfs_timestamp(naive) == "2026-12-19T20:18:25.000Z"
    with pytest.raises(ValueError):
        format_wfs_timestamp("   ")


def test_load_wfs_origin_from_env_and_missing_keys_do_not_leak(tmp_path: Path):
    env_full = _write_test_env(tmp_path, include_origin=True, include_optional=True)
    origin = load_wfs_origin_from_env(env_full)
    assert origin["location_name"] == "Example Warehouse"
    assert origin["address_line2"] == "Suite 2"
    assert origin["phone"] == "5550100100"

    env_minimal = tmp_path / "minimal.env"
    env_minimal.write_text(
        "\n".join(
            [
                "WALMART_CLIENT_ID=id",
                "WALMART_CLIENT_SECRET=secret_val_xyz",
                "WFS_RETURN_NAME=My Shop",
                "WFS_RETURN_ADDRESS1=100 Test Ave",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as exc_info:
        load_wfs_origin_from_env(env_minimal)
    msg = str(exc_info.value)
    assert "WFS_RETURN_CITY" in msg
    assert "WFS_RETURN_STATE" in msg
    assert "WFS_RETURN_POSTAL_CODE" in msg
    assert "WFS_RETURN_COUNTRY" in msg
    assert "secret_val_xyz" not in msg
    assert "100 Test Ave" not in msg

    env_no_opt = tmp_path / "no_opt.env"
    env_no_opt.write_text(
        "\n".join(
            [
                "WFS_RETURN_NAME=Example Warehouse",
                "WFS_RETURN_ADDRESS1=100 Test Ave",
                "WFS_RETURN_CITY=FORT LEE",
                "WFS_RETURN_STATE=NJ",
                "WFS_RETURN_POSTAL_CODE=07024",
                "WFS_RETURN_COUNTRY=US",
            ]
        ),
        encoding="utf-8",
    )
    no_opt = load_wfs_origin_from_env(env_no_opt)
    assert no_opt["address_line2"] == ""
    assert no_opt["phone"] == ""


def test_validate_wfs_parcel_packages_limits():
    valid = validate_wfs_parcel_packages(
        [
            {"length": 19, "width": 13, "height": 12, "weight": 31.2},
            {"length": 10, "width": 10, "height": 8, "weight": 12.0, "packageSequenceNumber": 2},
        ]
    )
    assert len(valid) == 2
    assert valid[0]["packageSequenceNumber"] == 1
    assert valid[0]["weightUOM"] == "LB"
    assert valid[0]["lengthUOM"] == "IN"

    with pytest.raises(ValueError, match="At least one"):
        validate_wfs_parcel_packages([])
    with pytest.raises(ValueError, match="150"):
        validate_wfs_parcel_packages([{"length": 10, "width": 10, "height": 10, "weight": 150.1}])
    with pytest.raises(ValueError, match="108"):
        validate_wfs_parcel_packages([{"length": 109, "width": 5, "height": 5, "weight": 10}])
    with pytest.raises(ValueError, match="165"):
        validate_wfs_parcel_packages([{"length": 60, "width": 30, "height": 30, "weight": 20}])


def test_preview_wfs_inbound_wrapped_json():
    client = WalmartClient("id", "secret")
    captured = []

    def fake_req(method, path, *, params=None, json_body=None, extra_headers=None):
        captured.append((method, path, json_body))
        return {"status": "OK", "payload": []}

    with patch.object(client, "_request", side_effect=fake_req):
        res = client.preview_wfs_inbound("ORD-1", SAMPLE_ORIGIN, SAMPLE_ORDER_ITEMS)

    assert res["status"] == "OK"
    method, path, body = captured[0]
    assert (method, path) == ("POST", "/v3/fulfillment/inbound-preview")
    assert body["header"] == {"headerAttributes": {"buId": "0", "martId": "0"}}
    assert body["payload"]["inboundOrderId"] == "ORD-1"
    assert body["payload"]["returnAddress"] == {
        "addressLine1": "100 Test Ave",
        "addressLine2": "Suite 2",
        "city": "FORT LEE",
        "stateCode": "NJ",
        "countryCode": "US",
        "postalCode": "07024",
    }
    assert body["payload"]["orderItems"] == SAMPLE_ORDER_ITEMS
    client.close()


def test_get_wfs_shipments_and_items_pagination_and_dates():
    client = WalmartClient("id", "secret")
    calls = []

    def fake_req(method, path, *, params=None, json_body=None, extra_headers=None):
        calls.append((method, path, params))
        if path == "/v3/fulfillment/inbound-shipments":
            if params["offset"] == 0:
                return {"headers": {"totalCount": 3}, "payload": [{"shipmentId": "S1"}, {"shipmentId": "S2"}]}
            return {"headers": {"totalCount": 3}, "payload": [{"shipmentId": "S3"}]}
        if params["offset"] == 0:
            return {"headers": {"totalCount": 2}, "payload": [{"sku": "A"}]}
        return {"headers": {"totalCount": 2}, "payload": [{"sku": "B"}]}

    with patch.object(client, "_request", side_effect=fake_req):
        shipments = client.get_wfs_shipments(
            from_created_date="2026-12-01",
            to_created_date="2026-12-19T12:00:00Z",
            limit=2,
        )
        items = client.get_wfs_shipment_items("S1", limit=1)

    assert [s["shipmentId"] for s in shipments] == ["S1", "S2", "S3"]
    assert calls[0][2]["fromCreatedDate"] == "2026-12-01T00:00:00.000Z"
    assert calls[0][2]["toCreatedDate"] == "2026-12-19T12:00:00.000Z"
    assert [i["sku"] for i in items] == ["A", "B"]
    client.close()


def test_get_and_create_wfs_carrier_quote_new_and_legacy():
    client = WalmartClient("id", "secret")
    calls = []

    def fake_req(method, path, *, params=None, json_body=None, extra_headers=None):
        calls.append((method, path, params, json_body, extra_headers))
        return _sample_quote_response()

    pkgs = [{"length": 19, "width": 13, "height": 12, "weight": 31.2}]
    with patch.object(client, "_request", side_effect=fake_req):
        client.get_wfs_carrier_quote("6458364WFB")
        client.get_wfs_carrier_quote("6458364WFB", use_legacy=True)
        client.create_wfs_carrier_quote("6458364WFB", SAMPLE_ORIGIN, pkgs)
        client.create_wfs_carrier_quote("6458364WFB", SAMPLE_ORIGIN, pkgs, use_legacy=True)

    # New GET
    assert calls[0][0:3] == ("GET", "/v3/fulfillment/inbound-shipments-quote", {"shipmentId": "6458364WFB", "quoteType": "Parcel"})
    assert calls[0][4] == WFS_GLOBAL_HEADERS
    # Legacy GET
    assert calls[1][0:3] == ("GET", "/v3/fulfillment/carrier-rate-quotes", {"shipmentId": "6458364WFB", "mode": "Parcel"})
    assert calls[1][4] is None
    # New POST
    assert calls[2][0:2] == ("POST", "/v3/fulfillment/inbound-shipments-quote")
    assert calls[2][4] == WFS_GLOBAL_HEADERS
    new_body = calls[2][3]
    assert new_body["payload"]["shipmentId"] == "6458364WFB"
    assert new_body["payload"]["quoteType"] == "Parcel"
    unit0 = new_body["payload"]["units"][0]
    assert unit0["origin"]["stateOrProvince"] == "NJ"
    assert unit0["origin"]["country"] == "US"
    assert unit0["origin"]["locationName"] == "Example Warehouse"
    assert unit0["unitDetails"]["shipmentPackages"][0]["weight"] == 31.2
    # Legacy POST
    assert calls[3][0:2] == ("POST", "/v3/fulfillment/carrier-rate-quotes")
    legacy_body = calls[3][3]
    assert legacy_body["originLocation"]["address"]["stateCode"] == "NJ"
    assert legacy_body["shipmentPackages"][0]["length"] == 19.0
    client.close()


def test_download_wfs_box_label_validates_pdf_and_writes_file(tmp_path: Path):
    client = WalmartClient("id", "secret")
    captured = []

    def fake_bytes(method, path, *, params=None, json_body=None, accept="application/pdf", extra_headers=None):
        captured.append((method, path, json_body, accept))
        return b"%PDF-1.4\nfake-label-bytes", "application/pdf"

    out_pdf = tmp_path / "labels" / "box.pdf"
    with patch.object(client, "_request_bytes", side_effect=fake_bytes):
        data = client.download_wfs_box_label(
            "6458364WFB",
            output_path=out_pdf,
        )

    assert data.startswith(b"%PDF")
    assert out_pdf.read_bytes() == data
    assert captured[0] == (
        "POST",
        "/v3/fulfillment/shipment-label",
        {
            "shipmentId": "6458364WFB",
            "labelSize": "X4_6",
            "labelFormat": "PDF",
        },
        "application/pdf",
    )

    with patch.object(client, "_request_bytes", side_effect=fake_bytes):
        client.download_wfs_box_label("6458364WFB", load_types=[{"loadType": "BOX", "count": 1}])
    assert captured[1][2]["loadTypes"] == [{"loadType": "BOX", "count": 1}]

    with patch.object(client, "_request_bytes", return_value=(b'{"error":"bad"}', "application/json")):
        with pytest.raises(ChannelAPIError, match="expected PDF bytes"):
            client.download_wfs_box_label("6458364WFB")
    client.close()


def test_hitl_gates_fail_closed_on_all_mutating_wfs_methods(tmp_path: Path):
    client = WalmartClient("id", "secret")

    # 1. create_wfs_shipment requires approved=True and sends flat JSON
    with pytest.raises(PermissionError, match="approved=True"):
        client.create_wfs_shipment("ORD-1", SAMPLE_ORIGIN, SAMPLE_ORDER_ITEMS, approved=False)

    captured = []

    def fake_req(method, path, *, params=None, json_body=None, extra_headers=None):
        captured.append((method, path, json_body, extra_headers))
        return {"payload": [{"shipmentId": "NEW123WFB"}]}

    with patch.object(client, "_request", side_effect=fake_req):
        res = client.create_wfs_shipment("ORD-1", SAMPLE_ORIGIN, SAMPLE_ORDER_ITEMS, approved=True)
        assert res["payload"][0]["shipmentId"] == "NEW123WFB"
        assert captured[0][0:2] == ("POST", "/v3/fulfillment/inbound-shipments")
        assert "header" not in captured[0][2]
        assert captured[0][2]["inboundOrderId"] == "ORD-1"

        # 2. confirm_wfs_carrier_quote gates + cost ceiling + quote_id check
        with pytest.raises(PermissionError, match="approved=True"):
            client.confirm_wfs_carrier_quote("6458364WFB", quote_id="Q1", approved=False)
        with pytest.raises(PermissionError, match="quoted_cost_usd"):
            client.confirm_wfs_carrier_quote("6458364WFB", quote_id="Q1", max_cost_usd=15.0, approved=True)
        with pytest.raises(PermissionError, match="exceeds max_cost_usd"):
            client.confirm_wfs_carrier_quote(
                "6458364WFB", quote_id="Q1", max_cost_usd=15.0, quoted_cost_usd=15.01, approved=True
            )
        with pytest.raises(ValueError, match="quote_id is required"):
            client.confirm_wfs_carrier_quote("6458364WFB", approved=True)

        client.confirm_wfs_carrier_quote(
            "6458364WFB", quote_id="Q1", max_cost_usd=15.0, quoted_cost_usd=10.27, approved=True
        )
        assert captured[1][0:2] == ("POST", "/v4/fulfillment/inbound-shipments-booking")
        assert captured[1][2] == {"payload": {"shipmentId": "6458364WFB", "quoteId": "Q1", "mode": "Parcel"}}
        assert captured[1][3] == WFS_GLOBAL_HEADERS

        client.confirm_wfs_carrier_quote("6458364WFB", quote_id="Q1", use_legacy=True, approved=True)
        assert captured[2][0:2] == ("POST", "/v3/fulfillment/carrier-rate-quote/confirm")
        assert captured[2][2] == {"shipmentId": "6458364WFB", "quoteId": "Q1"}

    # 3. download_wfs_carrier_label gate + wrapped payload + PDF check
    with pytest.raises(PermissionError, match="approved=True"):
        client.download_wfs_carrier_label("6458364WFB", approved=False)

    label_calls = []

    def fake_bytes(method, path, *, params=None, json_body=None, accept="application/pdf", extra_headers=None):
        label_calls.append((method, path, json_body, accept, extra_headers))
        return b"%PDF-1.4\ncarrier-label", "application/pdf"

    out_pdf = tmp_path / "carrier.pdf"
    with patch.object(client, "_request_bytes", side_effect=fake_bytes):
        pdf = client.download_wfs_carrier_label(
            "6458364WFB",
            ship_date="2026-12-20T12:00:00Z",
            approved=True,
            output_path=out_pdf,
        )
    assert pdf.startswith(b"%PDF")
    assert out_pdf.read_bytes() == pdf
    assert label_calls[0] == (
        "POST",
        "/v3/fulfillment/generate-label",
        {"payload": {"shipmentId": "6458364WFB", "labelType": "Parcel", "shipDate": "2026-12-20T12:00:00.000Z"}},
        "application/pdf",
        WFS_GLOBAL_HEADERS,
    )
    client.close()


class _FakeWFSClient:
    def __init__(self, *, live_quote_id: str = "Q-123", live_cost: float = 10.27):
        self.live_quote_id = live_quote_id
        self.live_cost = live_cost
        self.created_shipments = []
        self.confirmed = []
        self.carrier_labels = []
        self.quotes_created = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_wfs_shipments(self, **kwargs):
        return [
            {
                "inboundOrderId": "SILISLICK-TEST-01",
                "shipmentId": "6458364WFB",
                "status": "AWAITING_DELIVERY",
                "shipToAddress": {"fcName": "MCO1", "city": "Davenport", "stateCode": "FL", "postalCode": "33897"},
                "shipmentUnits": 1,
                "receivedUnits": 0,
                "carrierName": "WFS-FedEx",
                "trackingNo": ["556101698505"],
            }
        ]

    def get_wfs_shipment_items(self, shipment_id, **kwargs):
        return [{"sku": "RAIN5-RED", "itemQty": 1, "receivedQty": 0, "gtin": "08526849984766"}]

    def get_wfs_carrier_quote(self, shipment_id, **kwargs):
        return _sample_quote_response(self.live_quote_id, self.live_cost)

    def preview_wfs_inbound(self, order_id, return_address, order_items):
        return {
            "payload": [
                {
                    "previews": [
                        {
                            "preview": [
                                {
                                    "shipNode": "7853",
                                    "shipToAddress": {"fcName": "MCO1", "city": "Davenport", "stateCode": "FL", "postalCode": "33897"},
                                    "shipmentItems": order_items,
                                }
                            ]
                        }
                    ]
                }
            ]
        }

    def create_wfs_shipment(self, order_id, return_address, order_items, *, inbound_services=None, approved=False):
        assert approved is True
        self.created_shipments.append(order_id)
        return {"payload": [{"shipmentId": "NEW999WFB"}]}

    def download_wfs_box_label(self, shipment_id, *, output_path=None, **kwargs):
        data = b"%PDF-1.4\nbox"
        if output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(data)
        return data

    def create_wfs_carrier_quote(self, shipment_id, origin, packages, **kwargs):
        self.quotes_created.append((shipment_id, packages))
        return _sample_quote_response(self.live_quote_id, self.live_cost)

    def confirm_wfs_carrier_quote(self, shipment_id, **kwargs):
        assert kwargs.get("approved") is True
        self.confirmed.append((shipment_id, kwargs))
        return {"status": "BOOKED"}

    def download_wfs_carrier_label(self, shipment_id, *, output_path=None, **kwargs):
        assert kwargs.get("approved") is True
        self.carrier_labels.append(shipment_id)
        data = b"%PDF-1.4\ncarrier"
        if output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(data)
        return data


def test_silislick_wfs_cli_end_to_end_guardrails(tmp_path: Path, capsys):
    env_path = _write_test_env(tmp_path)
    manifest_path = _write_manifest(tmp_path)
    plans_dir = tmp_path / "plans"
    labels_dir = tmp_path / "labels"
    base_args = ["--env", str(env_path), "--plans-dir", str(plans_dir), "--labels-dir", str(labels_dir)]
    fake = _FakeWFSClient(live_quote_id="Q-123", live_cost=10.27)

    with patch.object(silislick_wfs.WalmartClient, "from_env", return_value=fake):
        assert silislick_wfs.main([*base_args, "status", "--shipment-id", "6458364WFB"]) == 0
        out = capsys.readouterr().out
        assert "6458364WFB" in out
        assert "RAIN5-RED" in out
        assert "$10.27" in out

        assert silislick_wfs.main([*base_args, "preview", "--manifest", str(manifest_path)]) == 0
        assert any(p.name.startswith("wfs_preview_") for p in plans_dir.iterdir())

        # create-shipment dry-run must NOT call API
        assert silislick_wfs.main([*base_args, "create-shipment", "--manifest", str(manifest_path)]) == 0
        assert fake.created_shipments == []
        assert any(p.name.startswith("wfs_shipment_plan_") for p in plans_dir.iterdir())

        # create-shipment --approve calls API
        assert silislick_wfs.main([*base_args, "create-shipment", "--manifest", str(manifest_path), "--approve"]) == 0
        assert fake.created_shipments == ["SILISLICK-TEST-01"]

        # box-label saves PDF
        assert silislick_wfs.main([*base_args, "box-label", "--shipment-id", "6458364WFB"]) == 0
        assert (labels_dir / "6458364WFB_wfs_box_label.pdf").read_bytes().startswith(b"%PDF")

        # quote parses --box LxWxH@WEIGHT
        assert silislick_wfs.main([*base_args, "quote", "--shipment-id", "6458364WFB", "--box", "19x13x12@31.2"]) == 0
        assert fake.quotes_created[0][1][0]["length"] == 19.0
        assert fake.quotes_created[0][1][0]["weight"] == 31.2

        # buy-label mismatch rejected
        with pytest.raises(PermissionError, match="does not match"):
            silislick_wfs.main([*base_args, "buy-label", "--shipment-id", "6458364WFB", "--quote-id", "WRONG", "--max-cost", "15", "--approve"])

        # buy-label over max-cost rejected
        with pytest.raises(PermissionError, match="exceeds --max-cost"):
            silislick_wfs.main([*base_args, "buy-label", "--shipment-id", "6458364WFB", "--quote-id", "Q-123", "--max-cost", "10.00", "--approve"])

        # buy-label dry-run without --approve does NOT book
        assert silislick_wfs.main([*base_args, "buy-label", "--shipment-id", "6458364WFB", "--quote-id", "Q-123", "--max-cost", "15.00"]) == 0
        assert fake.confirmed == []
        assert fake.carrier_labels == []

        # buy-label --approve books and saves PDF
        assert silislick_wfs.main([*base_args, "buy-label", "--shipment-id", "6458364WFB", "--quote-id", "Q-123", "--max-cost", "15.00", "--approve"]) == 0
        assert len(fake.confirmed) == 1
        assert fake.carrier_labels == ["6458364WFB"]
        assert (labels_dir / "6458364WFB_carrier_label.pdf").read_bytes().startswith(b"%PDF")
