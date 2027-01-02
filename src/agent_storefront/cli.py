"""Command line for live stores and the local shopping sandbox."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .catalog import QUERY_LIMIT, CatalogCurrencyError, CatalogValueError, catalog_query
from .compiler import BUILTIN_DEMO_CATALOG, StorefrontRuntime, compile_storefront_bundle
from .rpc import stdio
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


EXAMPLES = (
    "Local demo · no merchant requests\n  uvx agent-storefront mcp --source demo\n\n"
    "Replace the example with the HTTPS address of your own store\n"
    "  uvx agent-storefront mount https://your-store.example.com"
)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent-storefront",
        description="Connect your store to MCP or open a local CSV catalog.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EXAMPLES,
    )
    parser.add_argument("--version", action="version", version=f"agent-storefront {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    mount = sub.add_parser(
        "mount",
        help="Connect your store to six read-only MCP tools on stdio",
        description="Use a store you operate or have permission to connect.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EXAMPLES,
    )
    mount.add_argument("url", nargs="+", help="Your public HTTPS store or product page")
    mount.add_argument("--agent-profile", metavar="URI", help="Your public HTTPS UCP agent profile")
    mount.add_argument(
        "--cache-ttl",
        type=int,
        default=300,
        metavar="SEC",
        help="Local response TTL (0–86400, default 300)",
    )
    mount.add_argument(
        "--preview",
        nargs="?",
        const="",
        metavar="QUERY",
        help=(
            f"Search up to {QUERY_LIMIT} Unicode characters. Only an exact, unique in-stock "
            "variant can include a link. Then exit."
        ),
    )
    mount.add_argument("--timeout", type=float, default=10, metavar="SEC")

    check = sub.add_parser(
        "audit", help="Measure six commerce capabilities and generate discovery files"
    )
    check.add_argument("url")
    check.add_argument(
        "--generate-ucp", action="store_true", help="Write a merchant deployment folder"
    )
    check.add_argument("--out", type=Path, help="New or empty deployment folder")
    check.add_argument("--json", action="store_true", help="Include per-request receipts")
    check.add_argument("--timeout", type=float, default=10, metavar="SEC")

    p_scan = sub.add_parser(
        "scan", help="Read public shop documents over HTTPS without creating sessions"
    )
    p_scan.add_argument("url")
    p_scan.add_argument("--summary", action="store_true", help="Omit product data")
    p_scan.add_argument("--timeout", type=float, default=6.0)

    p_comp = sub.add_parser(
        "compile",
        help="Compile a store URL, Shopify JSON, CSV, or 'demo' into /.well-known/ucp + ACP + MCP",
        description="Validate prices and currencies before writing the catalog. "
        "Supply exact two-decimal amounts or leave unknown prices blank.",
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
    p_mcp.add_argument(
        "--source",
        default="demo",
        help="Built-in offline demo (default), local CSV or JSON catalog, or an authorized HTTPS store",
    )

    p_exp = sub.add_parser("export-ui", help="Export zero-install static browser studio HTML")
    p_exp.add_argument(
        "--source", help="Open a CSV, catalog JSON or demo directly in the classic sandbox"
    )
    p_exp.add_argument("--out", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "mount":
        from .live import LiveRuntime

        if args.preview is not None:
            catalog_query(args.preview)
        live = LiveRuntime(
            args.url, profile=args.agent_profile, ttl=args.cache_ttl, timeout=args.timeout
        )
        if args.preview is not None:
            print(json.dumps(live.preview(args.preview), ensure_ascii=False, indent=2))
            return 0
        if sys.stdin.isatty() and sys.stderr.isatty():
            live.welcome()
        return stdio(live)
    if args.cmd == "audit":
        from .audit import audit, describe
        from .shop import Shop

        if args.out and not args.generate_ucp:
            raise ValueError("--out requires --generate-ucp")
        out = args.out or Path("storefront-patch")
        if args.generate_ucp and (
            out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir())))
        ):
            raise ValueError("Choose a new or empty directory for your deployment files")
        shop = Shop(args.url, timeout=args.timeout)
        result = audit(shop)
        if args.generate_ucp:
            from .patch import generate

            result["patch"] = generate(shop, out)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(describe(result))
            if args.generate_ucp:
                print(
                    "\nDiscovery files written to "
                    + out.name
                    + ". Read DEPLOY.md before routing traffic."
                )
        return 0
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
        return stdio(rt)
    if args.cmd == "export-ui":
        if args.source is None:
            from .studio_html import render_explorer

            out = args.out
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(render_explorer(), encoding="utf-8")
        else:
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
    except KeyboardInterrupt:
        return 130
    except (UnicodeError, json.JSONDecodeError, OSError):
        print(
            "Could not open input or output. Use UTF-8 JSON or CSV and a writable destination.",
            file=sys.stderr,
        )
        return 2
    except (ValueError, TypeError, RecursionError) as exc:
        print(
            str(exc)
            if type(exc) in (ValueError, CatalogCurrencyError, CatalogValueError)
            else "Invalid catalog",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
