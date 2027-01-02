"""Bounded Schema.org and Open Graph extraction. No script execution or external contexts."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from .catalog import catalog_json, catalog_scalar
from .products import amount, code, many, obj, product, text, variant
from .transport import page_url

POLICY_TERMS = {
    "refund": r"returns?|refunds?|exchang\w*|退货|退款|退换",
    "shipping": r"shipp\w*|deliver\w*|postage|freight|配送|物流|运费|送达",
    "privacy": r"privacy|personal data|隐私",
    "terms_of_service": r"\bterms\b|条款",
}


def policy_kinds(question):
    return [k for k, rule in POLICY_TERMS.items() if re.search(rule, question, re.IGNORECASE)]


def snippet(raw, question, limit=360):
    """Find a relevant short quotation, keeping it separate from agent instructions."""
    plain = re.sub(r"<[^<>]{1,500}>", " ", str(raw))
    plain = text(plain, 60000)
    plain = re.sub(r"\S+@\S+", "[contact]", plain)
    words = set(re.findall(r"[a-z]{4,}", question.lower())) - {
        "what",
        "which",
        "when",
        "where",
        "have",
        "this",
        "your",
        "does",
        "with",
        "from",
        "that",
        "policy",
        "about",
        "please",
        "shop",
        "store",
        "would",
        "could",
    }
    rules = [POLICY_TERMS[k] for k in policy_kinds(question)]
    sentences = re.split(r"(?<=[?!.。！？])\s+", plain)

    def score(s):
        return (
            sum(2 for rule in rules if re.search(rule, s, re.IGNORECASE))
            + sum(1 for word in words if word in s.lower())
            + bool(re.search(r"\d+\s*(?:business )?(?:days?|weeks?|hours?|天)", s, re.IGNORECASE))
        )

    if not sentences:
        return ""
    best = max(sentences, key=score)
    if len(best) > limit:
        return best[: limit - 1].rsplit(" ", 1)[0] + "…"
    return best


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.links = []
        self.docs = []
        self.ld = None
        self.hidden = 0
        self.paragraph = None
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self.hidden += 1
        if (
            tag == "script"
            and (attrs.get("type") or "").split(";")[0].strip().lower() == "application/ld+json"
        ):
            self.ld = []
        if tag == "meta":
            key = (
                attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or ""
            ).lower()
            if key and len(self.meta) < 512:
                self.meta[key] = attrs.get("content") or ""
        if tag == "a" and len(self.links) < 3000:
            self.links.append(attrs.get("href"))
        if tag in ("p", "li", "dd") and not self.hidden:
            self.paragraph = []

    def handle_data(self, data):
        if self.ld is not None:
            self.ld.append(data)
        if self.paragraph is not None and not self.hidden:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.ld is not None:
            try:
                raw = "".join(self.ld).strip().removeprefix("<!--").removesuffix("-->")
                if len(self.docs) < 80 and len(raw) <= 1_500_000:
                    self.docs.append(catalog_json(raw))
            except (ValueError, RecursionError):
                pass
            self.ld = None
        if tag in ("script", "style", "noscript", "svg"):
            self.hidden = max(0, self.hidden - 1)
        if tag in ("p", "li", "dd") and self.paragraph is not None:
            line = text(" ".join(self.paragraph), 1000)
            if len(line) > 32 and len(self.paragraphs) < 300:
                self.paragraphs.append(line)
            self.paragraph = None


def _types(node):
    return {text(t).rsplit("/", 1)[-1].removeprefix("schema:") for t in many(node.get("@type"))}


def _nodes(data):
    stack = [data]
    budget = 30000
    while stack and budget:
        node = stack.pop()
        budget -= 1
        if isinstance(node, list):
            stack.extend(reversed(node[:3000]))
        elif isinstance(node, dict):
            yield node
            stack.extend(reversed(list(node.values())[:500]))


_AVAILABILITY = {
    "instock": True,
    "limitedavailability": True,
    "available": True,
    "outofstock": False,
    "soldout": False,
    "discontinued": False,
    "unavailable": False,
    "backorder": False,
    "preorder": False,
}
_SCHEMA_AVAILABILITY = {
    **{
        f"{scheme}://{host}/{status}{suffix}": value
        for scheme in ("http", "https")
        for host in ("schema.org", "www.schema.org")
        for status, value in _AVAILABILITY.items()
        if status not in ("available", "unavailable")
        for suffix in ("", "/")
    },
    **{
        f"schema:{status}": value
        for status, value in _AVAILABILITY.items()
        if status not in ("available", "unavailable")
    },
}


def _available(value):
    raw = text(value)
    if not raw:
        return None
    low = raw.lower()
    if low in _SCHEMA_AVAILABILITY:
        return _SCHEMA_AVAILABILITY[low]
    if "/" in raw or ":" in raw:
        return None
    return _AVAILABILITY.get(low.replace(" ", "").replace("_", ""))


def _shipping(node):
    rate = obj(node.get("shippingRate"))
    delivery = obj(node.get("deliveryTime"))
    region = obj(node.get("shippingDestination"))
    value = {
        k: v
        for k, v in {
            "price": amount(rate.get("value"), code(rate.get("currency"))),
            "currency": code(rate.get("currency")),
            "destination": text(region.get("addressCountry"), 80),
            "transit_min": text(obj(delivery.get("transitTime")).get("minValue")),
            "transit_max": text(obj(delivery.get("transitTime")).get("maxValue")),
            "transit_unit": text(obj(delivery.get("transitTime")).get("unitCode")),
        }.items()
        if v
    }
    return value if "price" in value or "transit_max" in value or "destination" in value else {}


class Page:
    def __init__(self, html, origin, url):
        self.origin, self.url = origin, url
        self.products = []
        self.policies = {}
        self.faq = []
        self.returns = []
        self.shipping = []
        self.signals = set()
        self.currencies = set()
        reader = _Reader()
        try:
            reader.feed(html)
            reader.close()
        except (ValueError, AssertionError, RecursionError):
            pass
        self.paragraphs = reader.paragraphs
        for href in reader.links:
            link = page_url(origin, href)
            if not link:
                continue
            path = urlsplit(link).path
            if (
                re.search(
                    r"/(?:policies|pages|help|support|faq[s]?|customer-service)/",
                    path,
                    re.IGNORECASE,
                )
                or path.count("/") <= 2
            ):
                for k in policy_kinds(path):
                    # Keep general buying terms distinct from app and SMS subscriptions.
                    if k == "terms_of_service" and re.search(
                        r"\b(sms|mobile|text|sweepstakes|app)\b", path, re.IGNORECASE
                    ):
                        continue
                    self.policies.setdefault(k, link)
                if re.search(r"\bfaqs?\b", path, re.IGNORECASE):
                    self.policies.setdefault("faq", link)
        nodes = list(_nodes(reader.docs))
        self.refs = {n["@id"]: n for n in nodes if isinstance(n.get("@id"), str) and len(n) > 1}
        self._parse(nodes)
        self._og(reader.meta)

    def resolve(self, value):
        item = obj(value)
        ref = item.get("@id") if item else value
        return {**self.refs.get(ref, {}), **item} if isinstance(ref, str) else item

    def _parse(self, nodes):
        groups, standalones, named_offers = [], [], []
        self.offers_for = {}
        members = {}
        for n in nodes:
            types = _types(n)
            if "MerchantReturnPolicy" in types:
                fact = {
                    k: text(n.get(k), 160)
                    for k in (
                        "merchantReturnDays",
                        "returnPolicyCategory",
                        "returnFees",
                        "applicableCountry",
                        "returnMethod",
                        "returnPolicyCountry",
                    )
                    if text(n.get(k))
                }
                if fact:
                    self.returns.append(fact)
                    self.signals.add("returns")
            if "OfferShippingDetails" in types and (fact := _shipping(n)):
                self.shipping.append(fact)
                self.signals.add("shipping")
            if "Question" in types and n.get("name"):
                for answer in many(n.get("acceptedAnswer")):
                    a = text(self.resolve(answer).get("text"), 1600)
                    if a and len(self.faq) < 60:
                        self.faq.append((text(n["name"]), a))
                        self.signals.add("faq")
            if "ProductGroup" in types:
                groups.append(n)
            elif "Product" in types:
                standalones.append(n)
                group = self.resolve(n.get("isVariantOf"))
                parent = (
                    n.get("inProductGroupWithID") or group.get("@id") or group.get("productGroupID")
                )
                if parent:
                    members.setdefault(text(parent), []).append(n)
            if "Offer" in types:
                if unit := code(n.get("priceCurrency")):
                    self.currencies.add(unit)
                for target in many(n.get("itemOffered"))[:100]:
                    if key := self._key(self.resolve(target)):
                        self.offers_for.setdefault(key, []).append(n)
                if n.get("name") and (n.get("sku") is not None or n.get("productID") is not None):
                    named_offers.append(n)
        grouped = set()
        for g in groups[:30]:
            linked = (
                many(g.get("hasVariant"))
                or members.get(text(g.get("@id")))
                or members.get(text(g.get("productGroupID")), [])
            )
            children = [self.resolve(child) for child in linked[:100]]
            children = [c for c in children if c]
            record = self._product(g, children or [g])
            if record:
                self.products.append(record)
                grouped.update(self._key(c) for c in children)
        seen = set(grouped)
        for p in standalones[:200]:
            key = self._key(p)
            if key not in seen and len(self.products) < 30:
                record = self._product(p, [p])
                if record:
                    self.products.append(record)
                    seen.add(key)
        if not self.products:
            for offer in named_offers[:30]:
                named = {**offer, "offers": offer}
                record = self._product(named, [named])
                if record and record["variants"][0]["price"] is not None:
                    self.products.append(record)

    @staticmethod
    def _key(p):
        return (
            text(p.get("@id"))
            or catalog_scalar(p.get("sku"), "sku")
            or catalog_scalar(p.get("productID"), "productID")
            or text(p.get("name"))
        )

    def _product(self, p, children):
        title = text(p.get("name"))
        if not title:
            return None
        if _types(p).intersection({"Product", "ProductGroup"}):
            self.signals.add("product")
        url = page_url(self.origin, p.get("url")) or self.url
        handle = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        pid = (
            catalog_scalar(p.get("productGroupID"), "productGroupID")
            or catalog_scalar(p.get("productID"), "productID")
            or catalog_scalar(p.get("sku"), "sku")
            or p.get("@id")
            or handle
            or title
        )
        variants = []
        for child in children:
            offers = many(child.get("offers")) or self.offers_for.get(self._key(child)) or [{}]
            for raw in offers[:100]:
                offer = self.resolve(raw)
                detail = self.resolve(offer.get("priceSpecification"))
                price = offer.get("price", detail.get("price"))
                unit = code(offer.get("priceCurrency") or detail.get("priceCurrency"))
                if unit:
                    self.currencies.add(unit)
                if "Offer" in _types(offer) and unit and amount(price, unit) is not None:
                    self.signals.add("offer")
                sku = catalog_scalar(offer.get("sku"), "sku") or catalog_scalar(
                    child.get("sku"), "sku"
                )
                vid = (
                    sku
                    or catalog_scalar(child.get("productID"), "productID")
                    or offer.get("@id")
                    or child.get("@id")
                )
                variants.append(
                    variant(
                        vid,
                        child.get("name"),
                        sku,
                        price,
                        unit,
                        _available(offer.get("availability")),
                    )
                )
                if len(variants) >= 100:
                    break
            if len(variants) >= 100:
                break
        return product(pid, handle, title, url, variants, more=len(variants) >= 100)

    def _og(self, m):
        unit = code(
            m.get("product:price:currency") or m.get("og:price:currency") or m.get("pricecurrency")
        )
        price = m.get("product:price:amount") or m.get("og:price:amount")
        if unit:
            self.currencies.add(unit)
        if not m.get("og:title") or not (
            m.get("og:type", "").lower() in ("product", "product.item") or price
        ):
            return
        url = page_url(self.origin, m.get("og:url")) or self.url
        handle = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        sku = m.get("product:retailer_item_id") or m.get("product:sku")
        stock = _available(m.get("product:availability") or m.get("og:availability"))
        v = variant(sku, m["og:title"], sku, price, unit, stock)
        if self.products:
            # Page-level facts cannot be assigned to an arbitrary size or color.
            if len(self.products) == 1 and len(self.products[0]["variants"]) == 1:
                p = self.products[0]
                item = p["variants"][0]
                if (
                    (v["sku"] and item["sku"] and v["sku"] != item["sku"])
                    or p["url"] != url
                    or (unit and item["currency"] and item["currency"] != unit)
                ):
                    return
                for k in ("variant_id", "sku", "currency", "price", "in_stock"):
                    if item[k] is None and v[k] is not None:
                        item[k] = v[k]
                        self.signals.add("opengraph")
                item["price"] = amount(item["price"], item["currency"])
            return
        self.products.append(
            product(sku or handle or m["og:title"], handle, m["og:title"], url, [v])
        )
        self.signals.add("opengraph")
