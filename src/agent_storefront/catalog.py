"""Public catalog import. Missing price, currency and availability stay missing."""

from __future__ import annotations

import csv
import io
import json
import re
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

DEFAULT_ORIGIN = "https://store.example.com"
# Only quote currencies whose minor unit we implement.
CURRENCIES = frozenset(
    ["USD", "GBP", "EUR", "CAD", "AUD", "NZD", "CNY", "HKD", "SGD", "CHF", "SEK", "NOK", "INR"]
)
MAX_CENTS = 10**10


def _price(value, *, cents=False):
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,11}" if cents else r"[0-9]{1,10}(?:\.[0-9]{1,6})?", raw):
        return None
    try:
        n = Decimal(raw) * (1 if cents else 100)
        return int(n) if n <= MAX_CENTS and n == n.to_integral() else None
    except InvalidOperation:
        return None


def _currency(value):
    c = str(value or "").strip().upper()
    return c if re.fullmatch("[A-Z]{3}", c) else None


def _stock(value):
    s = str(value).strip().lower().rstrip("/").rsplit("/", 1)[-1]
    if s in {"true", "yes", "1", "instock", "in_stock"}:
        return True
    if s in {"false", "no", "0", "out", "outofstock", "soldout", "discontinued", "out_of_stock"}:
        return False
    return None


def _str(value):
    return str(value if value is not None else "").strip()


def _safe_link(value, base):
    url = urljoin(base, _str(value))
    u = urlsplit(url)
    if (
        u.scheme == "https"
        and u.hostname
        and not (u.username or u.password or u.query or u.fragment)
    ):
        return url
    return ""


def _as_list(obj):
    return obj if isinstance(obj, list) else [obj]


def variant_currency(products):
    units = {v["currency"] for p in products for v in p["variants"]}
    return next(iter(units)) if len(units) == 1 else None


def parse_catalog_records(rows, store_name="Custom Store", base_url=DEFAULT_ORIGIN):
    grouped = {}
    seen = set()
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise TypeError(f"Expected a catalog object at row {number}")
        title = _str(row.get("title") or row.get("name"))
        if not title:
            raise ValueError(f"Missing title at row {number}")
        handle = _str(
            row.get("handle")
            or re.sub(r"[^\w.-]+", "-", title.lower()).strip("-")
            or f"row-{number}"
        )
        pid = _str(row.get("product_id") or handle)
        sku = _str(row.get("sku"))
        vid = _str(row.get("variant_id") or sku)
        if not vid or vid in seen:
            raise ValueError(f"Missing or duplicate variant_id/SKU at row {number}")
        seen.add(vid)
        p = grouped.setdefault(
            pid,
            {
                "product_id": pid,
                "handle": handle,
                "title": title,
                "vendor": _str(row.get("vendor")),
                "category": _str(row.get("category")),
                "description": _str(row.get("description"))[:280],
                "url": _safe_link(
                    row.get("url") or "/products/" + quote(handle, safe=""), base_url
                ),
                "image": "",
                "variants": [],
            },
        )
        if p["title"] != title:
            raise ValueError(f"Different products share an ID at row {number}")
        fields = [
            key for key in ("price", "price_usd", "price_cents") if row.get(key) not in ("", None)
        ]
        if len(fields) > 1:
            raise ValueError(f"Choose only one price field at row {number}")
        field = fields[0] if fields else "price"
        price = _price(row.get(field), cents=field == "price_cents")
        cur = _currency(row.get("currency") or ("USD" if field == "price_usd" else None))
        if (fields and price is None) or (field == "price_usd" and cur != "USD"):
            raise ValueError(f"Invalid price or units at row {number}")
        p["variants"].append(
            {
                "variant_id": vid,
                "sku": sku,
                "title": _str(row.get("variant") or row.get("variant_title") or "Standard"),
                "price_cents": price if cur in CURRENCIES or cur is None else None,
                "currency": cur,
                "in_stock": _stock(row.get("in_stock")),
                "requires_shipping": _stock(row.get("requires_shipping")) is not False,
            }
        )
    products = list(grouped.values())
    if not products:
        raise ValueError("Empty product catalog")
    return {
        "store_name": store_name,
        "base_url": base_url,
        "currency": variant_currency(products),
        "source_type": "tabular_catalog",
        "products": products,
    }


def parse_catalog_csv(csv_text, store_name="Custom Store", base_url=DEFAULT_ORIGIN):
    csv_rows = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff").strip()))
    if len(set(csv_rows.fieldnames or [])) != len(csv_rows.fieldnames or []):
        raise ValueError("Duplicate CSV column")
    return parse_catalog_records(csv_rows, store_name, base_url)


def parse_shopify_products_json(payload, base_url, currency=None):
    """Shopify products.json quotes major units, frequently omitting ISO currency."""
    products = []
    if not isinstance(payload, dict) or not isinstance(payload.get("products"), list):
        return products
    for p in payload["products"]:
        if not isinstance(p, dict) or not p.get("title") or not isinstance(p.get("variants"), list):
            continue
        pid = _str(p.get("id") or p.get("handle"))
        if not pid:
            continue
        variants = []
        for v in p["variants"]:
            if not isinstance(v, dict):
                continue
            vid = _str(v.get("id") or v.get("sku"))
            if not vid:
                continue
            cur = _currency(
                v.get("currency") or p.get("currency") or payload.get("currency") or currency
            )
            variants.append(
                {
                    "variant_id": vid,
                    "title": _str(v.get("title") or "Standard"),
                    "sku": _str(v.get("sku")),
                    "price_cents": _price(v.get("price"))
                    if cur in CURRENCIES or cur is None
                    else None,
                    "currency": cur,
                    "in_stock": _stock(v.get("available")),
                    "requires_shipping": v.get("requires_shipping") is not False,
                }
            )
        if variants:
            handle = _str(p.get("handle"))
            products.append(
                {
                    "product_id": pid,
                    "handle": handle,
                    "title": _str(p["title"]),
                    "vendor": _str(p.get("vendor")),
                    "category": _str(p.get("product_type")),
                    "description": "",
                    "image": "",
                    "url": base_url + "/products/" + quote(handle, safe="") if handle else "",
                    "variants": variants,
                }
            )
    return products


class _LdScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.on = False
        self.objects = []

    def handle_starttag(self, tag, attrs):
        self.on = (
            tag == "script"
            and _str(dict(attrs).get("type")).lower().split(";")[0] == "application/ld+json"
        )

    def handle_endtag(self, tag):
        if tag == "script":
            self.on = False

    def handle_data(self, data):
        if self.on:
            try:
                self.objects.extend(_as_list(json.loads(data)))
            except (ValueError, RecursionError):
                pass


def parse_jsonld_products(html, base_url):
    parser = _LdScripts()
    parser.feed(html)
    out = []
    for doc in parser.objects:
        if not isinstance(doc, dict):
            continue
        for obj in [doc] + _as_list(doc.get("@graph", [])):
            if (
                not isinstance(obj, dict)
                or "Product" not in _as_list(obj.get("@type"))
                or not obj.get("name")
            ):
                continue
            offers = _as_list(obj.get("offers", []))
            variants = []
            for offer in offers:
                if not isinstance(offer, dict) or "Offer" not in _as_list(offer.get("@type")):
                    continue
                sku = _str(offer.get("sku") or (obj.get("sku") if len(offers) == 1 else ""))
                if not sku:
                    continue
                cur = _currency(offer.get("priceCurrency"))
                variants.append(
                    {
                        "variant_id": sku,
                        "sku": sku,
                        "title": _str(offer.get("name") or "Standard"),
                        "price_cents": _price(offer.get("price"))
                        if cur in CURRENCIES or cur is None
                        else None,
                        "currency": cur,
                        "in_stock": _stock(offer.get("availability")),
                        "requires_shipping": True,
                    }
                )
            if variants:
                out.append(
                    {
                        "product_id": _str(
                            obj.get("productID") or obj.get("sku") or variants[0]["sku"]
                        ),
                        "title": _str(obj.get("name")),
                        "url": _safe_link(obj.get("url"), base_url),
                        "description": "",
                        "image": "",
                        "vendor": "",
                        "category": "",
                        "variants": variants,
                    }
                )
    return out


def load_catalog_file(path: Path):
    if path.stat().st_size > 8_000_000:
        raise ValueError("Catalog exceeds 8 MB")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".csv":
        return parse_catalog_csv(text, "Local catalog")
    data = json.loads(text)
    if isinstance(data, list):
        return parse_catalog_records(data, "Local catalog")
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("products"), list)
        or not data["products"]
    ):
        raise ValueError("Expected products.json, a catalog, or an array of variants")
    base = _safe_link(data.get("base_url") or DEFAULT_ORIGIN, DEFAULT_ORIGIN) or DEFAULT_ORIGIN
    name = _str(data.get("store_name")) or "Local catalog"
    first = data["products"][0]
    variants = first.get("variants") if isinstance(first, dict) else []
    if not isinstance(variants, list) or not variants or not isinstance(variants[0], dict):
        raise ValueError("Missing product variants")
    if "price_cents" in variants[0]:
        # Never forward extra merchant columns (buyer notes, supplier contacts, private IDs).
        products = []
        for p in data["products"]:
            if (
                not isinstance(p, dict)
                or not isinstance(p.get("variants"), list)
                or not p["variants"]
            ):
                raise ValueError("Each product needs variants")
            item = {
                k: _str(p.get(k))
                for k in ("product_id", "title", "vendor", "category", "description", "handle")
                if type(p.get(k)) in (str, int)
            }
            if not item.get("product_id") or not item.get("title"):
                raise ValueError("Catalog products require product_id and title")
            item["url"] = _safe_link(p.get("url"), base) if p.get("url") else ""
            item["variants"] = []
            for v in p["variants"]:
                if not isinstance(v, dict) or "price_cents" not in v or "price" in v:
                    raise ValueError("Use price_cents throughout a compiled catalog")
                var = {k: v.get(k) for k in ("variant_id", "price_cents", "in_stock", "currency")}
                var["title"] = v.get("title") if isinstance(v.get("title"), str) else "Standard"
                var["sku"] = v.get("sku") if isinstance(v.get("sku"), str) else ""
                var["requires_shipping"] = v.get("requires_shipping") is not False
                item["variants"].append(var)
            products.append(item)
        if any(
            v["currency"] is not None and not isinstance(v["currency"], str)
            for p in products
            for v in p["variants"]
        ):
            raise ValueError("Currency must be a code or null")
        return {
            "store_name": name,
            "base_url": base,
            "currency": variant_currency(products),
            "source_type": "catalog_json",
            "products": products,
        }
    products = parse_shopify_products_json(data, base, data.get("currency"))
    return {
        "store_name": name,
        "base_url": base,
        "currency": variant_currency(products),
        "source_type": "shopify_json",
        "products": products,
    }
