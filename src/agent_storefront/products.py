"""Small live product projection. Keep major-unit decimals exact and unknowns explicit."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from html import unescape
from urllib.parse import quote

from .catalog import (
    CatalogValueError,
    catalog_query,
    catalog_record,
    catalog_scalar,
    option_values,
    read_stock,
    stock_flag,
)
from .transport import page_url


def _codes(values: str) -> frozenset[str]:
    return frozenset(values.split())


# ISO 4217 currencies in retail use. No default currency is inferred from a domain or symbol.
CODES = _codes("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD
GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT
LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR
NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP
STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VED VES VND VUV WST XAF XCD
XCG XOF XPF YER ZAR ZMW ZWG
""")
ZERO = _codes("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF")
THREE = _codes("BHD IQD JOD KWD LYD OMR TND")


def obj(x):
    return x if isinstance(x, dict) else {}


def seq(x):
    return x if isinstance(x, list) else []


def many(x):
    return x if isinstance(x, list) else [] if x is None else [x]


def text(x, n=200):
    if isinstance(x, str):
        # Store names and SKUs can be displayed directly in a user's terminal.
        plain = unescape(x).encode("utf-8", "replace").decode()
        return re.sub(
            r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", " ".join(plain.split())[:n]
        )
    return str(x)[:n] if type(x) in (int, float, Decimal) else ""


def _spelling(value):
    """Do not decode entities, collapse spaces or clip a field into a different key."""
    raw = catalog_scalar(value, "catalog field")
    # Do not print terminal controls or silently join the pieces around them.
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", "�", raw)


def boolean(x):
    return x if type(x) is bool else None


def code(raw):
    value = text(raw).upper()
    return value if value in CODES else None


def digits(currency):
    return 0 if currency in ZERO else 3 if currency in THREE else 2


def amount(raw, currency=None, *, minor=None):
    """Format without rounding. Woo supplies its exponent, UCP uses the ISO exponent."""
    value = str(raw).strip()
    if not re.fullmatch(r"\d{1,16}(?:\.\d{1,8})?", value):
        return None
    try:
        num = Decimal(value)
        if minor is not None:
            if type(minor) is not int or not 0 <= minor <= 8 or not value.isdigit():
                return None
            num = num.scaleb(-minor)
        places = max(digits(currency) if currency else 0, -num.normalize().as_tuple().exponent)
        return f"{num:.{places}f}"
    except InvalidOperation:
        return None


def numeric_id(raw, resource="ProductVariant"):
    value = _spelling(raw).removeprefix("gid://shopify/" + resource + "/")
    return value if re.fullmatch(r"[1-9][0-9]{0,23}", value) else ""


def variant(vid, name, sku, price, currency, stock, *, minor=None, link=False):
    currency = code(currency)
    return {
        "variant_id": _spelling(vid) or None,
        "title": _spelling(name) or None,
        "sku": _spelling(sku) or None,
        "price": amount(price, currency, minor=minor),
        "currency": currency,
        "in_stock": boolean(stock),
        "checkout_link": bool(link and numeric_id(vid) and stock is True),
    }


def product(pid, handle, title, url, variants, *, more=False):
    return {
        "product_id": _spelling(pid) or None,
        "handle": text(handle) or None,
        "title": _spelling(title),
        "url": url,
        "variants": variants,
        "more_variants": bool(more),
    }


def connection(doc):
    if isinstance(doc, list):
        return doc
    return seq(obj(doc).get("nodes")) or [obj(e).get("node") for e in seq(obj(doc).get("edges"))]


def _shopify_id(record, alias, resource):
    """Check both declared identifiers before trusting a platform-specific cart key."""
    keys = {numeric_id(record[key], resource) for key in ("id", alias) if record.get(key)}
    if len(keys) != 1 or "" in keys:
        raise CatalogValueError("Missing, invalid or conflicting Shopify IDs")
    return keys.pop()


def _shopify_variant(row, currency, plan):
    v = catalog_record(row)
    vid = _shopify_id(v, "variant_id", "ProductVariant")
    price = v.get("price")
    item = variant(
        vid,
        v.get("title"),
        v.get("sku"),
        obj(price).get("amount", price),
        obj(price).get("currencyCode") or v.get("currency") or currency,
        read_stock(v, fields=("availableForSale", "available", "in_stock")),
        link=v.get("requiresSellingPlan") is not True and plan is not True,
    )
    if values := option_values(v):
        item["option_values"] = values
    return item


def unconfirmed(item, withdrawn=()):
    """Keep manual choices and withdrawals, without positive stock or link evidence."""
    return {
        **item,
        "incomplete": True,
        "variants": [
            {
                **v,
                "in_stock": False
                if v["in_stock"] is False or v["variant_id"] in withdrawn
                else None,
                "checkout_link": False,
            }
            for v in item["variants"]
        ],
    }


def _checked_page(products, incomplete):
    """Compare canonical identities before any product can enter the session cache."""
    out = []
    seen_products, seen_variants = {}, set()
    for view in products:
        pid = view["product_id"]
        if seen_products.get(pid) == view:
            continue  # The same node can occur in several results.
        ids = {v["variant_id"] for v in view["variants"]}
        if (
            pid in seen_products
            or len(ids) != len(view["variants"])
            or seen_variants.intersection(ids)
        ):
            incomplete = True
        seen_products[pid] = view
        seen_variants.update(ids)
        out.append(view)
    return [unconfirmed(p) for p in out] if incomplete else out


def shopify(nodes, origin, currency=None):
    """GraphQL connections and products.json share one conservative projection."""
    out = []
    incomplete = len(seq(nodes)) > 32
    for raw in seq(nodes)[:32]:
        p = obj(raw)
        handle, title = _spelling(p.get("handle")), _spelling(p.get("title"))
        if not (title and handle):
            incomplete = True
            continue
        try:
            pid = _shopify_id(catalog_record(p), "product_id", "Product")
        except CatalogValueError:
            incomplete = True
            if "id" not in p and "product_id" not in p and isinstance(p.get("variants"), dict):
                # An unidentified GraphQL stub can still provide a currency hint.
                continue
            pid = None
        url = page_url(origin, p.get("onlineStoreUrl")) or page_url(
            origin, "/products/" + quote(handle, safe="-_")
        )
        items = []
        vs = p.get("variants")
        records = connection(vs)
        if len(records) > 100:
            incomplete = True
        for row in records[:100]:
            try:
                items.append(_shopify_variant(obj(row), currency, p.get("requiresSellingPlan")))
            except CatalogValueError:
                # An unseen identifier could outrank any visible option on this page.
                incomplete = True
        more = obj(obj(vs).get("pageInfo")).get("hasNextPage") or len(records) > 100
        # An empty page can still withdraw eligibility for previously seen options.
        if items or records or p.get("requiresSellingPlan") is True:
            view = product(pid, handle, title, url, items, more=more)
            # Keep the product rule separate from option-level stock and eligibility.
            view["requires_selling_plan"] = boolean(p.get("requiresSellingPlan"))
            out.append(view)
    return _checked_page(out, incomplete)


def partial_shopify(nodes, origin, known, detail=None):
    """An errored page may revoke offers but cannot rewrite an observed identity."""
    by_id = {p["product_id"]: p for p in known}
    by_handle = {p["handle"]: p for p in by_id.values() if p["handle"]}
    by_variant = {v["variant_id"]: p for p in by_id.values() for v in p["variants"]}
    key = (detail or "").removeprefix("gid://shopify/Product/")
    out = []
    for raw in seq(nodes)[:32]:
        p = obj(raw)
        pid = numeric_id(p.get("id"), "Product")
        prior = by_id.get(pid) or by_handle.get(text(p.get("handle")))
        variants = connection(p.get("variants"))
        if not prior and p:
            # Missing parent keys do not cancel a withdrawal on a known detail
            # or globally identified Shopify variant. Never infer from position.
            prior = by_id.get(key) or by_handle.get(key)
            for v in variants:
                if prior:
                    break
                prior = by_variant.get(numeric_id(obj(v).get("id")))
        if prior is None:
            # A first observation can still be shown as unconfirmed.
            parsed = shopify([p], origin)
            if not parsed:
                continue
            prior = parsed[0]
        withdrawn = {
            numeric_id(obj(v).get("id"))
            for v in variants
            if obj(v).get("availableForSale") is False
        }
        item = unconfirmed(prior, withdrawn)
        if p.get("requiresSellingPlan") is True:
            item["requires_selling_plan"] = True
        out.append(item)
    return out


def woo_variant(row, title=None):
    p = catalog_record(obj(row))
    money = obj(p.get("prices"))
    unit, exponent = money.get("currency_code"), money.get("currency_minor_unit")
    value = money.get("price") if type(exponent) is int else None
    vid = numeric_id(p.get("id"))
    if not vid:
        raise CatalogValueError("Missing or invalid WooCommerce ID")
    result = variant(
        vid,
        title or p.get("name"),
        p.get("sku"),
        value,
        unit,
        stock_flag(p.get("is_in_stock")),
        minor=exponent,
        link=p.get("is_purchasable") is True
        and p.get("type") in ("simple", "variation")
        and not p.get("has_options")
        and not p.get("is_password_protected"),
    )
    # Parent terms describe the offered range, not a buyer's chosen option.
    if p.get("type") in ("simple", "variable") and isinstance(p.get("attributes"), list):
        p["attributes"] = [
            a
            for a in p["attributes"]
            if not (
                isinstance(obj(a).get("terms"), list) and "option" not in a and "value" not in a
            )
        ]
    if values := option_values(p):
        result["option_values"] = values
    return result


def woocommerce(rows, origin):
    out = []
    for row in seq(rows)[:32]:
        p = catalog_record(obj(row))
        pid = numeric_id(p.get("id"))
        if not p.get("name") or not isinstance(p.get("prices"), dict):
            continue
        variants = []
        if p.get("type") == "variable":
            for opt in seq(p.get("variations"))[:100]:
                v = obj(opt)
                details = option_values(v)
                variants.append(woo_variant(v, " / ".join(details)))
        else:
            variants.append(woo_variant(p))
        result = product(
            pid,
            p.get("slug"),
            p["name"],
            page_url(origin, p.get("permalink")),
            variants,
            more=len(seq(p.get("variations"))) > 100,
        )
        if p.get("type") == "variable":
            # Parent availability and range are not proof that any particular size is for sale.
            price = woo_variant(p)
            result["from_price"] = price["price"]
            result["currency"] = price["currency"]
            result["any_in_stock"] = price["in_stock"]
        out.append(result)
    return out


def _ucp_has_more(data, count):
    raw = obj(data).get("pagination")
    if raw is None:
        return False
    if not isinstance(raw, dict):
        return True
    has_next = raw.get("has_next_page") if "has_next_page" in raw else raw.get("hasNextPage")
    if has_next is True:
        return True
    if has_next is not None and type(has_next) is not bool:
        return True
    total = raw.get("total_count") if "total_count" in raw else raw.get("totalCount")
    if type(total) is int and total > count:
        return True
    if total is not None and type(total) is not int:
        return True
    if has_next is not False:
        for key in ("cursor", "next_cursor", "nextCursor", "endCursor"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                return True
            if val is not None and not isinstance(val, str):
                return True
    return False


def ucp_products(data, origin, shopify_store):
    results = []
    rows = seq(obj(data).get("products"))
    incomplete = len(rows) > 20 or _ucp_has_more(data, len(rows))
    for item in rows[:20]:
        p = catalog_record(obj(item))
        pid = _shopify_id(p, "product_id", "Product") if shopify_store else p.get("id")
        if not pid:
            raise CatalogValueError("Missing UCP product ID")
        if not _spelling(p.get("title")):
            # Keep exact variant IDs visible, but a nameless product invalidates the page.
            incomplete = True
        url = page_url(origin, p.get("url"))
        handle = url.rstrip("/").rsplit("/", 1)[-1] if url else None
        variants = []
        records = seq(p.get("variants"))
        if len(records) > 100:
            incomplete = True
        for row in records[:100]:
            v = catalog_record(obj(row))
            price = obj(v.get("price"))
            currency = code(price.get("currency"))
            vid = _shopify_id(v, "variant_id", "ProductVariant") if shopify_store else v.get("id")
            if vid:
                variants.append(
                    variant(
                        vid,
                        v.get("title"),
                        v.get("sku"),
                        price.get("amount") if currency else None,
                        currency,
                        stock_flag(obj(v.get("availability")).get("available")),
                        minor=digits(currency),
                        link=shopify_store,
                    )
                )
                if values := option_values(v):
                    variants[-1]["option_values"] = values
            else:
                incomplete = True
        result = product(pid, handle, p.get("title"), url, variants, more=len(records) > 100)
        if not variants:
            low = obj(obj(p.get("price_range")).get("min"))
            c = code(low.get("currency"))
            result.update(
                currency=c, from_price=amount(low.get("amount"), c, minor=digits(c)) if c else None
            )
        results.append(result)
    return _checked_page(results, incomplete)


def normalized(value):
    """Broader Unicode matches are for manual discovery only."""
    return unicodedata.normalize("NFKC", str(value or "").strip()).casefold()


# These two names are the only evidence that may automate selection. The browser
# receives the same field aliases via render_studio, never as word replacements.
CONFIRMED = ("identifier", "option")
OPTION_ALIASES = {"eu/uk plug": ["eu/uk"]}
OPTION_STATE_LIMIT = 4096


_ASCII_FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def fold_identifier(value):
    """Length-preserving case map for every automatic match, independent of Unicode tables."""
    return value.translate(_ASCII_FOLD)


def _confirmation_key(value):
    return fold_identifier(value.strip())


def _choice_key(products, i, j):
    p = products[i]
    return p.get("product_id") or p.get("handle") or i, p["variants"][j].get("variant_id") or j


def _identities(products):
    """Index both fields together. Repeating a SKU as its own ID is one choice."""
    literal, folded = {}, {}
    for i, p in enumerate(products):
        for j, v in enumerate(p["variants"]):
            for field in ("sku", "variant_id"):
                value = str(v.get(field) or "").strip()
                if value:
                    key = _choice_key(products, i, j)
                    literal.setdefault(value, {})[key] = (i, j)
                    folded.setdefault(fold_identifier(value), {})[key] = (i, j)

    def lookup(value):
        return (literal.get(value) or folded.get(fold_identifier(value), {})).values()

    return lookup


def _spans(text, name):
    """Complete phrases only. Punctuation is never a boundary."""
    if not name:
        return
    start = text.find(name)
    while start != -1:
        end = start + len(name)
        if (start == 0 or text[start - 1].isspace()) and (end == len(text) or text[end].isspace()):
            yield start, end
        start = text.find(name, start + 1)


def _parents(products, query):
    for i, product in enumerate(products):
        for start, end in _spans(query, _confirmation_key(product["title"])):
            yield i, start, end


def _values(variant, raw="", parent="", *, key=_confirmation_key):
    """Use the declared fields, falling back only to delimited display values."""
    label = catalog_scalar(variant.get("title"), "title")
    parts = [key(part) for part in re.split(r" / | · | \| ", label) if part.strip()]
    declared = [key(part) for part in option_values(variant)]
    if (
        raw
        and not declared
        and len(parts) == 1
        and label in (variant.get("sku"), variant.get("variant_id"))
    ):
        # Whole IDs and title + ID were already tested literally. If the label
        # mirrors an ID, apply the same spelling rule in the reverse order.
        tail = raw[len(label) :]
        if not (
            tail
            and tail[0].isspace()
            and key(tail) == key(parent)
            and fold_identifier(raw[: len(label)]) == fold_identifier(label)
        ):
            return {}, ""
    fields = {name: name for name in declared or parts}
    # A pasted label with separators must agree with the supplied fields.
    whole = key(label) if all(name in fields for name in parts) else ""
    for name, aliases in OPTION_ALIASES.items():
        if name in fields:
            for alias in aliases:
                fields.setdefault(alias, name)
    return fields, whole


def _covers(parts, fields):
    """Consume whole fields once, in any order, with whitespace between them."""
    if len(parts) == 1 and parts[0] in fields:
        return True
    # Each step consumes an entire field (including internal whitespace).
    # Never splice pieces of a value across the removed parent title.
    pending = [(parts, frozenset())]
    seen = set()
    while pending:
        state = pending.pop()
        if state in seen:
            continue
        seen.add(state)
        if len(seen) > OPTION_STATE_LIMIT:
            # Excessive overlapping fields force manual selection for the whole query.
            return None
        rest, used = state
        for value, field in fields.items():
            if field in used or not rest[0].startswith(value):
                continue
            tail = rest[0][len(value) :]
            if tail and not tail[0].isspace():
                continue
            remaining = (tail.lstrip(), *rest[1:]) if tail else rest[1:]
            if not remaining:
                return True
            pending.append((remaining, used | {field}))
    return False


def _resolve(products, raw):
    """An opaque ID wins first. Otherwise every complete reading gets a vote."""
    lookup = _identities(products)
    if whole := lookup(raw):
        return sorted(whole), "identifier" if len(whole) == 1 else "manual"

    query = fold_identifier(raw)
    # A complete option can also be a different product's title plus a suffix.
    # Collect by identity, so multiple readings of the same row are harmless.
    readings = {}
    choices = {}
    parents = {}
    ambiguous = False
    id_tie = False
    for i, start, end in _parents(products, query):
        p = products[i]
        pid = p.get("product_id") or p.get("handle") or i
        if parents.setdefault((start, end), pid) != pid:
            ambiguous = True  # The same parent name identifies different products.
        parts = tuple(s for s in (query[:start].strip(), query[end:].strip()) if s)
        if not parts:
            ambiguous = True  # Keep the whole family browsable, including title-only rows.
            for j in range(len(p["variants"])):
                choices[_choice_key(products, i, j)] = (i, j, "manual")
            continue
        readings.setdefault(i, set()).add(parts)
        # ASCII folding leaves indices intact. Preserve the suffix's literal case.
        if start == 0 and (suffix := raw[end:].lstrip()):
            ids = lookup(suffix)
            if len(ids) > 1:
                id_tie = True
            for a, b in ids:
                if a == i or len(ids) > 1:
                    choices[_choice_key(products, a, b)] = (a, b, "identifier")

    for i, product in enumerate(products):
        for j, variant in enumerate(product["variants"]):
            fields, label = _values(variant, raw, product["title"])
            for parts in ((query,), *readings.get(i, ())):
                covered = parts == (label,) or _covers(parts, fields)
                if covered is None:
                    return [], "manual"
                if covered:
                    choices.setdefault(_choice_key(products, i, j), (i, j, "option"))
                    break
    rows = [(i, j) for i, j, _ in choices.values()]
    if id_tie:
        return rows, "manual"
    if not ambiguous and len(choices) == 1:
        return rows, next(iter(choices.values()))[2]
    return rows, "options"


def _browse(products, query):
    """Find product pages and possible rows for a human. No positive evidence here."""
    families, rows = [], []
    words = query.split()
    for i, p in enumerate(products):
        title = normalized(p.get("title"))
        labels = [_values(v, key=normalized)[0] for v in p["variants"]]
        axes = set().union(*labels)
        # Keep family pages browsable, but surface partial option labels as suggestions.
        if query in (title, normalized(p.get("vendor")), normalized(p.get("category"))) or (
            all(w.isalpha() for w in words)
            and any(_spans(title, query))
            and not any(query in field and not any(_spans(field, query)) for field in axes)
        ):
            families.append({**p, "matched_by": "manual"})
            continue
        parent = " ".join(
            normalized(p.get(k)) for k in ("title", "handle", "vendor", "category", "description")
        )
        for j, v in enumerate(p["variants"]):
            haystack = " ".join(
                [
                    parent,
                    normalized(v.get("title")),
                    normalized(v.get("sku")),
                    normalized(v.get("variant_id")),
                    *labels[j],
                ]
            )
            if all(word in haystack and (word not in axes or word in labels[j]) for word in words):
                rows.append((i, j))
    return families, rows


def match_variants(items, query, *, observed=(), suggestions=None):
    """Classify before any price, stock, sorting or display cap can remove a tie."""
    raw = catalog_query(query)
    if not raw:
        return [{**p, "matched_by": "manual"} for p in items]
    seen = {p.get("product_id") or p.get("handle") for p in items}
    extra = [p for p in observed if (p.get("product_id") or p.get("handle")) not in seen]
    products = [*items, *extra]
    choices, evidence = _resolve(products, raw)
    if choices and (evidence in CONFIRMED or evidence == "options"):
        # Several exact options are useful to browse. They stay manual even if
        # a subsequent price or stock filter leaves only one eligible row.
        grouped = {}
        for i, j in choices:
            if evidence == "identifier" or i < len(items):
                grouped.setdefault(i, []).append(products[i]["variants"][j])
        reason = evidence if evidence in CONFIRMED else "manual"
        return [
            {**products[i], "variants": rows, "matched_by": reason} for i, rows in grouped.items()
        ]
    families = []
    if not choices:
        families, choices = _browse(items, normalized(raw))
    if suggestions is not None:
        for i, j in choices[:8]:
            p = products[i]
            v = p["variants"][j]
            suggestions.append(
                {
                    "reason": "manual",
                    "product_id": p.get("product_id"),
                    "product": p["title"],
                    "variant_id": v.get("variant_id"),
                    "sku": v.get("sku"),
                    "title": v.get("title"),
                }
            )
    return families


def filter_products(items, max_price=None, in_stock_only=False):
    output = []
    for p in items:
        selected = [
            v
            for v in p["variants"]
            if (not in_stock_only or v["in_stock"] is True)
            and (
                max_price is None
                or (
                    v["price"] is not None
                    and v["currency"]
                    and Decimal(v["price"]) <= Decimal(str(max_price))
                )
            )
        ]
        if selected or (max_price is None and not in_stock_only):
            view = {**p, "variants": selected}
            if selected and "any_in_stock" in view:
                # Woo's parent range and availability can describe an excluded sibling.
                for key in ("from_price", "any_in_stock", "currency"):
                    view.pop(key, None)
            output.append(view)
    return output
