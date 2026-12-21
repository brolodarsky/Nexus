"""Amazon Selling Partner API (SP-API) read-only client using pure LWA OAuth 2.0 (zero AWS SigV4)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx

from .common import (
    ChannelAPIError,
    ChannelAuthError,
    DEFAULT_ENV_PATH,
    execute_with_resilience,
    load_silislick_env,
    require_env_keys,
)

LWA_TOKEN_URL = "https://api.amazon.com/auth/o2/token"
SP_API_NA_BASE_URL = "https://sellingpartnerapi-na.amazon.com"
DEFAULT_US_MARKETPLACE_ID = "ATVPDKIKX0DER"

# Strip any buyer/recipient PII fields before returning order records to callers or SQLite
_PII_ORDER_KEYS = ("BuyerInfo", "ShippingAddress", "BuyerTaxInformation", "DefaultShipFromLocationAddress")


def _strip_order_pii(order: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of an SP-API Order dict excluding buyer PII fields."""
    return {k: v for k, v in order.items() if k not in _PII_ORDER_KEYS}


class AmazonSPAPIClient:
    """Thin official Amazon SP-API client for non-PII Seller roles (inventory, orders, marketplace checks).

    Uses pure Login with Amazon (LWA) bearer tokens via the `x-amz-access-token` header;
    Amazon retired AWS IAM / SigV4 signing for SP-API.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        *,
        marketplace_id: str = DEFAULT_US_MARKETPLACE_ID,
        base_url: str = SP_API_NA_BASE_URL,
        timeout: float = 30.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self.marketplace_id = marketplace_id or DEFAULT_US_MARKETPLACE_ID
        self.base_url = base_url.rstrip("/")
        self._access_token: str = ""
        self._token_expires_at: float = 0.0
        self._http = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "SiliSlickOps/0.4 (Language=Python)"},
        )

    @staticmethod
    def is_configured(env_path: Path = DEFAULT_ENV_PATH) -> bool:
        """Return True when all 3 required LWA credentials exist and are non-empty in `silislick/.env`."""
        if not env_path.exists():
            return False
        env = load_silislick_env(env_path)
        return all(env.get(k) for k in ("SP_API_CLIENT_ID", "SP_API_CLIENT_SECRET", "SP_API_REFRESH_TOKEN"))

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> "AmazonSPAPIClient":
        """Construct a client from `silislick/.env` without touching global process env."""
        env = load_silislick_env(env_path)
        creds = require_env_keys(
            env,
            ["SP_API_CLIENT_ID", "SP_API_CLIENT_SECRET", "SP_API_REFRESH_TOKEN"],
            "Amazon SP-API",
        )
        return cls(
            creds["SP_API_CLIENT_ID"],
            creds["SP_API_CLIENT_SECRET"],
            creds["SP_API_REFRESH_TOKEN"],
            marketplace_id=env.get("SP_API_MARKETPLACE_ID") or DEFAULT_US_MARKETPLACE_ID,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "AmazonSPAPIClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # Exchanges the long-lived `Atzr|...` refresh token for a ~1h in-memory `Atza|...` access token
    def refresh_token(self) -> str:
        """Obtain a short-lived LWA access token kept strictly in memory (never written to disk)."""
        resp = self._http.post(
            LWA_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": self._refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        if resp.status_code != 200:
            raise ChannelAuthError(f"Amazon LWA token exchange failed (HTTP {resp.status_code}): {resp.text[:250]}")
        data = resp.json()
        token = data.get("access_token") or ""
        if not token:
            raise ChannelAuthError("Amazon LWA token response missing access_token")
        self._access_token = token
        # Subtract 120s safety margin so tokens refresh cleanly before expiry mid-pagination
        self._token_expires_at = time.time() + max(60, int(data.get("expires_in", 3600)) - 120)
        return token

    def _ensure_token(self) -> str:
        if not self._access_token or time.time() >= self._token_expires_at:
            self.refresh_token()
        return self._access_token

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"

        def _do() -> httpx.Response:
            token = self._ensure_token()
            # Header must be `x-amz-access-token` (not `x-amzn-...`)
            headers = {"x-amz-access-token": token, "Accept": "application/json"}
            return self._http.request(method, url, params=params, headers=headers)

        resp = execute_with_resilience(_do, refresh_auth_fn=self.refresh_token, service="AmazonSPAPI")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ChannelAPIError(f"Amazon SP-API non-JSON response on {path}: {resp.text[:200]}") from exc
        if isinstance(data, dict) and data.get("errors"):
            raise ChannelAPIError(f"Amazon SP-API error payload on {path}: {data['errors']}")
        return data

    def get_marketplace_participations(self) -> list[dict[str, Any]]:
        """Smoke-test seller marketplace participation via `/sellers/v1/marketplaceParticipations`."""
        data = self._request("GET", "/sellers/v1/marketplaceParticipations")
        return list(data.get("payload") or [])

    def list_fba_inventory_summaries(
        self,
        marketplace_id: str | None = None,
        *,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        """Fetch paginated FBA inventory summaries (`GET /fba/inventory/v1/summaries?details=true`)."""
        mp = marketplace_id or self.marketplace_id
        summaries: list[dict[str, Any]] = []
        next_token: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {
                "granularityType": "Marketplace",
                "granularityId": mp,
                "marketplaceIds": mp,
                "details": "true",
            }
            if next_token:
                params["nextToken"] = next_token
            data = self._request("GET", "/fba/inventory/v1/summaries", params=params)
            payload = data.get("payload") or {}
            summaries.extend(payload.get("inventorySummaries") or [])
            next_token = (data.get("pagination") or {}).get("nextToken")
            if not next_token:
                break
        return summaries

    def list_orders(
        self,
        created_after_iso: str,
        *,
        fulfillment_channels: list[str] | None = None,
        order_statuses: list[str] | None = None,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        """Fetch paginated non-PII orders (`GET /orders/v0/orders`) created at/after `created_after_iso`."""
        orders: list[dict[str, Any]] = []
        next_token: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"MarketplaceIds": self.marketplace_id}
            if next_token:
                params["NextToken"] = next_token
            else:
                params["CreatedAfter"] = created_after_iso
                if fulfillment_channels:
                    params["FulfillmentChannels"] = ",".join(fulfillment_channels)
                if order_statuses:
                    params["OrderStatuses"] = ",".join(order_statuses)
            data = self._request("GET", "/orders/v0/orders", params=params)
            payload = data.get("payload") or {}
            for raw in payload.get("Orders") or []:
                orders.append(_strip_order_pii(raw))
            next_token = payload.get("NextToken")
            if not next_token:
                break
        return orders

    def list_order_items(self, amazon_order_id: str, *, max_pages: int = 5) -> list[dict[str, Any]]:
        """Fetch SKU/quantity line items for a single order (`GET /orders/v0/orders/{id}/orderItems`)."""
        items: list[dict[str, Any]] = []
        next_token: str | None = None
        for _ in range(max_pages):
            params = {"NextToken": next_token} if next_token else None
            data = self._request("GET", f"/orders/v0/orders/{amazon_order_id}/orderItems", params=params)
            payload = data.get("payload") or {}
            items.extend(payload.get("OrderItems") or [])
            next_token = payload.get("NextToken")
            if not next_token:
                break
        return items
