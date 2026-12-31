"""Amazon Selling Partner API (SP-API) client using pure LWA OAuth 2.0 (zero AWS SigV4).

Covers all 12 active SiliSlick SP-API domains:
- Read-only: Sellers v1, FBA Inventory v1, Orders v0 (non-PII), Reports 2021-06-30,
  Catalog Items 2022-04-01, Product Pricing v0, Product Fees v0, Finances v0 & 2024-06-19,
  Sales v1, and FBA Inbound v2024-03-20 / v0 inspection.
- HITL-gated mutations (called only by `silislick_fba.py` with explicit `--approve`):
  Fulfillment Inbound v2024-03-20 Send-to-Amazon workflow & v0 shipment label download.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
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

# Optional local `.env` overrides for FBA Send-to-Amazon ship-from address (fallback: latest existing plan)
_FBA_ORIGIN_ENV_MAP = (
    ("name", "FBA_SHIP_FROM_NAME"),
    ("addressLine1", "FBA_SHIP_FROM_ADDRESS1"),
    ("addressLine2", "FBA_SHIP_FROM_ADDRESS2"),
    ("city", "FBA_SHIP_FROM_CITY"),
    ("stateOrProvinceCode", "FBA_SHIP_FROM_STATE"),
    ("postalCode", "FBA_SHIP_FROM_POSTAL_CODE"),
    ("countryCode", "FBA_SHIP_FROM_COUNTRY"),
    ("phoneNumber", "FBA_SHIP_FROM_PHONE"),
    ("email", "FBA_SHIP_FROM_EMAIL"),
)


def _strip_order_pii(order: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of an SP-API Order dict excluding buyer PII fields."""
    return {k: v for k, v in order.items() if k not in _PII_ORDER_KEYS}


def _parse_iso_utc(value: str | None) -> dt.datetime | None:
    """Parse an SP-API ISO-8601 timestamp into timezone-aware UTC datetime."""
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _decode_bytes(raw: bytes) -> str:
    """Decode Amazon report payloads cleanly across UTF-8 BOM, CP1252, and Latin-1."""
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _parse_delimited_rows(text: str) -> list[dict[str, str]]:
    """Parse an SP-API TSV/CSV report document into a list of dicts, stripping blank lines."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln for ln in normalized.splitlines() if ln.strip()]
    if not lines:
        return []
    header = lines[0]
    delimiter = "\t" if "\t" in header else ","
    return list(csv.DictReader(lines, delimiter=delimiter))


def _resolve_owner_from_constraint(constraint: str | None, *, fallback: str) -> str:
    """Map SP-API v2024 `labelOwnerConstraint`/`prepOwnerConstraint` to valid `SELLER`/`AMAZON`/`NONE`."""
    c = (constraint or "").strip().upper()
    if c == "SELLER_ONLY":
        return "SELLER"
    if c == "AMAZON_ONLY":
        return "AMAZON"
    if c == "NONE_ONLY":
        return "NONE"
    return fallback


class AmazonSPAPIClient:
    """Official Amazon SP-API client for non-PII Seller roles (all 12 active SiliSlick domains).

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
            headers={"User-Agent": "SiliSlickOps/0.5 (Language=Python)"},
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

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"

        def _do() -> httpx.Response:
            token = self._ensure_token()
            # Header must be `x-amz-access-token` (not `x-amzn-...`)
            headers = {"x-amz-access-token": token, "Accept": "application/json"}
            if json_body is not None:
                headers["Content-Type"] = "application/json"
                return self._http.request(method, url, params=params, json=json_body, headers=headers)
            return self._http.request(method, url, params=params, headers=headers)

        resp = execute_with_resilience(_do, refresh_auth_fn=self.refresh_token, service="AmazonSPAPI")
        if resp.status_code == 204 or not resp.content.strip():
            return {}
        try:
            data = resp.json()
        except ValueError as exc:
            raise ChannelAPIError(f"Amazon SP-API non-JSON response on {path}: {resp.text[:200]}") from exc
        if isinstance(data, dict) and data.get("errors"):
            raise ChannelAPIError(f"Amazon SP-API error payload on {path}: {data['errors']}")
        return data

    # ── Sellers & FBA Inventory v1 ──────────────────────────────────────────────────────────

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

    # ── Orders v0 (non-PII) ─────────────────────────────────────────────────────────────────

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

    # ── Reports API (2021-06-30) ────────────────────────────────────────────────────────────

    def list_reports(
        self,
        report_types: list[str],
        *,
        processing_statuses: list[str] | None = None,
        page_size: int = 10,
    ) -> list[dict[str, Any]]:
        """List recent SP-API reports matching `report_types`."""
        params: dict[str, Any] = {
            "reportTypes": ",".join(report_types),
            "pageSize": min(max(1, page_size), 100),
        }
        if processing_statuses:
            params["processingStatuses"] = ",".join(processing_statuses)
        data = self._request("GET", "/reports/2021-06-30/reports", params=params)
        return list(data.get("reports") or [])

    def create_report(
        self,
        report_type: str,
        *,
        marketplace_ids: list[str] | None = None,
        data_start_time: str | None = None,
        data_end_time: str | None = None,
        report_options: dict[str, str] | None = None,
    ) -> str:
        """Request generation of a read-only SP-API report and return its `reportId`."""
        body: dict[str, Any] = {
            "reportType": report_type,
            "marketplaceIds": marketplace_ids or [self.marketplace_id],
        }
        if data_start_time:
            body["dataStartTime"] = data_start_time
        if data_end_time:
            body["dataEndTime"] = data_end_time
        if report_options:
            body["reportOptions"] = report_options
        data = self._request("POST", "/reports/2021-06-30/reports", json_body=body)
        report_id = str(data.get("reportId") or "").strip()
        if not report_id:
            raise ChannelAPIError(f"SP-API createReport missing reportId for {report_type}: {data}")
        return report_id

    def get_report(self, report_id: str) -> dict[str, Any]:
        """Fetch processing status and `reportDocumentId` for an SP-API report."""
        return self._request("GET", f"/reports/2021-06-30/reports/{report_id}")

    def download_report_document(self, report_document_id: str) -> str:
        """Download and decompress an SP-API report document URL without leaking LWA headers to S3."""
        meta = self._request("GET", f"/reports/2021-06-30/documents/{report_document_id}")
        url = str(meta.get("url") or "").strip()
        if not url:
            raise ChannelAPIError(f"SP-API report document {report_document_id} missing download URL")
        # Plain GET without `x-amz-access-token` so S3 presigned URL signatures stay valid
        resp = httpx.get(url, timeout=30.0)
        resp.raise_for_status()
        raw = gzip.decompress(resp.content) if meta.get("compressionAlgorithm") == "GZIP" else resp.content
        return _decode_bytes(raw)

    def fetch_report_rows(
        self,
        report_type: str,
        *,
        max_age_hours: float = 12.0,
        poll_interval_s: float = 3.0,
        timeout_s: float = 90.0,
    ) -> list[dict[str, str]]:
        """Reuse a fresh DONE report (<= `max_age_hours`) or generate + poll one, returning parsed rows."""
        now = dt.datetime.now(dt.timezone.utc)
        doc_id = ""
        for rep in self.list_reports([report_type], processing_statuses=["DONE"], page_size=10):
            mps = rep.get("marketplaceIds") or []
            if mps and self.marketplace_id not in mps:
                continue
            finished = _parse_iso_utc(rep.get("processingEndTime") or rep.get("createdTime"))
            if finished and (now - finished).total_seconds() <= max_age_hours * 3600.0:
                cand_doc = str(rep.get("reportDocumentId") or "").strip()
                if cand_doc:
                    doc_id = cand_doc
                    break

        if not doc_id:
            report_id = self.create_report(report_type)
            deadline = time.monotonic() + timeout_s
            while True:
                info = self.get_report(report_id)
                status = str(info.get("processingStatus") or "").upper()
                if status == "DONE":
                    doc_id = str(info.get("reportDocumentId") or "").strip()
                    break
                if status in ("CANCELLED", "FATAL"):
                    raise ChannelAPIError(f"SP-API report {report_type} ({report_id}) ended with status={status}")
                if time.monotonic() >= deadline:
                    raise ChannelAPIError(f"SP-API report {report_type} ({report_id}) timed out (last status={status})")
                time.sleep(poll_interval_s)

        if not doc_id:
            raise ChannelAPIError(f"SP-API report {report_type} finished DONE without reportDocumentId")
        return _parse_delimited_rows(self.download_report_document(doc_id))

    # ── Catalog, Pricing, Fees, Finances & Sales (Read-Only) ────────────────────────────────

    def get_catalog_item(self, asin: str, *, included_data: list[str] | None = None) -> dict[str, Any]:
        """Fetch Amazon Catalog Items 2022-04-01 record (identifiers, summaries, dimensions)."""
        inc = included_data or ["identifiers", "summaries", "dimensions"]
        return self._request(
            "GET",
            f"/catalog/2022-04-01/items/{asin}",
            params={"marketplaceIds": self.marketplace_id, "includedData": ",".join(inc)},
        )

    def get_competitive_pricing(self, asins: list[str]) -> list[dict[str, Any]]:
        """Fetch Product Pricing v0 offers/featured pricing for up to 20 ASINs per call."""
        clean = [a.strip() for a in asins if a and a.strip()]
        if not clean:
            return []
        data = self._request(
            "GET",
            "/products/pricing/v0/price",
            params={"MarketplaceId": self.marketplace_id, "Asins": ",".join(clean[:20]), "ItemType": "Asin"},
        )
        return list(data.get("payload") or [])

    def get_my_fees_estimate(
        self,
        asin: str,
        price_usd: float,
        *,
        is_fba: bool = True,
        currency: str = "USD",
    ) -> dict[str, Any]:
        """Estimate referral + FBA fulfillment fees via Product Fees v0 for a single ASIN/price."""
        body = {
            "FeesEstimateRequest": {
                "MarketplaceId": self.marketplace_id,
                "IsAmazonFulfilled": bool(is_fba),
                "PriceToEstimateFees": {"ListingPrice": {"CurrencyCode": currency, "Amount": round(float(price_usd), 2)}},
                "Identifier": f"fee-{asin}",
            }
        }
        data = self._request("POST", f"/products/fees/v0/items/{asin}/feesEstimate", json_body=body)
        return dict((data.get("payload") or {}).get("FeesEstimateResult") or {})

    def list_financial_event_groups(self, started_after_iso: str, *, max_pages: int = 5) -> list[dict[str, Any]]:
        """Fetch paginated settlement/payout event groups via Finances v0."""
        groups: list[dict[str, Any]] = []
        next_token: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"NextToken": next_token} if next_token else {"FinancialEventGroupStartedAfter": started_after_iso}
            data = self._request("GET", "/finances/v0/financialEventGroups", params=params)
            payload = data.get("payload") or {}
            groups.extend(payload.get("FinancialEventGroupList") or [])
            next_token = payload.get("NextToken")
            if not next_token:
                break
        return groups

    def list_financial_transactions(self, posted_after_iso: str, *, max_pages: int = 5) -> list[dict[str, Any]]:
        """Fetch paginated ledger transactions via Finances API `2024-06-19`."""
        txns: list[dict[str, Any]] = []
        next_token: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"nextToken": next_token} if next_token else {"postedAfter": posted_after_iso}
            data = self._request("GET", "/finances/2024-06-19/transactions", params=params)
            payload = data.get("payload") or {}
            txns.extend(payload.get("transactions") or [])
            next_token = payload.get("nextToken")
            if not next_token:
                break
        return txns

    def get_order_metrics(self, interval_iso: str, *, granularity: str = "Total") -> list[dict[str, Any]]:
        """Fetch aggregate order metrics via Sales v1 (e.g. `2026-12-01T00:00:00Z--2026-12-31T00:00:00Z`)."""
        data = self._request(
            "GET",
            "/sales/v1/orderMetrics",
            params={"marketplaceIds": self.marketplace_id, "interval": interval_iso, "granularity": granularity},
        )
        return list(data.get("payload") or [])

    # ── Fulfillment Inbound API v2024-03-20 (Send to Amazon) & v0 Labels ────────────────────

    def list_prep_details(self, mskus: list[str]) -> list[dict[str, Any]]:
        """Fetch live prep/label owner constraints (`GET /inbound/fba/2024-03-20/items/prepDetails`)."""
        clean = [m.strip() for m in mskus if m and m.strip()]
        if not clean:
            return []
        details: list[dict[str, Any]] = []
        for idx in range(0, len(clean), 20):
            batch = clean[idx : idx + 20]
            data = self._request(
                "GET",
                "/inbound/fba/2024-03-20/items/prepDetails",
                params={"marketplaceId": self.marketplace_id, "mskus": ",".join(batch)},
            )
            details.extend(data.get("mskuPrepDetails") or [])
        return details

    def resolve_inbound_item_owners(self, mskus: list[str]) -> dict[str, dict[str, str]]:
        """Resolve valid `labelOwner`/`prepOwner` values per MSKU from live Amazon prep constraints."""
        resolved: dict[str, dict[str, str]] = {}
        for row in self.list_prep_details(mskus):
            msku = str(row.get("msku") or "").strip()
            if not msku:
                continue
            prep_types = list(row.get("prepTypes") or [])
            label_fallback = "SELLER" if "ITEM_LABELING" in prep_types else "NONE"
            prep_fallback = "SELLER" if any(t not in ("ITEM_LABELING", "ITEM_NO_PREP") for t in prep_types) else "NONE"
            resolved[msku] = {
                "labelOwner": _resolve_owner_from_constraint(row.get("labelOwnerConstraint"), fallback=label_fallback),
                "prepOwner": _resolve_owner_from_constraint(row.get("prepOwnerConstraint"), fallback=prep_fallback),
                "labelOwnerConstraint": str(row.get("labelOwnerConstraint") or ""),
                "prepOwnerConstraint": str(row.get("prepOwnerConstraint") or ""),
                "prepCategory": str(row.get("prepCategory") or ""),
                "prepTypes": prep_types,  # type: ignore[dict-item]
            }
        return resolved

    def list_inbound_plans(
        self,
        *,
        status: str | None = None,
        page_size: int = 10,
        sort_by: str = "LAST_UPDATED_TIME",
        sort_order: str = "DESC",
    ) -> list[dict[str, Any]]:
        """List recent Fulfillment Inbound v2024 plans."""
        params: dict[str, Any] = {
            "pageSize": min(max(1, page_size), 30),
            "sortBy": sort_by,
            "sortOrder": sort_order,
        }
        if status:
            params["status"] = status
        data = self._request("GET", "/inbound/fba/2024-03-20/inboundPlans", params=params)
        return list(data.get("inboundPlans") or [])

    def get_inbound_plan(self, inbound_plan_id: str) -> dict[str, Any]:
        """Fetch full Inbound Plan metadata including `packingOptions`, `placementOptions`, and `shipments`."""
        return self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}")

    def list_inbound_plan_items(self, inbound_plan_id: str) -> list[dict[str, Any]]:
        """List all MSKUs and quantities inside an Inbound Plan."""
        data = self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/items")
        return list(data.get("items") or [])

    def list_inbound_plan_boxes(self, inbound_plan_id: str) -> list[dict[str, Any]]:
        """List boxes registered on an Inbound Plan."""
        data = self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/boxes")
        return list(data.get("boxes") or [])

    def list_inbound_plan_shipments(self, inbound_plan_id: str) -> list[dict[str, Any]]:
        """List shipments created under an Inbound Plan."""
        data = self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/shipments")
        return list(data.get("shipments") or [])

    def get_inbound_shipment(self, inbound_plan_id: str, shipment_id: str) -> dict[str, Any]:
        """Fetch shipment detail inside an Inbound v2024 plan."""
        return self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/shipments/{shipment_id}")

    def get_inbound_operation_status(self, operation_id: str) -> dict[str, Any]:
        """Fetch status for an async Inbound v2024 operationId."""
        return self._request("GET", f"/inbound/fba/2024-03-20/operations/{operation_id}")

    def wait_for_inbound_operation(
        self,
        operation_id: str,
        *,
        poll_interval_s: float = 2.0,
        timeout_s: float = 60.0,
    ) -> dict[str, Any]:
        """Poll an async Inbound v2024 operation until SUCCESS; raise with `operationProblems` on failure."""
        deadline = time.monotonic() + timeout_s
        while True:
            info = self.get_inbound_operation_status(operation_id)
            status = str(info.get("operationStatus") or "").upper()
            if status == "SUCCESS":
                return info
            if status == "FAILED":
                problems = info.get("operationProblems") or []
                raise ChannelAPIError(f"SP-API Inbound operation {operation_id} FAILED: {problems}")
            if time.monotonic() >= deadline:
                raise ChannelAPIError(f"SP-API Inbound operation {operation_id} timed out (status={status})")
            time.sleep(poll_interval_s)

    def discover_source_address(self, env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
        """Load ship-from address from `FBA_SHIP_FROM_*` env keys, or reuse the latest existing plan in memory.

        Never logs or persists personal street/phone/email fields outside this in-memory dict.
        """
        if env_path.exists():
            env = load_silislick_env(env_path)
            if all(env.get(env_key) for _, env_key in _FBA_ORIGIN_ENV_MAP if env_key not in ("FBA_SHIP_FROM_ADDRESS2", "FBA_SHIP_FROM_EMAIL")):
                addr: dict[str, str] = {}
                for api_key, env_key in _FBA_ORIGIN_ENV_MAP:
                    val = (env.get(env_key) or "").strip()
                    if val:
                        addr[api_key] = val
                return addr

        for summary in self.list_inbound_plans(page_size=10):
            pid = str(summary.get("inboundPlanId") or "").strip()
            if not pid:
                continue
            plan = self.get_inbound_plan(pid)
            sa = plan.get("sourceAddress")
            if isinstance(sa, dict) and sa.get("addressLine1") and sa.get("postalCode"):
                return {k: str(v) for k, v in sa.items() if v not in (None, "")}
        raise ChannelAPIError(
            "Unable to discover FBA ship-from address: set FBA_SHIP_FROM_* in silislick/.env or create an inbound plan first."
        )

    def create_inbound_plan(
        self,
        name: str,
        items: list[dict[str, Any]],
        source_address: dict[str, str],
        *,
        destination_marketplaces: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create an FBA Inbound v2024 plan (`POST /inbound/fba/2024-03-20/inboundPlans`)."""
        body = {
            "name": name,
            "destinationMarketplaces": destination_marketplaces or [self.marketplace_id],
            "items": items,
            "sourceAddress": source_address,
        }
        return self._request("POST", "/inbound/fba/2024-03-20/inboundPlans", json_body=body)

    def cancel_inbound_plan(self, inbound_plan_id: str) -> dict[str, Any]:
        """Cancel an unshipped Inbound v2024 plan."""
        return self._request("PUT", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/cancellation")

    def generate_packing_options(self, inbound_plan_id: str) -> dict[str, Any]:
        """Trigger async packing-option generation for an Inbound v2024 plan."""
        return self._request("POST", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/packingOptions")

    def list_packing_options(self, inbound_plan_id: str) -> list[dict[str, Any]]:
        """List generated packing options and their `packingGroups`."""
        data = self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/packingOptions")
        return list(data.get("packingOptions") or [])

    def list_packing_group_items(self, inbound_plan_id: str, packing_group_id: str) -> list[dict[str, Any]]:
        """List MSKUs allowed inside a specific `packingGroupId`."""
        data = self._request(
            "GET",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/packingGroups/{packing_group_id}/items",
        )
        return list(data.get("items") or [])

    def confirm_packing_option(self, inbound_plan_id: str, packing_option_id: str) -> dict[str, Any]:
        """Confirm a `packingOptionId` before submitting box contents."""
        return self._request(
            "POST",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/packingOptions/{packing_option_id}/confirmation",
        )

    def set_packing_information(self, inbound_plan_id: str, package_groupings: list[dict[str, Any]]) -> dict[str, Any]:
        """Submit exact box dimensions, weights, and SKU contents (`POST .../packingInformation`)."""
        return self._request(
            "POST",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/packingInformation",
            json_body={"packageGroupings": package_groupings},
        )

    def generate_placement_options(self, inbound_plan_id: str) -> dict[str, Any]:
        """Trigger async FC placement-option generation after packing info is saved."""
        return self._request("POST", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/placementOptions")

    def list_placement_options(self, inbound_plan_id: str) -> list[dict[str, Any]]:
        """List available FC split / placement options and fees."""
        data = self._request("GET", f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/placementOptions")
        return list(data.get("placementOptions") or [])

    def confirm_placement_option(self, inbound_plan_id: str, placement_option_id: str) -> dict[str, Any]:
        """Lock in a placement option (assigns final FC destinations & shipmentIds)."""
        return self._request(
            "POST",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/placementOptions/{placement_option_id}/confirmation",
        )

    def generate_transportation_options(
        self,
        inbound_plan_id: str,
        placement_option_id: str,
        shipment_transportation_configurations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Generate carrier rate quotes (e.g., Amazon Partnered Carrier UPS) for a placement option."""
        return self._request(
            "POST",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/transportationOptions",
            json_body={
                "placementOptionId": placement_option_id,
                "shipmentTransportationConfigurations": shipment_transportation_configurations,
            },
        )

    def list_transportation_options(
        self,
        inbound_plan_id: str,
        *,
        placement_option_id: str | None = None,
        shipment_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List carrier quotes generated for an Inbound v2024 plan."""
        params: dict[str, Any] = {}
        if placement_option_id:
            params["placementOptionId"] = placement_option_id
        if shipment_id:
            params["shipmentId"] = shipment_id
        data = self._request(
            "GET",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/transportationOptions",
            params=params or None,
        )
        return list(data.get("transportationOptions") or [])

    def confirm_transportation_options(
        self,
        inbound_plan_id: str,
        transportation_selections: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Confirm selected carrier options and book shipping charges."""
        return self._request(
            "POST",
            f"/inbound/fba/2024-03-20/inboundPlans/{inbound_plan_id}/transportationOptions/confirmation",
            json_body={"transportationSelections": transportation_selections},
        )

    def download_fba_shipment_labels(
        self,
        shipment_id: str,
        out_path: Path,
        *,
        page_type: str = "PackageLabel_Letter_2",
        label_type: str = "UNIQUE",
    ) -> Path:
        """Download FBA box/carrier labels via v0 `/fba/inbound/v0/shipments/{id}/labels`."""
        data = self._request(
            "GET",
            f"/fba/inbound/v0/shipments/{shipment_id}/labels",
            params={"PageType": page_type, "LabelType": label_type},
        )
        url = str((data.get("payload") or {}).get("DownloadURL") or "").strip()
        if not url:
            raise ChannelAPIError(f"SP-API labels response missing DownloadURL for {shipment_id}: {data}")
        resp = httpx.get(url, timeout=30.0)
        resp.raise_for_status()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(resp.content)
        return out_path
