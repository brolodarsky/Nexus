"""TikTok Shop US Open API (`202309`) client with HMAC-SHA256 signing and non-PII order polling."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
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

TIKTOK_OPEN_API_BASE = "https://open-api.tiktokglobalshop.com"
TIKTOK_AUTH_REFRESH_URL = "https://auth.tiktok-shops.com/api/v2/token/refresh"

# Normalize TikTok `202309` order statuses into SiliSlick's canonical order status labels
TIKTOK_STATUS_MAP: dict[str, str] = {
    "UNPAID": "Pending",
    "ON_HOLD": "Pending",
    "AWAITING_SHIPMENT": "Unshipped",
    "AWAITING_COLLECTION": "Unshipped",
    "PARTIALLY_SHIPPING": "PartiallyShipped",
    "IN_TRANSIT": "Shipped",
    "DELIVERED": "Delivered",
    "COMPLETED": "Completed",
    "CANCELLED": "Canceled",
}


# Official TikTok Shop `202309` HMAC-SHA256 signing algorithm:
# 1. Exclude `sign` and `access_token` from URL query params; sort keys alphabetically.
# 2. Concatenate `api_path + ''.join(f'{k}{v}') + minified_json_body`.
# 3. Wrap with `app_secret` at head and tail, then compute HMAC-SHA256 hex digest using `app_secret`.
def compute_tiktok_signature(
    app_secret: str,
    api_path: str,
    query_params: dict[str, Any],
    body_dict: dict[str, Any] | None = None,
) -> str:
    """Compute TikTok Shop `202309` lowercase HMAC-SHA256 request signature."""
    filtered = {k: v for k, v in query_params.items() if k not in ("sign", "access_token") and v is not None}
    query_str = "".join(f"{k}{filtered[k]}" for k in sorted(filtered.keys()))
    base_str = f"{api_path}{query_str}"
    if body_dict is not None:
        base_str += json.dumps(body_dict, separators=(",", ":"), ensure_ascii=False)
    wrapped = f"{app_secret}{base_str}{app_secret}"
    return hmac.new(app_secret.encode("utf-8"), wrapped.encode("utf-8"), hashlib.sha256).hexdigest()


def _epoch_to_iso(raw_ts: Any) -> str:
    if not raw_ts:
        return ""
    try:
        return dt.datetime.fromtimestamp(int(raw_ts), tz=dt.timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError):
        return str(raw_ts)


class TikTokShopClient:
    """Thin official TikTok Shop US Open API (`202309`) client for read-only non-PII order polling."""

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        shop_cipher: str,
        *,
        access_token: str = "",
        refresh_token_value: str = "",
        base_url: str = TIKTOK_OPEN_API_BASE,
        timeout: float = 30.0,
    ) -> None:
        self._app_key = app_key
        self._app_secret = app_secret
        self._shop_cipher = shop_cipher
        self._access_token = access_token
        self._refresh_token_value = refresh_token_value
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout, headers={"Accept": "application/json"})

    @staticmethod
    def is_configured(env_path: Path = DEFAULT_ENV_PATH) -> bool:
        """Return True when app keys, shop cipher, and either access or refresh token are configured."""
        if not env_path.exists():
            return False
        env = load_silislick_env(env_path)
        has_core = all(env.get(k) for k in ("TIKTOK_APP_KEY", "TIKTOK_APP_SECRET", "TIKTOK_SHOP_CIPHER"))
        has_tok = bool(env.get("TIKTOK_ACCESS_TOKEN") or env.get("TIKTOK_REFRESH_TOKEN"))
        return has_core and has_tok

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> "TikTokShopClient":
        env = load_silislick_env(env_path)
        creds = require_env_keys(env, ["TIKTOK_APP_KEY", "TIKTOK_APP_SECRET", "TIKTOK_SHOP_CIPHER"], "TikTokShop")
        if not (env.get("TIKTOK_ACCESS_TOKEN") or env.get("TIKTOK_REFRESH_TOKEN")):
            raise ChannelAuthError("TikTokShop credentials incomplete (need TIKTOK_ACCESS_TOKEN or TIKTOK_REFRESH_TOKEN)")
        return cls(
            creds["TIKTOK_APP_KEY"],
            creds["TIKTOK_APP_SECRET"],
            creds["TIKTOK_SHOP_CIPHER"],
            access_token=env.get("TIKTOK_ACCESS_TOKEN", ""),
            refresh_token_value=env.get("TIKTOK_REFRESH_TOKEN", ""),
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "TikTokShopClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def refresh_token(self) -> str:
        """Exchange `TIKTOK_REFRESH_TOKEN` for a fresh in-memory access token via TikTok's auth endpoint."""
        if not self._refresh_token_value:
            raise ChannelAuthError("TikTokShop cannot refresh token without TIKTOK_REFRESH_TOKEN")
        resp = self._http.get(
            TIKTOK_AUTH_REFRESH_URL,
            params={
                "app_key": self._app_key,
                "app_secret": self._app_secret,
                "refresh_token": self._refresh_token_value,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code != 200:
            raise ChannelAuthError(f"TikTokShop token refresh failed (HTTP {resp.status_code}): {resp.text[:200]}")
        body = resp.json()
        data = body.get("data") or {}
        token = data.get("access_token") or ""
        if not token:
            raise ChannelAuthError(f"TikTokShop refresh response missing access_token: {body.get('message')}")
        self._access_token = token
        if data.get("refresh_token"):
            self._refresh_token_value = data["refresh_token"]
        return token

    def _ensure_token(self) -> str:
        if not self._access_token:
            self.refresh_token()
        return self._access_token

    def search_orders(
        self,
        *,
        create_time_ge: int | None = None,
        page_size: int = 50,
        max_pages: int = 5,
    ) -> list[dict[str, Any]]:
        """Search paginated non-PII orders via `POST /order/202309/orders/search`."""
        api_path = "/order/202309/orders/search"
        normalized: list[dict[str, Any]] = []
        page_token: str | None = None

        for _ in range(max_pages):
            body_dict: dict[str, Any] = {}
            if create_time_ge is not None:
                body_dict["create_time_ge"] = int(create_time_ge)
            raw_body = json.dumps(body_dict, separators=(",", ":"), ensure_ascii=False)

            def _do() -> httpx.Response:
                token = self._ensure_token()
                query_params: dict[str, Any] = {
                    "app_key": self._app_key,
                    "timestamp": str(int(time.time())),
                    "shop_cipher": self._shop_cipher,
                    "page_size": str(max(1, min(int(page_size), 100))),
                }
                if page_token:
                    query_params["page_token"] = page_token
                query_params["sign"] = compute_tiktok_signature(
                    self._app_secret, api_path, query_params, body_dict
                )
                return self._http.post(
                    f"{self.base_url}{api_path}",
                    params=query_params,
                    content=raw_body.encode("utf-8"),
                    headers={"content-type": "application/json", "x-tts-access-token": token},
                )

            resp = execute_with_resilience(_do, refresh_auth_fn=self.refresh_token, service="TikTokShop")
            try:
                payload = resp.json()
            except ValueError as exc:
                raise ChannelAPIError(f"TikTokShop non-JSON response on {api_path}: {resp.text[:200]}") from exc
            if payload.get("code") not in (0, None):
                raise ChannelAPIError(f"TikTokShop API error {payload.get('code')}: {payload.get('message')}")

            data = payload.get("data") or {}
            orders = data.get("orders") or []
            for raw in orders:
                oid = str(raw.get("id") or "").strip()
                if not oid:
                    continue
                raw_status = str(raw.get("status") or "").upper()
                status_label = TIKTOK_STATUS_MAP.get(raw_status, raw_status or "Unknown")
                fulf_type = str(raw.get("fulfillment_type") or "FULFILLMENT_BY_SELLER").upper()
                fulf_mode = "FBT" if "TIKTOK" in fulf_type else "TIKTOK_SELF"
                items: list[dict[str, Any]] = []
                for idx, line in enumerate(raw.get("line_items") or []):
                    sku = str(line.get("seller_sku") or line.get("sku_id") or "").strip()
                    l_status = str(line.get("display_status") or raw_status).upper()
                    items.append(
                        {
                            "line_id": str(line.get("id") or f"{idx}:{sku}"),
                            "sku": sku,
                            "qty": safe_int(line.get("quantity"), 1),
                            "status": TIKTOK_STATUS_MAP.get(l_status, status_label),
                        }
                    )
                normalized.append(
                    {
                        "order_id": oid,
                        "order_date": _epoch_to_iso(raw.get("create_time")),
                        "ship_by_date": _epoch_to_iso(raw.get("rts_sla_time") or raw.get("tts_sla_time")),
                        "status": status_label,
                        "fulfillment_mode": fulf_mode,
                        "items": items,
                        "total_units": sum(i["qty"] for i in items),
                    }
                )

            page_token = data.get("next_page_token")
            if not page_token:
                break
        return normalized
