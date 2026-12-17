"""Official Walmart Marketplace API v3 OAuth client (read-only X-Ray + gated write helpers)."""

from __future__ import annotations

import base64
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from .common import (
    ChannelAPIError,
    ChannelAuthError,
    DEFAULT_ENV_PATH,
    execute_with_resilience,
    load_silislick_env,
    require_env_keys,
)

WALMART_BASE_URL = "https://marketplace.walmartapis.com"
WALMART_SERVICE_NAME = "Walmart Marketplace"


class WalmartClient:
    """Thin Walmart Marketplace API v3 client using short-lived in-memory client_credentials tokens."""

    def __init__(self, client_id: str, client_secret: str, timeout_s: float = 30.0) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = httpx.Client(base_url=WALMART_BASE_URL, timeout=timeout_s)
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def __repr__(self) -> str:
        return f"WalmartClient(authenticated={self._access_token is not None})"

    @classmethod
    def from_env(cls, env_path=DEFAULT_ENV_PATH) -> "WalmartClient":
        """Construct a client from `silislick/.env` without leaking credentials."""
        env = load_silislick_env(env_path)
        creds = require_env_keys(env, ["WALMART_CLIENT_ID", "WALMART_CLIENT_SECRET"], "Walmart")
        return cls(creds["WALMART_CLIENT_ID"], creds["WALMART_CLIENT_SECRET"])

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "WalmartClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _base_headers(self) -> dict[str, str]:
        return {
            "WM_SVC.NAME": WALMART_SERVICE_NAME,
            "WM_QOS.CORRELATION_ID": str(uuid.uuid4()),
            "Accept": "application/json",
        }

    def refresh_token(self) -> str:
        """Fetch a fresh 15-minute OAuth access token via `/v3/token` (in memory only)."""
        raw_basic = f"{self._client_id}:{self._client_secret}".encode("utf-8")
        b64_basic = base64.b64encode(raw_basic).decode("ascii")
        headers = {
            **self._base_headers(),
            "Authorization": f"Basic {b64_basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        resp = self._http.post("/v3/token", headers=headers, content="grant_type=client_credentials")
        if resp.status_code in (401, 403):
            raise ChannelAuthError(f"Walmart /v3/token HTTP {resp.status_code}: credential rejected")
        if resp.status_code >= 400:
            raise ChannelAPIError(f"Walmart /v3/token HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise ChannelAuthError("Walmart /v3/token response missing access_token")
        expires_in = int(data.get("expires_in", 900))
        self._access_token = token
        # Refresh 60s ahead of expiry to avoid mid-pagination expiry
        self._token_expires_at = time.monotonic() + max(60, expires_in - 60)
        return token

    def _ensure_token(self) -> str:
        if not self._access_token or time.monotonic() >= self._token_expires_at:
            return self.refresh_token()
        return self._access_token

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        def _send() -> httpx.Response:
            token = self._ensure_token()
            headers = {
                **self._base_headers(),
                "WM_SEC.ACCESS_TOKEN": token,
            }
            if json_body is not None:
                headers["Content-Type"] = "application/json"
            return self._http.request(method, path, params=params, json=json_body, headers=headers)

        resp = execute_with_resilience(_send, refresh_auth_fn=self.refresh_token, service="Walmart")
        if not resp.text.strip():
            return {}
        return resp.json()

    @staticmethod
    def _extract_next_cursor_params(next_cursor: str | None) -> dict[str, str] | None:
        """Normalize Walmart `nextCursor` strings (either raw cursor tokens or `?limit=...&nextCursor=...`)."""
        if not next_cursor:
            return None
        stripped = next_cursor.strip()
        if not stripped:
            return None
        if stripped.startswith("?") or "=" in stripped:
            parsed = parse_qs(urlparse(stripped if stripped.startswith("?") else f"?{stripped}").query)
            return {k: v[0] for k, v in parsed.items() if v}
        return {"nextCursor": stripped}

    def list_items(self, limit: int = 50) -> list[dict[str, Any]]:
        """Retrieve full Walmart catalog items (`GET /v3/items`) with pagination."""
        items: list[dict[str, Any]] = []
        params: dict[str, Any] = {"limit": limit, "nextCursor": "*"}
        seen_cursors: set[str] = set()
        use_offset_fallback = False

        while True:
            try:
                data = self._request("GET", "/v3/items", params=params)
            except ChannelAPIError as exc:
                # Fallback if account/endpoint expects offset rather than nextCursor=*
                if not use_offset_fallback and not items and "nextCursor" in params:
                    use_offset_fallback = True
                    params = {"limit": limit, "offset": 0}
                    continue
                raise exc

            batch = data.get("ItemResponse") or data.get("items") or []
            if isinstance(batch, dict):
                batch = [batch]
            items.extend(batch)

            next_cursor = data.get("nextCursor") or (data.get("meta") or {}).get("nextCursor")
            if next_cursor and not use_offset_fallback:
                if next_cursor in seen_cursors:
                    break
                seen_cursors.add(next_cursor)
                next_params = self._extract_next_cursor_params(next_cursor)
                if not next_params:
                    break
                params = next_params
                continue

            total_items = data.get("totalItems")
            if use_offset_fallback and batch and len(batch) >= limit:
                next_offset = int(params.get("offset", 0)) + len(batch)
                if total_items is not None and next_offset >= int(total_items):
                    break
                params = {"limit": limit, "offset": next_offset}
                continue
            break

        return items

    def list_inventories(self, limit: int = 50) -> list[dict[str, Any]]:
        """Retrieve multi-node inventory (`GET /v3/inventories`) across ship nodes."""
        records: list[dict[str, Any]] = []
        params: dict[str, Any] = {"limit": limit}
        seen_cursors: set[str] = set()

        while True:
            data = self._request("GET", "/v3/inventories", params=params)
            elements = data.get("elements") or {}
            batch = elements.get("inventories") or data.get("inventories") or []
            records.extend(batch)

            meta = data.get("meta") or {}
            next_cursor = meta.get("nextCursor") or data.get("nextCursor")
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            next_params = self._extract_next_cursor_params(next_cursor)
            if not next_params:
                break
            params = next_params

        return records

    def get_inventory_single(self, sku: str) -> dict[str, Any]:
        """Fallback single-SKU default-node inventory read (`GET /v3/inventory?sku=...`)."""
        return self._request("GET", "/v3/inventory", params={"sku": sku})

    def list_wfs_inventory(self, limit: int = 200) -> list[dict[str, Any]]:
        """Retrieve WFS fulfillment inventory (`GET /v3/fulfillment/inventory` or `/v3/wfs/inventory`)."""
        for endpoint in ("/v3/fulfillment/inventory", "/v3/wfs/inventory"):
            try:
                records: list[dict[str, Any]] = []
                offset = 0
                while True:
                    data = self._request("GET", endpoint, params={"limit": limit, "offset": offset})
                    payload = data.get("payload") or {}
                    batch = payload.get("inventory") or data.get("inventory") or []
                    if not batch:
                        break
                    records.extend(batch)
                    headers = data.get("headers") or {}
                    total = headers.get("totalCount")
                    if len(batch) < limit or (total is not None and offset + len(batch) >= int(total)):
                        break
                    offset += len(batch)
                return records
            except ChannelAPIError as exc:
                if "404" in str(exc):
                    continue
                raise
        return []

    def get_ship_nodes(self) -> list[dict[str, Any]]:
        """Retrieve configured seller fulfillment nodes (`GET /v3/settings/shipping/shipnodes`)."""
        try:
            data = self._request("GET", "/v3/settings/shipping/shipnodes")
            if isinstance(data, list):
                return data
            return data.get("shipNodes") or data.get("nodes") or ([data] if data else [])
        except ChannelAPIError as exc:
            if "404" in str(exc):
                return []
            raise

    def list_orders(
        self,
        created_start_date: str,
        *,
        created_end_date: str | None = None,
        ship_node_type: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Retrieve orders via `GET /v3/orders` (`SellerFulfilled` by default or `WFSFulfilled`)."""
        orders: list[dict[str, Any]] = []
        params: dict[str, Any] = {"createdStartDate": created_start_date, "limit": limit}
        if created_end_date:
            params["createdEndDate"] = created_end_date
        if ship_node_type:
            params["shipNodeType"] = ship_node_type
        seen_cursors: set[str] = set()

        while True:
            data = self._request("GET", "/v3/orders", params=params)
            list_obj = data.get("list") or {}
            elements = list_obj.get("elements") or {}
            batch = elements.get("order") or []
            if isinstance(batch, dict):
                batch = [batch]
            orders.extend(batch)

            meta = list_obj.get("meta") or {}
            next_cursor = meta.get("nextCursor")
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            next_params = self._extract_next_cursor_params(next_cursor)
            if not next_params:
                break
            params = next_params

        return orders

    def list_returns(
        self,
        return_start_date: str,
        *,
        return_end_date: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Retrieve returns via `GET /v3/returns` (both start & end ISO timestamps required by Walmart)."""
        if not return_end_date:
            import datetime as dt

            return_end_date = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        returns: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "returnCreationStartDate": return_start_date,
            "returnCreationEndDate": return_end_date,
            "limit": limit,
        }
        seen_cursors: set[str] = set()

        while True:
            data = self._request("GET", "/v3/returns", params=params)
            batch = data.get("returnOrders") or []
            if isinstance(batch, dict):
                batch = [batch]
            returns.extend(batch)

            meta = data.get("meta") or {}
            next_cursor = meta.get("nextCursor")
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            next_params = self._extract_next_cursor_params(next_cursor)
            if not next_params:
                break
            params = next_params

        return returns

    # --- Explicit HITL Write Methods (Invoked ONLY by silislick_sync.py --apply) ---

    def update_inventory(self, sku: str, amount: int, ship_node: str | None = None) -> dict[str, Any]:
        """Update seller-fulfilled inventory for a single SKU."""
        if ship_node:
            body = {"shipNode": ship_node, "quantity": {"unit": "EACH", "amount": int(amount)}}
            return self._request("PUT", f"/v3/inventories/{sku}", json_body=body)
        body = {"sku": sku, "quantity": {"unit": "EACH", "amount": int(amount)}}
        return self._request("PUT", "/v3/inventory", params={"sku": sku}, json_body=body)

    def update_price(
        self,
        sku: str,
        amount_usd: float,
        *,
        comparison_price_usd: float | None = None,
    ) -> dict[str, Any]:
        """Update base price for a single Walmart SKU (`PUT /v3/price`)."""
        pricing_entry: dict[str, Any] = {
            "currentPrice": {"currency": "USD", "amount": round(float(amount_usd), 2)},
            "currentPriceType": "BASE",
        }
        if comparison_price_usd and comparison_price_usd > amount_usd:
            pricing_entry["comparisonPrice"] = {
                "currency": "USD",
                "amount": round(float(comparison_price_usd), 2),
            }
        body = {"sku": sku, "pricing": [pricing_entry]}
        return self._request("PUT", "/v3/price", json_body=body)
