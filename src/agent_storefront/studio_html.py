"""Inline only the selected catalog and aggregate field evidence in the offline shop."""

from __future__ import annotations

import json
from html import escape
from importlib.resources import files

from . import __version__
from .catalog import CURRENCIES, FLAG_TEXT, ID_FIELDS, QUERY_LIMIT, SLUG_BREAK
from .checkout import PROMO_BP, SHIPPING, TAX_BP, Till, validate_catalog
from .contracts import build_acp_openapi, build_mcp_tools_manifest, build_ucp_manifest
from .products import OPTION_ALIASES, OPTION_STATE_LIMIT


def render_studio(catalog, served=False, base="http://127.0.0.1:7430"):
    validate_catalog(catalog)
    package = files("agent_storefront")
    template = package.joinpath("studio.html").read_text(encoding="utf-8")
    run = json.loads(package.joinpath("field.json").read_text(encoding="utf-8"))
    payload = {
        "catalog": catalog,
        "field": run,
        "served": served,
        "queryLimit": QUERY_LIMIT,
        "idFields": ID_FIELDS,
        "flagText": FLAG_TEXT,
        "slugBreak": SLUG_BREAK,
        "optionAliases": OPTION_ALIASES,
        "optionStateLimit": OPTION_STATE_LIMIT,
        "currency": sorted(CURRENCIES),
        "terms": {"promo": PROMO_BP, "shipping": SHIPPING, "tax": TAX_BP},
        "ucp": build_ucp_manifest(catalog, base),
        "tools": build_mcp_tools_manifest(catalog),
        "checkout": build_acp_openapi(catalog, base),
    }
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return template.replace("__VERSION__", __version__).replace(
        "__RUNTIME__", text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )


def render_explorer():
    """One offline HTML file. Reuse the CSV editor with isolated styles and state."""
    from .example import BUILTIN_DEMO_CATALOG

    package = files("agent_storefront")
    template = package.joinpath("explorer.html").read_text(encoding="utf-8")
    snapshot = package.joinpath("snapshot.json").read_text(encoding="utf-8")
    css = package.joinpath("sandbox.css").read_text(encoding="utf-8")
    sandbox = render_studio(BUILTIN_DEMO_CATALOG).replace("</style>", "\n" + css + "\n</style>", 1)
    sandbox = sandbox.replace("<body>", '<body class="embedded">', 1)
    # Derive the illustrated receipt from the same quote rules as the local MCP tools.
    quote = Till().create_checkout(
        [{"variant_id": "so101-12v-eu", "quantity": 2}],
        shipping_tier="express",
        promo_code="AGENT10",
    )
    template = template.replace("__VERSION__", __version__)
    template = template.replace("__SKU__", escape(quote["line_items"][0]["sku"]))
    template = template.replace("__TOTALS__", json.dumps(quote["totals"]))
    return template.replace("__INDEX__", snapshot.replace("<", "\\u003c")).replace(
        "__SANDBOX__", json.dumps(sandbox, ensure_ascii=False).replace("<", "\\u003c")
    )
