"""Read a shop's public machine-readable documents. Never call merchant tools."""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import ipaddress
import json
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field

from . import USER_AGENT
from .catalog import (
    CatalogCurrencyError,
    catalog_json,
    load_catalog_file,
    parse_catalog_csv,
    parse_catalog_records,
    parse_jsonld_products,
    parse_shopify_products_json,
    variant_currency,
)
from .observations import ACCESS_RESULTS, access_result, receipt_outcome

__all__ = [
    "load_catalog_file",
    "normalize_store_url",
    "parse_catalog_csv",
    "parse_catalog_records",
    "parse_jsonld_products",
    "parse_shopify_products_json",
    "scan_live_store",
]
DOCS = (
    ("ucp", "/.well-known/ucp"),
    ("acp", "/.well-known/acp.json"),
    ("mcp_index", "/.well-known/mcp.json"),
    ("llms", "/llms.txt"),
)
LIMIT = 1_500_000


def normalize_store_url(raw: str) -> str:
    if (
        not isinstance(raw, str)
        or not raw.strip()
        or any(c.isspace() or ord(c) < 32 for c in raw.strip())
    ):
        raise ValueError("Provide an HTTPS shop origin, without credentials")
    url = raw.strip()
    parts = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.port not in (None, 443)
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or len(host) > 253
        or not re.fullmatch(r"(?i)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
        or host.endswith((".local", ".internal", ".localhost", ".lan", ".home", ".arpa"))
    ):
        raise ValueError("Provide a public HTTPS shop origin only")
    return "https://" + host


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass
class Document:
    status: int | None
    elapsed_ms: int = 0
    media: str = ""
    error: str = ""
    body: bytes = field(default=b"", repr=False)

    @property
    def text(self):
        return self.body.decode("utf-8-sig", "replace")

    def record(self, path, match):
        d = {
            "path": path,
            "http_status": self.status,
            "ms": self.elapsed_ms,
            "media": self.media,
            "outcome": receipt_outcome(
                self.status, self.error or ("matched" if match else "other_content")
            ),
        }
        if self.body:
            d.update(size=len(self.body), sha256=hashlib.sha256(self.body).hexdigest())
        return d


def _http_get(url, timeout_s):
    started = time.monotonic()

    def result(status, **kwargs):
        return Document(status, round((time.monotonic() - started) * 1000), **kwargs)

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
            "Accept": "application/json, text/markdown, text/plain, text/html;q=0.5",
        },
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout_s) as resp:
            media = resp.headers.get_content_type()
            if resp.status != 200:
                return result(resp.status, error="not_200", media=media)
            data = bytearray()
            while len(data) <= LIMIT:
                if time.monotonic() - started > timeout_s:
                    return result(200, media=media, error="timeout")
                chunk = resp.read1(min(65536, LIMIT + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > LIMIT:
                return result(200, media=media, error="size_limit")
            enc = resp.headers.get("Content-Encoding", "identity").lower()
            if enc not in ("", "identity"):
                return result(200, media=media, error="encoded_response")
            head = bytes(data[:8000]).lower()
            if b"captcha" in head or b"cf-chl-" in head or b"just a moment..." in head:
                return result(200, media=media, error="challenge response")
            return result(200, media=media, body=bytes(data))
    except urllib.error.HTTPError as exc:
        with exc:
            why = (
                "redirect"
                if 300 <= exc.code < 400
                else "not_found"
                if exc.code in (404, 410)
                else access_result(exc.code) or "http_error"
            )
            return result(
                exc.code, media=exc.headers.get_content_type() if exc.headers else "", error=why
            )
    except (TimeoutError, OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        return result(
            None,
            error="timeout"
            if isinstance(getattr(exc, "reason", exc), TimeoutError)
            else "unavailable",
        )


def _json(doc, *, catalog=False):
    if (
        doc.status != 200
        or doc.error
        or not (doc.media == "application/json" or doc.media.endswith("+json"))
    ):
        return {}
    try:
        obj = catalog_json(doc.text) if catalog else json.loads(doc.text)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _date(s):
    try:
        return isinstance(s, str) and len(s) == 10 and dt.date.fromisoformat(s).isoformat() == s
    except ValueError:
        return False


def _transports(profile):
    """Read declarations only. Both legacy and map-of-arrays UCP profiles occur."""
    meta = profile.get("ucp")
    if not isinstance(meta, dict) or not _date(meta.get("version")):
        return []
    services = meta.get("services")
    if not isinstance(services, dict):
        return []
    result = []
    shop = services.get("dev.ucp.shopping")
    if isinstance(shop, dict):
        for key in ("rest", "mcp", "a2a", "embedded"):
            entry = shop.get(key)
            if isinstance(entry, dict) and str(entry.get("endpoint", "")).startswith("https://"):
                result.append(key)
    elif isinstance(shop, list):
        for entry in shop:
            if (
                isinstance(entry, dict)
                and entry.get("transport") in ("rest", "mcp", "a2a", "embedded")
                and str(entry.get("endpoint", "")).startswith("https://")
            ):
                result.append(entry["transport"])
    return sorted(set(result))


def _acp(d):
    p, c = d.get("protocol"), d.get("capabilities")
    return (
        isinstance(p, dict)
        and p.get("name") == "acp"
        and _date(p.get("version"))
        and isinstance(p.get("supported_versions"), list)
        and p["version"] in p["supported_versions"]
        and str(d.get("api_base_url", "")).startswith("https://")
        and isinstance(d.get("transports"), list)
        and bool(d["transports"])
        and isinstance(c, dict)
        and isinstance(c.get("services"), list)
        and "checkout" in c["services"]
    )


def _matched(key, doc):
    d = _json(doc)
    if key == "ucp":
        return bool(_transports(d))
    if key == "acp":
        return _acp(d)
    if key == "mcp_index":
        return isinstance(d.get("tools"), list) and any(
            isinstance(tool, dict)
            and tool.get("name")
            and isinstance(tool.get("inputSchema"), dict)
            for tool in d["tools"]
        )
    return bool(
        doc.status == 200
        and not doc.error
        and doc.media in ("text/markdown", "text/plain", "text/x-markdown")
        and re.search(r"^#\s+\S", doc.text.lstrip())
        and "<html" not in doc.text[:512].lower()
    )


def _public(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return bool(addresses) and all(ipaddress.ip_address(a[4][0]).is_global for a in addresses)


def _robots(doc):
    if doc.status in (404, 410):
        return None, 1
    if doc.status != 200 or doc.error or doc.media != "text/plain":
        return False, 1
    parser = urllib.robotparser.RobotFileParser()
    rules = doc.text.splitlines()
    parser.parse(rules)
    wait = max(1, parser.crawl_delay(USER_AGENT) or 0)
    rate = parser.request_rate(USER_AGENT)
    if rate:
        wait = max(wait, rate.seconds / max(1, rate.requests))
    # robotparser before 3.14 does not expand asterisk paths. Respect these too.
    patterns = []
    group = []
    directives = False
    for line in rules:
        name, _, value = line.split("#")[0].partition(":")
        value = value.strip()
        key = name.strip().lower()
        if key == "user-agent":
            if directives:
                group.clear()
            directives = False
            group.append(value.lower())
        elif key in ("disallow", "allow"):
            directives = True
            if (
                key == "disallow"
                and value
                and ("*" in group or any(s and s in USER_AGENT.lower() for s in group))
            ):
                # Conservative subset: do not rely on a shorter disallow being overridden.
                patterns.append(
                    "^"
                    + ".*".join(re.escape(x) for x in value.rstrip("$").split("*"))
                    + ("$" if value.endswith("$") else "")
                )
    return (
        lambda url, path: (
            parser.can_fetch(USER_AGENT, url) and not any(re.match(p, path) for p in patterns)
        )
    ), wait


def scan_live_store(raw_url, timeout_s=6.0, max_products=5, *, summary_only=False):
    """Read the same finite list for each shop. Do not crawl links or follow redirects."""
    origin = normalize_store_url(raw_url)
    if (
        type(timeout_s) not in (int, float)
        or not math.isfinite(timeout_s)
        or not 0 < timeout_s <= 30
    ):
        raise ValueError("timeout must be in (0,30] seconds")
    if type(max_products) is not int or not 1 <= max_products <= 25:
        raise ValueError("max_products must be an integer in [1,25]")
    host = urllib.parse.urlsplit(origin).hostname
    started = time.monotonic()
    timestamp = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    try:
        public = _public(host)
    except OSError:
        public = None
    if public is False:
        raise ValueError("Non-public origin")
    robots = (
        _http_get(origin + "/robots.txt", timeout_s)
        if public
        else Document(None, error="unavailable")
    )
    can_read, wait = _robots(robots)
    report = {
        "store_name": host,
        "base_url": origin,
        "scanned_at_utc": timestamp,
        "user_agent": USER_AGENT,
        "robots": robots.record("/robots.txt", can_read is not False),
        "documents": {},
        "source_type": "none",
    }
    stop = "robots_unconfirmed" if can_read is False else "crawl_delay" if wait > 6 else None

    def read(path):
        nonlocal stop
        if stop:
            return Document(None, error=stop)
        if can_read and not can_read(origin + path, path):
            return Document(None, error="disallowed")
        time.sleep(wait)
        doc = _http_get(origin + path, timeout_s)
        if (
            access_result(doc.status)
            or doc.error in (*ACCESS_RESULTS, "timeout", "unavailable")
            or doc.status
            in (
                502,
                503,
                504,
            )
        ):
            stop = "stopped"
        return doc

    transports: list[str] = []
    for key, path in DOCS:
        doc = read(path)
        report["documents"][key] = doc.record(path, _matched(key, doc))
        if key == "ucp":
            transports = _transports(_json(doc))
            report["ucp_transports"] = transports
            if report["ucp_transports"]:
                report["ucp_version"] = _json(doc)["ucp"]["version"]
    cat_path = f"/products.json?limit={max_products}"
    catalog = read(cat_path)
    products = parse_shopify_products_json(
        _json(catalog, catalog=True), origin, strict=True
    )[:max_products]
    report["documents"]["products"] = catalog.record(cat_path, bool(products))
    if products:
        report["source_type"] = "shopify_products_json"
    else:
        home = read("/")
        if not home.error and home.media == "text/html":
            try:
                products = parse_jsonld_products(home.text, origin)[:max_products]
            except CatalogCurrencyError:
                raise
            except (ValueError, RecursionError):
                products = []
        report["documents"]["home"] = home.record("/", bool(products))
        if products:
            report["source_type"] = "schema_org_jsonld"
    variants = [v for p in products for v in p["variants"]]
    matches = {k: v["outcome"] == "matched" for k, v in report["documents"].items()}
    # A point is a document signal. A single response describes only the sampled path.
    inventory = sum(
        type(v.get("in_stock")) is bool and v.get("price_cents") is not None for v in variants
    )
    priced = sum(
        v["in_stock"] is True and v["currency"] is not None and v["price_cents"] is not None
        for v in variants
    )
    mcp = matches["mcp_index"] or "mcp" in transports
    evidence = {
        "ucp": matches["ucp"],
        "acp_draft": matches["acp"],
        "mcp": mcp,
        "catalog": bool(products),
        "llms": matches["llms"],
        "inventory": bool(inventory),
    }
    weights = {"ucp": 30, "acp_draft": 25, "mcp": 20, "catalog": 15, "llms": 5, "inventory": 5}
    report.update(
        live_probe=True,
        products_found=len(products),
        variants_found=len(variants),
        stock_and_price=inventory,
        priced_available_with_currency=priced,
        currency=variant_currency(products),
        evidence=evidence,
        weights=weights,
        confirmed_points=sum(weights[k] for k in evidence if evidence[k]),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )
    if not summary_only:
        report["products"] = products
    return report
