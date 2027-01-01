"""Pinned UCP catalog projection, ACP-style local OpenAPI and executable tool descriptions."""

from urllib.parse import urlsplit

from . import __version__
from .acp import document_paths
from .catalog import CURRENCIES, QUERY_LIMIT

UCP = "2026-08-25"
ROOT = f"https://ucp.dev/{UCP}"
SEARCH = "dev.ucp.shopping.catalog.search"


def checked_base(url):
    if not isinstance(url, str) or any(ch.isspace() for ch in url):
        raise ValueError("An API origin is required")
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if (
        not parts.hostname
        or (parts.scheme != "https" and not (local and parts.scheme == "http"))
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.port == 0
        or parts.path not in ("", "/")
    ):
        raise ValueError("Use an HTTPS origin or a loopback HTTP origin with no path")
    return url.rstrip("/")


def build_ucp_manifest(catalog, api_base):
    # Declare only the operations actually implemented. This local shop has no payment handlers.
    return {
        "ucp": {
            "version": UCP,
            "services": {
                "dev.ucp.shopping": [
                    {
                        "version": UCP,
                        "transport": "rest",
                        "endpoint": checked_base(api_base) + "/ucp",
                        "spec": ROOT + "/specification/overview/",
                        "schema": ROOT + "/services/shopping/rest.openapi.json",
                    }
                ]
            },
            "capabilities": {
                SEARCH: [{"version": UCP, "schema": ROOT + "/schemas/shopping/catalog_search.json"}]
            },
            "payment_handlers": {},
        }
    }


def ucp_search(runtime, request):
    # in_stock_only is an optional convenience of the local sandbox.
    if not isinstance(request, dict) or set(request) - {"query", "in_stock_only"}:
        raise ValueError("This local catalog supports query and in_stock_only")
    data = runtime.search_catalog(
        query=request.get("query", ""), in_stock_only=request.get("in_stock_only", False)
    )
    products = []
    for p in data["products"]:
        offers = []
        for v in p["variants"]:
            if v.get("price_cents") is None or v.get("currency") not in CURRENCIES:
                continue
            offer = {
                "id": v["variant_id"],
                "title": v.get("title") or p["title"],
                "description": {"plain": v.get("title") or p["title"]},
                "price": {"currency": v["currency"], "amount": v["price_cents"]},
            }
            if v.get("sku"):
                offer["sku"] = v["sku"]
            if v.get("in_stock") is not None:
                offer["availability"] = {"available": v["in_stock"]}
            offers.append(offer)
        if not offers:
            continue
        if len({o["price"]["currency"] for o in offers}) != 1:
            raise ValueError("Cannot build one price range across currencies")
        prices = [v["price"] for v in offers]
        product = {
            "id": p["product_id"],
            "title": p["title"],
            "description": {"plain": p.get("description") or p["title"]},
            "price_range": {
                "min": min(prices, key=lambda v: v["amount"]),
                "max": max(prices, key=lambda v: v["amount"]),
            },
            "variants": offers,
        }
        if p.get("url", "").startswith("https://"):
            product["url"] = p["url"]
        products.append(product)
    return {
        "ucp": {"version": UCP, "status": "success", "capabilities": {SEARCH: [{"version": UCP}]}},
        "products": products,
    }


def obj(props=None, required=()):
    return {
        "type": "object",
        "properties": props or {},
        "required": list(required),
        "additionalProperties": False,
    }


QUERY = {
    "type": "string",
    "maxLength": QUERY_LIMIT,
    "description": (
        "Send a complete SKU, variant ID or whole option values. An optional product "
        "title must be complete. Use other text or an empty query for manual browsing."
    ),
}
STRING = {"type": "string"}
CENTS = {"type": "integer", "minimum": 0}
SID = {"session_id": {"type": "string", "minLength": 1}}
ITEMS = {
    "type": "array",
    "minItems": 1,
    "maxItems": 50,
    "items": obj(
        {
            "variant_id": {"type": "string", "minLength": 1},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 99},
        },
        ["variant_id", "quantity"],
    ),
}
FIELDS = {
    "items": ITEMS,
    "shipping_tier": {"type": "string", "enum": ["standard", "express"]},
    "promo_code": {
        "type": "string",
        "description": "AGENT10 or LAUNCH15. Send an empty string to clear.",
    },
}
CREATE = obj(
    {**FIELDS, "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 80}}, ["items"]
)
UPDATE = obj(FIELDS)
COMPLETE = obj(
    {
        "payment_token": {
            "type": "string",
            "pattern": "^spt_test_[A-Za-z0-9_-]{32}$",
            "description": "One local test grant. Never pass a real token or card.",
        }
    },
    ["payment_token"],
)
GRANT = obj(
    {"amount_cents": CENTS, "currency": {"type": "string", "enum": sorted(CURRENCIES)}},
    ["amount_cents", "currency"],
)


def _with_id(schema):
    return obj({**SID, **schema["properties"]}, ["session_id", *schema["required"]])


def build_mcp_tools_manifest(catalog):
    definitions = [
        (
            "search_catalog",
            "Find exact variant IDs and minor-unit prices. Only explicit stock passes in_stock_only. Manual results require a choice. No order is created.",
            obj(
                {
                    "query": QUERY,
                    "in_stock_only": {"type": "boolean"},
                    "max_price_cents": CENTS,
                    "currency": {"type": "string", "enum": sorted(CURRENCIES)},
                }
            ),
            True,
        ),
        (
            "get_ucp_manifest",
            "Read the local shop's UCP catalog-search profile without creating a checkout.",
            obj(),
            True,
        ),
        (
            "create_checkout",
            "Quote exact variant IDs, shipping, simulated tax and total in one currency. No real order or charge.",
            CREATE,
            False,
        ),
        (
            "get_checkout",
            "Read one local quote, its revision, currency and total.",
            obj(SID, ["session_id"]),
            True,
        ),
        (
            "update_checkout",
            "Change a local quote. Any edit voids earlier approvals. Send the full item list when replacing items.",
            _with_id(UPDATE),
            False,
        ),
        (
            "issue_test_token",
            "Simulate approval for the current exact total and currency. Sandbox only. Never pass buyer or card details.",
            _with_id(GRANT),
            False,
        ),
        (
            "complete_checkout",
            "Produce a local receipt with a one-use test grant. No funds or orders leave this computer.",
            _with_id(COMPLETE),
            False,
        ),
        (
            "cancel_checkout",
            "Close an uncompleted local quote. Cannot cancel a real order.",
            obj(SID, ["session_id"]),
            False,
        ),
    ]
    return {
        "sandbox": True,
        "tools": [
            {
                "name": "store_" + name,
                "description": desc,
                "inputSchema": schema,
                "annotations": {"readOnlyHint": read, "openWorldHint": False},
            }
            for name, desc, schema, read in definitions
        ],
    }


def build_acp_openapi(catalog, api_base):
    # Local subset deliberately omits live delegation, credentials, identity and card inputs.
    endpoints = document_paths()
    for verb, suffix, op, schema, status in (
        ("post", "", "create_checkout", CREATE, 201),
        ("get", "/{session_id}", "get_checkout", None, 200),
        ("patch", "/{session_id}", "update_checkout", UPDATE, 200),
        ("post", "/{session_id}/test-grants", "issue_test_token", GRANT, 200),
        ("post", "/{session_id}/complete", "complete_checkout", COMPLETE, 200),
        ("post", "/{session_id}/cancel", "cancel_checkout", obj(), 200),
    ):
        spec = {
            "operationId": op,
            "responses": {
                str(status): {"description": "Sandbox result. No charge."},
                "400": {"description": "Rejected request or closed quote"},
            },
        }
        if suffix:
            spec["parameters"] = [
                {"name": "session_id", "in": "path", "required": True, "schema": STRING}
            ]
        if schema is not None:
            spec["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": schema}},
            }
        endpoints.setdefault("/checkout_sessions" + suffix, {})[verb] = spec
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Agent Storefront · ACP-style checkout sandbox",
            "description": "Local training interface. No Stripe integration or live orders.",
            "version": __version__,
        },
        "servers": [{"url": checked_base(api_base) + "/acp"}],
        "paths": endpoints,
    }


def build_llms_txt(catalog, api_base):
    base = checked_base(api_base)
    return (
        f"# {' '.join(str(catalog.get('store_name') or 'Local shop').split())}\n\n"
        "> Local catalog search and simulated checkout only. No real payment or shipment.\n\n"
        f"## Shopping\n- [UCP catalog search profile]({base}/.well-known/ucp)\n"
        f"- [MCP tool index]({base}/.well-known/mcp.json)\n"
        f"- [Local checkout sandbox]({base}/acp/openapi.json)\n"
    )
