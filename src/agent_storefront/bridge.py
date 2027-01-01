"""Optional merchant-hosted UCP catalog search. There are no checkout routes."""

from __future__ import annotations

import json
from decimal import Decimal
from threading import Lock

from .catalog import QUERY_LIMIT
from .contracts import SEARCH, UCP
from .products import digits
from .shop import Shop


def project(products):
    """Map store amounts into the UCP minor units without rounding or inventing prices."""
    output = []
    for p in products:
        if not p["product_id"]:
            continue
        vs = []
        for v in p["variants"]:
            c = v["currency"]
            if not (c and v["variant_id"] and v["price"] is not None):
                continue
            minor = Decimal(v["price"]).scaleb(digits(c))
            if minor != minor.to_integral_value() or minor > 2**53 - 1:
                continue
            title = v["title"] or p["title"]
            item = {
                "id": v["variant_id"],
                "title": title,
                "description": {"plain": title},
                "price": {"amount": int(minor), "currency": c},
            }
            if v["in_stock"] is not None:
                item["availability"] = {"available": v["in_stock"]}
            if v["sku"]:
                item["sku"] = v["sku"]
            vs.append(item)
        if len({v["price"]["currency"] for v in vs}) != 1:
            continue
        prices = sorted((v["price"] for v in vs), key=lambda x: x["amount"])
        result = {
            "id": p["product_id"],
            "title": p["title"],
            "description": {"plain": p["title"]},
            "variants": vs,
            "price_range": {"min": prices[0], "max": prices[-1]},
        }
        if p["url"]:
            result["url"] = p["url"]
        output.append(result)
    return {
        "ucp": {"version": UCP, "status": "success", "capabilities": {SEARCH: [{"version": UCP}]}},
        "products": output,
    }


class CatalogApplication:
    """WSGI application scoped to a single operator-configured shop and one read-only route."""

    def __init__(self, origin):
        self.shop = Shop(origin, ttl=120)
        self.lock = Lock()

    def __call__(self, environ, start_response):
        def send(status, data):
            body = json.dumps(data, allow_nan=False).encode()
            start_response(
                status,
                [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(body))),
                    ("Cache-Control", "no-store"),
                ],
            )
            return [body]

        if environ.get("PATH_INFO") != "/ucp/catalog/search":
            return send("404 Not Found", {"error": "Unknown route"})
        if environ.get("REQUEST_METHOD") != "POST":
            return send("405 Method Not Allowed", {"error": "POST required"})
        if environ.get("CONTENT_TYPE", "").partition(";")[0].strip().lower() != "application/json":
            return send("415 Unsupported Media Type", {"error": "Send application/json"})
        try:
            size = int(environ.get("CONTENT_LENGTH", ""))
            if not 1 <= size <= 4096:
                raise ValueError
            params = json.loads(environ["wsgi.input"].read(size).decode())
            if not isinstance(params, dict) or set(params) - {"query"}:
                raise ValueError
            query = params.get("query", "")
            if not isinstance(query, str) or len(query) > QUERY_LIMIT or not query.isprintable():
                raise ValueError
            query.encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            return send("400 Bad Request", {"error": "Send one short UTF-8 query string"})
        if not self.lock.acquire(blocking=False):
            return send("503 Service Unavailable", {"error": "Catalog busy"})
        try:
            response = self.shop.search(query)
            if response["status"] != "ok":
                return send("503 Service Unavailable", {"error": "Catalog unavailable"})
            return send("200 OK", project(response["products"]))
        finally:
            self.lock.release()
