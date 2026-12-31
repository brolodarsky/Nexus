"""
main.py — FastAPI application for the Nexus Engine Control Panel.
Serves as the HTTP bridge between the Next.js frontend and the Python engine.
Automatically boots the Telegram Mobile Bridge long-polling worker during server lifespan.
"""
# asynccontextmanager: Decorator transforming an async generator (`yield`) into an async context manager
# used by FastAPI's `lifespan` hook to run startup initialization before `yield` and shutdown cleanup after `yield`.
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from nexus.api.routers import agents, browser, chat_branches, hitl, tools, tts, vault
from nexus.api.security import HostValidationMiddleware, get_or_create_api_token, verify_api_token
from nexus.core.cache_gc import run_maintenance_gc, start_cache_gc_worker, stop_cache_gc_worker
from nexus.core.config import warn_if_langsmith_enabled
from nexus.core.hitl_queue import prune_hitl_history
from nexus.core.logger import logger
from nexus.core.run_logger import reconcile_interrupted_runs
from nexus.core.vault_sync import (
    get_vault_sync_public_status,
    start_vault_sync_worker,
    stop_vault_sync_worker,
)
from nexus.shared_tools.telegram_bridge import (
    get_telegram_bridge_status,
    start_telegram_poller,
    stop_telegram_poller,
)


# `app: FastAPI` is the application instance passed by Starlette/Uvicorn during server startup and shutdown.
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage background engine workers and startup security/privacy initialization across FastAPI lifespan."""
    # Ensure `.secrets/api_token` exists before serving authenticated requests and warn if LangSmith is opted in
    get_or_create_api_token()
    warn_if_langsmith_enabled()
    # Reconcile any orphaned `status='running'` runs left behind by a prior server reload/crash
    try:
        reconciled = reconcile_interrupted_runs()
        if reconciled:
            recovered_count = sum(1 for item in reconciled if item.get("recovered_message_id") is not None)
            logger.info(
                f"Reconciled {len(reconciled)} interrupted run(s) on startup "
                f"({recovered_count} stranded chat turn(s) recovered)."
            )
    except Exception as exc:
        logger.warning(f"Failed to reconcile interrupted runs on startup: {exc}")
    # Prune resolved HITL transactions, revisions, and outcomes past `nexus_hitl_retention_days`
    try:
        prune_stats = prune_hitl_history()
        total_pruned = (
            prune_stats["deleted_outcomes"]
            + prune_stats["deleted_revisions"]
            + prune_stats["deleted_transactions"]
        )
        if total_pruned > 0:
            logger.info(
                f"Pruned {total_pruned} expired HITL row(s) older than {prune_stats['retention_days']}d "
                f"(outcomes={prune_stats['deleted_outcomes']}, revisions={prune_stats['deleted_revisions']}, "
                f"transactions={prune_stats['deleted_transactions']})."
            )
    except Exception as exc:
        logger.warning(f"Failed to prune expired HITL history on startup: {exc}")
    # Prune aged staging files from allowlisted `logs/` caches (including `gdrive_staging`) and orphaned `logs/uploads/`
    # (opening `chats.db` and `hitl.db` strictly read-only so `chats.db` is never modified).
    try:
        gc_stats = run_maintenance_gc()
        cache_stats = gc_stats["ephemeral_caches"]
        if cache_stats["deleted_files"] > 0 or cache_stats["deleted_dirs"] > 0:
            logger.info(
                f"Pruned {cache_stats['deleted_files']} expired cache file(s) and "
                f"{cache_stats['deleted_dirs']} empty dir(s) older than {cache_stats['retention_days']}d "
                f"(freed {cache_stats['freed_human']})."
            )
        upload_stats = gc_stats.get("orphaned_uploads") or {}
        if upload_stats.get("deleted_files", 0) > 0:
            logger.info(
                f"Pruned {upload_stats['deleted_files']} orphaned upload file(s) "
                f"(freed {upload_stats['freed_human']})."
            )
    except Exception as exc:
        logger.warning(f"Failed to run startup maintenance GC: {exc}")
    await start_telegram_poller()
    await start_vault_sync_worker()
    await start_cache_gc_worker()
    try:
        yield
    finally:
        await stop_cache_gc_worker()
        await stop_vault_sync_worker()
        await stop_telegram_poller()


app = FastAPI(
    title="Nexus Engine API",
    description="HTTP bridge for the Nexus Agentic Engine Control Panel",
    version="2.0.0",
    lifespan=lifespan,
)

# ── CORS Middleware ───────────────────────────────────────────
# Cross-Origin Resource Sharing (CORS) security configuration:
# When browsing the Next.js frontend from a mobile device or laptop across a local area network (LAN)
# or Tailscale mesh VPN, the client browser originates requests from distinct IP addresses or hostnames
# (e.g. http://192.168.1.50:3000 or http://100.x.y.z:3000) targeting the FastAPI backend (port 8000).
#
# allow_origin_regex:
#   Starlette evaluates this regex pattern against incoming Origin headers. Matches:
#   - Local loopback: localhost, 127.0.0.1
#   - Tailscale CGNAT IP range: 100.64.0.0/10 (100.x.y.z)
#   - Private RFC 1918 LAN ranges: 192.168.x.y, 10.x.y.z
#   - Tailscale MagicDNS hostnames: *.ts.net
#   - Optional port specifier: (:\d+)? allowing :3000, :8000, or standard web ports
# allow_credentials=True: Permits cookies, credentials, and authorization headers across origins
# allow_methods=["*"]: Permits all HTTP methods (GET, POST, OPTIONS, PUT, DELETE)
# allow_headers=["*"]: Permits all headers (e.g., Content-Type, Accept, Cache-Control)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|100\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|[a-zA-Z0-9-]+\.ts\.net)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Register HostValidationMiddleware AFTER CORSMiddleware so it executes outermost on incoming requests,
# rejecting DNS-rebinding `Host` headers before routing or SSE streaming begins.
app.add_middleware(HostValidationMiddleware)

# ── Route Mounts ──────────────────────────────────────────────
# Protect all `/api/*` routers with Bearer / `X-Nexus-Token` auth (`verify_api_token`).
# `/api/browser/*` retains its stricter loopback check plus Chrome Extension probe/WS verification.
_auth_deps = [Depends(verify_api_token)]
app.include_router(agents.router, prefix="/api/agents", tags=["agents"], dependencies=_auth_deps)
app.include_router(chat_branches.router, prefix="/api/agents", tags=["agents"], dependencies=_auth_deps)
app.include_router(vault.router, prefix="/api/vault", tags=["vault"], dependencies=_auth_deps)
app.include_router(hitl.router, prefix="/api/hitl", tags=["hitl"], dependencies=_auth_deps)
app.include_router(browser.router, prefix="/api/browser", tags=["browser"])
app.include_router(tools.router, prefix="/api/tools", tags=["tools"], dependencies=_auth_deps)
app.include_router(tts.router, prefix="/api/tts", tags=["tts"], dependencies=_auth_deps)


# ── Health Check & Mobile Bridge Status ───────────────────────
@app.get("/api/health")
async def health_check():
    """Basic health check — confirms the API is reachable and reports Telegram Mobile Bridge status."""
    return {
        "status": "ok",
        "engine": "Nexus",
        "version": "2.0.0",
        "auth_enabled": True,
        "telegram": get_telegram_bridge_status(),
        # Privacy-redacted status only (`S6`): omits note filenames, commit messages, stderr, and disk paths.
        "vault_sync": get_vault_sync_public_status(),
    }


@app.get("/api/telegram/status", dependencies=_auth_deps)
async def telegram_status():
    """Returns live status and configuration diagnostics for the Telegram Mobile Bridge."""
    return get_telegram_bridge_status()
