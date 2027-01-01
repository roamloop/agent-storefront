"""Shared JSON-RPC envelope for disjoint local and live tool sets."""

from __future__ import annotations

import json
import math
import re
import sys

from . import __version__


def validate(value, schema):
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
            validate(v, allowed[k])
    elif kind == "array":
        if (
            not isinstance(value, list)
            or not schema["minItems"] <= len(value) <= schema["maxItems"]
        ):
            raise ValueError("Invalid item count")
        for item in value:
            validate(item, schema["items"])
    elif kind == "number":
        if type(value) not in (int, float) or not 0 <= value <= 10**15 or not math.isfinite(value):
            raise ValueError("Expected a finite non-negative price in major currency units")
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
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
            or len(value) < schema.get("minLength", 0)
            or len(value) > schema.get("maxLength", 200)
            or ("enum" in schema and value not in schema["enum"])
            or ("pattern" in schema and not re.fullmatch(schema["pattern"], value))
        ):
            raise ValueError("Check the text, length or format of this argument")
    else:
        raise ValueError("Unsupported field type")


class ToolServer:
    instructions: str

    def tools(self):
        raise NotImplementedError

    def invoke(self, tool, args):
        raise NotImplementedError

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
                "instructions": self.instructions,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.tools()}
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
            except (ValueError, KeyError, TypeError, RecursionError, OSError) as exc:
                msg = str(exc) if type(exc) is ValueError else "Check the catalog or arguments"
                result = {"content": [{"type": "text", "text": msg}], "isError": True}
        else:
            return error(-32601, "Method not found")
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def stdio(runtime):
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            resp = runtime.handle_mcp(req)
        except (ValueError, RecursionError):
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        if resp is not None:
            print(json.dumps(resp, allow_nan=False), flush=True)
    return 0
