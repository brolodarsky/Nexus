"""Temu Partner Platform Open API client (US router, MD5 request signing, non-PII order polling)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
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
    safe_int,
)

TEMU_US_API_URL = "https://openapi-b-us.temu.com/openapi/router"

# Official Temu `parentOrderStatus` integer codes -> normalized status labels
TEMU_ORDER_STATUS_MAP: dict[int, str] = {
    1: "Pending",
    2: "Unshipped",
    3: "Canceled",
    4: "Shipped",
    5: "Delivered",
}


# Official Temu MD5 signing algorithm:
# 1. Exclude `sign` and None values; sort all keys in ascending ASCII order.
# 2. Concatenate `key + value` with zero delimiters (nested dicts/lists serialized as compact JSON).
# 3. Wrap with `app_secret` at head and tail, then compute uppercase MD5 hex digest.
def compute_temu_signature(params: dict[str, Any], app_secret: str) -> str:
    """Compute Temu Open Platform uppercase MD5 request signature."""
    parts: list[str] = []
    for key in sorted(k for k, v in params.items() if k != "sign" and v is not None):
        val = params[key]
        if isinstance(val, (dict, list)):
            val_str = json.dumps(val, separators=(",", ":"), ensure_ascii=False)
        elif isinstance(val, bool):
            val_str = "true" if val else "false"
        else:
            val_str = str(val)
        parts.append(f"{key}{val_str}")
    payload = f"{app_secret}{''.join(parts)}{app_secret}"
    return hashlib.md5(payload.encode("utf-8")).hexdigest().upper()


def _epoch_to_iso(raw_ts: Any) -> str:
    """Convert Unix seconds (or milliseconds) integer/string into UTC ISO-8601 string."""
    if not raw_ts:
        return ""
    try:
        val = float(raw_ts)
        if val > 1e12:
            val /= 1000.0
        return dt.datetime.fromtimestamp(val, tz=dt.timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError):
        return str(raw_ts)


class TemuClient:
    """Official Temu Partner Platform client (`POST /openapi/router`) for read-only order polling."""

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        access_token: str,
        *,
        api_url: str = TEMU_US_API_URL,
        timeout: float = 30.0,
    ) -> None:
        self._app_key = app_key
        self._app_secret = app_secret
        self._access_token = access_token
        self.api_url = api_url
        self._http = httpx.Client(timeout=timeout, headers={"Content-Type": "application/json", "Accept": "application/json"})

    @staticmethod
    def is_configured(env_path: Path = DEFAULT_ENV_PATH) -> bool:
        """Return True when all 3 Temu credentials are populated in `silislick/.env`."""
        if not env_path.exists():
            return False
        env = load_silislick_env(env_path)
        return all(env.get(k) for k in ("TEMU_APP_KEY", "TEMU_APP_SECRET", "TEMU_ACCESS_TOKEN"))

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> "TemuClient":
        env = load_silislick_env(env_path)
        creds = require_env_keys(env, ["TEMU_APP_KEY", "TEMU_APP_SECRET", "TEMU_ACCESS_TOKEN"], "Temu")
        return cls(
            creds["TEMU_APP_KEY"],
            creds["TEMU_APP_SECRET"],
            creds["TEMU_ACCESS_TOKEN"],
            api_url=env.get("TEMU_API_URL") or TEMU_US_API_URL,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "TemuClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def call(self, api_type: str, business_params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a signed POST request against Temu's router endpoint."""
        payload: dict[str, Any] = {
            "type": api_type,
            "app_key": self._app_key,
            "access_token": self._access_token,
            "timestamp": str(int(time.time())),
            "data_type": "JSON",
        }
        if business_params:
            for k, v in business_params.items():
                if v is not None:
                    payload[k] = v
        payload["sign"] = compute_temu_signature(payload, self._app_secret)

        def _do() -> httpx.Response:
            return self._http.post(self.api_url, json=payload)

        def _no_refresh() -> None:
            pass

        resp = execute_with_resilience(_do, refresh_auth_fn=_no_refresh, service="Temu")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ChannelAPIError(f"Temu non-JSON response on {api_type}: {resp.text[:200]}") from exc
        if data.get("success") is False:
            err_code = str(data.get("errorCode") or "")
            err_msg = str(data.get("errorMsg") or data.get("error_msg") or "Unknown Temu error")
            if err_code in ("4000001", "4000002", "4010001"):
                raise ChannelAuthError(f"Temu auth error {err_code}: {err_msg}")
            raise ChannelAPIError(f"Temu API error {err_code} on {api_type}: {err_msg}")
        return data

    def list_orders(
        self,
        *,
        parent_order_status: int = 0,
        page_size: int = 50,
        create_after_epoch: int | None = None,
        max_pages: int = 5,
    ) -> list[dict[str, Any]]:
        """Poll paginated non-PII Temu orders via `bg.order.list.v2.get`."""
        normalized: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            params: dict[str, Any] = {
                "pageNumber": page,
                "pageSize": max(1, min(int(page_size), 100)),
                "parentOrderStatus": parent_order_status,
            }
            if create_after_epoch is not None:
                params["createAfter"] = int(create_after_epoch)
            data = self.call("bg.order.list.v2.get", params)
            result = data.get("result") or {}
            page_items = result.get("pageItems") or result.get("orders") or []
            if not page_items:
                break

            for raw in page_items:
                po = raw.get("parentOrderMap") or raw
                order_sn = str(po.get("parentOrderSn") or raw.get("parentOrderSn") or "").strip()
                if not order_sn:
                    continue
                status_code = safe_int(po.get("parentOrderStatus"))
                status_label = TEMU_ORDER_STATUS_MAP.get(status_code, str(status_code or "Unknown"))
                order_date = _epoch_to_iso(po.get("parentOrderTime"))
                ship_by = _epoch_to_iso(po.get("latestDeliveryTime") or po.get("expectShipLatestTime"))

                # Extract strictly non-PII line item SKU/quantity metadata
                items: list[dict[str, Any]] = []
                for idx, line in enumerate(raw.get("orderList") or []):
                    sku = str(
                        line.get("outSkuSn")
                        or line.get("skuId")
                        or line.get("goodsId")
                        or ""
                    ).strip()
                    qty = safe_int(line.get("goodsNumber") or line.get("quantity"), 0)
                    line_status_code = safe_int(line.get("orderStatus"), status_code)
                    items.append(
                        {
                            "line_id": str(line.get("orderSn") or f"{idx}:{sku}"),
                            "sku": sku,
                            "qty": qty,
                            "status": TEMU_ORDER_STATUS_MAP.get(line_status_code, status_label),
                        }
                    )
                normalized.append(
                    {
                        "order_id": order_sn,
                        "order_date": order_date,
                        "ship_by_date": ship_by,
                        "status": status_label,
                        "fulfillment_mode": "TEMU_SELF",
                        "items": items,
                        "total_units": sum(i["qty"] for i in items),
                    }
                )

            if len(page_items) < page_size:
                break
        return normalized
