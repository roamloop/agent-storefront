"""Inline only the selected catalog and aggregate field evidence in the offline shop."""

from __future__ import annotations

import json
from importlib.resources import files

from .catalog import CURRENCIES
from .checkout import PROMO_BP, SHIPPING, TAX_BP, validate_catalog
from .contracts import build_acp_openapi, build_mcp_tools_manifest, build_ucp_manifest


def render_studio(catalog, served=False, base="http://127.0.0.1:7430"):
    validate_catalog(catalog)
    package = files("agent_storefront")
    template = package.joinpath("studio.html").read_text(encoding="utf-8")
    run = json.loads(package.joinpath("field.json").read_text(encoding="utf-8"))
    payload = {
        "catalog": catalog,
        "field": run,
        "served": served,
        "currency": sorted(CURRENCIES),
        "terms": {"promo": PROMO_BP, "shipping": SHIPPING, "tax": TAX_BP},
        "ucp": build_ucp_manifest(catalog, base),
        "tools": build_mcp_tools_manifest(catalog),
        "checkout": build_acp_openapi(catalog, base),
    }
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return template.replace(
        "__RUNTIME__", text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )
