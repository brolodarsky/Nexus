"""
silislick_wfs.py — End-to-End Walmart WFS Inbound & Preferred Carrier CLI.

Handles WFS boxes without touching `silislick.db` or manually filling Seller Center forms:
- Read-only: `status`, `preview`, `quote`, `box-label`
- Strictly HITL-gated (fail closed unless `--approve` is passed):
  - `create-shipment` (stages a dry-run plan JSON in `silislick/plans/` without `--approve`)
  - `buy-label` (verifies live `quoteId` & `--max-cost` ceiling before booking/downloading)

All personal return-address/contact details stay in `silislick/.env` (`WFS_RETURN_*`).
Downloaded PDFs are saved to `silislick/labels/` (gitignored).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.common import ChannelAPIError, DEFAULT_ENV_PATH, safe_float, safe_int  # noqa: E402
from clients.walmart import (  # noqa: E402
    WalmartClient,
    format_wfs_return_address,
    load_wfs_origin_from_env,
    validate_wfs_parcel_packages,
)

PLANS_DIR = SILISLICK_DIR / "plans"
LABELS_DIR = SILISLICK_DIR / "labels"


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")


def _safe_slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned.strip("_") or "wfs"


def parse_box_spec(spec: str) -> dict[str, Any]:
    """Parse a box spec like `19x13x12@31.2` (`LxWxH@WEIGHT` in inches and pounds)."""
    match = re.fullmatch(
        r"\s*(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)\s*@\s*(\d+(?:\.\d+)?)\s*",
        spec,
    )
    if not match:
        raise ValueError(f"Invalid --box spec {spec!r}; expected format LxWxH@WEIGHT (e.g. 19x13x12@31.2)")
    length, width, height, weight = (float(g) for g in match.groups())
    return {
        "length": length,
        "width": width,
        "height": height,
        "weight": weight,
        "lengthUOM": "IN",
        "weightUOM": "LB",
    }


def _extract_quote_payload(quote_resp: dict[str, Any]) -> dict[str, Any]:
    payload = quote_resp.get("payload")
    if isinstance(payload, dict):
        return payload
    return quote_resp


def _extract_quote_summary(quote_resp: dict[str, Any]) -> dict[str, Any]:
    payload = _extract_quote_payload(quote_resp)
    rate_quote = payload.get("rateQuote") if isinstance(payload.get("rateQuote"), dict) else {}
    packages = payload.get("shipmentPackages") or []
    first_pkg = packages[0] if isinstance(packages, list) and packages and isinstance(packages[0], dict) else {}
    carrier = payload.get("carrier") if isinstance(payload.get("carrier"), dict) else {}
    dest = payload.get("destinationLocation") if isinstance(payload.get("destinationLocation"), dict) else {}

    net_charge = rate_quote.get("netCharge")
    if net_charge is None:
        net_charge = first_pkg.get("netCharge")
    billing_weight = rate_quote.get("totalBillingWeight")
    if billing_weight is None:
        billing_weight = first_pkg.get("billingWeight")
    quote_id = str(payload.get("quoteId") or rate_quote.get("quoteId") or "").strip()
    return {
        "quote_id": quote_id,
        "shipment_id": str(payload.get("shipmentId") or "").strip(),
        "carrier_id": str(carrier.get("carrierId") or carrier.get("carrierName") or "").strip(),
        "destination_fc": str(dest.get("locationName") or "").strip(),
        "net_charge_usd": safe_float(net_charge) if net_charge is not None else None,
        "billing_weight_lb": safe_float(billing_weight) if billing_weight is not None else None,
        "status": str(rate_quote.get("status") or "").strip(),
        "eta": str(payload.get("estimatedDeliveryDateTime") or rate_quote.get("estimatedDeliveryDateTime") or "").strip(),
        "packages": packages if isinstance(packages, list) else [],
    }


def _load_manifest(manifest_path: Path, env_path: Path) -> tuple[str, dict[str, str], list[dict[str, Any]], dict[str, Any] | None]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    inbound_order_id = str(raw.get("inboundOrderId") or "").strip()
    if not inbound_order_id:
        raise ValueError(f"Manifest {manifest_path} missing required 'inboundOrderId'")
    order_items = raw.get("orderItems")
    if not isinstance(order_items, list) or not order_items:
        raise ValueError(f"Manifest {manifest_path} missing non-empty 'orderItems' list")
    raw_addr = raw.get("returnAddress")
    if isinstance(raw_addr, dict):
        return_address = format_wfs_return_address(raw_addr)
    else:
        return_address = format_wfs_return_address(load_wfs_origin_from_env(env_path))
    inbound_services = raw.get("inboundServices") if isinstance(raw.get("inboundServices"), dict) else None
    return inbound_order_id, return_address, order_items, inbound_services


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def cmd_status(args: argparse.Namespace) -> int:
    with WalmartClient.from_env(args.env) as wc:
        shipments = wc.get_wfs_shipments(
            shipment_id=args.shipment_id,
            status=args.status,
            from_created_date=args.from_date,
            to_created_date=args.to_date,
        )
        if not shipments:
            print("No matching WFS shipments found.")
            return 0

        details: list[dict[str, Any]] = []
        for shp in shipments:
            sid = str(shp.get("shipmentId") or "").strip()
            entry: dict[str, Any] = {"shipment": shp}
            if args.shipment_id and sid:
                entry["items"] = wc.get_wfs_shipment_items(sid)
                try:
                    entry["quote"] = wc.get_wfs_carrier_quote(sid, mode=args.mode, use_legacy=args.legacy)
                except ChannelAPIError as exc:
                    entry["quote_error"] = str(exc)
            details.append(entry)

    if args.json:
        print(json.dumps(details, indent=2))
        return 0

    for entry in details:
        shp = entry["shipment"]
        sid = shp.get("shipmentId", "?")
        ship_to = shp.get("shipToAddress") or {}
        fc = ship_to.get("fcName") or ""
        loc = f"{ship_to.get('city', '')}, {ship_to.get('stateCode', '')} {ship_to.get('postalCode', '')}".strip()
        tracking = ", ".join(shp.get("trackingNo") or []) or "none"
        print(
            f"\n=== WFS SHIPMENT {sid} ({shp.get('status', 'UNKNOWN')}) ===\n"
            f"  Order ID : {shp.get('inboundOrderId', '')}\n"
            f"  Dest FC  : {fc} ({loc})\n"
            f"  Units    : {shp.get('shipmentUnits', 0)} shipped / {shp.get('receivedUnits', 0)} received\n"
            f"  Carrier  : {shp.get('carrierName', '') or 'none'} | Tracking: {tracking}\n"
            f"  Created  : {shp.get('createdDate', '')} | ETA: {shp.get('updatedExpectedDeliveryDate') or shp.get('expectedDeliveryDate', '')}"
        )
        if "items" in entry:
            items = entry["items"]
            print(f"  Items ({len(items)} SKUs):")
            for it in items:
                print(
                    f"    - {it.get('sku', '?'):20} | qty={safe_int(it.get('itemQty')):3d} "
                    f"(rcvd={safe_int(it.get('receivedQty'))}) | gtin={it.get('gtin', '')}"
                )
        if "quote" in entry:
            qs = _extract_quote_summary(entry["quote"])
            cost_str = f"${qs['net_charge_usd']:.2f}" if qs["net_charge_usd"] is not None else "n/a"
            wt_str = f"{qs['billing_weight_lb']:.1f} lb" if qs["billing_weight_lb"] is not None else "n/a"
            print(
                f"  Carrier Quote: quoteId={qs['quote_id']} | netCharge={cost_str} | "
                f"billingWeight={wt_str} | status={qs['status']} | ETA={qs['eta']}"
            )
            for pkg in qs["packages"]:
                print(
                    f"    - Box #{pkg.get('packageSequenceNumber', 1)}: "
                    f"{pkg.get('length')}x{pkg.get('width')}x{pkg.get('height')} {pkg.get('lengthUOM', 'IN')} "
                    f"@ {pkg.get('weight')} {pkg.get('weightUOM', 'LB')}"
                )
        elif "quote_error" in entry:
            print(f"  Carrier Quote: unavailable ({entry['quote_error']})")
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    order_id, return_address, order_items, _ = _load_manifest(args.manifest, args.env)
    with WalmartClient.from_env(args.env) as wc:
        resp = wc.preview_wfs_inbound(order_id, return_address, order_items)

    out_path = args.plans_dir / f"wfs_preview_{_utc_stamp()}_{_safe_slug(order_id)}.json"
    _write_json(out_path, resp)

    print(f"\n=== WFS INBOUND PREVIEW: {order_id} ===")
    for entry in resp.get("payload") or []:
        for pset in entry.get("previews") or []:
            for dest in pset.get("preview") or []:
                addr = dest.get("shipToAddress") or {}
                items = dest.get("shipmentItems") or []
                total_qty = sum(safe_int(i.get("itemQty")) for i in items)
                print(
                    f"  - Node {dest.get('shipNode', '?')} / {addr.get('fcName', '?')} "
                    f"({addr.get('city', '')}, {addr.get('stateCode', '')} {addr.get('postalCode', '')}) | "
                    f"{len(items)} SKUs / {total_qty} units"
                )
    print(f"Saved JSON: {out_path}")
    return 0


def cmd_create_shipment(args: argparse.Namespace) -> int:
    order_id, return_address, order_items, inbound_services = _load_manifest(args.manifest, args.env)
    total_qty = sum(safe_int(i.get("itemQty")) for i in order_items)

    if not args.approve:
        plan = {
            "dry_run": True,
            "action": "create_wfs_shipment",
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "inboundOrderId": order_id,
            "returnCityStatePostal": f"{return_address['city']}, {return_address['stateCode']} {return_address['postalCode']}",
            "skuCount": len(order_items),
            "totalUnits": total_qty,
            "orderItems": order_items,
            "inboundServices": inbound_services,
        }
        plan_path = args.plans_dir / f"wfs_shipment_plan_{_utc_stamp()}_{_safe_slug(order_id)}.json"
        _write_json(plan_path, plan)
        print(
            f"\n[DRY-RUN] Staged WFS shipment plan ({len(order_items)} SKUs / {total_qty} units) "
            f"for {order_id}.\nSaved plan: {plan_path}\n"
            f"Re-run with `--approve` to call POST /v3/fulfillment/inbound-shipments."
        )
        return 0

    with WalmartClient.from_env(args.env) as wc:
        resp = wc.create_wfs_shipment(
            order_id,
            return_address,
            order_items,
            inbound_services=inbound_services,
            approved=True,
        )
    receipt_path = args.plans_dir / f"wfs_shipment_receipt_{_utc_stamp()}_{_safe_slug(order_id)}.json"
    _write_json(receipt_path, resp)
    print(f"\nCreated WFS inbound shipment for {order_id}. Saved receipt: {receipt_path}")
    for row in resp.get("payload") or []:
        print(f"  - shipmentId: {row.get('shipmentId', '?')}")
    return 0


def cmd_box_label(args: argparse.Namespace) -> int:
    ext = "pdf" if args.format.upper() == "PDF" else args.format.lower()
    out_path = args.out or (args.labels_dir / f"{_safe_slug(args.shipment_id)}_wfs_box_label.{ext}")
    load_types = [{"loadType": args.load_type, "count": int(args.count)}] if args.count is not None else None

    with WalmartClient.from_env(args.env) as wc:
        data = wc.download_wfs_box_label(
            args.shipment_id,
            label_size=args.size,
            label_format=args.format,
            load_types=load_types,
            output_path=out_path,
        )
    print(f"Saved WFS receiving box label ({len(data)} bytes): {out_path}")
    return 0


def _collect_packages_from_args(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.box:
        return validate_wfs_parcel_packages([parse_box_spec(s) for s in args.box])
    single_vals = (args.length, args.width, args.height, args.weight)
    if all(v is not None for v in single_vals):
        return validate_wfs_parcel_packages(
            [{"length": args.length, "width": args.width, "height": args.height, "weight": args.weight}]
        )
    raise ValueError("Provide either repeatable --box LxWxH@WEIGHT or all of --length --width --height --weight.")


def cmd_quote(args: argparse.Namespace) -> int:
    packages = _collect_packages_from_args(args)
    origin = load_wfs_origin_from_env(args.env)
    with WalmartClient.from_env(args.env) as wc:
        resp = wc.create_wfs_carrier_quote(
            args.shipment_id,
            origin,
            packages,
            mode=args.mode,
            use_legacy=args.legacy,
        )

    out_path = args.plans_dir / f"wfs_quote_{_utc_stamp()}_{_safe_slug(args.shipment_id)}.json"
    _write_json(out_path, resp)
    qs = _extract_quote_summary(resp)
    cost_str = f"${qs['net_charge_usd']:.2f}" if qs["net_charge_usd"] is not None else "n/a"
    wt_str = f"{qs['billing_weight_lb']:.1f} lb" if qs["billing_weight_lb"] is not None else "n/a"
    print(
        f"\n=== WFS CARRIER RATE QUOTE (READ-ONLY): {args.shipment_id} ===\n"
        f"  quoteId       : {qs['quote_id']}\n"
        f"  netCharge     : {cost_str}\n"
        f"  billingWeight : {wt_str}\n"
        f"  destinationFC : {qs['destination_fc']}\n"
        f"  ETA           : {qs['eta']}\n"
        f"  Saved JSON    : {out_path}"
    )
    return 0


def cmd_buy_label(args: argparse.Namespace) -> int:
    out_path = args.out or (args.labels_dir / f"{_safe_slug(args.shipment_id)}_carrier_label.pdf")
    with WalmartClient.from_env(args.env) as wc:
        live_quote = wc.get_wfs_carrier_quote(args.shipment_id, mode=args.mode, use_legacy=args.legacy)
        qs = _extract_quote_summary(live_quote)

        if qs["quote_id"] != str(args.quote_id):
            raise PermissionError(
                f"Live quoteId {qs['quote_id']!r} does not match requested --quote-id {args.quote_id!r}; aborting."
            )
        if qs["net_charge_usd"] is None:
            raise PermissionError("Live carrier quote is missing netCharge; refusing to book blindly.")
        if qs["net_charge_usd"] > float(args.max_cost):
            raise PermissionError(
                f"Live netCharge ${qs['net_charge_usd']:.2f} exceeds --max-cost ${float(args.max_cost):.2f}; aborting."
            )

        if not args.approve:
            print(
                f"\n[DRY-RUN] Carrier label purchase check PASSED (NOT purchased):\n"
                f"  shipmentId    : {args.shipment_id}\n"
                f"  destinationFC : {qs['destination_fc']}\n"
                f"  quoteId       : {qs['quote_id']}\n"
                f"  live netCharge: ${qs['net_charge_usd']:.2f} (<= max-cost ${float(args.max_cost):.2f})\n"
                f"  output PDF    : {out_path}\n"
                f"Re-run with `--approve` to book and download the carrier label."
            )
            return 0

        booking = wc.confirm_wfs_carrier_quote(
            args.shipment_id,
            quote_id=qs["quote_id"],
            mode=args.mode,
            max_cost_usd=float(args.max_cost),
            quoted_cost_usd=qs["net_charge_usd"],
            use_legacy=args.legacy,
            approved=True,
        )
        pdf_bytes = wc.download_wfs_carrier_label(
            args.shipment_id,
            ship_date=args.ship_date,
            label_type=args.mode,
            use_legacy=args.legacy,
            approved=True,
            output_path=out_path,
        )

    receipt_path = args.plans_dir / f"wfs_booking_receipt_{_utc_stamp()}_{_safe_slug(args.shipment_id)}.json"
    _write_json(
        receipt_path,
        {
            "shipment_id": args.shipment_id,
            "quote_id": qs["quote_id"],
            "net_charge_usd": qs["net_charge_usd"],
            "max_cost_usd": float(args.max_cost),
            "label_path": str(out_path),
            "label_bytes": len(pdf_bytes),
            "booking_response": booking,
        },
    )
    print(
        f"Booked quote {qs['quote_id']} (${qs['net_charge_usd']:.2f}) and saved carrier label "
        f"({len(pdf_bytes)} bytes): {out_path}\nSaved receipt: {receipt_path}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SiliSlick Walmart WFS Inbound & Preferred Carrier CLI")
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--plans-dir", type=Path, default=PLANS_DIR)
    parser.add_argument("--labels-dir", type=Path, default=LABELS_DIR)

    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Inspect WFS shipment(s), items, and FedEx quote (read-only)")
    p_status.add_argument("--shipment-id")
    p_status.add_argument("--from-date")
    p_status.add_argument("--to-date")
    p_status.add_argument("--status")
    p_status.add_argument("--mode", default="Parcel")
    p_status.add_argument("--legacy", action="store_true")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_prev = sub.add_parser("preview", help="Preview WFS FC routing from a manifest JSON (read-only)")
    p_prev.add_argument("--manifest", type=Path, required=True)
    p_prev.set_defaults(func=cmd_preview)

    p_create = sub.add_parser("create-shipment", help="Create a WFS inbound shipment (requires --approve)")
    p_create.add_argument("--manifest", type=Path, required=True)
    p_create.add_argument("--approve", action="store_true")
    p_create.set_defaults(func=cmd_create_shipment)

    p_box = sub.add_parser("box-label", help="Download WFS FC receiving box label PDF")
    p_box.add_argument("--shipment-id", required=True)
    p_box.add_argument("--size", default="X4_6")
    p_box.add_argument("--format", default="PDF")
    p_box.add_argument("--load-type", default="BOX")
    p_box.add_argument("--count", type=int, default=None, help="Optional loadTypes count (omitted by default; Walmart returned 520 on live test)")
    p_box.add_argument("--out", type=Path)
    p_box.set_defaults(func=cmd_box_label)

    p_quote = sub.add_parser("quote", help="Request a read-only WFS carrier rate quote")
    p_quote.add_argument("--shipment-id", required=True)
    p_quote.add_argument("--box", action="append", help="Repeatable box spec LxWxH@WEIGHT (e.g. 19x13x12@31.2)")
    p_quote.add_argument("--length", type=float)
    p_quote.add_argument("--width", type=float)
    p_quote.add_argument("--height", type=float)
    p_quote.add_argument("--weight", type=float)
    p_quote.add_argument("--mode", default="Parcel")
    p_quote.add_argument("--legacy", action="store_true")
    p_quote.set_defaults(func=cmd_quote)

    p_buy = sub.add_parser("buy-label", help="Confirm quote & download carrier label PDF (HITL-gated)")
    p_buy.add_argument("--shipment-id", required=True)
    p_buy.add_argument("--quote-id", required=True)
    p_buy.add_argument("--max-cost", type=float, required=True, help="Hard USD ceiling verified against live netCharge")
    p_buy.add_argument("--ship-date")
    p_buy.add_argument("--mode", default="Parcel")
    p_buy.add_argument("--legacy", action="store_true")
    p_buy.add_argument("--out", type=Path)
    p_buy.add_argument("--approve", action="store_true")
    p_buy.set_defaults(func=cmd_buy_label)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
