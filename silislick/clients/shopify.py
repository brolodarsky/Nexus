"""Official Shopify Admin GraphQL API client (Dev Dashboard client_credentials, 24h in-memory token)."""

from __future__ import annotations

import time
import uuid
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

# Pinned GraphQL Admin API version per Protocol §3.1 (semiannual update cycle)
SHOPIFY_API_VERSION = "2026-10"


def _normalize_shop_domain(domain: str) -> str:
    cleaned = domain.strip().lower()
    for prefix in ("https://", "http://"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    return cleaned.rstrip("/")


class ShopifyClient:
    """Thin Shopify Admin GraphQL client using Dev Dashboard 24h client_credentials tokens."""

    def __init__(
        self,
        store_domain: str,
        client_id: str,
        client_secret: str,
        *,
        api_version: str = SHOPIFY_API_VERSION,
        timeout_s: float = 30.0,
    ) -> None:
        self.store_domain = _normalize_shop_domain(store_domain)
        self.api_version = api_version
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = httpx.Client(base_url=f"https://{self.store_domain}", timeout=timeout_s)
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0
        self.granted_scopes: list[str] = []

    def __repr__(self) -> str:
        return f"ShopifyClient(store={self.store_domain!r}, api_version={self.api_version!r}, authenticated={self._access_token is not None})"

    @classmethod
    def from_env(cls, env_path=DEFAULT_ENV_PATH, api_version: str = SHOPIFY_API_VERSION) -> "ShopifyClient":
        """Construct a client from `silislick/.env` without leaking credentials."""
        env = load_silislick_env(env_path)
        creds = require_env_keys(
            env,
            ["SHOPIFY_STORE_DOMAIN", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET"],
            "Shopify",
        )
        return cls(
            creds["SHOPIFY_STORE_DOMAIN"],
            creds["SHOPIFY_CLIENT_ID"],
            creds["SHOPIFY_CLIENT_SECRET"],
            api_version=api_version,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ShopifyClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def refresh_token(self) -> str:
        """Exchange Dev Dashboard client credentials for a 24h in-memory access token."""
        resp = self._http.post(
            "/admin/oauth/access_token",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "client_credentials",
            },
        )
        if resp.status_code in (401, 403):
            raise ChannelAuthError(f"Shopify access_token HTTP {resp.status_code}: credential rejected")
        if resp.status_code >= 400:
            raise ChannelAPIError(f"Shopify access_token HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise ChannelAuthError("Shopify access_token response missing access_token")
        scope_str = (data.get("scope") or "").strip()
        self.granted_scopes = [s.strip() for s in scope_str.split(",") if s.strip()]
        expires_in = int(data.get("expires_in", 86399))
        self._access_token = token
        self._token_expires_at = time.monotonic() + max(120, expires_in - 120)
        return token

    def _ensure_token(self) -> str:
        if not self._access_token or time.monotonic() >= self._token_expires_at:
            return self.refresh_token()
        return self._access_token

    def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a GraphQL Admin API operation with throttle-budget awareness."""
        endpoint = f"/admin/api/{self.api_version}/graphql.json"

        def _send() -> httpx.Response:
            token = self._ensure_token()
            return self._http.post(
                endpoint,
                headers={
                    "X-Shopify-Access-Token": token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json={"query": query, "variables": variables or {}},
            )

        resp = execute_with_resilience(_send, refresh_auth_fn=self.refresh_token, service="Shopify")
        payload = resp.json()

        # Respect Shopify GraphQL leaky-bucket cost budget
        throttle = ((payload.get("extensions") or {}).get("cost") or {}).get("throttleStatus") or {}
        avail = throttle.get("currentlyAvailable")
        restore_rate = throttle.get("restoreRate") or 50
        if avail is not None and avail < 150:
            sleep_s = min(5.0, max(0.5, (200 - avail) / max(1, restore_rate)))
            time.sleep(sleep_s)

        errors = payload.get("errors")
        if errors:
            raise ChannelAPIError(f"Shopify GraphQL error: {errors}")
        return payload.get("data") or {}

    def get_shop_and_locations(self) -> dict[str, Any]:
        """Fetch store metadata (and locations when `read_locations` scope is granted)."""
        shop_query = """
        query ShopInfo {
          shop {
            name
            myshopifyDomain
            primaryDomain { url host }
            currencyCode
            plan { displayName partnerDevelopment shopifyPlus }
          }
        }
        """
        result = self.graphql(shop_query)
        try:
            loc_query = """
            query LocationsInfo {
              locations(first: 20) {
                nodes {
                  id
                  name
                  isActive
                  fulfillsOnlineOrders
                }
              }
            }
            """
            result["locations"] = self.graphql(loc_query)["locations"]
        except ChannelAPIError as exc:
            result["locations"] = {"nodes": []}
            result["locations_warning"] = str(exc)
        return result

    def list_products(self) -> list[dict[str, Any]]:
        """Retrieve all Shopify products, variants, prices, barcodes, and inventory levels."""
        query = """
        query ListProducts($cursor: String) {
          products(first: 25, after: $cursor) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id
              title
              handle
              status
              productType
              vendor
              tags
              totalInventory
              updatedAt
              variants(first: 25) {
                nodes {
                  id
                  title
                  sku
                  barcode
                  price
                  compareAtPrice
                  inventoryPolicy
                  inventoryQuantity
                  inventoryItem {
                    id
                    sku
                    tracked
                    requiresShipping
                    unitCost { amount currencyCode }
                    inventoryLevels(first: 5) {
                      nodes {
                        location { id }
                        quantities(names: ["available", "on_hand", "committed"]) {
                          name
                          quantity
                        }
                      }
                    }
                  }
                }
              }
            }
          }
        }
        """
        products: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            data = self.graphql(query, {"cursor": cursor})
            conn = data["products"]
            products.extend(conn["nodes"])
            if not conn["pageInfo"]["hasNextPage"]:
                break
            cursor = conn["pageInfo"]["endCursor"]
        return products

    def list_orders(self, created_since_iso: str = "2026-01-01T00:00:00Z") -> list[dict[str, Any]]:
        """Retrieve non-PII order totals, fulfillment statuses, and line items since `created_since_iso`."""
        query = """
        query ListOrders($cursor: String, $query: String) {
          orders(first: 50, after: $cursor, query: $query, sortKey: CREATED_AT) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id
              name
              createdAt
              cancelledAt
              displayFinancialStatus
              displayFulfillmentStatus
              totalPriceSet { shopMoney { amount currencyCode } }
              subtotalPriceSet { shopMoney { amount currencyCode } }
              totalShippingPriceSet { shopMoney { amount currencyCode } }
              totalRefundedSet { shopMoney { amount currencyCode } }
              lineItems(first: 50) {
                nodes {
                  sku
                  title
                  quantity
                  originalUnitPriceSet { shopMoney { amount } }
                }
              }
            }
          }
        }
        """
        orders: list[dict[str, Any]] = []
        cursor: str | None = None
        q = f"created_at:>={created_since_iso}"
        while True:
            data = self.graphql(query, {"cursor": cursor, "query": q})
            conn = data["orders"]
            orders.extend(conn["nodes"])
            if not conn["pageInfo"]["hasNextPage"]:
                break
            cursor = conn["pageInfo"]["endCursor"]
        return orders

    def list_content_audit(self) -> dict[str, Any]:
        """Inspect all paginated blogs/articles, pages, redirects, and webhooks for AI spam / legacy residue."""
        audit: dict[str, Any] = {"blogs": [], "pages": [], "url_redirects": [], "webhooks": [], "warnings": []}

        # 1. Blogs + fully paginated Articles (`read_content` / `write_content`)
        try:
            blogs = self.graphql("{ blogs(first: 20) { nodes { id title handle } } }")["blogs"]["nodes"]
            art_q = """
            query AuditBlogArticles($id: ID!, $cursor: String) {
              blog(id: $id) {
                articles(first: 100, after: $cursor) {
                  pageInfo { hasNextPage endCursor }
                  nodes {
                    id
                    title
                    handle
                    isPublished
                    publishedAt
                    updatedAt
                    tags
                    author { name }
                  }
                }
              }
            }
            """
            for blog in blogs:
                articles: list[dict[str, Any]] = []
                cursor: str | None = None
                while True:
                    page = self.graphql(art_q, {"id": blog["id"], "cursor": cursor})["blog"]["articles"]
                    articles.extend(page["nodes"])
                    if not page["pageInfo"]["hasNextPage"]:
                        break
                    cursor = page["pageInfo"]["endCursor"]
                audit["blogs"].append({**blog, "articles": {"nodes": articles}})
        except ChannelAPIError as exc:
            audit["warnings"].append(f"blogs: {exc}")

        # 2. Online Store Pages (`read_content` or `read_online_store_pages` depending on version)
        try:
            pages_q = """
            query AuditPages {
              pages(first: 100) {
                nodes {
                  id
                  title
                  handle
                  isPublished
                  updatedAt
                }
              }
            }
            """
            audit["pages"] = self.graphql(pages_q)["pages"]["nodes"]
        except ChannelAPIError as exc:
            audit["warnings"].append(f"pages: {exc}")

        # 3. URL Redirects
        try:
            redir_q = """
            query AuditRedirects {
              urlRedirects(first: 100) {
                nodes { id path target }
              }
            }
            """
            audit["url_redirects"] = self.graphql(redir_q)["urlRedirects"]["nodes"]
        except ChannelAPIError as exc:
            audit["warnings"].append(f"urlRedirects: {exc}")

        # 4. Webhook Subscriptions
        try:
            wh_q = """
            query AuditWebhooks {
              webhookSubscriptions(first: 100) {
                nodes {
                  id
                  topic
                  createdAt
                  endpoint {
                    __typename
                    ... on WebhookHttpEndpoint { callbackUrl }
                  }
                }
              }
            }
            """
            audit["webhooks"] = self.graphql(wh_q)["webhookSubscriptions"]["nodes"]
        except ChannelAPIError as exc:
            audit["warnings"].append(f"webhookSubscriptions: {exc}")

        return audit

    # --- Explicit HITL Write Methods (Invoked ONLY by silislick_sync.py --apply) ---

    def update_variant_prices(
        self,
        product_id: str,
        variants: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Bulk-update variant prices/compareAtPrices on a Shopify product (`write_products`)."""
        mutation = """
        mutation ProductVariantsBulkUpdate($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
          productVariantsBulkUpdate(productId: $productId, variants: $variants) {
            productVariants {
              id
              sku
              price
              compareAtPrice
            }
            userErrors {
              field
              message
            }
          }
        }
        """
        data = self.graphql(mutation, {"productId": product_id, "variants": variants})["productVariantsBulkUpdate"]
        if data.get("userErrors"):
            raise ChannelAPIError(f"Shopify productVariantsBulkUpdate userErrors: {data['userErrors']}")
        return data

    def set_inventory_quantities(
        self,
        quantities: list[dict[str, Any]],
        *,
        reason: str = "correction",
        name: str = "available",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Set inventory quantities via `inventorySetQuantities` (requires `write_inventory` scope)."""
        mutation = """
        mutation InventorySetQuantities($input: InventorySetQuantitiesInput!, $idempotencyKey: String!) {
          inventorySetQuantities(input: $input) @idempotent(key: $idempotencyKey) {
            inventoryAdjustmentGroup {
              createdAt
              reason
              changes {
                name
                delta
                quantityAfterChange
              }
            }
            userErrors {
              field
              message
              code
            }
          }
        }
        """
        data = self.graphql(
            mutation,
            {
                "idempotencyKey": idempotency_key or str(uuid.uuid4()),
                "input": {
                    "name": name,
                    "reason": reason,
                    "quantities": quantities,
                },
            },
        )["inventorySetQuantities"]
        if data.get("userErrors"):
            raise ChannelAPIError(f"Shopify inventorySetQuantities userErrors: {data['userErrors']}")
        return data

    def unpublish_article(self, article_id: str) -> dict[str, Any]:
        """Quarantine a Shopify blog article by unpublishing it (`isPublished: false`, never hard-delete)."""
        mutation = """
        mutation ArticleUnpublish($id: ID!, $article: ArticleUpdateInput!) {
          articleUpdate(id: $id, article: $article) {
            article {
              id
              title
              isPublished
              publishedAt
            }
            userErrors {
              field
              message
            }
          }
        }
        """
        data = self.graphql(mutation, {"id": article_id, "article": {"isPublished": False}})["articleUpdate"]
        if data.get("userErrors"):
            raise ChannelAPIError(f"Shopify articleUpdate userErrors: {data['userErrors']}")
        return data
