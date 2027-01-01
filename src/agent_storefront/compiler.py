"""Generate local files and dispatch the same operations over MCP."""

from __future__ import annotations

import json
from pathlib import Path

from .checkout import Till, validate_catalog
from .contracts import (
    build_acp_openapi,
    build_llms_txt,
    build_mcp_tools_manifest,
    build_ucp_manifest,
    checked_base,
)
from .example import BUILTIN_DEMO_CATALOG
from .rpc import ToolServer, validate

__all__ = ["BUILTIN_DEMO_CATALOG", "StorefrontRuntime", "compile_storefront_bundle"]

DEFAULT_API = "http://127.0.0.1:7430"


def compile_storefront_bundle(catalog, out_dir, api_base=None):
    validate_catalog(catalog)
    base = checked_base(api_base or DEFAULT_API)
    ucp = build_ucp_manifest(catalog, base)
    acp = build_acp_openapi(catalog, base)
    mcp = build_mcp_tools_manifest(catalog)
    llms = build_llms_txt(catalog, base)
    files = {
        ".well-known/ucp": ucp,
        ".well-known/mcp.json": mcp,
        "acp_openapi.json": acp,
        "catalog.json": catalog,
        "llms.txt": llms,
    }
    out_dir = Path(out_dir)
    (out_dir / ".well-known").mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        data = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        )
        (out_dir / name).write_text(data, encoding="utf-8")
    return {
        "ok": True,
        "sandbox": True,
        "store_name": catalog.get("store_name"),
        "api_base": base,
        "products_compiled": len(catalog["products"]),
        "variants_compiled": sum(len(p["variants"]) for p in catalog["products"]),
        "files": list(files),
        "ucp": ucp,
        "acp": acp,
        "mcp": mcp,
        "llms_txt": llms,
    }


class StorefrontRuntime(Till, ToolServer):
    instructions = "Local catalog and checkout sandbox. No real payments or merchant orders."

    def tools(self):
        return build_mcp_tools_manifest(self.catalog)["tools"]

    def get_ucp_manifest(self):
        return build_ucp_manifest(self.catalog, self.api_base)

    def invoke(self, tool, args):
        choices = {t["name"]: t["inputSchema"] for t in self.tools()}
        if not isinstance(tool, str) or tool not in choices:
            raise ValueError("Unknown tool")
        validate(args, choices[tool])
        return getattr(self, tool.removeprefix("store_"))(**args)
