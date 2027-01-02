"""Buyer-facing checks across the CLI, MCP, loopback HTTP and injected mounted reads."""

import io
import json
import sys
import tempfile
import threading
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from decimal import Decimal
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from round7_cases import (
    FLAGS,
    LAYOUTS,
    OPTIONS,
    UNSAFE,
    fallback_handle,
    fixture,
    flag,
    pair,
    public,
)
from test_live import BASE, GRAPH, PROFILE, WOO, Network, Offline, Response, manifest, rpc, woo
from test_round2 import local_ids, lowest, matches, ucp_ids
from test_round5 import explicit

from agent_storefront.catalog import (
    catalog_scalar,
    load_catalog_file,
    parse_jsonld_products,
    stock_flag,
)
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.live import LiveRuntime
from agent_storefront.server import create_server

PUBLIC = "/products.json?limit=20"


def body(source):
    return Response(200, source.encode(), "application/json")


def graph_pair(token, reverse):
    rows = json.loads(pair(token='"TOKEN"', reverse=reverse))
    nodes = []
    for row in rows[1:]:
        nodes.append(
            {
                "id": "gid://shopify/ProductVariant/" + row["variant_id"],
                "sku": row["sku"],
                "title": row["variant"],
                "price": {"amount": row["price_usd"], "currencyCode": "USD"},
                "availableForSale": row["in_stock"],
                "selectedOptions": row["selectedOptions"],
            }
        )
    tea = {
        "id": "gid://shopify/Product/42",
        "title": "Tea",
        "handle": "tea",
        "variants": {"nodes": nodes, "pageInfo": {"hasNextPage": False}},
    }
    raw = json.dumps({"data": {"search": {"nodes": [tea]}}})
    return body(raw.replace('"TOKEN"', token))


def variants(data):
    return [v for p in data["products"] for v in p["variants"]]


def line(vid):
    return {"items": [{"variant_id": vid, "quantity": 1}]}


@contextmanager
def loopback(rt):
    with create_server(port=0, runtime=rt) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.005})
        thread.start()

        def post(path, args):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request("POST", path, json.dumps(args), {"Content-Type": "application/json"})
                response = conn.getresponse()
                return response.status, json.load(response)
            finally:
                conn.close()

        try:
            yield post
        finally:
            server.shutdown()
            thread.join(2)


class TestMountedTokens(Offline):
    def test_exact_public_ids_skus_and_cli_preview_in_both_orders(self):
        for reverse in (False, True):
            for key, vid in (("id", "81"), ("sku", "99"), ("product_id", "81"), ("handle", "81")):
                for token in ("81.0", "81", "8.1e1", "810e-1", '"81"'):
                    with self.subTest(key=key, token=token, reverse=reverse):
                        net = Network({PUBLIC: body(public(key, token, reverse))})
                        api = LiveRuntime([BASE], read=net)
                        view = api.preview("81")[0]
                        self.assertEqual(view["source"], "shopify_products_json")
                        self.assertEqual(view["status"], "ok")
                        self.assertEqual(view["products"][0]["matched_by"], "identifier")
                        if key == "product_id":
                            self.assertEqual(view["products"][0]["product_id"], "81")
                        if key == "handle":
                            self.assertEqual(view["products"][0]["handle"], "81")
                        (v,) = variants(view)
                        self.assertEqual(v["variant_id"], vid)
                        self.assertEqual(v["sku"], "81" if key == "sku" else "LARGE")
                        self.assertIs(v["in_stock"], False)
                        self.assertNotIn("handoff", view)
                        self.assertEqual(matches(api, "81", in_stock_only=True), [])
                        self.assertEqual(lowest(api, "81"), [])
                        if token == "81.0":
                            with (
                                patch("agent_storefront.transport._read", net),
                                redirect_stdout(io.StringIO()) as log,
                            ):
                                self.assertEqual(main(["mount", BASE, "--preview", "81"]), 0)
                            self.assertEqual(json.loads(log.getvalue()), [view])

    def test_unrepresentable_keys_never_authorize_a_survivor(self):
        for reverse in (False, True):
            for key in ("id", "sku", "product_id", "handle"):
                for token in (*UNSAFE, "NaN", "Infinity", "-Infinity"):
                    with self.subTest(key=key, token=token, reverse=reverse):
                        net = Network({PUBLIC: body(public(key, token, reverse))})
                        api = LiveRuntime([BASE], read=net)
                        view = api.preview("81")[0]
                        self.assertEqual(view["status"], "incomplete")
                        self.assertNotIn("handoff", view)
                        for p in view["products"]:
                            self.assertTrue(p["incomplete"])
                            self.assertEqual(p["matched_by"], "manual")
                            self.assertFalse(any(v["checkout_link"] for v in p["variants"]))
                        self.assertEqual(lowest(api, "81"), [])
                        self.assertEqual(matches(api, "81", in_stock_only=True), [])
                        with self.assertRaises(ValueError):
                            explicit(api, "80")

    def test_bad_page_withdraws_cached_eligibility_until_fresh_read(self):
        for key in ("id", "product_id", "sku"):
            with self.subTest(key=key):
                net = Network({PUBLIC: body(public())})
                api = LiveRuntime([BASE], ttl=0, read=net)
                self.assertEqual(api.preview("SMALL")[0]["handoff"]["variant_id"], "80")
                net.routes[PUBLIC] = body(public(key, "1e-400"))
                self.assertEqual(api.preview("81")[0]["status"], "incomplete")
                with self.assertRaises(ValueError):
                    explicit(api)
                net.routes[PUBLIC] = body(public())
                self.assertEqual(api.preview("SMALL")[0]["handoff"]["variant_id"], "80")

    def test_unidentified_public_feed_cannot_fall_through_to_another_offer(self):
        net = Network(
            {
                PUBLIC: body('{"products":[{"id":1e-400,"variants":[{"id":81.0}]}]}'),
                WOO + "?search=81&per_page=12": body(json.dumps([woo(81)])),
            }
        )
        api = LiveRuntime([BASE], read=net)
        view = api.preview("81")[0]
        self.assertEqual(view["status"], "incomplete")
        self.assertNotIn("handoff", view)
        self.assertEqual(lowest(api, "81"), [])
        self.assertFalse(any(path.startswith(WOO) for path in net.paths()))

    def test_colliding_ids_and_invalid_aliases_make_the_page_incomplete(self):
        for reverse in (False, True):
            for source in (
                public("id", "80.0", reverse),
                public("id", "0.0", reverse),
                public("id", '"81.0"', reverse),
                public("variant_id", "81.0", reverse),
                public("product_id", "41.0", reverse),
                public("id", "9" * 5000, reverse),
                public(reverse=reverse).replace('"sku": "LARGE"', '"product_id": 1e-400'),
            ):
                with self.subTest(source=source):
                    api = LiveRuntime([BASE], read=Network({PUBLIC: body(source)}))
                    for q in ("81", "80", "SMALL"):
                        view = api.preview(q)[0]
                        self.assertEqual(view["status"], "incomplete")
                        self.assertNotIn("handoff", view)
                        self.assertEqual(lowest(api, q), [])

    def test_mounted_stock_keeps_ambiguous_flags_unknown(self):
        for token, expected in FLAGS:
            with self.subTest(token=token):
                src = fixture("products").replace('"available":true', '"available":' + token)
                api = LiveRuntime([BASE], read=Network({PUBLIC: body(src)}))
                view = api.preview("SMALL")[0]
                (v,) = variants(view)
                self.assertIs(v["in_stock"], expected)
                self.assertEqual("handoff" in view, expected is True)
                self.assertEqual(bool(lowest(api, "SMALL")), expected is True)

    def test_graphql_numeric_selected_options_and_opaque_text(self):
        for reverse in (False, True):
            for token in ("81.0", "81", "8.1e1", '"81"', "81.0000000000000001", '"81.0"'):
                with self.subTest(token=token, reverse=reverse):
                    doc = graph_pair(token, reverse)
                    api = LiveRuntime([BASE], read=Network({GRAPH: doc}))
                    view = api.preview("81")[0]
                    if token == '"81.0"':
                        self.assertEqual(view["handoff"]["variant_id"], "80")
                        self.assertEqual(matches(api, "81.0"), ["99"])
                        self.assertEqual(lowest(api, "81.0"), [])
                        continue
                    if token == "81.0000000000000001":
                        self.assertEqual(view["status"], "incomplete")
                    else:
                        self.assertEqual(view["status"], "ok")
                        self.assertCountEqual(matches(api, "81"), ["80", "99"])
                        self.assertEqual(matches(api, "81", in_stock_only=True), ["80"])
                    self.assertEqual(view["products"][0]["matched_by"], "manual")
                    self.assertNotIn("handoff", view)
                    self.assertEqual(lowest(api, "81"), [])

    def test_precision_survives_json_and_event_stream_transport(self):
        for doc in (
            body('{"id":1,"result":81.0000000000000001}'),
            Response(200, b'data: {"id":1,"result":81.0000000000000001}\n\n', "text/event-stream"),
        ):
            self.assertEqual(doc.json(catalog=True)["result"], Decimal("81.0000000000000001"))
        with self.assertRaises(ValueError):
            catalog_scalar(float("81.0000000000000001"), "id")
        self.assertIsNone(stock_flag(float("1.0000000000000001")))
        self.assertIsNone(stock_flag(float("1e-400")))

    def test_native_catalog_structured_and_text_blocks_keep_original_tokens(self):
        for mode in ("structuredContent", "content"):
            for token in ("81.0", "81.0000000000000001", '"81.0"'):
                with self.subTest(mode=mode, token=token):
                    raw = (
                        '{"products":[{"id":42.0,"title":"Tea","variants":['
                        '{"id":80,"title":"81","sku":"SMALL","availability":{"available":1.0},'
                        '"price":{"amount":1000,"currency":"USD"}},'
                        '{"id":TOKEN,"title":"Large","sku":"LARGE","availability":{"available":0.0},'
                        '"price":{"amount":2200,"currency":"USD"}}]}]}'
                    ).replace("TOKEN", token)

                    def native(request, mode=mode, raw=raw):
                        if request["method"] == "tools/list":
                            return rpc({"tools": [{"name": "search_catalog", "inputSchema": {}}]})
                        if mode == "content":
                            return rpc({"content": [{"type": "text", "text": raw}]})
                        return body('{"id":1,"result":{"structuredContent":' + raw + "}}")

                    net = Network({"/.well-known/ucp": manifest(), "/api/ucp/mcp": native})
                    with patch("agent_storefront.transport.public_addresses"):
                        api = LiveRuntime([BASE], profile=PROFILE, read=net)
                    view = api.preview("81")[0]
                    self.assertNotIn("handoff", view)
                    self.assertEqual(lowest(api, "81"), [])
                    if token == "81.0":
                        self.assertEqual(view["source"], "ucp_mcp")
                        self.assertEqual(matches(api, "81"), ["81"])
                        self.assertIs(variants(view)[0]["in_stock"], False)
                    else:
                        self.assertEqual(view["status"], "incomplete")

    def test_woo_variation_attributes_keep_ties_separate_from_parent_terms(self):
        for reverse in (False, True):
            parent = woo(42.0, kind="variable")
            parent["attributes"] = [{"name": "Size", "terms": [{"name": "81"}]}]
            parent["variations"] = [
                dict(woo(80, kind="variation"), attributes=[{"value": 81}], sku="SMALL"),
                dict(
                    woo(99.0, kind="variation"),
                    attributes=[{"value": 81.0}],
                    sku="LARGE",
                    is_in_stock=False,
                ),
            ]
            if reverse:
                parent["variations"].reverse()
            net = Network({WOO + "?search=81&per_page=12": body(json.dumps([parent]))})
            api = LiveRuntime([BASE], read=net)
            view = api.preview("81")[0]
            self.assertEqual(view["status"], "ok")
            self.assertCountEqual(matches(api, "81"), ["80", "99"])
            self.assertEqual(matches(api, "81", in_stock_only=True), ["80"])
            self.assertEqual(view["products"][0]["matched_by"], "manual")
            self.assertNotIn("handoff", view)
            self.assertEqual(lowest(api, "81"), [])

    def test_jsonld_preserves_zero_and_integral_skus(self):
        html = (
            '<script type="application/ld+json">{"@type":"Product","productID":0.0,'
            '"name":"Tea","offers":[{"@type":"Offer","sku":81.0,"price":"10",'
            '"priceCurrency":"USD","availability":"InStock"}]}</script>'
        )
        (p,) = parse_jsonld_products(html, BASE)
        self.assertEqual((p["product_id"], p["variants"][0]["sku"]), ("0", "81"))
        net = Network({"/": Response(200, html.encode(), "text/html")})
        api = LiveRuntime([BASE], read=net)
        view = api.preview("81")[0]
        self.assertEqual(view["products"][0]["product_id"], "0")
        self.assertEqual(variants(view)[0]["variant_id"], "81")


class TestRound7Import(Offline):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source.json"

    def load(self, source):
        self.source.write_text(source, encoding="utf-8")
        return StorefrontRuntime(load_catalog_file(self.source))

    def test_exact_flags_in_all_three_layouts(self):
        for layout in LAYOUTS:
            for key in ("in_stock", "available", "requires_shipping"):
                for token, expected in FLAGS:
                    for reverse in (False, True):
                        with self.subTest(layout=layout, key=key, token=token, reverse=reverse):
                            rt = self.load(flag(key, token, layout, reverse))
                            (v,) = variants(rt.search_catalog("TEA-1"))
                            stock = True if key == "requires_shipping" else expected
                            shipped = key != "requires_shipping" or expected is not False
                            self.assertIs(v["in_stock"], stock)
                            self.assertIs(v["requires_shipping"], shipped)
                            for search in (local_ids, ucp_ids):
                                self.assertEqual(
                                    search(rt, "TEA-1", in_stock_only=True),
                                    ["80"] if stock else [],
                                )
                            if stock:
                                totals = rt.create_checkout(**line("80"))["totals"]
                                self.assertEqual(totals["shipping_cents"], 900 if shipped else 0)
                                self.assertEqual(totals["total_cents"], 1983 if shipped else 1083)
                            else:
                                error = "Stock unconfirmed" if stock is None else "Out of stock"
                                with self.assertRaisesRegex(ValueError, error):
                                    rt.create_checkout(**line("80"))

    def test_fallback_handles_follow_the_product_id_rule(self):
        for layout in LAYOUTS:
            for token, pid in (("81.0", "81"), ("-0.0", "0"), ('"81.0"', "81.0")):
                rt = self.load(fallback_handle(token, layout))
                (item,) = rt.search_catalog("TEA-1")["products"]
                self.assertEqual(item["product_id"], pid)
            for token in UNSAFE:
                with self.subTest(token=token, layout=layout), self.assertRaises(ValueError):
                    self.load(fallback_handle(token, layout))

    def test_numeric_options_and_fallback_titles_never_break_a_tie(self):
        for layout in LAYOUTS:
            for key in OPTIONS:
                for reverse in (False, True):
                    for token, first in (("81.0", "81"), ("8.10e1", "81"), ("-0.0", "0")):
                        with self.subTest(layout=layout, key=key, token=token, reverse=reverse):
                            rt = self.load(pair(key, token, reverse, layout, first))
                            self.assertCountEqual(ucp_ids(rt, first), ["80", "99"])
                            for stock in (False, True):
                                view = rt.search_catalog(first, in_stock_only=stock)
                                self.assertEqual(view["products"][0]["matched_by"], "manual")
                                for v in variants(view):
                                    actual = [v["title"]] if key == "title" else v["option_values"]
                                    self.assertEqual(actual, [first])
                    rt = self.load(pair(key, '"81.0"', reverse, layout))
                    self.assertEqual(local_ids(rt, "81"), ["80"])
                    self.assertEqual(local_ids(rt, "81.0"), ["99"])

    def test_unsupported_options_fail_before_bundle_creation(self):
        for key in OPTIONS:
            for token in UNSAFE:
                for layout in LAYOUTS:
                    with (
                        self.subTest(key=key, token=token, layout=layout),
                        self.assertRaises(ValueError),
                    ):
                        self.load(pair(key, token, layout=layout))
            out = self.source.parent / "bundle"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["compile", str(self.source), "--out", str(out)]), 2)
            self.assertFalse(out.exists())

    def test_cli_mcp_ucp_and_acp_round_trip(self):
        for reverse in (False, True):
            for name, src, query, ids, expected in (
                ("products", public(reverse=reverse), "81", ["81"], "Out of stock"),
                ("sku", public("sku", reverse=reverse), "81", ["99"], "Out of stock"),
                ("stock", flag("in_stock", "1.0", reverse=reverse), "TEA-1", ["80"], 1983),
                ("ship", flag("requires_shipping", "0.0", reverse=reverse), "TEA-1", ["80"], 1083),
                ("pair", pair(reverse=reverse), "81", ["80", "99"], None),
            ):
                with self.subTest(case=name, reverse=reverse), tempfile.TemporaryDirectory() as tmp:
                    if not reverse and name != "sku":
                        src = fixture(name)
                    source = Path(tmp) / (name + ".json")
                    source.write_text(src, encoding="utf-8")
                    out = Path(tmp) / "out"
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["compile", str(source), "--out", str(out)]), 0)
                    for path in (source, out / "catalog.json"):
                        self.check_clients(path, query, ids, expected)

    def check_clients(self, path, query, ids, expected):
        calls = [
            ("store_search_catalog", {"query": query, "in_stock_only": stock})
            for stock in (False, True)
        ]
        if expected is not None:
            calls.append(("store_create_checkout", line(ids[0])))
        requests = [
            {
                "jsonrpc": "2.0",
                "id": n,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
            for n, (name, args) in enumerate(calls, 1)
        ]
        stdin = io.StringIO("".join(json.dumps(r) + "\n" for r in requests))
        with patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["mcp", "--source", str(path)]), 0)
        results = [json.loads(s)["result"] for s in output.getvalue().splitlines()]
        rt = StorefrontRuntime(load_catalog_file(path))
        with loopback(rt) as post:
            for n, required in enumerate((ids, [] if isinstance(expected, str) else ["80"])):
                view = results[n]["structuredContent"]
                self.assertCountEqual([v["variant_id"] for v in variants(view)], required)
                status, ucp = post("/ucp/catalog/search", calls[n][1])
                self.assertEqual(status, 200)
                self.assertCountEqual([v["id"] for v in variants(ucp)], required)
                if expected is None:
                    self.assertEqual(view["products"][0]["matched_by"], "manual")
                    for v in variants(view):
                        self.assertEqual(v["option_values"], ["81"])
            if expected is None:
                return  # A tie has no automatic choice. Do not submit an explicit order.
            status, acp = post("/acp/checkout_sessions", line(ids[0]))
            reply = results[2]
            if isinstance(expected, str):
                self.assertEqual((status, acp["error"]), (400, expected))
                self.assertTrue(reply["isError"])
                self.assertEqual(reply["content"][0]["text"], expected)
            else:
                self.assertEqual(status, 201)
                self.assertEqual(acp["totals"], reply["structuredContent"]["totals"])
                self.assertEqual(acp["totals"]["total_cents"], expected)

    def test_ucp_does_not_strip_line_breaks_into_a_confirmed_sku(self):
        with loopback(self.load(fixture("stock"))) as post:
            for suffix in ("\n", "\r", "\r\n", "\n1"):
                code, _ = post("/ucp/catalog/search", {"query": "TEA-1" + suffix})
                self.assertEqual(code, 400)

    def test_exact_exponent_price_and_stable_generated_product_ids(self):
        src = fixture("stock").replace('"price_usd":"10"', '"price_usd":1e-2')
        rt = self.load(src)
        self.assertEqual(rt.create_checkout(**line("80"))["totals"]["total_cents"], 901)
        for character in ("\ua7f1", "\U0001ccd6"):
            rt = self.load(src.replace('"Tea"', f'"{character}-X"'))
            self.assertEqual(rt.search_catalog("TEA-1")["products"][0]["product_id"], "x")
