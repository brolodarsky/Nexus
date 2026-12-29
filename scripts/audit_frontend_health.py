"""
audit_frontend_health.py — CLI wrapper for Nexus full-stack frontend/runtime error diagnostics.

Queries live Next.js 16 `/_next/mcp` (`get_errors` + `get_page_metadata`), parses
`gui/.next/dev/logs/next-development.log`, checks teed `logs/nextjs.log`, and correlates recent
FastAPI backend errors from `logs/uvicorn_err.log` and `logs/engine.log`.

Usage:
    .venv\\Scripts\\python.exe scripts/audit_frontend_health.py
    .venv\\Scripts\\python.exe scripts/audit_frontend_health.py --port 3000 --tail 400 --json
    .venv\\Scripts\\python.exe scripts/audit_frontend_health.py --fail-on-error
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

# Ensure `src/` is importable when running this script directly without editable install activation
_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from nexus.core.frontend_diagnostics import (  # noqa: E402
    DEFAULT_MAX_REPORT_BYTES,
    DEFAULT_NEXT_PORT,
    collect_frontend_diagnostics,
    format_frontend_diagnostics_markdown,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Parse CLI arguments, collect diagnostics across all 4 surfaces, and print Markdown or JSON."""
    parser = argparse.ArgumentParser(
        description="Inspect live Next.js 16 Redbox errors, browser console logs, and FastAPI backend errors."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_NEXT_PORT,
        help=f"Next.js dev server port (default: {DEFAULT_NEXT_PORT}).",
    )
    parser.add_argument(
        "--tail",
        type=int,
        default=300,
        help="Number of trailing lines to parse from next-development.log (default: 300).",
    )
    parser.add_argument(
        "--include-info",
        action="store_true",
        help="Include INFO/LOG/DEBUG JSONL browser entries alongside WARN/ERROR.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON instead of the compact Markdown summary.",
    )
    parser.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit with status 1 if any live, JSONL, terminal, or backend errors are detected.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    report = collect_frontend_diagnostics(
        repo_root=_REPO_ROOT,
        port=args.port,
        tail_lines=args.tail,
        include_info=args.include_info,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_frontend_diagnostics_markdown(report, max_bytes=DEFAULT_MAX_REPORT_BYTES))

    if args.fail_on_error and report.get("has_errors"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
