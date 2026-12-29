"""A deliberately small ACP 2026-04-17 checkout message subset, without payment.

The unversioned till is for the local simulated sale. These other sessions never
reach payment, accept customer data or acquire a grant from the local till.
"""

from __future__ import annotations

import re

from .checkout import Till, locked

VERSION = "2026-04-17"
PREFIX = "/acp/" + VERSION + "/checkout_sessions"
RESOURCE = re.compile(re.escape(PREFIX) + r"/([a-zA-Z0-9_-]+)(/cancel)?")


def _total(kind, label, cost):
    return {"type": kind, "display_text": label, "amount": cost}


def _describe(q):
    amounts = q["totals"]
    lines = []
    for item in q["line_items"]:
        unit = item["unit_price_cents"]
        lines.append(
            {
                "id": "line_" + item["variant_id"],
                "item": {"id": item["variant_id"], "name": item["title"], "unit_amount": unit},
                "quantity": item["quantity"],
                "totals": [_total("items_base_amount", "Item", item["line_total_cents"])],
            }
        )
    paid_shipping = amounts["shipping_cents"]
    kind = "shipping" if paid_shipping else "digital"
    delivery = _total("fulfillment", "Standard delivery", paid_shipping)
    return {
        "id": q["id"],
        "status": "canceled" if q["status"] == "canceled" else "not_ready_for_payment",
        "currency": q["currency"].lower(),
        "capabilities": {},
        "line_items": lines,
        "fulfillment_options": [
            {"type": kind, "id": "standard", "title": "Standard", "totals": [delivery]}
        ],
        "selected_fulfillment_options": [
            {"type": kind, "option_id": "standard", "item_ids": [line["id"] for line in lines]}
        ],
        "totals": [
            _total("subtotal", "Subtotal", amounts["subtotal_cents"]),
            delivery,
            _total("tax", "Test tax", amounts["tax_cents"]),
            _total("total", "Estimate", amounts["total_cents"]),
        ],
        "messages": [
            {
                "type": "info",
                "content_type": "plain",
                "content": "Local estimate. No live fulfillment or payment.",
            }
        ],
        "links": [],
        "metadata": {"sandbox": True},
    }


class Preview(Till):
    """Scope the same price rules to a separate namespace without a completion endpoint."""

    def _read_items(self, body, currency):
        lines = body["line_items"]
        if not isinstance(lines, list) or not 1 <= len(lines) <= 50:
            raise ValueError("Provide 1 to 50 item IDs")
        basket = []
        for x in lines:
            if not isinstance(x, dict) or set(x) != {"id"} or not isinstance(x["id"], str):
                raise ValueError("Use one item per distinct variant and supply only its id")
            basket.append({"variant_id": x["id"], "quantity": 1})
        preview = self._quote(basket, "standard", None)
        if not isinstance(currency, str) or preview["currency"].lower() != currency.lower():
            raise ValueError("Use the exact currency of the catalog")
        if (
            len(
                {
                    self._variants[line["variant_id"]][1].get("requires_shipping") is not False
                    for line in basket
                }
            )
            > 1
        ):
            raise ValueError("Separate digital and physical baskets in the preview")
        return basket

    @locked
    def create(self, body, key=None):
        if set(body) != {"line_items", "currency", "capabilities"} or body["capabilities"] != {}:
            raise ValueError(
                "Provide line_items, currency and empty capabilities. No personal data."
            )
        basket = self._read_items(body, body["currency"])
        return _describe(self.create_checkout(basket, idempotency_key=key))

    @locked
    def get(self, sid):
        return _describe(self.get_checkout(sid))

    @locked
    def update(self, sid, body):
        if set(body) != {"line_items"}:
            raise ValueError("Replace line_items only")
        old = self.get_checkout(sid)
        basket = self._read_items(body, old["currency"])
        return _describe(self.update_checkout(sid, items=basket))

    @locked
    def cancel(self, sid, body):
        if body != {}:
            raise ValueError("Send an empty cancellation object")
        return _describe(self.cancel_checkout(sid))


def document_paths():
    """Write our implemented subset only. Do not advertise digital wallet support."""
    items = {
        "type": "array",
        "minItems": 1,
        "maxItems": 50,
        "uniqueItems": True,
        "items": {
            "type": "object",
            "properties": {"id": {"type": "string", "minLength": 1}},
            "required": ["id"],
            "additionalProperties": False,
        },
    }
    root = f"/{VERSION}/checkout_sessions"
    paths = {}
    for suffix, method, name, fields, status in (
        (
            "",
            "post",
            "createPreview",
            {
                "line_items": items,
                "currency": {"type": "string", "pattern": "^[A-Za-z]{3}$"},
                "capabilities": {"type": "object", "maxProperties": 0},
            },
            201,
        ),
        ("/{session_id}", "post", "replacePreview", {"line_items": items}, 200),
        ("/{session_id}", "get", "getPreview", None, 200),
        ("/{session_id}/cancel", "post", "cancelPreview", {}, 200),
    ):
        op = {
            "operationId": name,
            "description": "ACP 2026-04-17 message subset. Local estimate only, one unit per variant.",
            "responses": {
                str(status): {"description": "CheckoutSession. Payment is unavailable."},
                "400": {"description": "Unsupported request"},
            },
        }
        if suffix:
            op["parameters"] = [
                {"name": "session_id", "in": "path", "required": True, "schema": {"type": "string"}}
            ]
        if fields is not None:
            schema = {"type": "object", "properties": fields, "additionalProperties": False}
            if fields:
                schema["required"] = list(fields)
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": schema}},
            }
        paths.setdefault(root + suffix, {})[method] = op
    return paths
