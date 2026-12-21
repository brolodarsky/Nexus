"""GoShippo REST API read-only client for non-PII shipping label and tracking audits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from .common import (
    ChannelAPIError,
    DEFAULT_ENV_PATH,
    execute_with_resilience,
    load_silislick_env,
    require_env_keys,
    safe_float,
)

SHIPPO_BASE_URL = "https://api.goshippo.com"
SHIPPO_API_VERSION = "2018-02-08"


class ShippoClient:
    """Thin official GoShippo client returning strictly non-PII label/tracking summaries."""

    def __init__(self, api_token: str, *, base_url: str = SHIPPO_BASE_URL, timeout: float = 25.0) -> None:
        self._api_token = api_token
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            timeout=timeout,
            headers={
                "Authorization": f"ShippoToken {api_token}",
                "Shippo-API-Version": SHIPPO_API_VERSION,
                "Accept": "application/json",
            },
        )

    @staticmethod
    def is_configured(env_path: Path = DEFAULT_ENV_PATH) -> bool:
        """Return True when `SHIPPO_API_TOKEN` is populated in `silislick/.env`."""
        if not env_path.exists():
            return False
        return bool(load_silislick_env(env_path).get("SHIPPO_API_TOKEN"))

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> "ShippoClient":
        env = load_silislick_env(env_path)
        creds = require_env_keys(env, ["SHIPPO_API_TOKEN"], "GoShippo")
        return cls(creds["SHIPPO_API_TOKEN"])

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ShippoClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def list_transactions(self, results: int = 25) -> list[dict[str, Any]]:
        """List recent shipping label transactions with zero buyer/recipient address PII."""
        url = f"{self.base_url}/transactions/"

        def _do() -> httpx.Response:
            return self._http.get(url, params={"results": max(1, min(int(results), 100))})

        def _no_refresh() -> None:
            # Shippo uses a static token; retry handler calls this once before raising ChannelAuthError
            pass

        resp = execute_with_resilience(_do, refresh_auth_fn=_no_refresh, service="GoShippo")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ChannelAPIError(f"GoShippo non-JSON response: {resp.text[:200]}") from exc

        cleaned: list[dict[str, Any]] = []
        for raw in data.get("results") or []:
            rate_obj = raw.get("rate")
            # Rate may be expanded dict or string ID depending on API response settings
            rate_usd = safe_float(rate_obj.get("amount")) if isinstance(rate_obj, dict) else 0.0
            carrier = str(rate_obj.get("provider") or "") if isinstance(rate_obj, dict) else ""
            cleaned.append(
                {
                    "object_id": str(raw.get("object_id") or ""),
                    "object_created": str(raw.get("object_created") or ""),
                    "status": str(raw.get("status") or ""),
                    "tracking_number": str(raw.get("tracking_number") or ""),
                    "tracking_status": str(raw.get("tracking_status") or ""),
                    "eta": str(raw.get("eta") or ""),
                    "rate_usd": round(rate_usd, 2),
                    "carrier": carrier,
                    "metadata": str(raw.get("metadata") or ""),
                }
            )
        return cleaned
