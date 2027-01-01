"""A local till. No payment processor, personal data or live payment instruments."""

from __future__ import annotations

import copy
import json
import re
import secrets
import threading
import time
from functools import wraps

from .catalog import CURRENCIES, QUERY_LIMIT, catalog_query, check_unit
from .example import BUILTIN_DEMO_CATALOG
from .products import match_variants

SHIPPING = {"standard": 900, "express": 2400}
PROMO_BP = {"AGENT10": 1000, "LAUNCH15": 1500}
TAX_BP = 825
TOKEN = re.compile(r"spt_test_[A-Za-z0-9_-]{32}")
PAN = re.compile(r"(?:[0-9][ -]?){12,19}")


def _round_bp(amount, rate):
    return (amount * rate + 5000) // 10000


def locked(f):
    @wraps(f)
    def apply(self, *args, **kwargs):
        with self._lock:
            return copy.deepcopy(f(self, *args, **kwargs))

    return apply


def validate_catalog(catalog):
    if (
        not isinstance(catalog, dict)
        or not isinstance(catalog.get("products"), list)
        or not catalog["products"]
    ):
        raise ValueError("Supply a catalog with at least one product")
    seen, product_ids = set(), set()
    for number, product in enumerate(catalog["products"], 1):
        unit = None
        if (
            not isinstance(product, dict)
            or not isinstance(product.get("title"), str)
            or not product["title"].strip()
        ):
            raise ValueError("Each product needs a title")
        pid = product.get("product_id")
        if not isinstance(pid, str) or not pid.strip() or pid in product_ids:
            raise ValueError("Use distinct, nonempty product IDs")
        product_ids.add(pid)
        if not isinstance(product.get("variants"), list) or not product["variants"]:
            raise ValueError("Each product needs variants")
        for var in product["variants"]:
            if not isinstance(var, dict):
                raise TypeError("Expected a variant")
            vid = var.get("variant_id")
            if not isinstance(vid, str) or not vid.strip() or vid in seen or len(vid) > QUERY_LIMIT:
                raise ValueError("Use distinct, nonempty variant IDs")
            seen.add(vid)
            if var.get("in_stock") is not None and type(var["in_stock"]) is not bool:
                raise ValueError("Stock must be true, false or null")
            price = var.get("price_cents")
            if price is not None and (type(price) is not int or not 0 <= price <= 10**10):
                raise ValueError("Use integer minor units for price_cents")
            if var.get("currency") is not None and (
                not isinstance(var["currency"], str)
                or not re.fullmatch(r"[A-Z]{3}", var["currency"])
            ):
                raise ValueError("Use an uppercase three-letter currency code")
            unit = check_unit(var.get("currency"), price is not None, number, unit)


class Till:
    """Each runtime owns a separate, in-memory set of sandbox grants."""

    def __init__(self, catalog=None, api_base="http://127.0.0.1:7430", *, clock=time.monotonic):
        self._clock = clock
        self.api_base = api_base.rstrip("/")
        self._lock = threading.RLock()
        self.set_catalog(BUILTIN_DEMO_CATALOG if catalog is None else catalog)

    @locked
    def set_catalog(self, catalog):
        validate_catalog(catalog)
        self.catalog = copy.deepcopy(catalog)
        self._shop = secrets.token_hex(10)
        self.sessions = {}
        self._idempotency = {}
        self._grants = {}
        self._variants = {
            v["variant_id"]: (p, v) for p in self.catalog["products"] for v in p["variants"]
        }

    @locked
    def search_catalog(self, query="", in_stock_only=False, max_price_cents=None, currency=None):
        catalog_query(query)
        if type(in_stock_only) is not bool:
            raise ValueError("Use text for query and a boolean for in_stock_only")
        if currency is not None and (not isinstance(currency, str) or currency not in CURRENCIES):
            raise ValueError("Select a supported two-decimal currency")
        if max_price_cents is not None:
            if type(max_price_cents) is not int or max_price_cents < 0:
                raise ValueError("Use an integer price cap in minor units")
            if not currency:
                currencies = {v.get("currency") for _, v in self._variants.values()}
                if len(currencies) != 1 or next(iter(currencies)) not in CURRENCIES:
                    raise ValueError("Select currency before comparing prices")
        # MCP and UCP consume the same pre-filter selection as the mounted shop.
        # Never retry a failed price or availability check against suggestions.
        suggestions = []
        resolved = match_variants(self.catalog["products"], query, suggestions=suggestions)

        def eligible(v):
            if in_stock_only and v.get("in_stock") is not True:
                return False
            if currency and currency != v.get("currency"):
                return False
            price = v.get("price_cents")
            return max_price_cents is None or (price is not None and price <= max_price_cents)

        products = []
        for p in resolved:
            matches = [v for v in p["variants"] if eligible(v)]
            if matches:
                products.append({**p, "variants": matches})
        return {
            "ok": True,
            "store_name": self.catalog.get("store_name", "Local shop"),
            "query": query,
            "count": len(products),
            "variants_found": sum(len(p["variants"]) for p in products),
            "products": products,
            **({"suggestions": suggestions} if suggestions and not resolved else {}),
        }

    def _quote(self, items, shipping_tier, promo_code):
        if not isinstance(items, list) or not 1 <= len(items) <= 50:
            raise ValueError("Select 1 to 50 distinct variants")
        if not isinstance(shipping_tier, str) or shipping_tier not in SHIPPING:
            raise ValueError("Select standard or express shipping")
        if promo_code is not None and not isinstance(promo_code, str):
            raise ValueError("Invalid promo code")
        promo = (promo_code or "").strip().upper()
        if promo and promo not in PROMO_BP:
            raise ValueError("Unknown sandbox promotion")
        subtotal = 0
        shipping_needed = False
        lines, seen, currencies = [], set(), set()
        for line in items:
            if not isinstance(line, dict) or set(line) != {"variant_id", "quantity"}:
                raise ValueError("Each line needs exactly variant_id and quantity")
            qty, vid = line["quantity"], line["variant_id"]
            if type(qty) is not int or not 1 <= qty <= 99:
                raise ValueError("Quantity must be a whole number from 1 to 99")
            if not isinstance(vid, str) or vid not in self._variants or vid in seen:
                raise ValueError("Unknown or repeated variant ID")
            seen.add(vid)
            p, v = self._variants[vid]
            if v.get("in_stock") is not True:
                raise ValueError(
                    "Stock unconfirmed" if v.get("in_stock") is None else "Out of stock"
                )
            cur, price = v.get("currency"), v.get("price_cents")
            if price is None or cur not in CURRENCIES:
                raise ValueError("Confirm the price and a supported currency before quoting")
            currencies.add(cur)
            if len(currencies) > 1:
                raise ValueError("One currency per quote. Split the basket.")
            shipping_needed |= v.get("requires_shipping") is not False
            subtotal += price * qty
            lines.append(
                {
                    "variant_id": vid,
                    "sku": v.get("sku", ""),
                    "quantity": qty,
                    "title": f"{p['title']} · {v.get('title') or 'Standard'}",
                    "currency": cur,
                    "unit_price_cents": price,
                    "line_total_cents": price * qty,
                }
            )
        discount = _round_bp(subtotal, PROMO_BP.get(promo, 0))
        tax = _round_bp(subtotal - discount, TAX_BP)
        shipping = SHIPPING[shipping_tier] if shipping_needed else 0
        return {
            "line_items": lines,
            "shipping_tier": shipping_tier,
            "promo_code": promo or None,
            "currency": lines[0]["currency"],
            "totals": {
                "subtotal_cents": subtotal,
                "discount_cents": discount,
                "shipping_cents": shipping,
                "tax_cents": tax,
                "total_cents": subtotal - discount + tax + shipping,
            },
        }

    def _session(self, session_id, editable=True):
        if not isinstance(session_id, str) or session_id not in self.sessions:
            raise ValueError("Unknown local session")
        row = self.sessions[session_id]
        if editable and row["status"] != "ready_for_payment":
            raise ValueError("Session is closed")
        return row

    @locked
    def get_checkout(self, session_id):
        return self._session(session_id, editable=False)

    @locked
    def create_checkout(
        self, items, shipping_tier="standard", promo_code=None, idempotency_key=None
    ):
        quote = self._quote(items, shipping_tier, promo_code)
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not re.fullmatch(
                r"[\w.-]{1,80}", idempotency_key
            ):
                raise ValueError("Use a short nonempty request identifier")
            fingerprint = json.dumps(quote, sort_keys=True)
            old = self._idempotency.get(idempotency_key)
            if old is not None:
                sid, old_request = old
                if old_request != fingerprint:
                    raise ValueError("Request identifier already used for another basket")
                return {**self.sessions[sid], "idempotent_replay": True}
        sid = "cs_local_" + secrets.token_hex(10)
        self.sessions[sid] = dict(
            quote, id=sid, sandbox=True, status="ready_for_payment", revision=1
        )
        if idempotency_key is not None:
            self._idempotency[idempotency_key] = sid, fingerprint
        return self.sessions[sid]

    @locked
    def update_checkout(self, session_id, shipping_tier=None, promo_code=None, items=None):
        sess = self._session(session_id)
        old = [
            {"variant_id": x["variant_id"], "quantity": x["quantity"]} for x in sess["line_items"]
        ]
        quote = self._quote(
            old if items is None else items,
            sess["shipping_tier"] if shipping_tier is None else shipping_tier,
            sess["promo_code"] if promo_code is None else promo_code,
        )
        sess.update(quote, revision=sess["revision"] + 1)
        return sess

    def _scope(self, sess):
        return (
            self._shop,
            sess["id"],
            sess["revision"],
            sess["currency"],
            sess["totals"]["total_cents"],
        )

    @locked
    def issue_test_token(self, session_id, amount_cents, currency, *, ttl_seconds=120):
        """Simulated buyer approval of this exact revision and total. Never touches Stripe."""
        sess = self._session(session_id)
        if (
            type(amount_cents) is not int
            or amount_cents != sess["totals"]["total_cents"]
            or sess["currency"] != currency
            or type(ttl_seconds) is not int
            or not 1 <= ttl_seconds <= 300
        ):
            raise ValueError("Test approval must match the current currency and total")
        now = self._clock()
        self._grants = {t: g for t, g in self._grants.items() if g[1] > now}
        handle = "spt_test_" + secrets.token_urlsafe(24)
        while PAN.search(handle):
            handle = "spt_test_" + secrets.token_urlsafe(24)
        self._grants[handle] = self._scope(sess), now + ttl_seconds
        return {"sandbox": True, "payment_token": handle, "expires_in": ttl_seconds}

    @locked
    def complete_checkout(self, session_id, payment_token):
        if (
            not isinstance(payment_token, str)
            or not TOKEN.fullmatch(payment_token)
            or PAN.search(payment_token)
        ):
            raise ValueError("Only locally issued test grants. No card data or real tokens.")
        sess = self._session(session_id)
        grant = self._grants.get(payment_token)
        if grant is None or grant[1] <= self._clock() or grant[0] != self._scope(sess):
            raise ValueError("Test grant unavailable, outdated or outside this quote")
        del self._grants[payment_token]
        sess.update(
            status="completed",
            order={
                "order_id": "ord_sim_" + secrets.token_hex(8),
                "amount_cents": sess["totals"]["total_cents"],
                "currency": sess["currency"],
                "charged": False,
            },
        )
        return sess

    @locked
    def cancel_checkout(self, session_id):
        sess = self._session(session_id)
        sess.update(status="canceled")
        return sess
