"""Generate local files and dispatch the same operations over MCP."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import __version__
from .checkout import Till, validate_catalog
from .contracts import (
    build_acp_openapi,
    build_llms_txt,
    build_mcp_tools_manifest,
    build_ucp_manifest,
    checked_base,
)
from .example import BUILTIN_DEMO_CATALOG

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


def _validate(value, schema):
    """Runtime check for the small JSON Schema subset emitted by our own tools."""
    kind = schema.get("type")
    if kind == "object":
        allowed = schema["properties"]
        if (
            not isinstance(value, dict)
            or set(value) - allowed.keys()
            or set(schema["required"]) - value.keys()
        ):
            raise ValueError("Check the required fields. Unexpected fields are refused.")
        for k, v in value.items():
            _validate(v, allowed[k])
    elif kind == "array":
        if (
            not isinstance(value, list)
            or not schema["minItems"] <= len(value) <= schema["maxItems"]
        ):
            raise ValueError("Invalid item count")
        for item in value:
            _validate(item, schema["items"])
    elif kind == "integer":
        if (
            type(value) is not int
            or value < schema["minimum"]
            or value > schema.get("maximum", 2**53 - 1)
        ):
            raise ValueError("Expected an in-range integer")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError("Expected true or false")
    elif kind == "string":
        if (
            not isinstance(value, str)
            or len(value) < schema.get("minLength", 0)
            or len(value) > schema.get("maxLength", 200)
            or ("enum" in schema and value not in schema["enum"])
            or ("pattern" in schema and not re.fullmatch(schema["pattern"], value))
        ):
            raise ValueError("Unexpected text or invalid test grant")
    else:
        raise ValueError("Unsupported field type")


class StorefrontRuntime(Till):
    def get_ucp_manifest(self):
        return build_ucp_manifest(self.catalog, self.api_base)

    def invoke(self, tool, args):
        choices = {
            t["name"]: t["inputSchema"] for t in build_mcp_tools_manifest(self.catalog)["tools"]
        }
        if not isinstance(tool, str) or tool not in choices:
            raise ValueError("Unknown tool")
        _validate(args, choices[tool])
        return getattr(self, tool.removeprefix("store_"))(**args)

    def handle_mcp(self, req):
        rid = req.get("id") if isinstance(req, dict) else None

        def error(code, msg):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}}

        if (
            not isinstance(req, dict)
            or req.get("jsonrpc") != "2.0"
            or not isinstance(req.get("method"), str)
        ):
            return error(-32600, "Invalid Request")
        method = req["method"]
        if "id" not in req:
            return None
        if type(rid) not in (int, str):
            rid = None
            return error(-32600, "Invalid id")
        params = req.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Expected parameters")
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = (
                requested
                if requested in ("2025-03-26", "2025-06-18", "2025-11-25")
                else "2025-11-25"
            )
            result = {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agent-storefront", "version": __version__},
                "instructions": "Local catalog and checkout sandbox. No real payments or merchant orders.",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": build_mcp_tools_manifest(self.catalog)["tools"]}
        elif method == "tools/call":
            try:
                data = self.invoke(params.get("name"), params.get("arguments", {}))
                result = {
                    "structuredContent": data,
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(data, ensure_ascii=False, allow_nan=False),
                        }
                    ],
                    "isError": False,
                }
            except (ValueError, KeyError, TypeError) as exc:
                msg = str(exc) if type(exc) is ValueError else "Check the catalog or arguments"
                result = {"content": [{"type": "text", "text": msg}], "isError": True}
        else:
            return error(-32601, "Method not found")
        return {"jsonrpc": "2.0", "id": rid, "result": result}
