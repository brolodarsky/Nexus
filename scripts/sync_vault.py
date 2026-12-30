"""
sync_vault.py — CLI wrapper for automated private `Vault/.git` synchronization (`nexus.core.vault_sync`).

Supports manual one-shot syncs, dry-run previews, status checks, quiet background execution
for Windows Task Scheduler (`Nexus-VaultAutoSync`), and idempotent schedule install/removal.
"""

import argparse
import json
from pathlib import Path
import sys

# Bootstrap `src/` onto `sys.path` when executed directly (`python scripts/sync_vault.py`)
# outside an editable install context.
_ROOT_DIR = Path(__file__).resolve().parent.parent
_SRC_DIR = _ROOT_DIR / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from nexus.core.vault_sync import (  # noqa: E402
    append_sync_log,
    get_vault_sync_status,
    install_vault_sync_schedule,
    sync_vault_repo,
    uninstall_vault_sync_schedule,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Synchronize the private nested Vault Git repository (brolodarsky/nexus-vault)."
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview pending changes without committing or pushing.")
    parser.add_argument("--no-push", action="store_true", help="Commit local changes without pushing to remote.")
    parser.add_argument("--quiet", action="store_true", help="Suppress stdout noise; log commits/errors to logs/vault_sync.log.")
    parser.add_argument("--trigger", default="manual", help="Caller label recorded in logs/vault_sync_state.json.")
    parser.add_argument("--status", action="store_true", help="Print Vault auto-sync and Windows Scheduled Task status.")
    parser.add_argument("--install-schedule", action="store_true", help="Install/update the Nexus-VaultAutoSync Windows Scheduled Task.")
    parser.add_argument("--uninstall-schedule", action="store_true", help="Remove the Nexus-VaultAutoSync Windows Scheduled Task.")
    parser.add_argument("--interval-minutes", type=int, default=60, help="Scheduled task repeat interval in minutes (default: 60).")
    args = parser.parse_args(argv)

    if args.install_schedule:
        res = install_vault_sync_schedule(interval_minutes=args.interval_minutes)
        if not res.get("ok"):
            print(f"[FAIL] Could not install scheduled task: {res.get('error')}")
            return 1
        print(f"[OK] Installed Windows Scheduled Task: {json.dumps(res)}")
        return 0

    if args.uninstall_schedule:
        res = uninstall_vault_sync_schedule()
        if not res.get("ok"):
            print(f"[FAIL] Could not remove scheduled task: {res.get('error')}")
            return 1
        print(f"[OK] Uninstalled Windows Scheduled Task: {json.dumps(res)}")
        return 0

    if args.status:
        status = get_vault_sync_status(include_scheduled_task=True)
        print(json.dumps(status, indent=2))
        return 0

    result = sync_vault_repo(
        trigger=args.trigger,
        push=not args.no_push,
        dry_run=args.dry_run,
    )
    status_code = result.get("status")

    if args.quiet:
        # Write durable log entries for real sync actions or errors; stay silent on idle clean checks.
        if result.get("committed") or result.get("pushed") or not result.get("ok"):
            detail = result.get("error") or result.get("commit_message") or status_code
            append_sync_log(
                f"trigger={args.trigger} status={status_code} ok={result.get('ok')} "
                f"sha={result.get('commit_sha') or '-'} changed={result.get('changed_count', 0)} "
                f"pushed={result.get('pushed', False)} detail={detail}"
            )
        return 0 if result.get("ok") else 1

    if args.dry_run:
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 1

    if not result.get("ok"):
        print(f"[FAIL] Vault sync failed ({status_code}): {result.get('error')}")
        return 1

    if status_code == "synced":
        print(f"[OK] Vault synced & pushed ({result.get('commit_sha')}): {result.get('commit_message')}")
    elif status_code == "committed_only":
        print(f"[OK] Vault committed locally ({result.get('commit_sha')}): {result.get('commit_message')}")
    elif status_code == "pushed_ahead":
        print("[OK] Pushed pre-existing local Vault commits to remote.")
    elif status_code in ("busy_skipped", "index_locked"):
        print(f"[INFO] Skipped Vault sync ({status_code}); another sync/git process is active.")
    else:
        print("[OK] Vault already clean and up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
