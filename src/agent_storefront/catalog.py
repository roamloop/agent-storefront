"""Catalog import. Preserve unknowns and reject prices the local till cannot represent."""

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
QUERY_LIMIT = 180
MAX_SAFE_ID = 2**53 - 1


def catalog_query(value):
    """Validate the original Unicode code points before trimming or discovery."""
    if not isinstance(value, str) or len(value) > QUERY_LIMIT:
        raise ValueError(f"Use a text query of at most {QUERY_LIMIT} Unicode characters")
    return value.strip()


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


def _catalog_record(record, number):
    """Canonicalize only identifier fields, before alias checks or grouping."""
    row = record.copy()
    for field in ("id", "variant_id", "product_id", "sku"):
        if field not in row:
            continue
        value = row[field]
        if value is None or isinstance(value, str):
            row[field] = _str(value)
        elif (
            type(value) in (int, float, Decimal)
            and (not isinstance(value, Decimal) or value.is_finite())
            and -MAX_SAFE_ID <= value <= MAX_SAFE_ID
            and value == int(value)
        ):
            row[field] = str(int(value))
        else:
            raise ValueError(f"Use text or a safe integer for {field} at row {number}")
    return row


def _variant_id(row, number):
    explicit, other = row.get("variant_id"), row.get("id")
    if explicit and other and explicit != other:
        raise ValueError(f"Product {number} has conflicting variant_id and id values")
    return explicit or other or row.get("sku", "")


def option_values(row):
    """Copy explicit variant option values without propagating extra source fields."""

    def items(key):
        data = row.get(key)
        return data if isinstance(data, list) else []

    values = [*items("option_values"), *(row.get(f"option{i}") for i in (1, 2, 3))]
    values.extend(o.get("value") for o in items("selectedOptions") if isinstance(o, dict))
    values.extend(
        o.get("option") or o.get("value") for o in items("attributes") if isinstance(o, dict)
    )
    return list(dict.fromkeys(_str(v) for v in values if type(v) in (str, int) and _str(v)))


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


class CatalogCurrencyError(ValueError):
    """A supplied currency cannot be represented without changing this catalog."""


def check_unit(unit, priced, number, previous=None):
    if unit and ((priced and unit not in CURRENCIES) or not _currency(unit)):
        raise CatalogCurrencyError(
            f"Unsupported currency {unit} at row {number}. Supported units: "
            + ", ".join(sorted(CURRENCIES))
        )
    if previous and unit and previous != unit:
        raise CatalogCurrencyError(
            f"Mixed currencies {previous} and {unit} in one product at row {number}"
        )
    return unit or previous


def _blank(value):
    return value is None or isinstance(value, str) and not value.strip()


def _read_price(row, number, *defaults):
    fields = [k for k in ("price", "price_usd", "price_cents") if not _blank(row.get(k))]
    if len(fields) > 1:
        raise ValueError(f"Choose only one price field at row {number}")
    field = fields[0] if fields else None
    value = _price(row[field], cents=field == "price_cents") if field else None
    if field and value is None:
        raise ValueError(f"Invalid price at row {number}. Supply an exact amount in whole cents.")
    code = next((v for v in (row.get("currency"), *defaults) if not _blank(v)), None)
    if code is not None and not isinstance(code, str):
        raise ValueError(f"Currency must be a code at row {number}")
    cur = _str(code).upper() or ("USD" if field == "price_usd" else None)
    if field == "price_usd" and cur != "USD":
        raise ValueError(f"price_usd requires USD, found {cur} at row {number}")
    return value, cur


def _read_stock(row, number):
    flags = {_stock(row[k]) for k in ("in_stock", "available") if not _blank(row.get(k))}
    if len(flags) > 1:
        raise ValueError(f"Conflicting in_stock and available values at row {number}")
    return next(iter(flags), None)


def _identified(rows):
    # Preserve familiar slugs where unique. Resolve collisions independently of file
    # order, without coalescing distinct titles such as C++ and C# into one product.
    records, titles, reserved = [], {}, set()
    for number, row in rows:
        if not isinstance(row, dict):
            raise TypeError(f"Expected a catalog object at row {number}")
        row = _catalog_record(row, number)
        title = _str(row.get("title") or row.get("name"))
        if not title:
            raise ValueError(f"Missing title at row {number}")
        handle = _str(row.get("handle"))
        explicit = _str(row.get("product_id")) or handle
        slug = re.sub(r"[^\w.-]+", "-", title.lower()).strip("-") or "product"
        if explicit:
            reserved.add(explicit)
        else:
            titles.setdefault(slug, set()).add(title)
        records.append((number, row, title, handle, explicit, slug))
    for number, row, title, handle, explicit, slug in records:
        pid = explicit or slug
        if not explicit and (len(titles[slug]) > 1 or slug in reserved):
            pid = slug + "~" + title.encode().hex()
            while pid in reserved:
                pid += "~"
        yield number, row, title, handle or (slug if explicit else pid), pid


def parse_catalog_records(rows, store_name="Custom Store", base_url=DEFAULT_ORIGIN):
    return _parse_records(enumerate(rows, 1), store_name, base_url)


def _parse_records(rows, store_name, base_url):
    grouped, units = {}, {}
    seen = set()
    for number, row, title, handle, pid in _identified(rows):
        sku = row.get("sku", "")
        vid = _variant_id(row, number)
        if len(vid) > QUERY_LIMIT:
            raise ValueError(
                f"Use at most {QUERY_LIMIT} characters for variant_id/SKU at row {number}"
            )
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
        price, cur = _read_price(row, number)
        units[pid] = check_unit(cur, price is not None, number, units.get(pid))
        p["variants"].append(
            {
                "variant_id": vid,
                "sku": sku,
                "title": _str(row.get("variant") or row.get("variant_title")),
                "price_cents": price,
                "currency": cur,
                "in_stock": _read_stock(row, number),
                "requires_shipping": _stock(row.get("requires_shipping")) is not False,
            }
        )
        if values := option_values(row):
            p["variants"][-1]["option_values"] = values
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
    def checked_lines():
        # csv.reader(strict=True) still accepts a quote inside a bare field.
        # Paired quotes inside a quoted field leave the quote state unchanged.
        quoted = False
        for line in io.StringIO(csv_text.lstrip("\ufeff"), newline=""):
            for mark in re.finditer('"', line):
                i = mark.start()
                if not quoted and i and line[i - 1] not in ',"':
                    raise csv.Error("Quote the entire field and double any literal quote")
                quoted = not quoted
            yield line

    def records():
        reader = csv.reader(checked_lines(), strict=True)
        header = None
        try:
            while True:
                start = reader.line_num + 1
                raw = next(reader, None)
                if raw is None:
                    break
                if not raw or len(raw) == 1 and not raw[0].strip():
                    continue
                fields = [s.strip() for s in raw]
                if header is None:
                    header = fields
                    if len(set(header)) != len(header):
                        raise ValueError("Duplicate CSV column")
                    if not (
                        {"name", "title"} & set(header) and {"sku", "variant_id"} & set(header)
                    ):
                        raise ValueError("Expected title or name and sku or variant_id")
                    continue
                if len(fields) != len(header):
                    raise ValueError(
                        f"CSV row {start} has {len(fields)} columns. The header has {len(header)}."
                    )
                record = dict(zip(header, fields))
                # Only JSON uses id as an alias. CSV has always used variant_id or sku.
                record.pop("id", None)
                yield start, record
        except csv.Error as exc:
            raise ValueError(f"Invalid CSV at row {start}: {exc}") from exc

    return _parse_records(records(), store_name, base_url)


def parse_shopify_products_json(payload, base_url, currency=None):
    """Shopify products.json quotes major units, frequently omitting ISO currency."""
    products = []
    if not isinstance(payload, dict) or not isinstance(payload.get("products"), list):
        return products
    for number, p in enumerate(payload["products"], 1):
        if not isinstance(p, dict) or not p.get("title") or not isinstance(p.get("variants"), list):
            continue
        p = _catalog_record(p, number)
        pid = p.get("product_id") or p.get("id") or _str(p.get("handle"))
        if not pid:
            continue
        variants = []
        unit = None
        for v in p["variants"]:
            if not isinstance(v, dict):
                continue
            v = _catalog_record(v, number)
            vid = _variant_id(v, number)
            if not vid:
                continue
            price, cur = _read_price(
                v, number, p.get("currency"), payload.get("currency"), currency
            )
            unit = check_unit(cur, price is not None, number, unit)
            variants.append(
                {
                    "variant_id": vid,
                    "title": _str(v.get("title")),
                    "sku": v.get("sku", ""),
                    "price_cents": price,
                    "currency": cur,
                    "in_stock": _read_stock(v, number),
                    "requires_shipping": _stock(v.get("requires_shipping")) is not False,
                }
            )
            if values := option_values(v):
                variants[-1]["option_values"] = values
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
            unit = None
            for number, offer in enumerate(offers, 1):
                if not isinstance(offer, dict) or "Offer" not in _as_list(offer.get("@type")):
                    continue
                sku = _str(offer.get("sku") or (obj.get("sku") if len(offers) == 1 else ""))
                if not sku:
                    continue
                price, cur = _read_price(
                    {"price": offer.get("price"), "currency": offer.get("priceCurrency")}, number
                )
                unit = check_unit(cur, price is not None, number, unit)
                variants.append(
                    {
                        "variant_id": sku,
                        "sku": sku,
                        "title": _str(offer.get("name")),
                        "price_cents": price,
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


def _invalid_number(_token):
    raise ValueError("Use finite JSON numbers")


def load_catalog_file(path: Path):
    if path.stat().st_size > 8_000_000:
        raise ValueError("Catalog exceeds 8 MB")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".csv":
        return parse_catalog_csv(text, "Local catalog")
    # Never round a supplied JSON number to a binary float before validating it.
    try:
        data = json.loads(text, parse_float=Decimal, parse_constant=_invalid_number)
    except InvalidOperation as exc:
        raise ValueError("Invalid JSON number") from exc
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
    if "price_cents" in variants[0] and "product_id" in first:
        # Never forward extra merchant columns (buyer notes, supplier contacts, private IDs).
        products = []
        for number, p in enumerate(data["products"], 1):
            if (
                not isinstance(p, dict)
                or not isinstance(p.get("variants"), list)
                or not p["variants"]
            ):
                raise ValueError("Each product needs variants")
            p = _catalog_record(p, number)
            item = {
                k: _str(p.get(k))
                for k in ("product_id", "title", "vendor", "category", "description", "handle")
                if type(p.get(k)) in (str, int)
            }
            if not item.get("product_id") or not item.get("title"):
                raise ValueError("Catalog products require product_id and title")
            item["url"] = _safe_link(p.get("url"), base) if p.get("url") else ""
            item["variants"] = []
            unit = None
            for v in p["variants"]:
                if not isinstance(v, dict) or "price_cents" not in v or "price" in v:
                    raise ValueError("Use price_cents throughout a compiled catalog")
                v = _catalog_record(v, number)
                price, cur = _read_price(v, number, p.get("currency"), data.get("currency"))
                var = {
                    "variant_id": _variant_id(v, number),
                    "price_cents": price,
                    "currency": cur,
                    "in_stock": _read_stock(v, number),
                }
                var["title"] = v.get("title") if isinstance(v.get("title"), str) else ""
                var["sku"] = v.get("sku", "")
                var["requires_shipping"] = _stock(v.get("requires_shipping")) is not False
                unit = check_unit(cur, price is not None, number, unit)
                if values := option_values(v):
                    var["option_values"] = values
                item["variants"].append(var)
            products.append(item)
        return {
            "store_name": name,
            "base_url": base,
            "currency": variant_currency(products),
            "source_type": "catalog_json",
            "products": products,
        }
    products = parse_shopify_products_json(data, base)
    # Network discovery can skip unidentified products. Local compilation must
    # account for every supplied row before the compiler writes anything.
    if len(products) != len(data["products"]) or any(
        len(p["variants"]) != len(source["variants"])
        for p, source in zip(products, data["products"])
    ):
        raise ValueError("Each imported product and variant needs an identifier")
    return {
        "store_name": name,
        "base_url": base,
        "currency": variant_currency(products),
        "source_type": "shopify_json",
        "products": products,
    }
