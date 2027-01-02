"""Blind-critic regressions. All storefront responses are synthetic or loopback-only."""

from __future__ import annotations

import io
import json
import re
import runpy
import struct
import sys
import tempfile
import threading
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from evidence import digest, public_record
from test_hardening import indexer
from test_live import BASE, GRAPH, OTHER, WOO, Network, Offline, gql, graph, response, woo

from agent_storefront import __version__, scanner
from agent_storefront.audit import audit
from agent_storefront.catalog import CURRENCIES, parse_catalog_csv
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.contracts import ucp_search
from agent_storefront.example import BUILTIN_DEMO_CATALOG
from agent_storefront.live import LiveRuntime
from agent_storefront.server import create_server
from agent_storefront.shop import Shop
from agent_storefront.transport import utc

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
EXPLORER = (ROOT / "studio-v1.html").read_text(encoding="utf-8")
REPORT = (ROOT / "INDEX_2027_01.md").read_text(encoding="utf-8")
CASES = json.loads((ROOT / "tests/csv_cases.json").read_bytes())
NEW = "/api/2026-10/graphql.json"
PREVIOUS = "/api/2026-07/graphql.json"


def cup(unit="CNY", *, more=False):
    product = gql(more=more)
    product.update(title="Travel cup", handle="travel-cup")
    product["variants"]["nodes"] = [
        {
            "id": f"gid://shopify/ProductVariant/{vid}",
            "sku": "MUG-" + color,
            "title": color,
            "availableForSale": color != "Crimson",
            "price": {"amount": price, "currencyCode": unit},
        }
        for vid, (color, price) in enumerate(
            zip(("Blue", "Green", "Orange", "Purple", "Crimson"), ("5", "8.95", "10", "20", "1")),
            110,
        )
    ]
    return product


def ids(result):
    return [v["variant_id"] for p in result["products"] for v in p["variants"]]


class TestIntent(Offline):
    def test_01_sold_out_is_never_short(self):
        api = LiveRuntime([BASE], read=Network({GRAPH: graph()}))
        for query in ("RL-L", "  rl-l  ", "ＲＬ－Ｌ", "81", "Rail long", "Rail Kit Long"):
            with self.subTest(query=query):
                self.assertEqual(
                    ids(api.invoke("store_search", {"query": query, "in_stock_only": True})), []
                )
                result = api.invoke("store_search", {"query": query})
                if query in ("Rail long", "ＲＬ－Ｌ"):
                    self.assertEqual(ids(result), [])
                    self.assertEqual([s["variant_id"] for s in result["suggestions"]], ["81"])
                else:
                    self.assertEqual(ids(result), ["81"])
                self.assertEqual(
                    api.invoke("store_compare", {"query": query})["stores"][0]["lowest_in_stock"],
                    [],
                )
                self.assertNotIn("handoff", api.preview(query)[0])

    def test_01_fourth_option_across_stores(self):
        net = Network({GRAPH: graph(cup()), ("second.example.org", GRAPH): graph(cup("USD"))})
        api = LiveRuntime([BASE, OTHER], read=net)
        for query in ("MUG-Purple", "113", "travel CUP purple"):
            matches = api.invoke("store_search", {"query": query, "in_stock_only": True})["stores"]
            self.assertEqual([ids(m) for m in matches], [["113"], ["113"]])
            stores = api.invoke("store_compare", {"query": query})["stores"]
            self.assertEqual(
                [
                    (v["variant_id"], v["price"], v["currency"])
                    for s in stores
                    for v in s["lowest_in_stock"]
                ],
                [("113", "20.00", "CNY"), ("113", "20.00", "USD")],
            )
            for result in api.preview(query):
                self.assertTrue(result["handoff"]["checkout_url"].endswith("/cart/113:1"))
                self.assertFalse(result["handoff"]["opened"])
        item = {"store": BASE, "quantity": 2, "variant_id": "113"}
        link = api.invoke("store_build_checkout_link", {"items": [item]})
        self.assertEqual(link["checkout_url"], BASE + "/cart/113:2")
        with self.assertRaises(ValueError):
            api.invoke("store_build_checkout_link", {"items": [{**item, "variant_id": "114"}]})

    def test_01_filters_precede_preview_cap_and_follow_match(self):
        api = LiveRuntime([BASE], read=Network({GRAPH: graph(cup())}))
        self.assertFalse(
            ids(api.invoke("store_search", {"query": "Travel cup Purple", "max_price": 9}))
        )
        for query in ("Blue Purple", "missing", "MUG-Crimson", "114"):
            with self.subTest(query=query):
                self.assertFalse(
                    ids(api.invoke("store_search", {"query": query, "in_stock_only": True}))
                )
                self.assertFalse(
                    api.invoke("store_compare", {"query": query})["stores"][0]["lowest_in_stock"]
                )
                self.assertNotIn("handoff", api.preview(query)[0])
        self.assertEqual(len(ids(api.invoke("store_search", {"query": "cup"}))), 3)
        for query in ("cup", "", "MUG"):
            self.assertNotIn("handoff", api.preview(query)[0])

    def test_01_fresh_full_detail_beats_cached_partial_search(self):
        partial = cup(more=True)
        partial["variants"]["nodes"] = partial["variants"]["nodes"][:3]

        def reply(body):
            return graph(cup()) if "Detail" in body["query"] else graph(partial)

        net = Network({GRAPH: reply})
        api = LiveRuntime([BASE], read=net)
        args = {"query": "MUG-Purple"}
        self.assertNotIn("handoff", api.preview(args["query"])[0])
        detail = {"product_id_or_handle": "travel-cup"}
        self.assertEqual(len(api.invoke("store_get_variants", detail)["variants"]), 5)
        self.assertEqual(ids(api.invoke("store_search", args)), ["113"])
        self.assertEqual(
            ids(api.invoke("store_search", {"query": "Travel cup Purple", "max_price": 9})), []
        )
        (best,) = api.invoke("store_compare", args)["stores"][0]["lowest_in_stock"]
        self.assertEqual((best["variant_id"], best["price"]), ("113", "20.00"))
        sold = {"query": "MUG-Crimson"}
        self.assertEqual(ids(api.invoke("store_search", {**sold, "in_stock_only": True})), [])
        self.assertEqual(api.invoke("store_compare", sold)["stores"][0]["lowest_in_stock"], [])
        self.assertNotIn("handoff", api.preview("MUG-Crimson")[0])
        self.assertEqual(api.preview(args["query"])[0]["handoff"]["variant_id"], "113")
        self.assertEqual(len(api.invoke("store_get_variants", detail)["variants"]), 5)

    def test_01_fresh_exact_option_beats_unrelated_remote_hits(self):
        # Detail may have found a SKU the storefront's title-only search cannot return.
        other = gql(pid="43", vid="90")
        other["title"] = "MUG-Crimson case"
        other["variants"]["nodes"] = [other["variants"]["nodes"][0]]

        def reply(body):
            return graph(cup()) if "Detail" in body["query"] else graph(other)

        api = LiveRuntime([BASE], read=Network({GRAPH: reply}))
        api.invoke("store_get_variants", {"product_id_or_handle": "travel-cup"})
        self.assertEqual(ids(api.invoke("store_search", {"query": "MUG-Crimson"})), ["114"])
        self.assertNotIn("handoff", api.preview("MUG-Crimson")[0])
        self.assertEqual(ids(api.invoke("store_search", {"query": "MUG-Purple"})), ["113"])
        self.assertEqual(ids(api.invoke("store_search", {"query": "Travel cup"})), [])

    def test_01_woo_parent_evidence_is_not_the_selected_offer(self):
        parent = woo(kind="variable")
        parent["variations"] = [{"id": 91}, {"id": 92}]
        green = dict(woo(91, kind="variation"), sku="CUP-G")
        red = dict(woo(92, kind="variation"), sku="CUP-R", is_in_stock=False)
        red["prices"]["price"] = "5900"
        net = Network(
            {
                WOO + "?search=CUP-R&per_page=12": response([parent]),
                WOO + "?type=variation&include=91%2C92&per_page=2": response([green, red]),
            }
        )
        api = LiveRuntime([BASE], read=net)
        item = api.invoke("store_search", {"query": "CUP-R"})["products"][0]
        self.assertEqual([v["variant_id"] for v in item["variants"]], ["92"])
        self.assertNotIn("from_price", item)
        self.assertNotIn("any_in_stock", item)
        self.assertNotIn("handoff", api.preview("CUP-R")[0])
        product = api.invoke("store_get_variants", {"product_id_or_handle": "90"})
        self.assertTrue(product["any_in_stock"])
        self.assertEqual(len(product["variants"]), 2)

    def test_01_missing_identifier_is_not_a_longer_sku(self):
        product = gql()
        product["variants"]["nodes"] = [product["variants"]["nodes"][0]]
        for sku in ("RL-L-TALL", "RL-L2", "RL-L.2"):
            product["variants"]["nodes"][0]["sku"] = sku
            api = LiveRuntime([BASE], read=Network({GRAPH: graph(product)}))
            with self.subTest(sku=sku):
                self.assertNotIn("handoff", api.preview("RL-L")[0])

    def test_01_partial_codes_do_not_select_a_different_option(self):
        product = gql()
        option = product["variants"]["nodes"][0]
        product["variants"]["nodes"] = [option]
        for query, sku in (
            ("TEA1", "TEA11"),
            ("TEA1", "TEA1-XL"),
            ("TEA_1", "TEA_11"),
            ("RL.L", "RL.L.2"),
            ("MUG/RED", "MUG/RED/L"),
            ("茶1", "茶11"),
            ("red", "INFRARED"),
        ):
            with self.subTest(query=query, sku=sku):
                option["sku"] = sku
                api = LiveRuntime([BASE], read=Network({GRAPH: graph(product)}))
                self.assertNotIn("handoff", api.preview(query)[0])
                self.assertEqual(ids(api.invoke("store_search", {"query": query})), [])
                self.assertFalse(
                    api.invoke("store_compare", {"query": query})["stores"][0]["lowest_in_stock"]
                )
                self.assertEqual(api.preview(sku)[0]["handoff"]["variant_id"], "80")

    def test_01_parent_mention_is_not_a_confirmed_variant(self):
        accessory = gql()
        accessory.update(title="Case for RL-L", handle="case-for-rl-l")
        accessory["variants"]["nodes"] = [accessory["variants"]["nodes"][0]]
        api = LiveRuntime([BASE], read=Network({GRAPH: graph(accessory)}))
        self.assertNotIn("handoff", api.preview("RL-L")[0])
        self.assertEqual(api.preview("RL-S")[0]["handoff"]["variant_id"], "80")

    def test_01_parent_title_cannot_override_a_specific_option(self):
        product = cup()
        product["title"] = "Travel cup in Blue, Green, Orange, Purple and Crimson"
        api = LiveRuntime([BASE], read=Network({GRAPH: graph(product)}))
        self.assertEqual(
            ids(api.invoke("store_search", {"query": "Travel cup Purple", "max_price": 9})), []
        )
        self.assertEqual(ids(api.invoke("store_search", {"query": "Blue Purple"})), [])
        partial = api.preview("Travel cup Purple")[0]
        self.assertNotIn("handoff", partial)
        self.assertEqual(ids(partial), [])
        self.assertEqual([v["variant_id"] for v in partial["suggestions"]], ["113"])
        full = product["title"] + " Purple"
        self.assertEqual(ids(api.invoke("store_search", {"query": full})), ["113"])
        self.assertEqual(api.preview(full)[0]["handoff"]["variant_id"], "113")
        self.assertEqual(
            api.invoke("store_compare", {"query": "Travel cup Crimson"})["stores"][0][
                "lowest_in_stock"
            ],
            [],
        )
        self.assertNotIn("handoff", api.preview("Travel cup Crimson")[0])
        rt = StorefrontRuntime(
            parse_catalog_csv(
                "title,variant,sku,in_stock,price_usd\n"
                "Tea in Blue or Purple,Blue,TEA11,true,8\nTea in Blue or Purple,Purple,TEA12,false,20\n"
            )
        )
        for term in ("Tea Purple", "TEA1", "Blue Purple"):
            self.assertEqual(ids(rt.search_catalog(term, in_stock_only=True)), [])

    def test_01_exact_across_parents_and_ambiguous_ids(self):
        other = gql(pid="43", vid="90")
        other["title"] = "RL-L kit"
        other["variants"]["nodes"] = [other["variants"]["nodes"][0]]

        def api():
            return LiveRuntime(
                [BASE],
                read=Network({GRAPH: response({"data": {"search": {"nodes": [other, gql()]}}})}),
            )

        self.assertEqual(ids(api().invoke("store_search", {"query": "RL-L"})), ["81"])
        other["variants"]["nodes"][0]["sku"] = "RL-L"
        self.assertNotIn("handoff", api().preview("RL-L")[0])

    def test_02_eu_stdio(self):
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "store_search_catalog",
                "arguments": {"query": "EU/UK", "in_stock_only": True},
            },
        }
        with (
            patch("sys.stdin", io.StringIO(json.dumps(req) + "\n")),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["mcp", "--source", "demo"]), 0)
        self.check_eu(json.loads(output.getvalue())["result"]["structuredContent"])

    def check_eu(self, result):
        self.assertEqual(ids(result), ["so101-12v-eu"])
        v = result["products"][0]["variants"][0]
        self.assertEqual((v["currency"], v["price_cents"]), ("USD", 25400))
        self.check_total(v["variant_id"])

    def check_total(self, vid):
        quote = StorefrontRuntime().create_checkout(
            [{"variant_id": vid, "quantity": 2}], shipping_tier="express", promo_code="AGENT10"
        )
        self.assertEqual(quote["totals"]["total_cents"], 51892)

    def test_02_loopback_mcp_and_ucp(self):
        with create_server(port=0) as server:
            thread = threading.Thread(
                target=server.serve_forever, daemon=True, kwargs={"poll_interval": 0.01}
            )
            thread.start()

            def post(path, data):
                client = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    client.request(
                        "POST", path, json.dumps(data), {"Content-Type": "application/json"}
                    )
                    reply = client.getresponse()
                    self.assertEqual(reply.status, 200)
                    return json.load(reply)
                finally:
                    client.close()

            try:
                with self.subTest("MCP"):
                    args = {"query": "EU/UK", "in_stock_only": True}
                    response = post(
                        "/mcp",
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {"name": "store_search_catalog", "arguments": args},
                        },
                    )
                    self.check_eu(response["result"]["structuredContent"])
                with self.subTest("UCP"):
                    data = post("/ucp/catalog/search", {"query": "EU/UK", "in_stock_only": True})
                    offers = [v for p in data["products"] for v in p["variants"]]
                    self.assertEqual(
                        [(v["id"], v["price"], v["availability"]["available"]) for v in offers],
                        [("so101-12v-eu", {"currency": "USD", "amount": 25400}, True)],
                    )
                    self.check_total(offers[0]["id"])
            finally:
                server.shutdown()
                thread.join(2)

    def test_02_option_priority_before_stock(self):
        cat = deepcopy(BUILTIN_DEMO_CATALOG)
        cat["products"][0]["description"] = "US or EU/UK."
        rt = StorefrontRuntime(cat)
        for q in ("EU/UK", "SO-101 EU/UK", "KRS-SO101-12V", "US"):
            expected = "eu" if "UK" in q else "us"
            self.assertEqual(ids(rt.search_catalog(q)), ["so101-12v-" + expected])
        self.assertEqual(ids(rt.search_catalog("12V servo")), ["sts3215-12v-6pk"])
        self.assertEqual(ids(rt.search_catalog("7.4V servo", in_stock_only=True)), [])
        header = "title,sku,price,currency,in_stock\n"
        lines = "".join(f"Tea,TEA-{i},21,CNY,true\n" for i in range(11, 20))
        rt = StorefrontRuntime(parse_catalog_csv(header + lines + "Tea,TEA-1,21,CNY,false"))
        self.assertEqual(ids(rt.search_catalog("tea-1")), ["TEA-1"])
        self.assertEqual(ids(rt.search_catalog("TEA-1", in_stock_only=True)), [])
        self.assertEqual(
            [
                v["id"]
                for p in ucp_search(rt, {"query": "TEA-1"})["products"]
                for v in p["variants"]
            ],
            ["TEA-1"],
        )

    def test_02_local_ucp_stock_filter(self):
        rt = StorefrontRuntime(
            parse_catalog_csv("title,sku,in_stock,price_usd\nTea,TEA-1,no,9\nTea,TEA-11,yes,10")
        )
        try:
            result = ucp_search(rt, {"query": "TEA-1", "in_stock_only": True})
        except ValueError as error:
            self.fail(str(error))
        self.assertEqual(result["products"], [])
        with self.assertRaises(ValueError):
            ucp_search(rt, {"query": "TEA-1", "in_stock_only": "false"})

    def test_13_shopify_versions_and_served_header(self):
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                routes = {PREVIOUS if fallback else NEW: replace(graph(), api_version="2027-01")}
                net = Network(routes)
                shop = Shop(BASE, read=net)
                result = shop.search("RL-S")
                self.assertEqual(
                    [p for p in net.paths() if "graphql" in p],
                    [NEW, PREVIOUS] if fallback else [NEW],
                )
                self.assertEqual(result["source"], "shopify_graphql_2027-01")
                self.assertEqual(shop.catalog_path, PREVIOUS if fallback else NEW)
                self.assertEqual(
                    shop.http.receipts["graphql_2026-07" if fallback else "graphql_2026-10"][
                        "http_status"
                    ],
                    200,
                )


class TestImport(unittest.TestCase):
    def matrix(self, section):
        for item in CASES:
            if (
                item["name"]
                in {
                    "yen",
                    "mixed",
                    "mixed_by_id",
                    "unsupported_minor",
                    "multiline",
                    "currency_code",
                }
            ) != (section == 3):
                continue
            with self.subTest(item["name"]), tempfile.TemporaryDirectory() as work:
                source = Path(work) / "order.csv"
                source.write_text(item["csv"], encoding="utf-8")
                output = Path(work) / "compiled"
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as log:
                    code = main(["compile", str(source), "--out", str(output)])
                message = log.getvalue()
                if "error" in item:
                    self.assertEqual(code, 2, item["name"])
                    self.assertFalse(output.exists())
                    for term in item["error"]:
                        self.assertIn(term, message)
                    if "JPY" in item["error"]:
                        self.assertTrue(all(c in message for c in CURRENCIES))
                else:
                    self.assertEqual(code, 0, message)
                    data = json.loads((output / "catalog.json").read_bytes())
                    self.assertEqual(
                        [
                            [p["product_id"], v["variant_id"], v["price_cents"], v["currency"]]
                            for p in data["products"]
                            for v in p["variants"]
                        ],
                        item["offers"],
                    )
                    offers = ucp_search(StorefrontRuntime(data), {})["products"]
                    self.assertEqual(
                        len(offers),
                        len(
                            {
                                id_
                                for id_, _, price, currency in item["offers"]
                                if price is not None and currency
                            }
                        ),
                    )

    def test_03_compile_rejects_currency_loss(self):
        self.matrix(3)

    def test_09_csv_width_aliases_and_collision_safe_ids(self):
        self.matrix(9)
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "large.csv"
            output = Path(td) / "shop"
            source.write_text(
                "title,sku,price_usd\n" + "".join(f"Tea,T{k},21\n" for k in range(5001))
            )
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["compile", str(source), "--out", str(output)]), 0)
            data = json.loads((output / "catalog.json").read_bytes())
            self.assertEqual(len(data["products"][0]["variants"]), 5001)
            with source.open("rb+") as fh:
                fh.truncate(8_000_001)
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["compile", str(source), "--out", str(output)]), 2)
            self.assertIn("8 MB", err.getvalue())

    def test_03_jsonld_price_rejection_survives_cli_import(self):
        markup = b"""<script type="application/ld+json">
        {"@type":"Product","name":"Tea","sku":"JP-A",
         "offers":{"@type":"Offer","price":"1200","priceCurrency":"JPY"}}
        </script>"""
        docs = [scanner.Document(404)] * 6 + [scanner.Document(200, media="text/html", body=markup)]
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(scanner, "_public", return_value=True),
            patch.object(scanner.time, "sleep"),
            patch.object(scanner, "_http_get", side_effect=docs),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
        ):
            out = Path(td) / "shop"
            self.assertEqual(main(["compile", BASE, "--out", str(out)]), 2)
            self.assertIn("JPY", err.getvalue())
            self.assertIn("USD", err.getvalue())
            self.assertFalse(out.exists())

    def test_03_json_and_compiled_files(self):
        v = {"id": 1, "currency": "JPY", "price": "1200"}
        for variants in (
            [v],
            [{"variant_id": "A", "price_cents": 1200, "currency": "JPY"}],
            [
                {"variant_id": "A", "price_cents": 1, "currency": "USD"},
                {"variant_id": "B", "price_cents": 2, "currency": "EUR"},
            ],
        ):
            with self.subTest(variants=variants), tempfile.TemporaryDirectory() as work:
                file = Path(work) / "catalog.json"
                file.write_text(
                    json.dumps(
                        {
                            "products": [
                                {
                                    "title": "Tea",
                                    "id": "tea",
                                    "product_id": "tea",
                                    "variants": variants,
                                }
                            ]
                        }
                    )
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                    code = main(["compile", str(file), "--out", str(Path(work) / "out")])
                self.assertEqual(code, 2)
                self.assertIn("JPY" if len(variants) == 1 else "EUR", errors.getvalue())


class TestFieldwork(Offline):
    def test_10_no_targets_no_network(self):
        index = ROOT / "scripts/index.py"
        old = ROOT / "measure.py"
        for script, option in ((index, "--measure"), (old, "--live")):
            for extra in ([], ["--targets", str(ROOT / "scripts/brands.json")]):
                with (
                    self.subTest(script=script.name, extra=bool(extra)),
                    tempfile.TemporaryDirectory() as td,
                ):
                    out = str(Path(td) / "new")
                    argv = (
                        [str(script), option]
                        + (["--out"] if script == index else [])
                        + [out]
                        + extra
                    )
                    with (
                        patch.object(sys, "argv", argv),
                        patch(
                            "agent_storefront.audit.audit_url",
                            side_effect=AssertionError("Unrequested audit"),
                        ) as run,
                        patch(
                            "subprocess.run", side_effect=AssertionError("Unrequested scan")
                        ) as scan,
                        redirect_stderr(io.StringIO()) as err,
                    ):
                        with self.assertRaises(SystemExit) as caught:
                            runpy.run_path(str(script), run_name="__main__")
                        self.assertEqual(caught.exception.code, 2)
                        self.assertIn("--targets", err.getvalue())
                        self.assertFalse(Path(out).exists())
                        run.assert_not_called()
                        scan.assert_not_called()

    def test_10_collect_only_operator_targets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            targets = root / "owned.json"
            targets.write_text(json.dumps({"Example": BASE}))
            net = Network({GRAPH: graph()})

            def inspect(url, timeout):
                self.assertEqual(url, BASE)

                def read(*args):
                    return replace(net(*args), observed=utc())

                return audit(Shop(url, read=read))

            out = root / "fresh"
            argv = ["index.py", "--measure", "--targets", str(targets), "--out", str(out)]
            with (
                patch.object(sys, "argv", argv),
                patch.object(indexer, "audit_url", side_effect=inspect) as do,
                redirect_stdout(io.StringIO()),
            ):
                try:
                    indexer.main()
                except SystemExit as error:
                    self.fail(f"Explicit operator targets rejected with exit {error.code}")
            do.assert_called_once_with(BASE, timeout=12)
            self.assertEqual({h for h, _, _ in net.calls}, {"shop.example.org"})
            row = json.loads(next(out.glob("*.json")).read_bytes())["brands"][0]
            self.assertEqual((row["brand"], row["domain"]), ("Example", "shop.example.org"))
            self.assertIn("graphql_2026-10", row["receipts"])
            result = {
                "robots": {"http_status": 200},
                "documents": {},
                "confirmed_points": 0,
                "variants_found": 0,
            }
            argv = ["measure.py", "--live", str(root / "sample.json"), "--targets", str(targets)]
            with (
                patch.object(sys, "argv", argv),
                patch("subprocess.run") as runner,
                redirect_stdout(io.StringIO()),
            ):
                runner.return_value.returncode = 0
                runner.return_value.stdout = json.dumps(result)
                runpy.run_path(str(ROOT / "measure.py"), run_name="__main__")
            runner.assert_called_once()
            self.assertEqual(runner.call_args.args[0][2], BASE)

    def test_11_smoke_digests_consistent(self):
        item = {
            "product": "Sample name",
            "title": "A cup",
            "handle": "cup",
            "sku": "TEA-1",
            "variant_id": "111",
            "product_id": "123",
            "price": "19.50",
            "currency": "USD",
            "in_stock": True,
        }
        clean = public_record(
            {
                "search": item,
                "args": {"product_id_or_handle": "cup", "query": "TEA-1"},
                "comparison": {"lowest_in_stock": [item]},
            }
        )
        for field in ("product", "title", "handle", "sku", "variant_id", "product_id"):
            self.assertNotIn(field, clean["search"])
            self.assertEqual(clean["search"][field + "_sha256"], digest(item[field]))
        self.assertEqual(clean["search"], clean["comparison"]["lowest_in_stock"][0])
        self.assertEqual(clean["args"]["query_sha256"], clean["search"]["sku_sha256"])
        self.assertEqual(
            clean["args"]["product_id_or_handle_sha256"], clean["search"]["handle_sha256"]
        )
        self.assertEqual(clean["search"]["price"], "19.50")
        self.assertEqual(public_record(clean), clean)


class TestPromise(unittest.TestCase):
    def test_pages_social_preview_and_reserved_hero(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sys, "argv", ["build_pages.py", "--out", tmp]),
            patch.object(sys, "path", sys.path.copy()),
            redirect_stdout(io.StringIO()),
        ):
            runpy.run_path(str(ROOT / "scripts" / "build_pages.py"), run_name="__main__")
            page = (Path(tmp) / "index.html").read_text(encoding="utf-8")
            self.assertEqual(page, EXPLORER)
            png = (Path(tmp) / "og-preview.png").read_bytes()
            self.assertEqual(png, (ROOT / "og-preview.png").read_bytes())
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", png[16:24]), (1200, 630))
        tags = dict(re.findall(r'<meta (?:property|name)="([^"]+)" content="([^"]+)"', page))
        self.assertIn("Agent Storefront", tags["og:title"])
        self.assertTrue(tags["og:description"])
        self.assertEqual(tags["og:url"], "https://roamloop.github.io/storefront/")
        self.assertEqual(tags["og:image"], tags["og:url"] + "og-preview.png")
        self.assertEqual(tags["twitter:card"], "summary_large_image")
        hero = page.partition('<section class="hero"')[2].partition("</section>")[0]
        self.assertIn("mount https://your-store.example.com", hero)
        self.assertNotIn("allbirds.com", hero.lower())

    def test_04_keyboard_does_not_activate_close(self):
        code = EXPLORER.split("e.target===el('q')&&shown.length")[-1].split(
            "openBrand(shown[0],shown)"
        )[0]
        self.assertIn("e.isComposing", code)
        self.assertIn("e.preventDefault()", code)
        self.assertNotIn("blur()", code)

    def test_05_receipt_first_and_correct_tool_sets(self):
        self.assertIn("agent-storefront export-ui --source demo --out demo.html", README)
        self.assertIn("518.92", README)
        self.assertIn("8 local", README)
        self.assertIn("6 mounted", README)
        glama = "https://glama.ai/mcp/servers/roamloop/agent-storefront"
        badge = f"[![Agent Storefront MCP server]({glama}/badges/score.svg)]({glama})"
        self.assertIn(badge, README.splitlines()[:6])
        self.assertEqual(README.count(badge), 1)
        first_screenshot = re.search(r"^!\[.*?\]\((.*?)\)", README, re.MULTILINE)[1]
        self.assertIn("sample-order", first_screenshot)
        self.assertNotIn("uvx --from .", EXPLORER)
        self.assertNotIn("Run in the project folder", EXPLORER)
        self.assertIn("https://github.com/roamloop/agent-storefront", EXPLORER)
        self.assertNotIn("Development Status :: 4 - Beta", (ROOT / "pyproject.toml").read_text())

    def test_06_ranked_denominator(self):
        self.assertIn("median of 30 ranked stores", REPORT)
        self.assertNotIn("One observation", EXPLORER)

    def test_07_link_scope(self):
        self.assertIn("50 selected stores · 30 ranked · 25 links built · 0 opened", REPORT)
        self.assertIn("5 of 29 detected UCP profiles", REPORT)
        self.assertIn("constructed", EXPLORER)

    def test_08_compact_mobile_labels(self):
        for phrase in (
            "Show setup commands",
            "Your store",
            "Prepare commands",
            "Run locally",
            "50 家店铺的公开接口观察",
            "需要帮忙接入自己的店铺？可咨询固定费用试点。",
        ):
            self.assertIn(phrase, EXPLORER)

    def test_12_protocol_boundary(self):
        for runtime in (StorefrontRuntime(), LiveRuntime([BASE], read=Network({}))):
            request = {
                "id": 1,
                "method": "server/discover",
                "jsonrpc": "2.0",
                "params": {"_meta": {"protocolVersion": "2026-07-28"}},
            }
            self.assertEqual(runtime.handle_mcp(request)["error"]["code"], -32601)
            for pv in ("2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"):
                request.update(method="initialize", params={"protocolVersion": pv})
                self.assertEqual(
                    runtime.handle_mcp(request)["result"]["protocolVersion"], min(pv, "2025-11-25")
                )
        for phrase in ("2025-11-25", "2026-07-28", "server/discover", "initialize"):
            self.assertIn(phrase, README)

    def test_14_export_disclosure_and_install_scope(self):
        self.assertIn("HTML and ZIP exports contain", README)
        self.assertIn(
            f"github.com/roamloop/agent-storefront/releases/tag/v{__version__}", README.lower()
        )
        self.assertIn("4 MB", README)
        self.assertIn("8 MB", README)
        self.assertIn("5,000", README)
        self.assertIn("导出的 HTML 和 ZIP", README)
        meta = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        package = (ROOT / meta["readme"]).read_text()
        self.assertNotIn("proof/", package)
        self.assertNotIn("uvx --from .", package)
        self.assertIn("HTML and ZIP exports contain", package)
        self.assertIn("https://github.com/roamloop/agent-storefront", package)
