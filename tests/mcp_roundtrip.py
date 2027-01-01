"""Optional interoperability proof. Requires the MCP Python SDK and the installed shop."""

import asyncio
import json
import shutil
import threading
from importlib.metadata import version

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from agent_storefront.server import create_server


async def transact(name, streams):
    async with ClientSession(*streams[:2]) as session:
        init = await session.initialize()
        tools = (await session.list_tools()).tools
        assert len(tools) == 8

        async def call(verb, invalid=False, **args):
            res = await session.call_tool("store_" + verb, arguments=args)
            err = getattr(res, "is_error", getattr(res, "isError", False))
            assert err == invalid, verb
            if not invalid:
                (item,) = res.content
                assert item.type == "text", verb
                raw = json.loads(item.text)
                assert (
                    getattr(res, "structured_content", getattr(res, "structuredContent", None))
                    == raw
                )
                return raw

        profile = await call("get_ucp_manifest")
        assert "dev.ucp.shopping.catalog.search" in profile["ucp"]["capabilities"]
        products = await call("search_catalog", query="EU/UK", in_stock_only=True)
        assert products["variants_found"] == 1
        selected = products["products"][0]["variants"][0]
        vid = selected["variant_id"]
        assert (vid, selected["currency"], selected["price_cents"]) == (
            "so101-12v-eu",
            "USD",
            25400,
        )
        items = [{"variant_id": vid, "quantity": 2}]
        quote = await call("create_checkout", items=items)
        sid = quote["id"]
        updated = await call(
            "update_checkout", session_id=sid, shipping_tier="express", promo_code="AGENT10"
        )
        total = updated["totals"]["total_cents"]
        assert total == 51892
        await call("issue_test_token", True, session_id=sid, currency="USD", amount_cents=total - 1)
        handle = await call("issue_test_token", session_id=sid, currency="USD", amount_cents=total)
        r = await call("complete_checkout", session_id=sid, payment_token=handle["payment_token"])
        assert not r["order"]["charged"] and r["order"]["amount_cents"] == total
        await call("complete_checkout", True, session_id=sid, payment_token=handle["payment_token"])
        assert (await call("get_checkout", session_id=sid))["status"] == "completed"
        sid2 = (await call("create_checkout", items=items))["id"]
        assert (await call("cancel_checkout", session_id=sid2))["status"] == "canceled"
        pv = getattr(init, "protocol_version", getattr(init, "protocolVersion", None))
        return {
            "transport": name,
            "protocol": pv,
            "tools": len(tools),
            "query": "EU/UK",
            "sku": vid,
            "total_minor_units": total,
            "charge": False,
            "wrong_total_rejected": True,
            "retry_rejected": True,
            "cancel": "canceled",
        }


async def main():
    command = shutil.which("agent-storefront")
    if not command:
        raise RuntimeError("Install agent-storefront first")
    out = {"mcp": version("mcp"), "store": version("agent-storefront"), "tests": []}
    async with stdio_client(StdioServerParameters(command=command, args=["mcp"])) as io:
        out["tests"].append(await transact("stdio", io))
    with create_server(port=0) as server:
        listener = threading.Thread(target=server.serve_forever, daemon=True)
        listener.start()
        try:
            async with streamable_http_client(f"http://127.0.0.1:{server.server_port}/mcp") as io:
                out["tests"].append(await transact("streamable-http", io))
        finally:
            server.shutdown()
            listener.join(timeout=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
