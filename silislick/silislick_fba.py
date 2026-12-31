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
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SILISLICK_DIR = Path(__file__).resolve().parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.common import ChannelAPIError, DEFAULT_ENV_PATH, safe_float, safe_int  # noqa: E402
from clients.sp_api import AmazonSPAPIClient  # noqa: E402

PLANS_DIR = SILISLICK_DIR / "plans"
LABELS_DIR = SILISLICK_DIR / "labels"


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")


def _safe_slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned.strip("_") or "fba"


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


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


def cmd_create_plan(args: argparse.Namespace) -> int:
    name, raw_items = _load_manifest(args.manifest)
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
            }
            out_path = _write_json(PLANS_DIR / f"{_utc_stamp()}_fba_plan_dry_run_{_safe_slug(name)}.json", preview)
            print(f"[DRY-RUN] Staged FBA plan preview (no Amazon write): {out_path}")
            print(f"  Name: {name} | Origin: {origin_preview} | {len(items)} SKUs / {total_units} units")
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
        }
        out_path = _write_json(PLANS_DIR / f"fba_active_{_safe_slug(plan_id)}.json", receipt)
        print(f"CREATED FBA Inbound Plan: {plan_id} ({name})")
        print(f"  Origin : {receipt['origin']} | {receipt['total_skus']} SKUs / {receipt['total_units']} units")
        print(f"  Receipt: {out_path}")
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

    p_cr = sub.add_parser("create-plan", help="Create Inbound Plan + generate packing groups (HITL --approve)")
    p_cr.add_argument("--manifest", type=Path, required=True)
    p_cr.add_argument("--approve", action="store_true")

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
        "create-plan": cmd_create_plan,
        "pack-boxes": cmd_pack_boxes,
        "quote-carrier": cmd_quote_carrier,
        "confirm-and-buy": cmd_confirm_and_buy,
        "cancel-plan": cmd_cancel_plan,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
