"""Opt-in live proof via the official MCP client SDK. Never opens a checkout link."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import shutil
import time
from importlib.metadata import version
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from evidence import public_record, store_origin
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agent_storefront import __version__
from agent_storefront.observations import ACCESS_RESULTS


def now():
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


async def exercise(options, *, fixture_server=None):
    out, local_uvx = options.out, options.local_uvx
    shopify = options.platform == "shopify"
    stores = [options.store] + ([options.compare] if options.compare else [])
    domains = [urlsplit(store_origin(s)).hostname for s in stores]
    if len(set(domains)) != len(domains):
        raise ValueError("Use two distinct store origins")
    args = ["mount", *("https://" + d for d in domains), "--cache-ttl", "900", "--timeout", "15"]
    executable = "uvx" if local_uvx else "agent-storefront"
    if local_uvx:
        args = ["--from", ".", "agent-storefront", *args]
    command = shutil.which(executable)
    if fixture_server is not None:
        # The separate offline replay uses the same SDK calls with synthetic HTTP fixtures.
        import sys

        command, args = sys.executable, ["-B", str(fixture_server), "--serve", *args]
    if not command:
        raise RuntimeError("Install this checkout first")
    extra = {
        k: os.environ[k]
        for k in (
            "TMPDIR",
            "UV_CACHE_DIR",
            "UV_TOOL_DIR",
            "UV_TOOL_BIN_DIR",
            "UV_PYTHON_DOWNLOADS",
            "UV_OFFLINE",
            "PYTHONDONTWRITEBYTECODE",
        )
        if k in os.environ
    }
    params = StdioServerParameters(command=command, args=args, env=extra)
    started = time.perf_counter()
    start_utc = now()
    async with stdio_client(params) as streams, ClientSession(*streams[:2]) as session:
        init = await session.initialize()
        names = [t.name for t in (await session.list_tools()).tools]
        assert len(names) == 6 and init.server_info.version == __version__
        proof = {
            "start_utc": start_utc,
            "mode": "synthetic HTTP fixtures"
            if fixture_server
            else "operator-supplied live origin",
            "command": [executable, *args],
            "ready_ms": round((time.perf_counter() - started) * 1000),
            "mcp_sdk": version("mcp"),
            "server": init.server_info.model_dump(by_alias=True, exclude_none=True),
            "protocol": init.protocol_version,
            "tools": names,
            "calls": [],
        }

        def save():
            out.write_text(
                json.dumps(public_record(proof), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

        async def call(name, **kwargs):
            t = time.perf_counter()
            result = await session.call_tool(name, arguments=kwargs)
            record = {
                "utc": now(),
                "name": name,
                "arguments": kwargs,
                "elapsed_ms": round((time.perf_counter() - t) * 1000),
            }
            proof["calls"].append(record)
            if result.is_error:
                record["error"] = result.content[0].text
                save()
                raise RuntimeError(record["error"])
            raw = result.structured_content
            record["structuredContent"] = raw
            save()
            assert json.loads(result.content[0].text) == raw
            print(name, raw.get("status", "received"), flush=True)
            if (
                raw.get("status") in (*ACCESS_RESULTS, "unavailable")
                or raw.get("access") in ACCESS_RESULTS
            ):
                raise RuntimeError("Access ended for this sample")
            return raw

        host = domains[0]
        search = await call(
            "store_search",
            store=host,
            query=options.query,
            in_stock_only=True,
            **({"max_price": options.max_price} if options.max_price is not None else {}),
        )
        assert search["platform"] == ("Shopify" if shopify else "WooCommerce")
        p = next(
            p
            for p in search["products"]
            if any(v["checkout_link"] and v["sku"] for v in p["variants"])
        )
        detail = await call(
            "store_get_variants", store=host, product_id_or_handle=p["handle"] or p["product_id"]
        )
        assert detail["product_id"] == p["product_id"]
        v = next(
            v
            for v in detail["variants"]
            if v in p["variants"]
            and v["in_stock"]
            and v["checkout_link"]
            and v["sku"]
            and v["currency"]
            and v["price"]
        )
        vid = v["variant_id"]
        print("Matching in-stock variant", v["price"], v["currency"], flush=True)
        policy = await call(
            "store_ask_policy",
            store=host,
            question="How many days do I have to return an item?",
        )
        print("Policy answers", len(policy["answers"]), flush=True)
        assert policy["answers"], "No policy evidence"
        handoff = await call(
            "store_build_checkout_link", items=[{"store": host, "variant_id": vid, "quantity": 1}]
        )
        link = urlsplit(handoff["checkout_url"])
        assert (
            link.scheme == "https"
            and link.hostname == host
            and not handoff["opened"]
            and not handoff["order_created"]
        )
        if shopify:
            assert link.path in (f"/buy/{vid}:1", f"/cart/{vid}:1")
        else:
            assert parse_qs(link.query) == {"add-to-cart": [vid], "quantity": ["1"]}
        proto = await call("store_protocol_info", store=host)
        assert proto["store"] == host and "observations" in proto
        if options.compare:
            compare = await call("store_compare", query=options.query)
            assert len(compare["stores"]) == 2
            assert all(s["status"] == "ok" for s in compare["stores"])
            print([(d["store"], d["products_matched"]) for d in compare["stores"]], flush=True)
        proof["end_utc"] = now()
        save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=["shopify", "woo"])
    parser.add_argument("--store", required=True, help="Your authorized HTTPS store origin")
    parser.add_argument("--compare", help="Second authorized HTTPS origin")
    parser.add_argument("--query", required=True, help="Short public catalog search")
    parser.add_argument("--max-price", type=float)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--local-uvx", action="store_true", help="Launch this checkout with uvx --from ."
    )
    parsed = parser.parse_args()
    asyncio.run(exercise(parsed))
