"""Run the opt-in SDK test offline against installed CLI code and synthetic public responses."""

import argparse
import asyncio
import json
import socket
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_live import BASE, GRAPH, OTHER, POLICY, WOO, Network, graph, manifest, response, rpc, woo

from agent_storefront.cli import main
from agent_storefront.transport import Response


def serve():
    def public(body):
        if body["method"] == "tools/list":
            return rpc({"tools": [{"name": POLICY, "inputSchema": {"properties": {"query": {}}}}]})
        assert body["params"]["name"] == POLICY
        fact = [
            {
                "policy_type": "refund",
                "answer": "Return within 14 days.",
                "url": BASE + "/policies/returns",
            }
        ]
        return rpc({"content": [{"type": "text", "text": json.dumps(fact)}]})

    net = Network(
        {
            ("shop.example.org", "/.well-known/ucp"): manifest(),
            ("shop.example.org", GRAPH): graph(),
            ("shop.example.org", "/api/mcp"): public,
            ("second.example.org", GRAPH): graph(),
            ("your-store.example.com", WOO + "?search=cup&per_page=12"): response([woo()]),
            ("your-store.example.com", WOO + "?slug=cup&per_page=12"): response([woo()]),
            ("your-store.example.com", "/"): Response(
                200, b'<a href="/returns/">Returns</a>', "text/html"
            ),
            ("your-store.example.com", "/returns/"): Response(
                200, b"<p>Return goods within 14 days of delivery for a refund.</p>", "text/html"
            ),
        }
    )
    assert sys.argv[2:3] == ["mount"]
    with (
        patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS disabled")),
        patch.object(socket.socket, "connect", side_effect=AssertionError("Connections disabled")),
        patch("agent_storefront.transport._read", net),
        patch("agent_storefront.transport.time.sleep"),
    ):
        return main(sys.argv[2:])


async def replay():
    from live_smoke import exercise
    from patch_fixture import ORIGIN

    results = []
    for platform, store, query, compare in [
        ("shopify", BASE, "rail", OTHER),
        ("woo", ORIGIN, "cup", None),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "test.json"
            args = argparse.Namespace(
                platform=platform,
                store=store,
                compare=compare,
                query=query,
                max_price=25,
                out=file,
                local_uvx=False,
            )
            with redirect_stdout(StringIO()):
                await exercise(args, fixture_server=Path(__file__).resolve())
            text = file.read_text(encoding="utf-8")
            record = json.loads(text)
            assert record["mode"] == "synthetic HTTP fixtures"
            assert not any(
                '"' + k + '":' in text
                for k in (
                    "command",
                    "excerpt",
                    "checkout_url",
                    "url",
                    "product",
                    "sku",
                    "title",
                    "handle",
                    "variant_id",
                    "product_id",
                    "query",
                )
            )
            assert all("error_sha256" not in c for c in record["calls"])
            values = {c["name"]: c["structuredContent"] for c in record["calls"]}
            expected = "detected" if platform == "shopify" else "HTTP 404 at /.well-known/ucp"
            assert values["store_protocol_info"]["ucp"]["status"] == expected
            handoff = values["store_build_checkout_link"]
            assert not handoff["opened"] and not handoff["order_created"]
            assert (
                len(handoff["checkout_url_sha256"]) == len(handoff["checkout_binding_sha256"]) == 64
            )
            results.append(
                {
                    "platform": platform,
                    "methods": list(values),
                    "ucp_status": expected,
                    "opened": False,
                    "order_created": False,
                }
            )
    return {
        "scope": "Synthetic responses at the HTTP boundary, real SDK and stdio transport",
        "sdk": record["mcp_sdk"],
        "version": record["server"]["version"],
        "protocol": record["protocol"],
        "merchant_requests": 0,
        "runs": results,
    }


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        sys.exit(serve())
    print(json.dumps(asyncio.run(replay()), indent=2))
