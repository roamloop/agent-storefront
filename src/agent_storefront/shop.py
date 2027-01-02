"""Read-only adapter cascade for one mounted origin."""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import quote, urlencode, urlsplit

from .catalog import CatalogValueError, catalog_query
from .discovery import Discovery
from .markup import Page, policy_kinds, snippet
from .products import (
    amount,
    code,
    connection,
    filter_products,
    match_variants,
    numeric_id,
    obj,
    partial_shopify,
    seq,
    shopify,
    _ucp_has_more,
    ucp_products,
    unconfirmed,
    woo_variant,
    woocommerce,
)
from .transport import MAX_OFFER_AGE, Origin, split_store

VERSIONS = ("2026-10", "2026-07")
WOO = "/wp-json/wc/store/v1/products"
FIELDS = """id title handle onlineStoreUrl requiresSellingPlan
  variants(first: %d) {
    nodes { id title sku selectedOptions { value } availableForSale price { amount currencyCode } }
    pageInfo { hasNextPage }
  }"""


def graphql(query, detail, sample=False):
    fields = FIELDS % (100 if detail else 8 if sample else 16)
    if detail:
        by_id = numeric_id(detail, "Product")
        lookup = "id: $id" if by_id else "handle: $handle"
        var = "$id: ID!" if by_id else "$handle: String!"
        values = {"id": "gid://shopify/Product/" + by_id} if by_id else {"handle": detail}
        return "product", {
            "query": f"query Detail({var}) {{ product({lookup}) {{ {fields} }} }}",
            "variables": values,
        }
    if query:
        return "search", {
            "query": "query Find($q: String!) { search(first: 6, types: [PRODUCT], query: $q) "
            "{ nodes { ... on Product { " + fields + " } } } }",
            "variables": {"q": query},
        }
    return "products", {"query": "query Browse { products(first: 6) { nodes { " + fields + " } } }"}


@dataclass(frozen=True)
class _Observation:
    latest: float
    oldest: float
    product: dict
    platform: str


class Shop:
    def __init__(self, url, *, ttl=300, profile=None, timeout=10, read=None):
        self.origin, self.path = split_store(url)
        self.http = Origin(self.origin, ttl, timeout, read=read)
        self.host = self.http.host
        self.discovery = Discovery(self.http, profile)
        self.platform = "Unknown"
        self.source = None
        self.catalog_path = None
        self.pages = []
        self._known = OrderedDict()
        self._revoked = {}
        self._missing_graphql = {}
        self._catalog_reads = set()
        self._incomplete = False
        self._currency_hints = set()

    def _revoke(self, detail, observed):
        """A successful null detail invalidates older reads by either known alias."""
        key = detail.removeprefix("gid://shopify/Product/")
        aliases = {key}
        for pid, read in list(self._known.items()):
            product = read.product
            if read.platform != "Shopify" or key not in (pid, product["handle"]):
                continue
            if read.latest > observed:
                return  # A cached null predates an explicit positive observation.
            aliases.update((pid, product["handle"]))
            del self._known[pid]
        for alias in aliases:
            if alias:
                self._revoked[alias] = max(observed, self._revoked.get(alias, observed))

    def _remember(self, items):
        # Replaying a cache hit cannot refresh stock or displace a newer detail read.
        reads = [
            self.http.observed_at[k] for k in self._catalog_reads if k in self.http.observed_at
        ]
        if not reads or self.http.stop:
            return items
        observed = min(reads)
        # A cached response keeps its original timestamp. Even an older keyword
        # result replayed after removal must not repopulate the session.
        if self._revoked and self.platform == "Shopify":
            cutoff = time.monotonic() - min(self.http.ttl, MAX_OFFER_AGE)
            self._revoked = {k: t for k, t in self._revoked.items() if t > cutoff}
            items = [
                p
                for p in items
                if all(
                    observed > self._revoked.get(alias, -1)
                    for alias in (p["product_id"], p["handle"])
                )
            ]
        pending = {}
        for p in items:
            pid = p["product_id"] or p["handle"]
            if not pid:
                continue
            if pid in pending and p.get("incomplete"):
                # A conflicting page withdraws the whole ID. Keep both sets of
                # unconfirmed variants so replaying an older query cannot lose one.
                prior = pending[pid]
                p = {**prior, "variants": prior["variants"] + p["variants"]}
            pending[pid] = p
        for pid, p in pending.items():
            previous = self._known.get(pid)
            if previous and previous.latest > observed:
                continue
            oldest = observed
            same_product = previous is not None and previous.platform == self.platform
            if (
                same_product
                and previous.product.get("requires_selling_plan") is True
                and p.get("requires_selling_plan") is None
            ):
                # An omitted field cannot rescind an observed plan requirement.
                p = {
                    **p,
                    "requires_selling_plan": True,
                    "variants": [{**v, "checkout_link": False} for v in p["variants"]],
                }
            # A short query page can follow a detail read. Retain its still-fresh tail
            # only for an identical ID prefix. Never renew stock on the unseen options.
            if (
                same_product
                and previous.product.get("requires_selling_plan") == p.get("requires_selling_plan")
                and p["more_variants"]
                and not p.get("incomplete")
                and not previous.product.get("incomplete")
                and time.monotonic() - previous.oldest < min(self.http.ttl, MAX_OFFER_AGE)
            ):
                old, new = previous.product["variants"], p["variants"]
                if 0 < len(new) < len(old) and all(
                    a["variant_id"] and a["variant_id"] == b["variant_id"] for a, b in zip(new, old)
                ):
                    oldest = previous.oldest
                    p = {
                        **p,
                        "variants": new + old[len(new) :],
                        "more_variants": previous.product["more_variants"],
                    }
            self._known.pop(pid, None)
            self._known[pid] = _Observation(observed, oldest, p, self.platform)
            if len(self._known) > 100:
                self._known.popitem(last=False)
        return items

    def recent_products(self, *, platform=None):
        """Products still backed by fresh catalog evidence from this session."""
        now = time.monotonic()
        for read in self._known.values():
            if platform and read.platform != platform:
                continue
            if now - read.oldest < min(self.http.ttl or 300, MAX_OFFER_AGE):
                yield read.product

    def known_variant(self, vid):
        """Link provenance is bounded even with a long TTL. This never issues a checkout request."""
        now = time.monotonic()
        for read in reversed(self._known.values()):
            if now - read.oldest >= min(self.http.ttl or 300, MAX_OFFER_AGE):
                continue
            for v in read.product["variants"]:
                if v["variant_id"] == vid:
                    if (
                        read.product.get("incomplete")
                        or read.product.get("requires_selling_plan") is True
                    ):
                        return None
                    return v, read.platform
        return None

    def _page(self, path, label):
        for page in self.pages:
            if page.url == self.origin + path:
                return page
        doc = self.http.get(label, path)
        if doc.ok and doc.media in ("text/html", "application/xhtml+xml"):
            page = Page(doc.text, self.origin, self.origin + path)
            self.pages.append(page)
            return page
        return None

    def markup(self):
        # Only sample the supplied URL. In particular, never walk unrelated product links.
        self._page(self.path, "home" if self.path == "/" else "product_page")

    def _graphql(self, query, detail, sample):
        key, body = graphql(query, detail, sample)
        for version in VERSIONS:
            if self.http.stop:
                break
            path = f"/api/{version}/graphql.json"
            if time.monotonic() < self._missing_graphql.get(path, 0):
                continue
            label = "graphql_" + version
            doc = self.http.get(label, path, body, catalog=True)
            if doc.status in (404, 405, 410) and self.http.ttl:
                self._missing_graphql[path] = doc.received_at + self.http.ttl
            data = obj(doc.json(catalog=True))
            root = obj(data.get("data"))
            # HTTP 200 and hasNextPage=false do not establish field completeness.
            # Treat the entire errored page as uncertain, including missing nodes.
            self._incomplete = "data" in data and bool(data.get("errors"))
            if key in root or self._incomplete:
                field = root.get(key)
                if (
                    key == "product"
                    and field is None
                    and doc.ok
                    and doc.body_complete
                    and not data.get("errors")
                ):
                    self._revoke(detail, doc.received_at)
                nodes = [field] if key == "product" else connection(field)
                if self._incomplete:
                    known = self.recent_products(platform="Shopify")
                    parsed = partial_shopify(nodes, self.origin, known, detail)
                else:
                    parsed = shopify(nodes, self.origin)
                # A partial GraphQL result can still supply the currency for products.json.
                for p in nodes[:6]:
                    for row in connection(obj(p).get("variants"))[:16]:
                        currency = code(obj(obj(row).get("price")).get("currencyCode"))
                        if currency:
                            self._currency_hints.add(currency)
                no_match = (key == "product" and field is None) or (
                    key == "search" and any(obj(field).get(k) == [] for k in ("nodes", "edges"))
                )
                if parsed or self._incomplete or no_match:
                    self._catalog_reads.add(label)
                    self.platform = "Shopify"
                    actual = (
                        doc.api_version
                        if re.fullmatch(r"\d{4}-\d{2}", doc.api_version)
                        else version
                    )
                    self.source, self.catalog_path = "shopify_graphql_" + actual, path
                    return parsed
            if doc.error == "disallowed":
                break
        return None

    def _public_products(self, detail):
        path = "/products.json?limit=20"
        if detail and not numeric_id(detail, "Product") and re.fullmatch(r"[\w-]{1,130}", detail):
            path = "/products/" + quote(detail, safe="") + ".json"
        doc = self.http.get("products_json", path, catalog=True)
        data = obj(doc.json(catalog=True))
        raw = [data.get("product")] if data.get("product") else data.get("products")
        items = shopify(raw, self.origin, data.get("currency"))
        if seq(raw) and not items:
            # A nonempty feed with no usable identities is not an empty store.
            raise CatalogValueError("Unidentified products")
        if items:
            self.platform, self.source, self.catalog_path = "Shopify", "shopify_products_json", path
            self._catalog_reads.add("products_json")
            if any(not v["currency"] for p in items for v in p["variants"]):
                units = {v["currency"] for p in items for v in p["variants"] if v["currency"]}
                units |= self._currency_hints
                if not units:
                    self.markup()
                    units = {u for page in self.pages for u in page.currencies}
                if len(units) == 1:
                    unit = units.pop()
                    for p in items:
                        for v in p["variants"]:
                            if not v["currency"]:
                                v["currency"] = unit
                                v["price"] = amount(v["price"], unit)
        return items

    def _woo(self, query, detail):
        if detail and numeric_id(detail):
            path = WOO + "/" + detail
        else:
            args = {"slug": detail} if detail else {"search": query} if query else {}
            path = WOO + "?" + urlencode({**args, "per_page": 12})
        data = self.http.get("woo", path, catalog=True).json(catalog=True)
        items = woocommerce([data] if isinstance(data, dict) else data, self.origin)
        if not items and not (data == [] and query):
            return []
        self._catalog_reads.add("woo")
        self.platform, self.source, self.catalog_path = "WooCommerce", "woo_store_api", path
        # A variable parent has no purchasable ID. Read one bounded batch of its actual variations.
        missing = {
            v["variant_id"]: v
            for p in items
            if "any_in_stock" in p
            for v in p["variants"]
            if v["in_stock"] is None and v["variant_id"]
        }
        ids = list(missing)[: 40 if detail else 16]
        if ids:
            path = (
                WOO
                + "?"
                + urlencode({"type": "variation", "include": ",".join(ids), "per_page": len(ids)})
            )
            rows = self.http.get("woo_variations", path, catalog=True).json(catalog=True)
            if seq(rows):
                self._catalog_reads.add("woo_variations")
            for v in seq(rows):
                vid = numeric_id(obj(v).get("id"))
                if vid in ids and v.get("type") == "variation":
                    old = missing[vid]
                    old.update(woo_variant(v, old["title"]))
        return items

    def catalog(self, query="", *, detail=None, sample=False):
        query = catalog_query(query)
        self.source, self.catalog_path, self.pages = None, None, []
        self._catalog_reads.clear()
        self._incomplete = False
        self._currency_hints.clear()
        if self.http.stop:
            return []
        try:
            items = self._fetch_catalog(query, detail, sample)
        except CatalogValueError:
            # No trustworthy key to scope this failure. Require fresh evidence,
            # including for explicit links that were previously eligible.
            self._incomplete = True
            self._known.clear()
            return []
        if any(p.get("incomplete") for p in items):
            self._incomplete = True
            # A malformed product ID must also withdraw an earlier observation
            # of the same handle, even when an older query is replayed.
            known = {p["handle"]: p for p in self.recent_products(platform=self.platform)}
            items = [
                unconfirmed(known[p["handle"]])
                if not p["product_id"] and p["handle"] in known
                else p
                for p in items
            ]
        if detail:
            key = detail.removeprefix("gid://shopify/Product/")
            items = [p for p in items if key in (p["product_id"], p["handle"])]
        if self.http.stop:
            # Display any observations made before a partial response, without offering a stale link.
            for p in items:
                for v in p["variants"]:
                    v["checkout_link"] = False
            return items
        items = self._remember(items)
        if self._incomplete:
            return items  # Preserve each manual row instead of substituting one cached record.
        # A recently refreshed offer may supersede an older cached query response.
        latest = {p["product_id"] or p["handle"]: p for p in self.recent_products()}
        return [latest.get(p["product_id"] or p["handle"], p) for p in items]

    def _fetch_catalog(self, query, detail, sample):
        d = self.discovery
        d.document("ucp")
        if d.shopify:
            self.platform = "Shopify"
        if self.http.stop:
            return []
        if detail:
            pid = numeric_id(detail, "Product")
            native_id = "gid://shopify/Product/" + pid if pid and d.shopify else detail
            result = obj(d.native("get_product", {"catalog": {"id": native_id}}))
            if result.get("product"):
                result = {"products": [result["product"]]}
        else:
            result = d.native(
                "search_catalog", {"catalog": {"query": query, "pagination": {"limit": 6}}}
            )
        items = ucp_products(result, self.origin, d.shopify)
        more_ucp = not detail and _ucp_has_more(result, len(seq(obj(result).get("products"))))
        if more_ucp:
            self._incomplete = True
        if items or more_ucp:
            self._catalog_reads.add("ucp_get_product" if detail else "ucp_search_catalog")
            self.source, self.catalog_path = "ucp_mcp", "/api/ucp/mcp"
            self.platform = "Shopify" if d.shopify else "UCP"
        else:
            items = self._graphql(query, detail, sample)
        if items is None and not self.http.stop:
            d.tools()
            items = self._public_products(detail)
            if not items and not self.http.stop:
                items = self._woo(query, detail)
                if not items and not self.source and not self.http.stop:
                    self.markup()
                    items = [p for page in self.pages for p in page.products]
                    if items:
                        self._catalog_reads.add("home" if self.path == "/" else "product_page")
                        schema = any(
                            page.signals.intersection({"product", "offer"}) for page in self.pages
                        )
                        self.platform = "Schema.org" if schema else "Open Graph"
                        self.source = "json_ld" if schema else "open_graph"
                        self.catalog_path = urlsplit(
                            next(p.url for p in self.pages if p.products)
                        ).path
        return items or []

    def search(self, query="", max_price=None, in_stock_only=False):
        # Catalog and detail caches must retain complete products. Only narrow a fresh view.
        catalog = self.catalog(query)
        observed = ()
        if self.source and self.http.ttl and not self.http.stop and not self._incomplete:
            observed = self.recent_products(platform=self.platform)
        suggestions = []
        items = match_variants(catalog, query, observed=observed, suggestions=suggestions)
        incomplete = self._incomplete or any(p.get("incomplete") for p in items)
        if incomplete:
            items = [{**p, "matched_by": "manual"} for p in items]
        selected = filter_products(items, max_price, in_stock_only)
        missing = self.http.access if self.http.access != "public" else "catalog-unconfirmed"
        status = "incomplete" if incomplete else "ok" if self.source else missing
        return {
            "store": self.host,
            "platform": self.platform,
            "source": self.source,
            "status": self.http.stop or status,
            **self.http.limitations(),
            "count": len(selected),
            "products": selected,
            **({"suggestions": suggestions} if suggestions and not items else {}),
        }

    def variants(self, key):
        if self.http.stop:
            raise ValueError(self.http.stop)
        for read in reversed(self._known.values()):
            p = read.product
            if (
                time.monotonic() - read.oldest < min(self.http.ttl, MAX_OFFER_AGE)
                and not p.get("incomplete")
                and not p["more_variants"]
                and p["variants"]
                and key in (p["product_id"], p["handle"])
                and not ("any_in_stock" in p and any(v["in_stock"] is None for v in p["variants"]))
            ):
                return {"store": self.host, **p}
        items = self.catalog(detail=key)
        if not items:
            raise ValueError(
                self.http.stop or "Product not found in this shop. Try a handle from store_search."
            )
        return {"store": self.host, **items[0]}

    def ask(self, question):
        self.discovery.document("ucp")
        source, answers = self.discovery.policy(question)
        if not answers and not self.http.stop:
            self.pages = []
            self.markup()
            kinds = policy_kinds(question)
            for page in self.pages:
                for k, facts in (("refund", page.returns), ("shipping", page.shipping)):
                    if k in kinds and facts:
                        answers.append({"topic": k, "facts": facts[:3], "url": page.url})
                        source = "schema_org"
                for q, a in page.faq:
                    if set(kinds).intersection(policy_kinds(q)) or (
                        not kinds
                        and set(re.findall(r"\w{5,}", question.lower())).intersection(
                            q.lower().split()
                        )
                    ):
                        answers.append(
                            {"topic": q, "excerpt": snippet(a, question), "url": page.url}
                        )
                        source = "schema_org"
            links = {k: url for page in self.pages for k, url in page.policies.items()}
            key = next((k for k in [*kinds, "faq"] if k in links), None)
            if not answers and key:
                page = self._page(urlsplit(links[key]).path, "policy_page")
                if page:
                    paras = [p for p in page.paragraphs if set(kinds).intersection(policy_kinds(p))]
                    if paras:
                        answers.append(
                            {
                                "topic": key,
                                "excerpt": snippet(" ".join(paras), question),
                                "url": page.url,
                            }
                        )
                        source = "merchant_page"
                    else:
                        answers.append({"topic": key, "url": page.url})
                        source = "merchant_link"
        return {
            "store": self.host,
            "source": source,
            "answers": answers[:3],
            "status": self.http.stop
            or ("link_only" if source == "merchant_link" else "ok" if answers else "unanswered"),
        }

    def link(self, quantities, discount_code=None, country=None):
        if self.http.stop or not quantities:
            raise ValueError("No current public catalog evidence for checkout")
        if len(quantities) > 20 or any(
            type(n) is not int or not 1 <= n <= 99 for n in quantities.values()
        ):
            raise ValueError("Supply 1–20 variants and 1–99 units per variant")
        if country is not None and not re.fullmatch("[A-Za-z]{2}", country):
            raise ValueError("Provide a two-letter country code")
        if discount_code is not None and not re.fullmatch("[A-Za-z0-9_.-]{1,64}", discount_code):
            raise ValueError("Unsupported discount code format")
        platforms = set()
        for vid in quantities:
            known = self.known_variant(vid)
            if not known or not known[0]["checkout_link"] or not numeric_id(vid):
                raise ValueError(
                    "Select a current, in-stock checkout variant from store_search or store_get_variants"
                )
            platforms.add(known[1])
        if platforms == {"Shopify"}:
            native = self.discovery.buy
            path = "/buy/" if native else "/cart/"
            path += ",".join(f"{vid}:{n}" for vid, n in quantities.items())
            args = {}
            if discount_code:
                args["discounts/codes/0" if native else "discount"] = discount_code
            if country:
                args["context/address_country" if native else "country"] = country.upper()
            suffix = "?" + urlencode(args, safe="/", quote_via=quote) if args else ""
            link = self.origin + path + suffix
        elif platforms == {"WooCommerce"}:
            if len(quantities) != 1 or discount_code or country:
                raise ValueError(
                    "A WooCommerce permalink supports one variant and quantity. Apply codes at the store."
                )
            vid, qty = next(iter(quantities.items()))
            link = self.origin + "/?" + urlencode({"add-to-cart": vid, "quantity": qty})
        else:
            raise ValueError("This catalog has no supported direct cart link")
        return {
            "store": self.host,
            "checkout_url": link,
            "opened": False,
            "order_created": False,
            "next_step": "Open in a browser to review availability, prices and delivery at the store.",
        }
