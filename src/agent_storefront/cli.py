"""Clean CLI for Agent-Storefront (`agent-storefront scan | compile | serve | mcp | export-ui`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .compiler import BUILTIN_DEMO_CATALOG, StorefrontRuntime, compile_storefront_bundle
from .scanner import load_catalog_file, scan_live_store
from .server import export_static_studio, serve_storefront


def _load_source(source: str | None) -> dict:
    if not source or source == "demo":
        return json.loads(json.dumps(BUILTIN_DEMO_CATALOG))
    p = Path(source)
    if p.is_file():
        return load_catalog_file(p)
    rep = scan_live_store(source)
    if not rep.get("products"):
        raise ValueError(
            "No variant catalog could be imported. Use a merchant-provided CSV or JSON."
        )
    return {
        "store_name": rep["store_name"],
        "base_url": rep["base_url"],
        "currency": rep["currency"],
        "source_type": rep["source_type"],
        "products": rep["products"],
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent-storefront",
        description="Preview a product catalog, UCP search, MCP tools and checkout on this computer.",
    )
    parser.add_argument("--version", action="version", version=f"agent-storefront {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser(
        "scan", help="Read public shop documents over HTTPS without creating sessions"
    )
    p_scan.add_argument("url")
    p_scan.add_argument("--summary", action="store_true", help="Omit product data")
    p_scan.add_argument("--timeout", type=float, default=6.0)

    p_comp = sub.add_parser(
        "compile",
        help="Compile a store URL, Shopify JSON, CSV, or 'demo' into /.well-known/ucp + ACP + MCP",
    )
    p_comp.add_argument("source", nargs="?", default="demo")
    p_comp.add_argument("--out", type=Path, default=Path("./dist-storefront"))
    p_comp.add_argument("--api-base", default=None)

    p_srv = sub.add_parser("serve", help="Run the local shopping simulator")
    p_srv.add_argument("--source", default="demo", help="Store URL, local JSON/CSV file, or 'demo'")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=7430)

    p_mcp = sub.add_parser(
        "mcp",
        help="Run native MCP stdio server exposing store_search_catalog and ACP checkout tools",
    )
    p_mcp.add_argument("--source", default="demo")

    p_exp = sub.add_parser("export-ui", help="Export zero-install static browser studio HTML")
    p_exp.add_argument("--source", default="demo", help="Local CSV, catalog JSON, or demo")
    p_exp.add_argument("--out", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "scan":
        rep = scan_live_store(args.url, timeout_s=args.timeout, summary_only=args.summary)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "compile":
        cat = _load_source(args.source)
        res = compile_storefront_bundle(cat, args.out, api_base=args.api_base)
        summary = {k: v for k, v in res.items() if k not in ("ucp", "acp", "mcp", "llms_txt")}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "serve":
        cat = _load_source(args.source)
        rt = StorefrontRuntime(catalog=cat, api_base=f"http://{args.host}:{args.port}")
        serve_storefront(host=args.host, port=args.port, runtime=rt)
        return 0
    if args.cmd == "mcp":
        cat = _load_source(args.source)
        rt = StorefrontRuntime(catalog=cat)
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                resp = rt.handle_mcp(json.loads(line))
            except (ValueError, RecursionError):
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
            if resp is not None:
                print(json.dumps(resp, ensure_ascii=False), flush=True)
        return 0
    if args.cmd == "export-ui":
        if args.source != "demo" and not Path(args.source).is_file():
            raise ValueError("Provide a local catalog file")
        out = export_static_studio(args.out, _load_source(args.source))
        print(
            json.dumps(
                {"ok": True, "file": out.name, "bytes": out.stat().st_size}, ensure_ascii=False
            )
        )
        return 0
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except (UnicodeError, json.JSONDecodeError, OSError):
        print(
            "Could not open input or output. Use UTF-8 JSON or CSV and a writable destination.",
            file=sys.stderr,
        )
        return 2
    except (ValueError, TypeError, RecursionError) as exc:
        print(str(exc) if type(exc) is ValueError else "Invalid catalog", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
