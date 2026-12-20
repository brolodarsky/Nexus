"""Official Walmart Marketplace API v3 OAuth client (read-only X-Ray + gated write helpers)."""

from __future__ import annotations

import base64
import datetime as dt
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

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

# New WFS Preferred Carrier APIs (replacing legacy carrier-rate-quotes / confirm /
# carrier-label endpoints scheduled for sunset Feb 9, 2027) require these headers.
WFS_GLOBAL_HEADERS: dict[str, str] = {
    "WM_GLOBAL_VERSION": "3.1",
    "WM_MARKET": "US",
}

WFS_REQUIRED_ORIGIN_KEYS: tuple[str, ...] = (
    "WFS_RETURN_NAME",
    "WFS_RETURN_ADDRESS1",
    "WFS_RETURN_CITY",
    "WFS_RETURN_STATE",
    "WFS_RETURN_POSTAL_CODE",
    "WFS_RETURN_COUNTRY",
)

# FedEx small-parcel limits enforced by Walmart's WFS Preferred Carrier program.
WFS_MAX_PARCEL_PACKAGES = 200
WFS_MAX_PARCEL_WEIGHT_LB = 150.0
WFS_MAX_PARCEL_LENGTH_IN = 108.0
WFS_MAX_PARCEL_LEN_PLUS_GIRTH_IN = 165.0


def format_wfs_timestamp(value: str | dt.datetime) -> str:
    """Format a date, datetime, or ISO-8601 string as UTC `yyyy-MM-dd'T'HH:mm:ss.SSS'Z'`."""
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("WFS timestamp value must not be empty")
        if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
            parsed = dt.datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
        else:
            normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            parsed = dt.datetime.fromisoformat(normalized)
    else:
        raise TypeError(f"Unsupported WFS timestamp type: {type(value).__name__}")

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    else:
        parsed = parsed.astimezone(dt.timezone.utc)
    millis = parsed.microsecond // 1000
    return f"{parsed.strftime('%Y-%m-%dT%H:%M:%S')}.{millis:03d}Z"


def load_wfs_origin_from_env(env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load default WFS return/origin address & contact from `silislick/.env` without leaking values."""
    env = load_silislick_env(env_path)
    missing = [k for k in WFS_REQUIRED_ORIGIN_KEYS if not env.get(k)]
    if missing:
        raise ValueError(
            f"WFS return/origin address incomplete in {env_path.name} (missing: {', '.join(missing)})"
        )
    return {
        "location_name": env["WFS_RETURN_NAME"],
        "address_line1": env["WFS_RETURN_ADDRESS1"],
        "address_line2": env.get("WFS_RETURN_ADDRESS2", ""),
        "city": env["WFS_RETURN_CITY"],
        "state_code": env["WFS_RETURN_STATE"],
        "postal_code": env["WFS_RETURN_POSTAL_CODE"],
        "country_code": env["WFS_RETURN_COUNTRY"],
        "phone": env.get("WFS_RETURN_PHONE", ""),
    }


def _pick_field(mapping: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = mapping.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def format_wfs_return_address(origin: dict[str, Any]) -> dict[str, str]:
    """Normalize a return-address dict into Walmart's `returnAddress` schema (`stateCode`, `countryCode`)."""
    addr = {
        "addressLine1": _pick_field(origin, "addressLine1", "address_line1"),
        "city": _pick_field(origin, "city"),
        "stateCode": _pick_field(origin, "stateCode", "state_code", "stateOrProvince"),
        "countryCode": _pick_field(origin, "countryCode", "country_code", "country"),
        "postalCode": _pick_field(origin, "postalCode", "postal_code"),
    }
    missing = [k for k, v in addr.items() if not v]
    if missing:
        raise ValueError(f"WFS returnAddress missing required fields: {', '.join(missing)}")
    line2 = _pick_field(origin, "addressLine2", "address_line2")
    if line2:
        addr["addressLine2"] = line2
    return addr


def format_wfs_quote_origin(origin: dict[str, Any]) -> dict[str, str]:
    """Normalize an origin dict into `POST /v3/fulfillment/inbound-shipments-quote` flat `origin` schema."""
    flat = {
        "locationName": _pick_field(origin, "locationName", "location_name", "name"),
        "addressLine1": _pick_field(origin, "addressLine1", "address_line1"),
        "city": _pick_field(origin, "city"),
        "stateOrProvince": _pick_field(origin, "stateOrProvince", "stateCode", "state_code"),
        "country": _pick_field(origin, "country", "countryCode", "country_code"),
        "postalCode": _pick_field(origin, "postalCode", "postal_code"),
    }
    missing = [k for k, v in flat.items() if not v]
    if missing:
        raise ValueError(f"WFS quote origin missing required fields: {', '.join(missing)}")
    line2 = _pick_field(origin, "addressLine2", "address_line2")
    if line2:
        flat["addressLine2"] = line2
    phone = _pick_field(origin, "phone")
    if phone:
        flat["phone"] = phone
    return flat


def validate_wfs_parcel_packages(packages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate and normalize WFS small-parcel box specs against FedEx/Walmart size & weight limits."""
    if not packages:
        raise ValueError("At least one parcel package is required")
    if len(packages) > WFS_MAX_PARCEL_PACKAGES:
        raise ValueError(f"WFS supports at most {WFS_MAX_PARCEL_PACKAGES} parcel packages (got {len(packages)})")

    normalized: list[dict[str, Any]] = []
    for idx, pkg in enumerate(packages, start=1):
        try:
            length = float(pkg["length"])
            width = float(pkg["width"])
            height = float(pkg["height"])
            weight = float(pkg["weight"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                f"Package #{idx} must specify numeric length, width, height, and weight"
            ) from exc

        if min(length, width, height, weight) <= 0:
            raise ValueError(f"Package #{idx} dimensions and weight must all be > 0")
        if weight > WFS_MAX_PARCEL_WEIGHT_LB:
            raise ValueError(f"Package #{idx} weight {weight} lb exceeds FedEx max {WFS_MAX_PARCEL_WEIGHT_LB} lb")
        if length > WFS_MAX_PARCEL_LENGTH_IN:
            raise ValueError(f"Package #{idx} length {length} in exceeds FedEx max {WFS_MAX_PARCEL_LENGTH_IN} in")
        length_plus_girth = length + 2.0 * (width + height)
        if length_plus_girth > WFS_MAX_PARCEL_LEN_PLUS_GIRTH_IN:
            raise ValueError(
                f"Package #{idx} length+girth {length_plus_girth:.1f} in exceeds FedEx max "
                f"{WFS_MAX_PARCEL_LEN_PLUS_GIRTH_IN} in"
            )

        seq = int(pkg.get("packageSequenceNumber", idx))
        normalized.append(
            {
                "packageSequenceNumber": seq,
                "weight": round(weight, 3),
                "weightUOM": str(pkg.get("weightUOM") or "LB").upper(),
                "length": round(length, 3),
                "width": round(width, 3),
                "height": round(height, 3),
                "lengthUOM": str(pkg.get("lengthUOM") or "IN").upper(),
            }
        )
    return normalized


def _ensure_pdf_bytes(data: bytes, content_type: str, context: str) -> bytes:
    """Verify Walmart returned a real PDF payload instead of an embedded JSON/text error."""
    if not data.startswith(b"%PDF"):
        preview = data[:240].decode("utf-8", errors="replace")
        raise ChannelAPIError(
            f"Walmart {context} expected PDF bytes (got content-type={content_type!r}): {preview}"
        )
    return data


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
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        def _send() -> httpx.Response:
            token = self._ensure_token()
            headers = {
                **self._base_headers(),
                "WM_SEC.ACCESS_TOKEN": token,
            }
            if json_body is not None:
                headers["Content-Type"] = "application/json"
            if extra_headers:
                headers.update(extra_headers)
            return self._http.request(method, path, params=params, json=json_body, headers=headers)

        resp = execute_with_resilience(_send, refresh_auth_fn=self.refresh_token, service="Walmart")
        if not resp.text.strip():
            return {}
        return resp.json()

    def _request_bytes(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        accept: str = "application/pdf",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes, str]:
        """Issue an HTTP request expecting binary content (e.g., WFS/FedEx PDF labels)."""
        def _send() -> httpx.Response:
            token = self._ensure_token()
            headers = {
                **self._base_headers(),
                "WM_SEC.ACCESS_TOKEN": token,
                "Accept": accept,
            }
            if json_body is not None:
                headers["Content-Type"] = "application/json"
            if extra_headers:
                headers.update(extra_headers)
            return self._http.request(method, path, params=params, json=json_body, headers=headers)

        resp = execute_with_resilience(_send, refresh_auth_fn=self.refresh_token, service="Walmart")
        return resp.content, resp.headers.get("content-type", "")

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
            body = {
                "inventories": {
                    "nodes": [
                        {
                            "shipNode": ship_node,
                            "inputQty": {"unit": "EACH", "amount": int(amount)},
                        }
                    ]
                }
            }
            return self._request("PUT", f"/v3/inventories/{quote(sku, safe='')}", json_body=body)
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

    # --- Walmart Fulfillment Services (WFS) Inbound Read-Only Methods ---
    # Note: On this account `GET /v3/token/detail` reports `"fulfillment": "no_access"`
    # even though all WFS endpoints below work live with HTTP 200.

    def preview_wfs_inbound(
        self,
        inbound_order_id: str,
        return_address: dict[str, Any],
        order_items: list[dict[str, Any]],
        *,
        bu_id: str = "0",
        mart_id: str = "0",
    ) -> dict[str, Any]:
        """Preview WFS FC routing and ITS cost (`POST /v3/fulfillment/inbound-preview`, wrapped JSON)."""
        body = {
            "header": {"headerAttributes": {"buId": str(bu_id), "martId": str(mart_id)}},
            "payload": {
                "inboundOrderId": inbound_order_id,
                "returnAddress": format_wfs_return_address(return_address),
                "orderItems": order_items,
            },
        }
        return self._request("POST", "/v3/fulfillment/inbound-preview", json_body=body)

    def get_wfs_shipments(
        self,
        *,
        shipment_id: str | None = None,
        inbound_order_id: str | None = None,
        status: str | None = None,
        from_created_date: str | dt.datetime | None = None,
        to_created_date: str | dt.datetime | None = None,
        limit: int = 50,
        offset: int = 0,
        paginate: bool = True,
    ) -> list[dict[str, Any]]:
        """Retrieve WFS inbound shipments (`GET /v3/fulfillment/inbound-shipments`)."""
        base_params: dict[str, Any] = {"limit": limit}
        if shipment_id:
            base_params["shipmentId"] = shipment_id
        if inbound_order_id:
            base_params["inboundOrderId"] = inbound_order_id
        if status:
            base_params["status"] = status
        if from_created_date is not None:
            base_params["fromCreatedDate"] = format_wfs_timestamp(from_created_date)
        if to_created_date is not None:
            base_params["toCreatedDate"] = format_wfs_timestamp(to_created_date)

        records: list[dict[str, Any]] = []
        current_offset = offset
        while True:
            params = {**base_params, "offset": current_offset}
            data = self._request("GET", "/v3/fulfillment/inbound-shipments", params=params)
            batch = data.get("payload") or []
            if isinstance(batch, dict):
                batch = [batch]
            records.extend(batch)
            if not paginate or not batch:
                break
            total = (data.get("headers") or {}).get("totalCount")
            if total is not None and current_offset + len(batch) >= int(total):
                break
            if len(batch) < limit:
                break
            current_offset += len(batch)
        return records

    def get_wfs_shipment_items(
        self,
        shipment_id: str,
        *,
        limit: int = 1000,
        offset: int = 0,
        paginate: bool = True,
    ) -> list[dict[str, Any]]:
        """Retrieve SKU line items for a WFS inbound shipment (`GET /v3/fulfillment/inbound-shipment-items`)."""
        records: list[dict[str, Any]] = []
        current_offset = offset
        while True:
            params = {"shipmentId": shipment_id, "limit": limit, "offset": current_offset}
            data = self._request("GET", "/v3/fulfillment/inbound-shipment-items", params=params)
            batch = data.get("payload") or []
            if isinstance(batch, dict):
                batch = [batch]
            records.extend(batch)
            if not paginate or not batch:
                break
            total = (data.get("headers") or {}).get("totalCount")
            if total is not None and current_offset + len(batch) >= int(total):
                break
            if len(batch) < limit:
                break
            current_offset += len(batch)
        return records

    def get_wfs_carrier_quote(
        self,
        shipment_id: str,
        *,
        mode: str = "Parcel",
        use_legacy: bool = False,
    ) -> dict[str, Any]:
        """Fetch an existing WFS carrier rate quote (new `inbound-shipments-quote` by default)."""
        if use_legacy:
            return self._request(
                "GET",
                "/v3/fulfillment/carrier-rate-quotes",
                params={"shipmentId": shipment_id, "mode": mode},
            )
        return self._request(
            "GET",
            "/v3/fulfillment/inbound-shipments-quote",
            params={"shipmentId": shipment_id, "quoteType": mode},
            extra_headers=WFS_GLOBAL_HEADERS,
        )

    def create_wfs_carrier_quote(
        self,
        shipment_id: str,
        origin: dict[str, Any],
        packages: list[dict[str, Any]],
        *,
        mode: str = "Parcel",
        use_legacy: bool = False,
        destination: dict[str, Any] | None = None,
        return_location: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Request a read-only WFS carrier rate quote (no booking or charge)."""
        norm_pkgs = validate_wfs_parcel_packages(packages) if mode.lower() == "parcel" else packages
        if not use_legacy:
            # New WFS Preferred Carrier schema (replaces legacy carrier-rate-quotes sunsetting Feb 9, 2027).
            body: dict[str, Any] = {
                "payload": {
                    "shipmentId": shipment_id,
                    "quoteType": mode,
                    "units": [
                        {
                            "origin": format_wfs_quote_origin(origin),
                            "unitDetails": {"shipmentPackages": norm_pkgs},
                        }
                    ],
                }
            }
            return self._request(
                "POST",
                "/v3/fulfillment/inbound-shipments-quote",
                json_body=body,
                extra_headers=WFS_GLOBAL_HEADERS,
            )

        # Legacy V2 schema fallback (scheduled sunset Feb 9, 2027).
        origin_addr = format_wfs_return_address(origin)
        phone = _pick_field(origin, "phone")
        if phone:
            origin_addr["phone"] = phone
        origin_name = _pick_field(origin, "locationName", "location_name", "name")
        origin_loc = {"locationName": origin_name, "address": origin_addr}
        ret_loc = return_location if return_location is not None else origin_loc
        legacy_body: dict[str, Any] = {
            "shipmentId": shipment_id,
            "mode": mode,
            "originLocation": origin_loc,
            "returnLocation": ret_loc,
            "shipmentPackages": norm_pkgs,
        }
        if destination is not None:
            legacy_body["destinationLocation"] = destination
        return self._request("POST", "/v3/fulfillment/carrier-rate-quotes", json_body=legacy_body)

    def download_wfs_box_label(
        self,
        shipment_id: str,
        *,
        label_size: str = "X4_6",
        label_format: str = "PDF",
        load_types: list[dict[str, Any]] | None = None,
        label_type: str | None = None,
        ship_date: str | dt.datetime | None = None,
        output_path: Path | None = None,
    ) -> bytes:
        """Download the WFS FC receiving box label (`POST /v3/fulfillment/shipment-label`, flat JSON).

        Note: Live verification on `6458364WFB` showed omitting `loadTypes` returns a valid
        4x6 PDF (`200 OK`, `%PDF-1.4`), whereas supplying `loadTypes` returned HTTP `520`.
        """
        body: dict[str, Any] = {
            "shipmentId": shipment_id,
            "labelSize": label_size,
            "labelFormat": label_format,
        }
        if load_types:
            body["loadTypes"] = load_types
        if label_type:
            body["labelType"] = label_type
        if ship_date is not None:
            body["shipDate"] = format_wfs_timestamp(ship_date)

        accept = "application/pdf" if label_format.upper() == "PDF" else "application/octet-stream"
        data, content_type = self._request_bytes(
            "POST",
            "/v3/fulfillment/shipment-label",
            json_body=body,
            accept=accept,
        )
        if label_format.upper() == "PDF":
            _ensure_pdf_bytes(data, content_type, "/v3/fulfillment/shipment-label")
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(data)
        return data

    # --- Walmart Fulfillment Services (WFS) HITL-Gated Write / Purchase Methods ---

    def create_wfs_shipment(
        self,
        inbound_order_id: str,
        return_address: dict[str, Any],
        order_items: list[dict[str, Any]],
        *,
        inbound_services: dict[str, Any] | None = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        """Create a live WFS inbound shipment (`POST /v3/fulfillment/inbound-shipments`, flat JSON).

        Fail-closed: raises `PermissionError` unless `approved=True`.
        """
        if not approved:
            raise PermissionError(
                "Refusing to create live WFS inbound shipment without explicit approval (approved=True)."
            )
        body: dict[str, Any] = {
            "inboundOrderId": inbound_order_id,
            "returnAddress": format_wfs_return_address(return_address),
            "orderItems": order_items,
        }
        if inbound_services:
            body["inboundServices"] = inbound_services
        return self._request("POST", "/v3/fulfillment/inbound-shipments", json_body=body)

    def confirm_wfs_carrier_quote(
        self,
        shipment_id: str,
        *,
        quote_id: str | None = None,
        mode: str = "Parcel",
        max_cost_usd: float | None = None,
        quoted_cost_usd: float | None = None,
        use_legacy: bool = False,
        approved: bool = False,
    ) -> dict[str, Any]:
        """Confirm/book a WFS Preferred Carrier quote (commits shipping charge).

        Fail-closed: raises `PermissionError` unless `approved=True` and (when
        `max_cost_usd` is supplied) `quoted_cost_usd <= max_cost_usd`.
        """
        if not approved:
            raise PermissionError(
                "Refusing to confirm/book live WFS carrier quote without explicit approval (approved=True)."
            )
        if max_cost_usd is not None:
            if quoted_cost_usd is None:
                raise PermissionError(
                    "max_cost_usd ceiling was set, so quoted_cost_usd must be provided to verify before booking."
                )
            if float(quoted_cost_usd) > float(max_cost_usd):
                raise PermissionError(
                    f"Quoted carrier cost ${float(quoted_cost_usd):.2f} exceeds max_cost_usd ceiling "
                    f"${float(max_cost_usd):.2f}; aborting booking."
                )

        if not use_legacy:
            if not quote_id:
                raise ValueError("quote_id is required for /v4/fulfillment/inbound-shipments-booking")
            body = {"payload": {"shipmentId": shipment_id, "quoteId": str(quote_id), "mode": mode}}
            return self._request(
                "POST",
                "/v4/fulfillment/inbound-shipments-booking",
                json_body=body,
                extra_headers=WFS_GLOBAL_HEADERS,
            )

        legacy_body: dict[str, Any] = {"shipmentId": shipment_id}
        if quote_id:
            legacy_body["quoteId"] = str(quote_id)
        return self._request("POST", "/v3/fulfillment/carrier-rate-quote/confirm", json_body=legacy_body)

    def download_wfs_carrier_label(
        self,
        shipment_id: str,
        *,
        ship_date: str | dt.datetime | None = None,
        label_type: str = "Parcel",
        use_legacy: bool = False,
        approved: bool = False,
        output_path: Path | None = None,
    ) -> bytes:
        """Generate/download a booked WFS carrier shipping label PDF (HITL-gated).

        Fail-closed: raises `PermissionError` unless `approved=True`.
        """
        if not approved:
            raise PermissionError(
                "Refusing to generate/download live WFS carrier label without explicit approval (approved=True)."
            )
        ts = format_wfs_timestamp(ship_date if ship_date is not None else dt.datetime.now(dt.timezone.utc))
        if not use_legacy:
            body = {
                "payload": {
                    "shipmentId": shipment_id,
                    "labelType": label_type,
                    "shipDate": ts,
                }
            }
            path = "/v3/fulfillment/generate-label"
            extra_headers = WFS_GLOBAL_HEADERS
        else:
            body = {"shipDate": ts}
            path = f"/v3/fulfillment/carrier-label/{quote(shipment_id, safe='')}"
            extra_headers = None

        data, content_type = self._request_bytes(
            "POST",
            path,
            json_body=body,
            accept="application/pdf",
            extra_headers=extra_headers,
        )
        _ensure_pdf_bytes(data, content_type, path)
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(data)
        return data
