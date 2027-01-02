"""Round 8 blind-review fixtures. All merchant reads are injected at the HTTP boundary."""

import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from itertools import product
from pathlib import Path
from unittest.mock import patch

from round7_cases import fixture
from test_live import BASE, GRAPH, PROFILE, Network, Offline, manifest, response, rpc
from test_round2 import lowest, matches, ucp_ids
from test_round5 import explicit
from test_round7 import PUBLIC, line, loopback, variants

from agent_storefront.catalog import load_catalog_file, stock_flag
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.live import LiveRuntime
from agent_storefront.transport import Response

SOURCES = ("ucp_mcp", "shopify_products_json", "shopify_graphql_2026-10")
GID = "gid://shopify/Product/"
INVALID = ("blank", "duplicate-gid", "duplicate-number")


def flags_csv(reverse):
    rows = ["Tea,80,TEA-1,10,0/1,true", "Mug,81,MUG-1,10,true,yes/no"]
    if reverse:
        rows.reverse()
    return "title,variant_id,sku,price_usd,in_stock,requires_shipping\n" + "\n".join(rows) + "\n"


def products(case, reverse=False):
    """Use the same major-unit inputs for the file, GraphQL and native adapters."""
    stand, tea = json.loads(fixture("products"))["products"]
    small, large = tea["variants"]
    if case in INVALID:
        large["id"] = 81
        tea["variants"] = [small]
        other = {**tea, "variants": [large]}
        if case == "blank":
            other.update(id=43, title=" ", handle="other")
        elif case == "duplicate-gid":
            tea["id"] = other["id"] = GID + "42"
        else:
            other["id"] = 42.0
        return [other, tea] if reverse else [tea, other]
    if case == "tie":
        small["title"] = "81 / Black"
        large.update(id=99, title="Silver (81 mm)")
        for v, color in ((small, "Black"), (large, "Silver")):
            v["options"] = [{"name": "Size", "label": "81"}, {"name": "Color", "label": color}]
    if case == "stock":
        small["available"] = "0/1"
    if reverse:
        tea["variants"].reverse()
    return [stand, tea]


def routes(source, rows):
    if source == "shopify_products_json":
        return {PUBLIC: response({"products": rows})}
    native = source == "ucp_mcp"
    numeric = any(type(p["id"]) is float for p in rows)
    for p in rows:
        if type(p["id"]) is int and not numeric:
            p["id"] = GID + str(p["id"])
        for v in p["variants"]:
            v["id"] = "gid://shopify/ProductVariant/" + str(int(v["id"]))
            price, unit, stock = v.pop("price"), v.pop("currency"), v.pop("available")
            if native:
                v["price"] = {"amount": int(price) * 100, "currency": unit}
                v["availability"] = {"available": stock}
            else:
                v["price"] = {"amount": price, "currencyCode": unit}
                v["availableForSale"] = stock
                if "options" in v:
                    v["selectedOptions"] = [{"value": o["label"]} for o in v.pop("options")]
        if not native:
            p["variants"] = {"nodes": p["variants"], "pageInfo": {"hasNextPage": False}}
    if not native:
        return {GRAPH: response({"data": {"search": {"nodes": rows}}})}

    def search(request):
        if request["method"] == "tools/list":
            return rpc({"tools": [{"name": "search_catalog", "inputSchema": {}}]})
        return rpc({"structuredContent": {"products": rows}})

    return {"/.well-known/ucp": manifest(buy=False), "/api/ucp/mcp": search}


def mounted(source, rows):
    net = Network(routes(source, rows))
    profile = PROFILE if source == "ucp_mcp" else None
    with patch("agent_storefront.transport.public_addresses"):
        return LiveRuntime([BASE], profile=profile, read=net), net


class TestMountedReview(Offline):
    def preview(self, source, case, reverse):
        api, net = mounted(source, products(case, reverse))
        query = "SMALL" if case == "stock" else "81"
        view = api.preview(query)[0]
        self.assertEqual(view["source"], source)
        self.assertNotIn("handoff", view)
        self.assertEqual(lowest(api, query), [])
        with (
            patch("agent_storefront.transport.public_addresses"),
            patch("agent_storefront.transport._read", net),
            redirect_stdout(io.StringIO()) as log,
        ):
            args = ["--agent-profile", PROFILE] if source == "ucp_mcp" else []
            self.assertEqual(main(["mount", BASE, *args, "--preview", query]), 0)
        self.assertEqual(json.loads(log.getvalue()), [view])
        return api, view

    def test_incomplete_pages_cannot_promote_an_option_or_issue_a_link(self):
        for case, source, reverse in product(INVALID, SOURCES, (False, True)):
            with self.subTest(case=case, source=source, reverse=reverse):
                api, view = self.preview(source, case, reverse)
                self.assertEqual(view["status"], "incomplete")
                self.assertTrue(view["products"])
                for p in view["products"]:
                    self.assertTrue(p["incomplete"])
                    self.assertEqual(p["matched_by"], "manual")
                    self.assertFalse(any(v["checkout_link"] for v in p["variants"]))
                if case != "blank" or source == "ucp_mcp":
                    self.assertEqual(matches(api, "81"), ["81"])
                    self.assertIs(variants(view)[0]["in_stock"], False)
                    self.assertEqual(matches(api, "SMALL"), ["80"])
                self.assertEqual(matches(api, "81", in_stock_only=True), [])
                self.assertEqual(lowest(api, "SMALL"), [])
                with self.assertRaises(ValueError):
                    explicit(api)

    def test_native_conflict_withdraws_a_cached_offer_until_a_clean_read(self):
        for case in INVALID:
            for reverse in (False, True):
                with self.subTest(case=case, reverse=reverse):
                    api, net = mounted("ucp_mcp", products("clean"))
                    self.assertEqual(api.preview("SMALL")[0]["handoff"]["variant_id"], "80")
                    net.routes.update(routes("ucp_mcp", products(case, reverse)))
                    self.assertEqual(api.preview("81")[0]["status"], "incomplete")
                    with self.assertRaises(ValueError):
                        explicit(api)
                    replay = api.preview("SMALL")[0]
                    self.assertEqual(replay["status"], "incomplete")
                    self.assertNotIn("handoff", replay)
                    self.assertEqual(lowest(api, "SMALL"), [])
                    net.routes.update(routes("ucp_mcp", products("clean")))
                    self.assertEqual(api.preview("80")[0]["handoff"]["variant_id"], "80")

    def test_identical_repeats_are_safe_and_exact_ids_still_win(self):
        for source in SOURCES:
            for reverse in (False, True):
                with self.subTest(source=source, reverse=reverse):
                    rows = products("clean", reverse)
                    rows.append(json.loads(json.dumps(rows[-1])))
                    api, _ = mounted(source, rows)
                    view = api.preview("81")[0]
                    self.assertEqual(view["status"], "ok")
                    self.assertEqual(view["products"][0]["matched_by"], "identifier")
                    self.assertEqual(matches(api, "81"), ["81"])
                    self.assertNotIn("handoff", view)
                    self.assertEqual(api.preview("SMALL")[0]["handoff"]["variant_id"], "80")

    def test_shared_size_is_manual_before_filtering(self):
        for source, reverse in product(SOURCES, (False, True)):
            with self.subTest(source=source, reverse=reverse):
                api, view = self.preview(source, "tie", reverse)
                self.assertEqual(view["status"], "ok")
                self.assertEqual(view["products"][0]["matched_by"], "manual")
                self.assertCountEqual(matches(api, "81"), ["80", "99"])
                for filters in ({"in_stock_only": True}, {"max_price": 15}):
                    result = api.invoke("store_search", {"query": "81", **filters})
                    self.assertEqual([v["variant_id"] for v in variants(result)], ["80"])
                    self.assertEqual(result["products"][0]["matched_by"], "manual")
                self.assertEqual(api.preview("81 Black")[0]["handoff"]["variant_id"], "80")
                self.assertEqual(matches(api, "Silver 81"), ["99"])

    def test_slash_stock_is_unknown(self):
        for source, reverse in product(SOURCES, (False, True)):
            with self.subTest(source=source, reverse=reverse):
                api, view = self.preview(source, "stock", reverse)
                (small,) = variants(view)
                self.assertIsNone(small["in_stock"])
                self.assertFalse(small["checkout_link"])
                self.assertEqual(matches(api, "SMALL", in_stock_only=True), [])
                with self.assertRaises(ValueError):
                    explicit(api)


class TestImportedReview(Offline):
    def compile(self, case, reverse, folder):
        csv = case == "flags"
        src = Path(folder) / ("catalog.csv" if csv else "products.json")
        raw = flags_csv(reverse) if csv else json.dumps({"products": products(case, reverse)})
        src.write_text(raw, encoding="utf-8")
        out = Path(folder) / "bundle"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(["compile", str(src), "--out", str(out)])
        self.assertEqual(code, 2 if case in INVALID else 0)
        self.assertEqual(out.exists(), case not in INVALID)
        return src, out / "catalog.json"

    def test_invalid_nested_products_never_write_a_bundle(self):
        for case in INVALID:
            for reverse in (False, True):
                with self.subTest(case=case, reverse=reverse), tempfile.TemporaryDirectory() as tmp:
                    self.compile(case, reverse, tmp)

    def test_option_labels_survive_compilation(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), tempfile.TemporaryDirectory() as tmp:
                for path in self.compile("tie", reverse, tmp):
                    rt = StorefrontRuntime(load_catalog_file(path))
                    self.assertCountEqual(ucp_ids(rt, "81"), ["80", "99"])
                    view = rt.invoke("store_search_catalog", {"query": "81", "in_stock_only": True})
                    self.assertEqual(view["products"][0]["matched_by"], "manual")
                    self.assertEqual(variants(view)[0]["option_values"], ["81", "Black"])

    def test_csv_and_compiled_mcp_acp_quotes(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), tempfile.TemporaryDirectory() as tmp:
                for path in self.compile("flags", reverse, tmp):
                    rt = StorefrontRuntime(load_catalog_file(path))
                    self.assertEqual(ucp_ids(rt, "TEA-1", in_stock_only=True), [])
                    self.assertIsNone(variants(rt.search_catalog("TEA-1"))[0]["in_stock"])
                    self.assertTrue(variants(rt.search_catalog("MUG-1"))[0]["requires_shipping"])
                    calls = [
                        {
                            "jsonrpc": "2.0",
                            "id": n,
                            "method": "tools/call",
                            "params": {"name": "store_create_checkout", "arguments": line(vid)},
                        }
                        for n, vid in enumerate(("80", "81"), 1)
                    ]
                    stdin = io.StringIO("".join(json.dumps(r) + "\n" for r in calls))
                    with patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(main(["mcp", "--source", str(path)]), 0)
                    tea, mug = [json.loads(s)["result"] for s in out.getvalue().splitlines()]
                    self.assertTrue(tea["isError"])
                    self.assertEqual(tea["content"][0]["text"], "Stock unconfirmed")
                    with loopback(rt) as post:
                        status, error = post("/acp/checkout_sessions", line("80"))
                        self.assertEqual((status, error["error"]), (400, "Stock unconfirmed"))
                        status, quote = post("/acp/checkout_sessions", line("81"))
                        self.assertEqual(status, 201)
                        self.assertEqual(quote["totals"], mug["structuredContent"]["totals"])
                        self.assertEqual(quote["totals"]["shipping_cents"], 900)
                        self.assertEqual(quote["totals"]["total_cents"], 1983)

    def test_only_recognized_availability_urls_can_contain_a_slash(self):
        for text in (
            "0/1",
            "yes/no",
            "a/true",
            "no/",
            "1/",
            "/InStock",
            "https://example.org/InStock",
            "https://schema.org/yes",
            "https://schema.org/a/InStock",
            "https://schema.org/0",
            "\ufeffhttps://schema.org/InStock",
            "https://schema.org/OutOfStock\ufeff",
        ):
            with self.subTest(text=text):
                self.assertIsNone(stock_flag(text))
        for scheme in ("https", "http"):
            for status in ("InStock", "OutOfStock", "SoldOut", "Discontinued"):
                self.assertIs(stock_flag(f"{scheme}://schema.org/{status}"), status == "InStock")


class TestRound2Blockers(Offline):
    def test_ucp_pagination_withholds_cart_link_and_lowest_offer(self):
        def mount_ucp(rows, pagination):
            table = routes("ucp_mcp", rows)

            def search(request):
                if request["method"] == "tools/list":
                    return rpc({"tools": [{"name": "search_catalog", "inputSchema": {}}]})
                payload = {"products": rows}
                if pagination is not None:
                    payload["pagination"] = pagination
                return rpc({"structuredContent": payload})

            table["/api/ucp/mcp"] = search
            net = Network(table)
            with patch("agent_storefront.transport.public_addresses"):
                return LiveRuntime([BASE], profile=PROFILE, read=net)

        _, tea = json.loads(fixture("products"))["products"]
        small, large = tea["variants"]
        page1 = [{**tea, "id": 42, "variants": [small]}]
        page2 = [{**tea, "id": 43, "title": "Oolong", "handle": "oolong", "variants": [large]}]
        for rows, pagination in (
            (page1, {"has_next_page": True, "cursor": "p2", "total_count": 2}),
            (page2, {"has_next_page": True, "cursor": "p2", "total_count": 2}),
            (page1, {"total_count": 2}),
            (page1, {"cursor": "p2"}),
            (page1, {"has_next_page": "false"}),
            ([], {"has_next_page": True, "cursor": "p2", "total_count": 2}),
        ):
            with self.subTest(rows=len(rows), pagination=pagination):
                api = mount_ucp(json.loads(json.dumps(rows)), pagination)
                view = api.preview("81")[0]
                self.assertEqual(view["status"], "incomplete")
                self.assertNotIn("handoff", view)
                self.assertEqual(lowest(api, "81"), [])
                self.assertEqual(lowest(api, "SMALL"), [])
                for p in view["products"]:
                    self.assertTrue(p["incomplete"])
                    self.assertEqual(p["matched_by"], "manual")
                    self.assertFalse(any(v["checkout_link"] for v in p["variants"]))
                with self.assertRaises(ValueError):
                    explicit(api)

        complete = mount_ucp(
            json.loads(json.dumps(page1)),
            {"has_next_page": False, "cursor": "p1", "total_count": 1},
        )
        ok_view = complete.preview("81")[0]
        self.assertEqual(ok_view["status"], "ok")
        self.assertEqual(ok_view["handoff"]["variant_id"], "80")

    def test_url_import_rejects_blank_title_product(self):
        from agent_storefront import scanner

        D = scanner.Document

        def fetch(rows):
            payload = json.dumps({"products": rows}).encode("utf-8")

            def http_get(url, _timeout):
                if url.endswith("/products.json?limit=5"):
                    return D(200, media="application/json", body=payload)
                return D(404)

            return http_get

        for reverse in (False, True):
            with self.subTest(reverse=reverse), tempfile.TemporaryDirectory() as tmp:
                rows = products("blank", reverse)
                out = Path(tmp) / "bundle"
                with (
                    patch.object(scanner, "_public", return_value=True),
                    patch.object(scanner.time, "sleep"),
                    patch.object(scanner, "_http_get", side_effect=fetch(rows)),
                    redirect_stdout(io.StringIO()),
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(main(["compile", BASE, "--out", str(out)]), 2)
                    self.assertFalse(out.exists())
                with (
                    patch.object(scanner, "_public", return_value=True),
                    patch.object(scanner.time, "sleep"),
                    patch.object(scanner, "_http_get", side_effect=fetch(rows)),
                    redirect_stdout(io.StringIO()),
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(main(["mcp", "--source", BASE]), 2)

        named = products("blank", False)
        named[1]["title"] = "Oolong"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bundle"
            with (
                patch.object(scanner, "_public", return_value=True),
                patch.object(scanner.time, "sleep"),
                patch.object(scanner, "_http_get", side_effect=fetch(named)),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(main(["compile", BASE, "--out", str(out)]), 0)
            rt = StorefrontRuntime(load_catalog_file(out / "catalog.json"))
            self.assertEqual(ucp_ids(rt, "81"), ["81"])
            self.assertEqual(ucp_ids(rt, "81", in_stock_only=True), [])

    def test_mounted_markup_validates_full_availability(self):
        from agent_storefront.markup import _available

        def page_html(kind, value):
            if kind == "jsonld":
                data = {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Tea",
                    "offers": {
                        "@type": "Offer",
                        "sku": "SMALL",
                        "price": "10.00",
                        "priceCurrency": "USD",
                        "availability": value,
                    },
                }
                return f'<html><head><script type="application/ld+json">{json.dumps(data)}</script></head></html>'
            return (
                "<html><head>"
                '<meta property="og:type" content="product">'
                '<meta property="og:title" content="Tea">'
                '<meta property="product:sku" content="SMALL">'
                '<meta property="product:price:amount" content="10.00">'
                '<meta property="product:price:currency" content="USD">'
                f'<meta property="product:availability" content="{value}">'
                "</head></html>"
            )

        ambiguous = (
            "OutOfStock/InStock",
            "InStock/OutOfStock",
            "https://example.org/InStock",
            "https://schema.org/OutOfStock/InStock",
            "\ufeffhttps://schema.org/InStock",
        )
        for val in ambiguous:
            with self.subTest(raw=val):
                self.assertIsNone(_available(val))
        for kind in ("jsonld", "og"):
            for val in ambiguous:
                with self.subTest(kind=kind, value=val):
                    net = Network({"/": Response(200, page_html(kind, val).encode("utf-8"), "text/html")})
                    with patch("agent_storefront.transport.public_addresses"):
                        api = LiveRuntime([BASE], read=net)
                    self.assertIsNone(variants(api.preview("SMALL")[0])[0]["in_stock"])
                    self.assertEqual(matches(api, "SMALL", in_stock_only=True), [])
                    self.assertEqual(lowest(api, "SMALL"), [])

        for val, expected in (
            ("https://schema.org/InStock", True),
            ("http://schema.org/OutOfStock", False),
            ("schema:InStock", True),
            ("in stock", True),
        ):
            with self.subTest(valid=val):
                self.assertIs(_available(val), expected)
