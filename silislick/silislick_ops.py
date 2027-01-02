"""
silislick_ops.py — Headless Multi-Channel Order Poller, Daily Checkup, Backup & Operator Alert Runner.

Strictly read-only toward all external marketplaces (zero unattended writes):
1. Polls recent orders/labels across live API channels (Walmart v3, Amazon SP-API, GoShippo,
   plus Temu Partner API and TikTok Shop US Open API automatically once keys land in `silislick/.env`).
2. Automatically promotes the first run after 08:30 ET each day to a full `daily_ops_check` X-Ray
   (Shopify + Walmart + Amazon FBA + Shippo + credential rotation check) and performs a Monday weekly
   online SQLite backup (`sqlite3.Connection.backup()`).
3. Runs `apply_shipped_order_deductions()` idempotently so newly shipped self-fulfilled orders
   decrement the unified `owned_local` pool exactly once (with automatic Starter Set BOM fallback).
4. Sends explicit `SiliSlick Agent` Telegram alerts to Bill ONLY on new deductions, unnotified P0s
   (12h dedupe), or fresh daily/weekly digests outside quiet hours (21:00–08:30 ET).

Register as a single Windows Scheduled Task (`SiliSlick-OpsPoller`, every 2h 08:30–20:30 local time,
`StartWhenAvailable`) via `--register-schedule`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from dotenv import dotenv_values

SILISLICK_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SILISLICK_DIR.parent
if str(SILISLICK_DIR) not in sys.path:
    sys.path.insert(0, str(SILISLICK_DIR))

from clients.common import ChannelAPIError, ChannelAuthError, DEFAULT_ENV_PATH, load_silislick_env  # noqa: E402
from clients.shippo import ShippoClient  # noqa: E402
from clients.sp_api import AmazonSPAPIClient  # noqa: E402
from clients.temu import TemuClient  # noqa: E402
from clients.tiktok import TikTokShopClient  # noqa: E402
from clients.walmart import WalmartClient  # noqa: E402
from ops_db import (  # noqa: E402
    BACKUPS_DIR,
    DEFAULT_DB_PATH,
    LOGS_DIR,
    OWNED_LOCAL_BASELINE_UTC,
    apply_shipped_order_deductions,
    backup_sqlite_db,
    build_upc_lookup,
    ensure_ops_schema,
    record_alert,
    utc_now_iso,
)
import silislick_ledger as ledger  # noqa: E402
import silislick_xray as xray  # noqa: E402

EASTERN_TZ = ZoneInfo("America/New_York")
TASK_NAME = "SiliSlick-OpsPoller"
LATEST_POLL_PATH = LOGS_DIR / "latest_ops_poll.json"


def _now_eastern() -> dt.datetime:
    return dt.datetime.now(EASTERN_TZ)


def _is_quiet_hours(now_et: dt.datetime | None = None) -> bool:
    """Protocol §5.3 quiet hours: hold non-urgent digests between 21:00 and 08:30 ET."""
    t = (now_et or _now_eastern()).time()
    return t >= dt.time(21, 0) or t < dt.time(8, 30)


def _resolve_telegram_creds(env_path: Path = DEFAULT_ENV_PATH) -> tuple[str, str]:
    """Resolve Bill's operator Telegram bot token + chat_id without printing secrets."""
    s_env = load_silislick_env(env_path) if env_path.exists() else {}
    token = s_env.get("SILISLICK_TELEGRAM_BOT_TOKEN", "")
    chat_id = s_env.get("SILISLICK_TELEGRAM_CHAT_ID", "")
    if token and chat_id:
        return token, chat_id

    # Fallback to workstation Nexus root `.env` bot + enrolled operator chat state
    root_env_path = PROJECT_ROOT / ".env"
    if not token and root_env_path.exists():
        root_env = dotenv_values(root_env_path)
        token = (root_env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    state_path = PROJECT_ROOT / "logs" / "telegram_state.json"
    if not chat_id and state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            cid = state.get("enrolled_chat_id")
            if cid:
                chat_id = str(cid)
        except (ValueError, OSError):
            pass
    return token, chat_id


def send_operator_telegram(text: str, *, env_path: Path = DEFAULT_ENV_PATH) -> bool:
    """Deliver a plain-text Telegram message signed by `SiliSlick Agent` to Bill's operator chat."""
    token, chat_id = _resolve_telegram_creds(env_path)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = httpx.post(
            url,
            json={"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": True},
            timeout=20.0,
        )
        return resp.status_code == 200 and bool(resp.json().get("ok"))
    except Exception:
        return False


def _has_daily_check_today(conn, today_et: str) -> bool:
    """Idempotency guard checking whether a full `daily_ops_check` already succeeded today (ET)."""
    row = conn.execute(
        """
        SELECT started_at FROM sync_runs
        WHERE job_name = 'daily_ops_check'
          AND status IN ('success', 'partial')
        ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if not row:
        return False
    try:
        started_dt = dt.datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
        return started_dt.astimezone(EASTERN_TZ).date().isoformat() == today_et
    except ValueError:
        return row["started_at"][:10] == today_et


def _needs_weekly_backup(backups_dir: Path = BACKUPS_DIR) -> bool:
    """Return True if no weekly SQLite backup exists from the past 6 days."""
    existing = sorted(backups_dir.glob("silislick_weekly_*.db"), key=lambda p: p.name, reverse=True)
    if not existing:
        return True
    age_secs = dt.datetime.now().timestamp() - existing[0].stat().st_mtime
    return age_secs > (6 * 86400)


def _pull_walmart_recent_orders(conn, env_path: Path, snapshot_date: str) -> dict[str, Any]:
    """Lightweight Walmart order poll (SF + WFS) since `2026-12-14` without pulling full catalog."""
    since_date = "2026-12-14"
    open_sf: list[dict[str, Any]] = []
    with WalmartClient.from_env(env_path) as wc:
        wc.refresh_token()
        orders_sf = wc.list_orders(since_date, limit=50)
        orders_wfs = wc.list_orders(since_date, ship_node_type="WFSFulfilled", limit=50)
    all_orders = {str(o["purchaseOrderId"]): o for o in orders_sf + orders_wfs if o.get("purchaseOrderId")}
    for oid, o in all_orders.items():
        ship_info = o.get("shippingInfo") or {}
        node_type = (o.get("shipNode") or {}).get("type") or "SellerFulfilled"
        order_date = xray._ms_to_iso(o.get("orderDate"))
        ship_by = xray._ms_to_iso(ship_info.get("estimatedShipDate"))
        lines = (o.get("orderLines") or {}).get("orderLine") or []
        if isinstance(lines, dict):
            lines = [lines]
        items = []
        statuses = []
        subtotal = 0.0
        shipping = 0.0
        for idx, ln in enumerate(lines):
            sku = ((ln.get("item") or {}).get("sku") or "").strip()
            qty = int(((ln.get("orderLineQuantity") or {}).get("amount")) or 0)
            line_statuses = (ln.get("orderLineStatuses") or {}).get("orderLineStatus") or []
            st = (line_statuses[0].get("status") if line_statuses else "") or "Unknown"
            statuses.append(st)
            charges = (ln.get("charges") or {}).get("charge") or []
            if isinstance(charges, dict):
                charges = [charges]
            for ch in charges:
                amt = float(((ch.get("chargeAmount") or {}).get("amount")) or 0.0)
                if (ch.get("chargeType") or "").upper() == "SHIPPING":
                    shipping += amt
                else:
                    subtotal += amt
            items.append({"line_id": str(ln.get("lineNumber") or f"{idx}:{sku}"), "sku": sku, "qty": qty, "status": st})
        agg_status = statuses[0] if len(set(statuses)) == 1 and statuses else ",".join(sorted(set(statuses)))
        xray._upsert_channel_order(
            conn,
            platform="walmart",
            order_id=oid,
            order_date=order_date,
            ship_by_date=ship_by,
            fulfillment_mode=node_type,
            status=agg_status,
            items=items,
            snapshot_date=snapshot_date,
            subtotal_usd=subtotal,
            shipping_usd=shipping,
        )
        if node_type == "SellerFulfilled" and any(s in ("Created", "Acknowledged") for s in statuses):
            open_sf.append({"order_id": oid, "ship_by_date": ship_by, "status": agg_status, "items": items})
            record_alert(
                conn,
                severity="P0",
                platform="walmart",
                target=oid,
                condition="open_sf_dispatch_sla",
                message=f"Open Walmart SF order {oid} ({items}) status={agg_status} ship_by={ship_by}",
                payload={"order_id": oid, "items": items},
            )
    return {"orders_count": len(all_orders), "open_sf_orders": open_sf}


def _collect_unnotified_p0s(conn) -> list[dict[str, Any]]:
    """Return active P0 alerts not yet notified within the past 12 hours (Protocol §5.3 dedupe)."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=12)).replace(microsecond=0).isoformat()
    rows = conn.execute(
        """
        SELECT id, platform, target, condition, message, last_notified_at
        FROM alert_events
        WHERE severity = 'P0' AND resolved = 0
          AND (last_notified_at = '' OR last_notified_at < ?)
        ORDER BY id ASC
        """,
        (cutoff,),
    ).fetchall()
    return [dict(r) for r in rows]


def _format_notification(
    *,
    job_label: str,
    deductions: list[dict[str, Any]],
    p0_alerts: list[dict[str, Any]],
    errors: list[str],
    promoted_daily: bool,
    weekly_backup: str,
    owned_total: int,
    missing_apis: list[str],
) -> str:
    """Format a plain-English, operator-ready Telegram update explicitly signed by `SiliSlick Agent`."""
    lines = [f"SiliSlick Agent Checkup ({job_label}):"]
    if deductions:
        lines.append(f"\nInventory Auto-Deducted ({len(deductions)} shipped line(s)):")
        for d in deductions:
            aff = ", ".join(f"{a['sku']}={a['new_qty']}" for a in d["affected"])
            lines.append(f"• {d['platform'].title()} {d['order_id']}: -{d['units_deducted']} {d['canonical_sku']} ({d['resolution_mode']}; left: {aff})")
    if p0_alerts:
        lines.append(f"\nP0 Alerts ({len(p0_alerts)}):")
        for a in p0_alerts[:8]:
            lines.append(f"• [{a['platform']}] {a['message']}")
        if len(p0_alerts) > 8:
            lines.append(f"• ...and {len(p0_alerts) - 8} more in silislick.db alert_events")
    if errors:
        lines.append(f"\nErrors ({len(errors)}):")
        for e in errors[:5]:
            lines.append(f"• {e}")
    if promoted_daily or weekly_backup:
        lines.append(f"\nOwned Local Stock: {owned_total} units")
    if weekly_backup:
        lines.append(f"Weekly DB Backup: {Path(weekly_backup).name}")
    if missing_apis and promoted_daily:
        lines.append(f"Manual-only channels (no keys yet in silislick/.env): {', '.join(missing_apis)}")
    lines.append("\n- SiliSlick Agent")
    return "\n".join(lines)


def run_ops_job(
    job: str = "poll_orders",
    *,
    db_path: Path = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
    notify: bool = True,
    notify_now: bool = False,
) -> dict[str, Any]:
    """Execute a read-only SiliSlick polling/checkup job and auto-deduct newly shipped self-ship orders."""
    now_et = _now_eastern()
    today_et = now_et.date().isoformat()
    started_at = utc_now_iso()
    snapshot_date = started_at[:10]

    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        promoted_daily = job == "daily_ops_check" or (
            job == "poll_orders"
            and now_et.time() >= dt.time(8, 30)
            and not _has_daily_check_today(conn, today_et)
        )
        run_weekly = job == "weekly_digest" or (
            promoted_daily and now_et.weekday() == 0 and now_et.time() >= dt.time(9, 0) and _needs_weekly_backup()
        )
        effective_job = "weekly_digest" if job == "weekly_digest" else ("daily_ops_check" if promoted_daily else "poll_orders")
        run_id = conn.execute(
            "INSERT INTO sync_runs (job_name, platform, mode, status, started_at) VALUES (?, 'all', 'read_only', 'running', ?)",
            (effective_job, started_at),
        ).lastrowid

    channel_results: dict[str, Any] = {}
    errors: list[str] = []
    missing_apis: list[str] = []
    weekly_backup_path = ""

    if run_weekly:
        weekly_backup_path = str(backup_sqlite_db(db_path, BACKUPS_DIR, tag="weekly"))

    if promoted_daily or job == "weekly_digest":
        # Full multi-channel X-Ray (Walmart + Shopify + Amazon + Shippo + optional Temu/TikTok)
        xray_report = xray.run_xray(db_path, env_path, channel="all", json_out=LOGS_DIR / "latest_xray.json")
        channel_results["xray_status"] = xray_report["status"]
        channel_results["alerts_recorded"] = xray_report["alerts_recorded"]
        errors.extend(xray_report["errors"])
        for label, is_ready in (
            ("Temu", TemuClient.is_configured(env_path)),
            ("TikTok Shop", TikTokShopClient.is_configured(env_path)),
        ):
            if not is_ready:
                missing_apis.append(label)
    else:
        with ledger.connect_db(db_path) as conn:
            ensure_ops_schema(conn)
            upc_lookup = build_upc_lookup(conn)
            try:
                channel_results["walmart"] = _pull_walmart_recent_orders(conn, env_path, snapshot_date)
            except (ChannelAuthError, ChannelAPIError) as exc:
                errors.append(f"Walmart poll error: {exc}")

            if AmazonSPAPIClient.is_configured(env_path):
                try:
                    channel_results["amazon"] = xray.pull_amazon_xray(
                        conn,
                        env_path,
                        upc_lookup,
                        snapshot_date,
                        orders_created_after="2026-12-14T00:00:00Z",
                        include_fba_summaries=False,
                    )
                except (ChannelAuthError, ChannelAPIError) as exc:
                    errors.append(f"Amazon SP-API poll error: {exc}")

            if ShippoClient.is_configured(env_path):
                try:
                    channel_results["shippo"] = xray.pull_shippo_xray(conn, env_path, snapshot_date, results=15)
                except (ChannelAuthError, ChannelAPIError) as exc:
                    errors.append(f"Shippo poll error: {exc}")

            if TemuClient.is_configured(env_path):
                try:
                    channel_results["temu"] = xray.pull_temu_xray(conn, env_path, snapshot_date)
                except (ChannelAuthError, ChannelAPIError) as exc:
                    errors.append(f"Temu poll error: {exc}")
            else:
                missing_apis.append("Temu")

            if TikTokShopClient.is_configured(env_path):
                try:
                    channel_results["tiktok"] = xray.pull_tiktok_xray(conn, env_path, snapshot_date)
                except (ChannelAuthError, ChannelAPIError) as exc:
                    errors.append(f"TikTok poll error: {exc}")
            else:
                missing_apis.append("TikTok Shop")

    # Apply idempotent possession-boundary deductions for newly shipped self-fulfilled orders
    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        deductions = apply_shipped_order_deductions(conn, baseline_utc=OWNED_LOCAL_BASELINE_UTC)
        owned_total = conn.execute(
            "SELECT COALESCE(SUM(qty), 0) FROM stock_pools WHERE pool_name = ? AND disposition = 'sellable_clean'",
            (ledger.POOL_OWNED_LOCAL,),
        ).fetchone()[0]
        p0_alerts = _collect_unnotified_p0s(conn)

        should_push = False
        if notify:
            quiet = _is_quiet_hours(now_et) and not notify_now
            if deductions or p0_alerts:
                should_push = not quiet or bool(p0_alerts and notify_now)
            elif (promoted_daily or job == "weekly_digest") and not quiet:
                should_push = True

        notified = False
        if should_push:
            msg = _format_notification(
                job_label=effective_job,
                deductions=deductions,
                p0_alerts=p0_alerts,
                errors=errors,
                promoted_daily=promoted_daily or job == "weekly_digest",
                weekly_backup=weekly_backup_path,
                owned_total=int(owned_total),
                missing_apis=missing_apis,
            )
            notified = send_operator_telegram(msg, env_path=env_path)
            if notified and p0_alerts:
                now_ts = utc_now_iso()
                ids = [a["id"] for a in p0_alerts]
                conn.executemany(
                    "UPDATE alert_events SET last_notified_at = ? WHERE id = ?",
                    [(now_ts, aid) for aid in ids],
                )

        finished_at = utc_now_iso()
        status = "success" if not errors else ("partial" if channel_results else "failed")
        summary = {
            "effective_job": effective_job,
            "promoted_daily": promoted_daily,
            "weekly_backup": weekly_backup_path,
            "deductions_count": len(deductions),
            "deductions": deductions,
            "owned_local_total": int(owned_total),
            "unnotified_p0_count": len(p0_alerts),
            "telegram_notified": notified,
            "missing_apis": missing_apis,
            "channels": channel_results,
            "errors": errors,
        }
        conn.execute(
            "UPDATE sync_runs SET status = ?, finished_at = ?, summary_json = ?, error_message = ? WHERE id = ?",
            (status, finished_at, json.dumps(summary), "\n".join(errors), run_id),
        )

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    result = {
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "status": status,
        **summary,
    }
    LATEST_POLL_PATH.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def print_status(db_path: Path = DEFAULT_DB_PATH) -> None:
    """Display recent `sync_runs`, `order_inventory_deductions`, credentials, and active alerts."""
    with ledger.connect_db(db_path) as conn:
        ensure_ops_schema(conn)
        owned_total = conn.execute(
            "SELECT COALESCE(SUM(qty), 0) FROM stock_pools WHERE pool_name = ? AND disposition = 'sellable_clean'",
            (ledger.POOL_OWNED_LOCAL,),
        ).fetchone()[0]
        ded_cnt = conn.execute("SELECT COUNT(*) FROM order_inventory_deductions").fetchone()[0]
        runs = conn.execute(
            "SELECT id, job_name, status, started_at, finished_at FROM sync_runs ORDER BY id DESC LIMIT 6"
        ).fetchall()
        creds = conn.execute(
            "SELECT service, status, last_verified_at, rotation_due_at FROM api_credentials_meta ORDER BY service"
        ).fetchall()
        p0_cnt = conn.execute(
            "SELECT COUNT(*) FROM alert_events WHERE severity = 'P0' AND resolved = 0"
        ).fetchone()[0]
        p1_cnt = conn.execute(
            "SELECT COUNT(*) FROM alert_events WHERE severity = 'P1' AND resolved = 0"
        ).fetchone()[0]

    print(f"=== SILISLICK OPS STATUS | owned_local={owned_total} units | Deductions={ded_cnt} | Alerts: P0={p0_cnt}, P1={p1_cnt} ===")
    print("Credentials:")
    for c in creds:
        rot = f" (rotate {c['rotation_due_at']})" if c["rotation_due_at"] else ""
        print(f"  - {c['service']:16}: {c['status']:10} | verified={c['last_verified_at'] or 'never'}{rot}")
    print("Recent sync_runs:")
    for r in runs:
        print(f"  #{r['id']:<4} {r['job_name']:18} {r['status']:8} {r['started_at']} -> {r['finished_at']}")


def register_scheduled_task() -> str:
    """Register Windows Task Scheduler job `SiliSlick-OpsPoller` (every 2h 08:30–20:30 local, StartWhenAvailable)."""
    pythonw_candidate = (PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe").resolve()
    py_exe = str(
        pythonw_candidate
        if pythonw_candidate.exists()
        else (PROJECT_ROOT / ".venv" / "Scripts" / "python.exe").resolve()
    )
    script = str((SILISLICK_DIR / "silislick_ops.py").resolve())
    workdir = str(PROJECT_ROOT.resolve())

    ps_script = f"""
$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute '{py_exe}' -Argument '"{script}" --job poll_orders' -WorkingDirectory '{workdir}'
$trigger = New-ScheduledTaskTrigger -Daily -At '08:30'
$rep = (New-ScheduledTaskTrigger -Once -At '08:30' -RepetitionInterval (New-TimeSpan -Hours 2) -RepetitionDuration (New-TimeSpan -Hours 14)).Repetition
$trigger.Repetition = $rep
$settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action -Trigger $trigger -Settings $settings -Description 'SiliSlick read-only multi-channel order poller, daily X-Ray, and owned_local auto-deductions' -Force | Out-Null
Get-ScheduledTask -TaskName '{TASK_NAME}' | Select-Object TaskName, State | Format-Table -AutoSize
"""
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Register-ScheduledTask failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def unregister_scheduled_task() -> str:
    """Remove Windows Task Scheduler job `SiliSlick-OpsPoller` cleanly."""
    ps_script = f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false -ErrorAction SilentlyContinue; Write-Output 'Unregistered {TASK_NAME}'"
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SiliSlick Headless Multi-Channel Poller & Scheduler")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument(
        "--job",
        choices=["poll_orders", "daily_ops_check", "weekly_digest", "status"],
        default="poll_orders",
    )
    parser.add_argument("--no-notify", action="store_true", help="Suppress outbound Telegram notifications")
    parser.add_argument("--notify-now", action="store_true", help="Send Telegram notification even during quiet hours")
    parser.add_argument("--register-schedule", action="store_true", help="Register Windows Task Scheduler job SiliSlick-OpsPoller")
    parser.add_argument("--unregister-schedule", action="store_true", help="Remove Windows Task Scheduler job SiliSlick-OpsPoller")
    return parser


def main(argv: list[str] | None = None) -> int:
    # Under windowless `pythonw.exe`, stdout/stderr are None; bind them to devnull so print() never raises.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    args = build_parser().parse_args(argv)
    if args.register_schedule:
        print(register_scheduled_task())
        return 0
    if args.unregister_schedule:
        print(unregister_scheduled_task())
        return 0
    if args.job == "status":
        print_status(args.db)
        return 0
    res = run_ops_job(
        args.job,
        db_path=args.db,
        env_path=args.env,
        notify=not args.no_notify,
        notify_now=args.notify_now,
    )
    print(json.dumps(res, indent=2))
    return 0 if res["status"] in ("success", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
