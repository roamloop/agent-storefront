"""Round 2 red/green reproductions. Only fixture HTTP, local files, stdio and loopback."""

from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from round2_cases import (
    ARM,
    ARM_CSV,
    ARM_DECLARED,
    ARM_OPTIONS,
    BAD_PRICES,
    BOX,
    CROSS,
    EU_ID,
    EU_QUERIES,
    EU_SKU,
    NEAR,
    TWINS,
    shop_json,
    table,
    twins,
)
from test_hardening import indexer
from test_live import BASE, GRAPH, WOO, Network, Offline, gql, graph, response, woo
from test_stage2 import cup, ids

from agent_storefront.audit import audit
from agent_storefront.catalog import parse_catalog_csv
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.contracts import ucp_search
from agent_storefront.live import LiveRuntime
from agent_storefront.server import create_server
from agent_storefront.shop import Shop
from agent_storefront.transport import utc

ROOT = Path(__file__).resolve().parents[1]


def option(vid, title, sku, price="10", stock=True):
    return {
        "id": f"gid://shopify/ProductVariant/{vid}",
        "title": title,
        "sku": sku,
        "availableForSale": stock,
        "price": {"amount": price, "currencyCode": "USD"},
    }


def fixture(title, *variants, more=False, plan=False):
    row = gql(more=more)
    row.update(title=title, requiresSellingPlan=plan)
    row["variants"]["nodes"] = list(variants)
    return row


def mount(product):
    return LiveRuntime([BASE], read=Network({GRAPH: graph(product)}))


def matches(api, query, **filters):
    return ids(api.invoke("store_search", {"query": query, **filters}))


def lowest(api, query):
    return api.invoke("store_compare", {"query": query})["stores"][0]["lowest_in_stock"]


def local_ids(runtime, query, **filters):
    return ids(runtime.search_catalog(query, **filters))


def ucp_ids(runtime, query, **filters):
    result = ucp_search(runtime, {"query": query, **filters})
    return [v["id"] for p in result["products"] for v in p["variants"]]


class TestSelection(Offline):
    def test_a_no_automatic_handoff_for_partial_or_compatible_text(self):
        for name, (title, label, sku, query) in NEAR.items():
            with self.subTest(case=name):
                api = mount(fixture(title, option(80, label, sku)))
                self.assertNotIn("handoff", api.preview(query)[0])
                self.assertEqual(api.preview(sku)[0]["handoff"]["variant_id"], "80")
        api = mount(fixture("Travel Cup", option(110, "Blue", "MUG-Blue")))
        self.assertNotIn("handoff", api.preview("Travel cup")[0])
        self.assertEqual(api.preview("Blue travel cup")[0]["handoff"]["variant_id"], "110")

    def test_a_no_lowest_offer_or_qualified_hit(self):
        for name, (title, label, sku, query) in NEAR.items():
            with self.subTest(case=name):
                api = mount(fixture(title, option(80, label, sku)))
                self.assertEqual(lowest(api, query), [])
                self.assertEqual(matches(api, query, in_stock_only=True), [])
                self.assertEqual(matches(api, sku), ["80"])

    def test_a_code_boundaries_both_sides_and_compatibility(self):
        for actual in ("RL-L+", "RL-L+2", "AA+RL-L", "RL-L/A", "RL-L.C", "RL-L_B", "RL-L-P"):
            with self.subTest(actual=actual):
                api = mount(fixture("Rails", option(80, actual, actual)))
                self.assertEqual(matches(api, "RL-L"), [])
                self.assertNotIn("handoff", api.preview("RL-L")[0])
                self.assertEqual(matches(api, actual), ["80"])
        for label in ("Fits RL-L", "For RL-L", "Suitable for RL-L", "RL-L compatible"):
            with self.subTest(label=label):
                api = mount(fixture("Rail sleeve", option(80, label, "CASE")))
                self.assertEqual(lowest(api, "RL-L"), [])
                self.assertNotIn("handoff", api.preview("RL-L")[0])

    def test_a_local_mcp_and_ucp_exclude_suggestions(self):
        for name, (title, label, sku, query) in NEAR.items():
            with self.subTest(case=name):
                runtime = StorefrontRuntime(
                    parse_catalog_csv(table(BOX, (title, label, sku, sku, 5, "USD", True, True)))
                )
                self.assertEqual(local_ids(runtime, query), [])
                self.assertEqual(ucp_ids(runtime, query, in_stock_only=True), [])
                self.assertEqual(local_ids(runtime, sku), [sku])

    def test_b_parent_phrases_and_qualifiers(self):
        original = StorefrontRuntime(parse_catalog_csv(ARM_CSV))
        for rt in (
            StorefrontRuntime(),
            original,
            StorefrontRuntime(parse_catalog_csv(ARM_DECLARED)),
        ):
            for query in (ARM, "Follower Arm Kit", "Follower"):
                with self.subTest(query=query):
                    expected = [v[2] for v in ARM_OPTIONS]
                    self.assertEqual(local_ids(rt, query, in_stock_only=True), expected)
                    self.assertEqual(ucp_ids(rt, query, in_stock_only=True), expected)
            for query in ("Follower Arm Kit EU/UK", EU_SKU + " " + ARM):
                with self.subTest(query=query):
                    self.assertEqual(local_ids(rt, query, in_stock_only=True), [])
                    self.assertEqual(ucp_ids(rt, query), [])
            for query in EU_QUERIES:
                with self.subTest(query=query):
                    if rt is original and query in (ARM + " EU/UK", "EU/UK plug"):
                        self.assertEqual(local_ids(rt, query), [])
                        self.assertEqual(ucp_ids(rt, query), [])
                        continue
                    self.assertEqual(local_ids(rt, query, in_stock_only=True), [EU_ID])
                    self.assertEqual(ucp_ids(rt, query, in_stock_only=True), [EU_ID])
                    offer = rt.search_catalog(query)["products"][0]["variants"][0]
                    self.assertEqual(
                        (offer["sku"], offer["price_cents"], offer["currency"]),
                        (EU_SKU, 25400, "USD"),
                    )
                    quote = rt.create_checkout(
                        [{"variant_id": offer["variant_id"], "quantity": 2}],
                        promo_code="AGENT10",
                        shipping_tier="express",
                    )
                    self.assertEqual(quote["totals"]["total_cents"], 51892)

    def test_b_title_in_live_search_preserves_choices(self):
        api = mount(
            fixture(
                ARM,
                *(
                    option(n, label, sku, price)
                    for n, (label, sku, _, price) in enumerate(ARM_OPTIONS, 101)
                ),
            )
        )
        for query in (ARM, "Follower Arm Kit", "Follower"):
            with self.subTest(query=query):
                self.assertEqual(matches(api, query), ["101", "102", "103"])
                self.assertNotIn("handoff", api.preview(query)[0])
        for query in (ARM + " EU/UK", "EU/UK plug"):
            self.assertNotIn("handoff", api.preview(query)[0])
            self.assertEqual(lowest(api, query), [])
        declared = fixture(
            ARM,
            *(
                option(n, label, sku, price)
                for n, (label, sku, _, price) in enumerate(ARM_OPTIONS, 101)
            ),
        )
        declared["variants"]["nodes"][1]["selectedOptions"] = [{"value": "EU/UK plug"}]
        api = mount(declared)
        for query in (ARM + " EU/UK", ARM + " " + EU_SKU, ARM + " 102", "EU/UK plug"):
            with self.subTest(query=query):
                self.assertEqual(matches(api, query), ["102"])
                self.assertEqual(lowest(api, query)[0]["price"], "254.00")
        colors = cup()
        colors["title"] = "Travel cup in Blue, Green, Orange, Purple and Crimson"
        self.assertEqual(matches(mount(colors), "Travel cup Purple", max_price=9), [])
        self.assertEqual(matches(mount(colors), "Blue Purple"), [])
        self.assertEqual(matches(mount(colors), "Travel cup in Blue"), [])
        self.assertEqual(lowest(mount(colors), "Travel cup in Blue"), [])
        self.assertEqual(matches(mount(colors), colors["title"] + " Blue"), ["110"])
        self.assertEqual(matches(mount(colors), "Travel cup in Blue Purple"), [])
        self.assertFalse(mount(colors).preview("Blue Purple")[0].get("suggestions"))

    def test_b_stdio_and_loopback_mcp_ucp(self):
        cases = [
            (ARM, [v[2] for v in ARM_OPTIONS]),
            ("Follower Arm Kit", [v[2] for v in ARM_OPTIONS]),
        ]
        cases += [(q, [EU_ID]) for q in EU_QUERIES]
        requests = [
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {
                    "name": "store_search_catalog",
                    "arguments": {"query": q, "in_stock_only": True},
                },
            }
            for i, (q, _) in enumerate(cases, 1)
        ]
        stream = io.StringIO("".join(json.dumps(r) + "\n" for r in requests))
        with patch("sys.stdin", stream), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["mcp", "--source", "demo"]), 0)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        with create_server(port=0) as srv:
            worker = threading.Thread(
                target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
            )
            worker.start()

            def post(path, body):
                conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                try:
                    conn.request(
                        "POST", path, json.dumps(body), {"Content-Type": "application/json"}
                    )
                    r = conn.getresponse()
                    self.assertEqual(r.status, 200)
                    return json.load(r)
                finally:
                    conn.close()

            try:
                for (q, expected), req, res in zip(cases, requests, replies, strict=True):
                    mcp = post("/mcp", req)
                    ucp = post("/ucp/catalog/search", req["params"]["arguments"])
                    for method, values in (
                        ("stdio", ids(res["result"]["structuredContent"])),
                        ("http", ids(mcp["result"]["structuredContent"])),
                        ("ucp", [v["id"] for p in ucp["products"] for v in p["variants"]]),
                    ):
                        with self.subTest(method=method, query=q):
                            self.assertEqual(values, expected)
            finally:
                srv.shutdown()
                worker.join(3)

    def test_c_literal_and_normalized_collision_across_protocols(self):
        for available, sold, ambiguous in TWINS:
            rt = StorefrontRuntime(parse_catalog_csv(twins(available, sold)))
            for key, expected in (
                (sold, [sold]),
                (available, [available]),
                # Strasse folds onto the ASCII STRASSE only. The ß stays literal.
                (ambiguous, [sold] if ambiguous == "Strasse" else []),
                ("Tea " + sold, [sold]),
            ):
                with self.subTest(key=key):
                    self.assertEqual(local_ids(rt, key), expected)
                    self.assertEqual(ucp_ids(rt, key), expected)
                    filtered = expected if key == available else []
                    self.assertEqual(local_ids(rt, key, in_stock_only=True), filtered)
                    self.assertEqual(ucp_ids(rt, key, in_stock_only=True), filtered)
                    self.assertEqual(local_ids(rt, key, max_price_cents=1500), filtered)

    def test_c_live_ties_never_resolved_by_stock_or_price(self):
        for available, sold, ambiguous in TWINS:
            for reverse in (False, True):
                variants = [
                    option(80, "Small", available, "12"),
                    option(81, "Large", sold, "22", False),
                ]
                if reverse:
                    variants.reverse()
                api = mount(fixture("Tea", *variants))
                for q in (sold, ambiguous, "Tea " + sold):
                    with self.subTest(reverse=reverse, key=q):
                        self.assertEqual(matches(api, q, in_stock_only=True), [])
                        self.assertEqual(matches(api, q, max_price=15), [])
                        self.assertEqual(lowest(api, q), [])
                        self.assertNotIn("handoff", api.preview(q)[0])
                        self.assertEqual(
                            matches(api, q), ["81"] if q != ambiguous or q == "Strasse" else []
                        )
                with self.subTest(reverse=reverse, available=available):
                    self.assertEqual(
                        api.preview(available)[0].get("handoff", {}).get("variant_id"), "80"
                    )
        self.assertEqual(matches(mount(gql()), "  Ｒｌ－Ｓ  "), [])
        self.assertEqual(matches(mount(gql()), "  Rl-S  "), ["80"])

    def test_c_cross_field_tie_and_duplicate_ids(self):
        rt = StorefrontRuntime(parse_catalog_csv(CROSS))
        for key in ("TEA-1", "Tea-1", "Tea TEA-1"):
            with self.subTest(key=key):
                self.assertEqual(local_ids(rt, key, in_stock_only=True), [])
                self.assertEqual(local_ids(rt, key, max_price_cents=1500), [])
                self.assertEqual(ucp_ids(rt, key), [])
        self.assertEqual(local_ids(rt, "SML"), ["TEA-1"])
        self.assertEqual(local_ids(rt, "LARGE"), ["LARGE"])
        api = mount(
            fixture("Tea", option(80, "Small", "SML"), option(81, "Large", "80", stock=False))
        )
        self.assertEqual(matches(api, "80", in_stock_only=True), [])
        self.assertEqual(lowest(api, "80"), [])
        self.assertNotIn("handoff", api.preview("80")[0])

    def test_c_literal_across_parent_products_and_refreshed_detail(self):
        a = fixture("Green tea", option(80, "Short", "tea-1"))
        b = fixture("White tea", option(81, "Long", "TEA-1", stock=False))
        b.update(id="gid://shopify/Product/99", handle="white-tea")

        def route(body):
            return graph(b) if "Detail" in body["query"] else graph(a)

        api = LiveRuntime([BASE], read=Network({GRAPH: route}))
        api.invoke("store_get_variants", {"product_id_or_handle": "99"})
        self.assertEqual(matches(api, "TEA-1"), ["81"])
        self.assertEqual(matches(api, "TEA-1", in_stock_only=True), [])
        self.assertEqual(matches(api, "Tea-1"), [])
        self.assertEqual(matches(api, "tea-1"), ["80"])


def pack(size, required):
    return fixture(
        "Sample pack",
        *(option(100 + n, f"Size {n}", f"PACK-{n}") for n in range(1, size + 1)),
        more=size < 17,
        plan=required,
    )


class TestRevocation(Offline):
    def assert_refused(self, api, vid):
        with self.assertRaises(ValueError):
            api.invoke("store_build_checkout_link", {"items": [{"variant_id": vid, "quantity": 1}]})

    def test_d_plan_change_drops_cached_tail_and_completeness(self):
        net = Network({GRAPH: graph(pack(17, False))})
        api = LiveRuntime([BASE], read=net)
        detail = api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        self.assertTrue(detail["variants"][16]["checkout_link"])
        net.routes[GRAPH] = graph(pack(16, True))
        result = api.invoke("store_search", {"query": "PACK-17", "in_stock_only": True})
        self.assertTrue(all(p["more_variants"] for p in result["products"]))
        self.assertFalse(any(v["checkout_link"] for p in result["products"] for v in p["variants"]))
        self.assertNotIn("handoff", api.preview("PACK-17")[0])
        for vid in ("101", "117"):
            self.assert_refused(api, vid)
        # The transport can still hold the previous complete detail response.
        detail = api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        self.assertFalse(any(v["checkout_link"] for v in detail["variants"]))
        self.assertTrue(detail["more_variants"] or len(detail["variants"]) == 17)
        self.assert_refused(api, "117")

    def test_d_plan_change_with_an_empty_variant_page(self):
        net = Network({GRAPH: graph(pack(17, False))})
        api = LiveRuntime([BASE], read=net)
        api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        net.routes[GRAPH] = graph(pack(0, True))
        matches(api, "PACK-17")
        self.assert_refused(api, "117")
        self.assert_refused(api, "101")

    def test_d_plan_toggle_cannot_restore_unseen_tail(self):
        net = Network({GRAPH: graph(pack(17, False))})
        api = LiveRuntime([BASE], read=net)
        api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        net.routes[GRAPH] = graph(pack(16, True))
        matches(api, "PACK-17")
        self.assert_refused(api, "117")
        partial = pack(16, False)
        del partial["requiresSellingPlan"]
        net.routes[GRAPH] = graph(partial)
        matches(api, "PACK-11")
        self.assert_refused(api, "111")
        net.routes[GRAPH] = graph(pack(16, False))
        matches(api, "PACK-12")
        self.assert_refused(api, "117")
        self.assertEqual(api.preview("PACK-12")[0].get("handoff"), None)
        net.routes[GRAPH] = graph(pack(17, False))
        self.assertEqual(matches(api, "Size 17"), ["117"])
        self.assertEqual(api.preview("PACK-17")[0]["handoff"]["variant_id"], "117")

    def test_d_null_detail_revokes_both_aliases_until_newer_positive(self):
        for detail in ("42", "rail-kit", "gid://shopify/Product/42"):
            with self.subTest(detail=detail):
                net = Network({GRAPH: graph(gql(more=True))})
                api = LiveRuntime([BASE], read=net)
                self.assertEqual(matches(api, "rail"), ["80", "81"])
                net.routes[GRAPH] = response({"data": {"product": None}})
                with self.assertRaisesRegex(ValueError, "Product not found"):
                    api.invoke("store_get_variants", {"product_id_or_handle": detail})
                self.assert_refused(api, "80")
                net.routes[GRAPH] = response({"data": {"search": {"nodes": []}}})
                self.assertEqual(matches(api, "RL-S"), [])
                self.assertEqual(lowest(api, "RL-S"), [])
                self.assertNotIn("handoff", api.preview("RL-S")[0])
                self.assertEqual(matches(api, "rail"), [])  # positive cache precedes the null
                self.assert_refused(api, "80")
                net.routes[GRAPH] = graph(gql(price="18.00"))
                self.assertEqual(matches(api, "Rail Kit Short"), ["80"])
                self.assertEqual(api.preview("RL-S")[0]["handoff"]["variant_id"], "80")
                self.assertEqual(lowest(api, "RL-S")[0]["price"], "18.00")

    def test_d_only_definitive_null_revokes_and_other_products_survive(self):
        second = fixture("Travel cup", option(120, "Orange", "CUP-ORG"))
        second.update(id="gid://shopify/Product/51", handle="orange-cup")
        net = Network({GRAPH: response({"data": {"search": {"nodes": [gql(more=True), second]}}})})
        api = LiveRuntime([BASE], read=net)
        matches(api, "rail")
        net.routes[GRAPH] = response({"data": {"search": {"nodes": []}}})
        self.assertEqual(matches(api, "RL-S"), ["80"])
        net.routes[GRAPH] = response(
            {"data": {"product": None}, "errors": [{"message": "field unavailable"}]}
        )
        with self.assertRaises(ValueError):
            api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        self.assertEqual(
            api.invoke(
                "store_build_checkout_link", {"items": [{"variant_id": "80", "quantity": 1}]}
            )["opened"],
            False,
        )
        net.routes[GRAPH] = response({"data": {"product": None}})
        with self.assertRaises(ValueError):
            api.invoke("store_get_variants", {"product_id_or_handle": "rail-kit"})
        self.assert_refused(api, "80")
        self.assertEqual(
            api.invoke(
                "store_build_checkout_link", {"items": [{"variant_id": "120", "quantity": 1}]}
            )["opened"],
            False,
        )

    def test_d_null_overrides_previously_eligible_historical_reads(self):
        net = Network({GRAPH: graph(gql(more=True))})
        api = LiveRuntime([BASE], read=net)
        matches(api, "rail")
        net.routes[GRAPH] = response({"data": {"product": None}})
        with self.assertRaises(ValueError):
            api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        net.routes[GRAPH] = response({"data": {"search": {"nodes": []}}})
        self.assertEqual(lowest(api, "RL-S"), [])
        self.assertEqual(matches(api, "rail"), [])
        self.assert_refused(api, "80")
        net.routes[GRAPH] = graph(gql(more=True))
        self.assertEqual(matches(api, "Rail Kit"), ["80", "81"])
        # Replaying the earlier negative detail must not cancel the new evidence.
        with self.assertRaises(ValueError):
            api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        api.invoke("store_build_checkout_link", {"items": [{"variant_id": "80", "quantity": 1}]})


class TestCatalog(unittest.TestCase):
    def compile(self, source, problem=None, *, raw_json=False):
        with tempfile.TemporaryDirectory() as tmp:
            csv = isinstance(source, str) and not raw_json
            path = Path(tmp) / ("input.csv" if csv else "input.json")
            path.write_text(source if csv or raw_json else json.dumps(source), encoding="utf-8")
            out = Path(tmp) / "output"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                status = main(["compile", str(path), "--out", str(out)])
            if problem:
                self.assertEqual((status, out.exists()), (2, False), err.getvalue())
                self.assertIn(problem, err.getvalue())
                return None
            self.assertEqual(status, 0, err.getvalue())
            return json.loads((out / "catalog.json").read_bytes())

    def test_e_supplied_unrepresentable_price_rejected_before_write(self):
        for price in (*BAD_PRICES, 12.345, 0.0001, True, "NaN", -1, "100000000.01", []):
            with self.subTest(price=price):
                self.compile(shop_json(price=price, currency="USD"), "price")
        with self.subTest("exact decimal token"):
            self.compile(
                json.dumps(shop_json(price="amt")).replace('"amt"', "12.34000000000000001"),
                "price",
                raw_json=True,
            )

    def test_e_invalid_second_variant_cannot_create_a_partial_bundle(self):
        data = shop_json(price="12.00")
        data["products"][0]["variants"].append({"id": 112, "price": "12.345", "currency": "USD"})
        self.compile(data, "price")
        data["products"][0]["variants"][1] = {"id": 112, "price_usd": "4", "price": "2"}
        self.compile(data, "price")

    def test_e_absent_blank_and_zero_prices_are_distinct(self):
        for fields, expected in (
            ({}, None),
            ({"price": None}, None),
            ({"price": ""}, None),
            ({"price": "  "}, None),
            ({"price": "0"}, 0),
            ({"price": "12.3400"}, 1234),
            ({"price_usd": "12.34"}, 1234),
        ):
            with self.subTest(fields=fields):
                v = self.compile(shop_json(**fields))["products"][0]["variants"][0]
                self.assertEqual(v["price_cents"], expected)

    def test_e_currency_inherits_first_nonempty_code(self):
        for blank in ("", "  ", None):
            with self.subTest(blank=blank):
                self.compile(shop_json(unit="JPY", currency=blank, price="1200"), "JPY")
                data = shop_json(unit="USD", price="12.34", currency=blank)
                data["products"][0]["currency"] = "EUR"
                v = self.compile(data)["products"][0]["variants"][0]
                self.assertEqual((v["currency"], v["price_cents"]), ("EUR", 1234))
        compiled = {
            "product_id": "P",
            "title": "Cup",
            "variants": [{"variant_id": "V", "price_cents": 1200, "currency": ""}],
        }
        with self.subTest("compiled currency"):
            self.compile({"currency": "JPY", "products": [compiled]}, "JPY")
            self.assertEqual(
                self.compile({"currency": "USD", "products": [compiled]})["currency"], "USD"
            )

    def test_p2_2_stock_aliases_vendor_and_conflicts(self):
        for data in (
            "title,variant,sku,price_usd,vendor,available\nTea,Small,SML,12,Alto,true\n",
            [{"title": "Tea", "sku": "SML", "vendor": "Alto", "price_usd": 12, "available": True}],
            shop_json(price="10.00", in_stock="1"),
        ):
            with self.subTest(data=data):
                catalog = self.compile(data)
                self.assertEqual(catalog["products"][0]["vendor"], "Alto")
                self.assertTrue(local_ids(StorefrontRuntime(catalog), "Alto", in_stock_only=True))
        for data in (
            "title,sku,available,in_stock\nTea,T,true,false\n",
            shop_json(price="2.00", in_stock=False),
            [{"title": "Tea", "sku": "T", "available": "no", "in_stock": "yes"}],
            {
                "products": [
                    {
                        "title": "Tea",
                        "product_id": "a",
                        "variants": [
                            {
                                "variant_id": "b",
                                "price_cents": 100,
                                "in_stock": True,
                                "available": False,
                            }
                        ],
                    }
                ]
            },
        ):
            with self.subTest(data=data):
                self.compile(data, "in_stock")

    def test_p2_2_quoting_is_strict_even_after_a_multiline_field(self):
        for bad, line in [
            ('title,sku\n1" nut,NUT\n', 2),
            ('title,sku\r\n"Perfect\r\ncup",P\r\n\r\n1" nut,NUT\r\n', 5),
        ]:
            with self.subTest(line=line):
                self.compile(bad, f"row {line}")
        ok = self.compile('title,sku\n"1"" nut",NUT\n')
        self.assertEqual(ok["products"][0]["title"], '1" nut')


class TestPolish(Offline):
    def test_p2_1_receipt_preset_and_language_refresh(self):
        page = (ROOT / "studio-v1.html").read_text(encoding="utf-8")
        self.assertIn("Featured preset", page)
        self.assertIn("Matched:", page)
        self.assertIn("renderReceipt", page)

    def test_p2_2_observation_heading(self):
        self.assertIn(
            "50 家店铺的公开接口观察", (ROOT / "studio-v1.html").read_text(encoding="utf-8")
        )

    def test_p2_3_measured_woo_report_refers_only_to_its_own_files(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            target = folder / "manifest.json"
            target.write_text(json.dumps({"Demo": BASE}))
            out = folder / "new"
            argv = ["index.py", "--measure", "--targets", str(target), "--out", str(out)]
            net = Network({WOO + "?per_page=12": response([woo()])})

            def collect(url, timeout):
                self.assertEqual(url, BASE)
                return audit(Shop(url, read=lambda *a: replace(net(*a), observed=utc())))

            with (
                patch.object(sys, "argv", argv),
                patch.object(indexer, "audit_url", side_effect=collect),
                redirect_stdout(io.StringIO()),
            ):
                indexer.main()
            report = next(out.glob("*.md")).read_text(encoding="utf-8")
            self.assertIn("WooCommerce", report.partition("## Collection notes")[2])
            self.assertNotIn("Shopify", report)
            self.assertNotIn("proof folder", report)
            self.assertNotIn("studio-v1.html", report)
            self.assertNotIn("1 ranked stores", report)
            linked = re.findall(r"\]\(([^#:)]+)\)", report)
            self.assertEqual(
                set(linked), {p.name for p in out.iterdir() if p.suffix in (".csv", ".json")}
            )
            self.assertTrue(all((out / name).is_file() for name in linked))

    def test_p2_3_archived_notes_count_the_ranked_adapters(self):
        md = (ROOT / "INDEX_2027_01.md").read_text(encoding="utf-8")
        notes = md.partition("## Collection notes")[2]
        for label, count in (("Shopify", 23), ("WooCommerce", 4), ("Schema.org", 3)):
            self.assertIn(f"{count} {label}", notes)
        self.assertIn("(studio-v1.html)", md)
