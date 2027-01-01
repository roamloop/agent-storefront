"""Receipt-backed scoring, shared by the CLI and the dated brand index."""

from __future__ import annotations

from .discovery import POLICY
from .observations import annotate, describe_status, describe_ucp
from .products import obj
from .shop import Shop
from .transport import utc

AI_AGENTS = ("OAI-SearchBot", "ClaudeBot", "PerplexityBot")
DIMENSIONS = {
    "protocol": ("Protocol discovery", 25),
    "catalog": ("Live catalog, currency and stock", 25),
    "robots": ("AI bot access", 15),
    "schema": ("Structured product and policy data", 15),
    "policy": ("Policy and FAQ access", 10),
    "handoff": ("Direct checkout handoff", 10),
}
WEIGHTS = {
    "protocol": {"ucp": 10, "acp": 5, "mcp": 7, "llms": 3},
    "catalog": {"product": 5, "variant_id": 4, "price": 4, "currency": 4, "in_stock": 4, "sku": 4},
    "robots": dict.fromkeys(AI_AGENTS, 5),
    "schema": {"product": 5, "offer": 4, "returns": 3, "shipping": 3},
    "policy": {"policy_query_or_faq": 5, "policy_detail": 5},
    "handoff": {"permalink": 10},
}


def _scores(shop, items):
    d, http = shop.discovery, shop.http
    signals = {s for page in shop.pages for s in page.signals}
    variants = [v for p in items for v in p["variants"]]
    core = {"product": 5 if any(p["product_id"] and p["title"] for p in items) else 0}
    for key in ("variant_id", "price", "currency", "in_stock", "sku"):
        known = sum(v[key] is not None and v[key] != "" for v in variants)
        core[key] = 4 * known // len(variants) if variants else 0
    facts = {
        "ucp": bool(d.transports),
        "acp": bool(obj(obj(d.documents.get("acp")).get("capabilities")).get("services")),
        "mcp": "mcp" in d.transports or "mcp_index" in d.documents or bool(d.public_tools),
        "llms": "llms" in d.documents,
    }
    query = "query" in obj(obj(d.public_tools.get(POLICY)).get("properties"))
    query |= "ask_business" in d.ucp_tools or "faq" in signals
    detail = "returns" in signals or "shipping" in signals
    can_link = False
    for v in variants:
        if v["checkout_link"] and v["currency"] and v["price"] is not None:
            try:
                shop.link({v["variant_id"]: 1})
            except ValueError:
                continue
            can_link = True
            break
    # A correct robots.txt 404/410 means there are no published restrictions.
    permitted = {
        a: bool(
            http.rules
            and http.rules.allows("/", a)
            and shop.catalog_path
            and http.rules.allows(shop.catalog_path, a)
        )
        for a in AI_AGENTS
    }
    yes = {
        "protocol": facts,
        "robots": permitted,
        "schema": {k: k in signals for k in WEIGHTS["schema"]},
        "policy": {"policy_query_or_faq": query, "policy_detail": query or detail},
        "handoff": {"permalink": can_link},
    }
    checks = {"catalog": core}
    for key, flags in yes.items():
        checks[key] = {name: weight if flags[name] else 0 for name, weight in WEIGHTS[key].items()}
    return {key: checks[key] for key in WEIGHTS}


def audit(shop):
    """Measure a finite sample. Keep separate evidence for each requested path."""
    start = utc()
    shop.http.delay = max(2.0, shop.http.delay)
    products = shop.catalog(sample=True)
    http, d = shop.http, shop.discovery
    if not http.stop:
        if "policy_mcp" not in d.status:
            d.tools()
        if not shop.pages:
            shop.markup()
        if "mcp" in d.transports:
            d.tools(native=True)
        for key in ("acp", "mcp_index", "llms"):
            if not http.stop:
                d.document(key)
    points = _scores(shop, products)
    breakdown = {k: sum(v.values()) for k, v in points.items()}
    status = http.stop or "measured"
    if not http.stop:
        if any(r["outcome"] == "disallowed" for r in http.receipts.values()):
            status = "robots-restricted"
        elif not products or d.status.get("ucp") in (
            "redirect",
            "size_limit",
            "encoded_response",
            "http_error",
        ):
            status = "partial"
    ucp_status = d.status.get("ucp", "unobserved")
    if ucp_status == "stopped":
        ucp_status = "unobserved"
    return annotate(
        {
            "domain": shop.host,
            "started_utc": start,
            "observed_utc": utc(),
            "platform": shop.platform,
            "catalog_adapter": shop.source,
            "status": status,
            "ucp_status": ucp_status,
            "score": sum(breakdown.values()) if status == "measured" else None,
            "confirmed_points": sum(breakdown.values()),
            "dimensions": breakdown,
            "checks": points,
            "receipts": dict(http.receipts),
        }
    )


def audit_url(raw, timeout=10):
    return audit(Shop(raw, timeout=timeout))


def describe(result):
    score = result["score"]
    outcome = f"{score}/100" if score is not None else f"Unranked · {describe_status(result)}"
    lines = [
        f"{result['domain']}  ·  {result['platform']}  ·  {outcome}",
        f"UCP {describe_ucp(result)}  ·  {result['observed_utc']}",
        "",
    ]
    for key, (label, maximum) in DIMENSIONS.items():
        lines.append(f"  {label:<38} {result['dimensions'][key]:>2} / {maximum:>2}")
    if score is None:
        lines.append("\nPartial evidence only. Unobserved signals are unknown.")
    for k, r in result["receipts"].items():
        if r["outcome"] not in ("ok", "HTTP 404", "HTTP 410"):
            lines.append(f"  {k}  {r['http_status'] or '—'}  {r['outcome']}")
    return "\n".join(lines)
