"""End-to-end unit tests for Agent-Storefront (UCP + OpenAI/Stripe ACP + MCP + live HTTP server)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_storefront.cli import main as cli_main
from agent_storefront.compiler import (
    BUILTIN_DEMO_CATALOG,
    StorefrontRuntime,
    compile_storefront_bundle,
)
from agent_storefront.scanner import (
    parse_catalog_csv,
    parse_jsonld_products,
    parse_shopify_products_json,
)


class TestAgentStorefront(unittest.TestCase):
    def test_csv_shopify_and_jsonld_ingestion(self) -> None:
        csv_text = "title,sku,variant,price,currency,in_stock\nCoffee Roaster,CR-01,1kg,199.50,USD,true\nCoffee Roaster,CR-02,2kg,349.00,USD,false\n"
        cat = parse_catalog_csv(csv_text, store_name="Bean Lab")
        self.assertEqual(len(cat["products"]), 1)
        self.assertEqual(len(cat["products"][0]["variants"]), 2)
        self.assertEqual(cat["products"][0]["variants"][0]["price_cents"], 19950)
        self.assertFalse(cat["products"][0]["variants"][1]["in_stock"])

        shopify = {
            "products": [
                {
                    "id": 42,
                    "handle": "trail-runner",
                    "title": "Trail Runner",
                    "vendor": "Demo",
                    "body_html": "<p>Breathable shoe</p>",
                    "variants": [
                        {
                            "id": 99,
                            "sku": "TR-10",
                            "title": "US 10",
                            "price": "128.00",
                            "available": True,
                        }
                    ],
                }
            ]
        }
        parsed = parse_shopify_products_json(shopify, "https://shop.example.com")
        self.assertEqual(parsed[0]["variants"][0]["price_cents"], 12800)

        html = '<html><script type="application/ld+json">{"@type":"Product","name":"Laser Level","sku":"LL-1","offers":{"@type":"Offer","price":"79.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}</script></html>'
        ld = parse_jsonld_products(html, "https://tools.example.com")
        self.assertEqual(len(ld), 1)
        self.assertEqual(ld[0]["variants"][0]["price_cents"], 7999)

    def test_compile_bundle_and_acp_spt_security(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            res = compile_storefront_bundle(
                BUILTIN_DEMO_CATALOG, out, api_base="https://api.kestrel.example.com"
            )
            self.assertTrue(res["ok"])
            self.assertTrue((out / ".well-known" / "ucp").is_file())
            self.assertTrue((out / ".well-known" / "mcp.json").is_file())
            self.assertTrue((out / "acp_openapi.json").is_file())
            self.assertTrue((out / "llms.txt").is_file())
            ucp = json.loads((out / ".well-known" / "ucp").read_text())
            self.assertEqual(ucp["ucp"]["version"], "2026-08-25")
            self.assertIn("dev.ucp.shopping", ucp["ucp"]["services"])

        rt = StorefrontRuntime()
        # Out-of-stock variant rejected
        with self.assertRaises(ValueError):
            rt.create_checkout([{"variant_id": "sts3215-7v-6pk", "quantity": 1}])

        # Idempotent checkout creation + promo + express upgrade
        s1 = rt.create_checkout(
            [{"variant_id": "so101-12v-us", "quantity": 1}],
            promo_code="AGENT10",
            idempotency_key="idem-1",
        )
        s1_dup = rt.create_checkout(
            [{"variant_id": "so101-12v-us", "quantity": 1}],
            promo_code="AGENT10",
            idempotency_key="idem-1",
        )
        self.assertEqual(s1["id"], s1_dup["id"])
        self.assertTrue(s1_dup["idempotent_replay"])
        self.assertEqual(s1["totals"]["discount_cents"], 2490)

        upd = rt.update_checkout(s1["id"], shipping_tier="express")
        self.assertEqual(upd["totals"]["shipping_cents"], 2400)

        # Raw credit card PAN strictly rejected; scoped spt_* accepted
        with self.assertRaises(ValueError):
            rt.complete_checkout(s1["id"], "42" * 8)
        with self.assertRaises(ValueError):
            rt.complete_checkout(s1["id"], "spt_live_" + "x" * 32)
        token = rt.issue_test_token(s1["id"], upd["totals"]["total_cents"], "USD")
        done = rt.complete_checkout(s1["id"], token["payment_token"])
        self.assertEqual(done["status"], "completed")
        self.assertTrue(done["order"]["order_id"].startswith("ord_"))

    def test_mcp_and_cli_export(self) -> None:
        rt = StorefrontRuntime()
        tl = rt.handle_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        names = {t["name"] for t in tl["result"]["tools"]}
        self.assertEqual(
            names,
            {
                "store_search_catalog",
                "store_create_checkout",
                "store_update_checkout",
                "store_complete_checkout",
                "store_get_ucp_manifest",
                "store_cancel_checkout",
                "store_issue_test_token",
                "store_get_checkout",
            },
        )
        sr = rt.handle_mcp(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "store_search_catalog",
                    "arguments": {"query": "STS3215", "in_stock_only": True},
                },
            }
        )
        payload = json.loads(sr["result"]["content"][0]["text"])
        self.assertEqual(payload["count"], 2)

        with tempfile.TemporaryDirectory() as td:
            html_out = Path(td) / "studio.html"
            self.assertEqual(cli_main(["export-ui", "--out", str(html_out)]), 0)
            self.assertGreater(html_out.stat().st_size, 10000)


if __name__ == "__main__":
    unittest.main()
