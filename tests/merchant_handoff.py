"""A 320px offline merchant sends only catalog.json to a fresh stdio client.

Run with an installed agent-storefront executable, Chrome, Playwright and the MCP SDK.
This is a generated SKU fixture, never a transaction at a sampled merchant.
"""

import asyncio
import io
import json
import shutil
import subprocess
import tempfile
import zipfile
from importlib.metadata import version
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.sync_api import sync_playwright

TABLE = """title,variant,sku,price,currency,in_stock,requires_shipping,internal_note
"镜头座, 快拆",标准,S,10.00,CNY,true,true,leave-this-out
"镜头座, 快拆",长杆,L,15.00,CNY,false,true,leave-this-out
"镜头座, 快拆",加长,XL,19.90,,,true,leave-this-out
"""


def merchant(command, src):
    studio = src / "studio.html"
    subprocess.run(
        [command, "export-ui", "--source", "demo", "--out", str(studio)],
        check=True,
        capture_output=True,
    )
    with sync_playwright() as browser_engine:
        chrome = browser_engine.chromium.launch(channel="chrome", headless=True)
        ctx = chrome.new_context(
            viewport={"width": 320, "height": 568},
            has_touch=True,
            is_mobile=True,
            offline=True,
            accept_downloads=True,
        )
        page = ctx.new_page()
        page.set_default_timeout(4500)
        outside = []
        page.on(
            "request",
            lambda req: outside.append(1) if req.url.startswith(("http:", "https:")) else None,
        )
        page.goto(studio.as_uri() + "#zh")

        def tap(selector):
            page.locator(selector).tap()

        def download(button):
            with page.expect_download() as download_task:
                tap(button)
            return download_task.value.path().read_bytes()

        tap("#open")
        page.set_input_files(
            "#load",
            {"name": "catalog.csv", "mimeType": "text/csv", "buffer": TABLE.encode("utf-8-sig")},
        )
        page.wait_for_selector("#importer", state="hidden")
        page.select_option("#variant", "1")
        assert page.is_disabled("#pay")
        page.select_option("#variant", "2")
        assert page.is_disabled("#pay")
        tap("#revise")
        assert page.is_disabled("#applySKU")
        assert page.input_value("#unitPrice") == "19.90"
        assert page.input_value("#iso") == "" and page.input_value("#supply") == ""
        page.select_option("#iso", "CNY")
        assert page.is_disabled("#applySKU")
        page.select_option("#supply", "yes")
        tap("#applySKU")
        tap("#plus")
        tap("#jump")
        tap("#coupon")
        tap("#pay")
        receipt = json.loads(download("#save"))
        assert receipt["charged"] is False and receipt["totals"]["total_cents"] == 4778
        assert receipt["terms_source"] == "confirmed_in_tab"
        tap("#done form button")
        tap("#tn3")
        with zipfile.ZipFile(io.BytesIO(download("#build"))) as z:
            assert z.testzip() is None
            assert all(b"leave-this-out" not in z.read(n) for n in z.namelist())
            catalog = z.read("catalog.json")
        assert not outside
        browser = chrome.version
        ctx.close()
        chrome.close()
    return catalog, receipt, browser


async def receive(command, isolated):
    endpoint = StdioServerParameters(
        command=command, args=["mcp", "--source", "catalog.json"], cwd=str(isolated)
    )
    async with stdio_client(endpoint) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name, expected_error=False, **arguments):
            result = await session.call_tool("store_" + name, arguments=arguments)
            assert getattr(result, "is_error", getattr(result, "isError", False)) == expected_error
            if not expected_error:
                (item,) = result.content
                assert item.type == "text", name
                receipt = json.loads(item.text)
                assert (
                    getattr(
                        result, "structured_content", getattr(result, "structuredContent", None)
                    )
                    == receipt
                )
                return receipt

        partial = await call(
            "search_catalog", query="镜头座 加长", currency="CNY", in_stock_only=True
        )
        assert not partial["products"] and partial["suggestions"][0]["variant_id"] == "XL"
        search = await call(
            "search_catalog", query="镜头座, 快拆 加长", currency="CNY", in_stock_only=True
        )
        assert search["variants_found"] == 1
        selected = search["products"][0]["variants"][0]
        assert selected["variant_id"] == "XL"
        await call("create_checkout", True, items=[{"variant_id": "L", "quantity": 1}])
        q = await call(
            "create_checkout",
            items=[{"variant_id": selected["variant_id"], "quantity": 2}],
            shipping_tier="standard",
            promo_code="AGENT10",
        )
        assert q["currency"] == "CNY" and q["line_items"][0]["sku"] == "XL"
        return q["totals"]


def main():
    command = shutil.which("agent-storefront")
    if not command:
        raise RuntimeError("Install the shop executable before running the handoff")
    with tempfile.TemporaryDirectory() as shop:
        raw, receipt, chrome = merchant(command, Path(shop))
    with tempfile.TemporaryDirectory() as receiver:
        root = Path(receiver)
        (root / "catalog.json").write_bytes(raw)
        totals = asyncio.run(receive(command, root))
    assert totals == receipt["totals"]
    print(
        json.dumps(
            {
                "input": "test CSV, Chinese, 3 variants",
                "chrome": chrome,
                "viewport": [320, 568],
                "offline_page": True,
                "external_http_requests": 0,
                "private_column_in_zip": False,
                "transferred": ["catalog.json"],
                "mcp": version("mcp"),
                "transport": "stdio",
                "refused_out_of_stock": True,
                "variant": receipt["variant_id"],
                "currency": receipt["currency"],
                "quoted_units": receipt["quantity"],
                "matched_all_components": True,
                "totals": totals,
                "charged": False,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
