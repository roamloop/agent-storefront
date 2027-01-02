"""Make origin-specific discovery assets, preserving live profiles and merchant control."""

from __future__ import annotations

import json
from pathlib import Path

from . import __version__
from .acp import VERSION
from .bridge import project
from .contracts import UCP, build_ucp_manifest
from .observations import UCP_PATH


def _json(data):
    return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _ld(shop):
    # A reusable site-wide fragment. Do not freeze live stock or prices into a static deployment.
    store = {
        "@context": "https://schema.org",
        "@type": "OnlineStore",
        "@id": shop.origin + "/#store",
        "name": shop.host.removeprefix("www."),
        "url": shop.origin + "/",
    }
    policies = {k: v for p in shop.pages for k, v in p.policies.items()}
    if "refund" in policies:
        store["hasMerchantReturnPolicy"] = {
            "@type": "MerchantReturnPolicy",
            "merchantReturnLink": policies["refund"],
        }
    encoded = _json(store).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return '<script type="application/ld+json">\n' + encoded + "</script>\n"


def generate(shop, target):
    out = Path(target)
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        raise ValueError("Use a new or empty deployment folder")
    origin = shop.origin
    d = shop.discovery
    documents = d.documents
    # Never suggest replacing an inaccessible, redirected or atypical existing profile.
    code = shop.http.receipts.get("ucp", {}).get("http_status")
    app = (
        code in (404, 410)
        and d.status.get("ucp") == f"HTTP {code} at {UCP_PATH}"
        and not shop.http.stop
        and bool(shop.source)
        and bool(project(shop.recent_products())["products"])
    )
    if "ucp" in documents:
        profile, ucp_mode = documents["ucp"], "preserved"
    elif app:
        profile, ucp_mode = build_ucp_manifest({}, origin), "catalog_service"
    else:
        profile = {
            "ucp": {"version": UCP, "services": {}, "capabilities": {}, "payment_handlers": {}}
        }
        ucp_mode = "empty"
    acp = documents.get("acp") or {
        "protocol": {"name": "acp", "version": VERSION, "supported_versions": [VERSION]},
        "api_base_url": origin,
        "transports": ["rest"],
        "capabilities": {"services": []},
    }
    llms = (
        f"# {shop.host}\n\n> Browse the merchant's public storefront and review purchases on its site.\n\n"
        f"## Shopping\n\n- [Store]({origin}/)\n"
        f"- [UCP discovery]({origin}/.well-known/ucp)\n"
        f"- [ACP service list]({origin}/.well-known/acp.json)\n"
    )
    links = {k: v for p in shop.pages for k, v in p.policies.items()}
    labels = {"refund": "Returns and refunds", "faq": "FAQ", "terms_of_service": "Terms of service"}
    for name, url in sorted(links.items()):
        label = labels.get(name, name.capitalize())
        llms += f"- [{label}]({url})\n"
    if app:
        llms += (
            f"\nSearch the catalog with a JSON POST to {origin}/ucp/catalog/search. "
            'Browse a sample with `{"query":""}`.\n'
        )
    robots = (
        "# Merge only the desired lines into each approved existing group in robots.txt.\n"
        "# Keep all other restrictions. Do not replace the file or start a broader group.\n"
        "Allow: /.well-known/ucp$\nAllow: /.well-known/acp.json$\nAllow: /llms.txt$\n"
    )
    if app:
        robots += "Allow: /ucp/catalog/search$\n"
    files = {
        ".well-known/ucp": _json(profile),
        ".well-known/acp.json": _json(acp),
        "llms.txt": llms,
        "jsonld-snippet.html": _ld(shop),
        "robots-ai-commerce.txt": robots,
    }
    if app:
        files["catalog_service.py"] = (
            '"""Expose only POST /ucp/catalog/search through your HTTPS reverse proxy."""\n\n'
            "from agent_storefront.bridge import CatalogApplication\n\n"
            f"application = CatalogApplication({(origin + shop.path)!r})\n"
        )
    note = {
        "preserved": "The store already declares UCP services. Keep its upstream profile and signing keys current. The included copy is a snapshot for comparison.",
        "catalog_service": (
            f"Install Agent Storefront {__version__} in your WSGI environment. Route only POST "
            "`/ucp/catalog/search` to `catalog_service:application` with the full path intact. "
            "Use a single worker with a request limit at the proxy. Test the route with "
            '`{"query":""}` and JSON content type before publishing the UCP profile. '
            "It offers free-text catalog search only. Cached reads expire after 120 seconds. "
            "A restricted response, rate limit or challenge stops further reads. Review the store policy before restarting."
        ),
        "empty": "A new catalog service could not be verified. The UCP document advertises no services. Hold deployment until the merchant confirms the original discovery files and routes.",
    }[ucp_mode]
    acp_note = (
        "Preserve the existing ACP service list and endpoint."
        if "acp" in documents
        else "The ACP file declares no services. Do not list checkout, cart, order or payment services until implemented. Confirm the REST base with the operator before enabling ACP."
    )
    files["DEPLOY.md"] = f"""# {shop.host} deployment

{note}

{acp_note}

1. Review against the merchant's current configuration. Preserve existing profiles on the origin, especially platform-managed files. Serve the reviewed `.well-known` files at the root over HTTPS as `application/json`.
2. Merge the shopping links into the existing `/llms.txt` or use the included file if there is none.
3. Merge the JSON-LD into the store template once. Replace the domain label with the official trading name. Bind product prices, stock and shipping to the merchant's own live product template.
4. Review the robots fragment with the operator. Keep existing rules for private paths and restricted crawlers.
5. Confirm the deployed documents by running `agent-storefront audit {origin} --json`. A published profile does not create an account, purchase, payment provider or sales channel.
"""
    out.mkdir(exist_ok=True, parents=True)
    (out / ".well-known").mkdir()
    for name, body in files.items():
        with (out / name).open("x", encoding="utf-8") as f:
            f.write(body)
    return {
        "files": list(files),
        "ucp": ucp_mode,
        "acp": "preserved" if "acp" in documents else "no_services",
        "llms": "merge" if "llms" in documents else "new",
    }
