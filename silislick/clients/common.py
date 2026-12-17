"""Shared environment loading, HTTP retry/backoff, and Path A secret-safe client helpers."""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from dotenv import dotenv_values

SILISLICK_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = SILISLICK_DIR / ".env"


class ChannelAPIError(RuntimeError):
    """Non-auth HTTP or payload error from a marketplace API."""


class ChannelAuthError(ChannelAPIError):
    """Unrecoverable 401/403 authentication or authorization failure (P0 circuit breaker)."""


def load_silislick_env(env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load `silislick/.env` key-value pairs cleanly without mutating global process env."""
    if not env_path.exists():
        raise FileNotFoundError(f"Missing SiliSlick env file: {env_path}")
    raw = dotenv_values(env_path)
    return {k: (v or "").strip() for k, v in raw.items() if k}


def require_env_keys(env: dict[str, str], keys: list[str], service: str) -> dict[str, str]:
    """Verify required env keys are populated without ever logging secret values."""
    missing = [k for k in keys if not env.get(k)]
    if missing:
        raise ChannelAuthError(f"{service} credentials incomplete in silislick/.env (missing: {', '.join(missing)})")
    return {k: env[k] for k in keys}


def _compute_backoff_seconds(attempt: int, retry_after_header: str | None) -> float:
    """Honor Retry-After header when present, otherwise jittered exponential backoff."""
    if retry_after_header:
        try:
            return max(0.5, min(float(retry_after_header.strip()), 30.0))
        except ValueError:
            pass
    base = min(16.0, 1.0 * (2**attempt))
    return base + random.uniform(0.1, 0.75)


def execute_with_resilience(
    request_fn: Callable[[], httpx.Response],
    *,
    refresh_auth_fn: Callable[[], None],
    service: str,
    max_retries: int = 3,
) -> httpx.Response:
    """Execute an HTTP request with single-refresh 401/403 circuit breaker and 429/5xx backoff."""
    refreshed_once = False
    for attempt in range(max_retries + 1):
        try:
            resp = request_fn()
        except httpx.RequestError as exc:
            if attempt >= max_retries:
                raise ChannelAPIError(f"{service} network error after {max_retries + 1} attempts: {type(exc).__name__}") from exc
            time.sleep(_compute_backoff_seconds(attempt, None))
            continue

        if resp.status_code in (401, 403):
            if not refreshed_once:
                refreshed_once = True
                refresh_auth_fn()
                continue
            raise ChannelAuthError(f"{service} HTTP {resp.status_code} auth failure after single token refresh")

        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt >= max_retries:
                raise ChannelAPIError(
                    f"{service} HTTP {resp.status_code} persisted after {max_retries + 1} attempts: {resp.text[:300]}"
                )
            time.sleep(_compute_backoff_seconds(attempt, resp.headers.get("Retry-After")))
            continue

        if resp.status_code >= 400:
            raise ChannelAPIError(f"{service} HTTP {resp.status_code}: {resp.text[:400]}")

        return resp

    raise ChannelAPIError(f"{service} request exhausted retries unexpectedly")


def safe_float(value: Any, default: float = 0.0) -> float:
    """Coerce numeric strings/numbers safely."""
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_int(value: Any, default: int = 0) -> int:
    """Coerce integer strings/numbers safely."""
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default
