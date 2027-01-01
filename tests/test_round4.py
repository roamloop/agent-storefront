"""The same inputs drive mounted preview, comparison, local MCP, UCP and Chrome."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from round4_cases import (
    BLOCK,
    MANUAL,
    Case,
    Row,
    adversarial,
    colors,
    controls,
    families,
    fuzz,
    lengths,
    prose,
    punctuation,
    replay,
)
from test_live import BASE, GRAPH, Network, Offline, graph, response
from test_round2 import fixture, local_ids, lowest, matches, option, ucp_ids

from agent_storefront.catalog import parse_catalog_csv
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.live import LiveRuntime
from agent_storefront.products import match_variants


def runtime(case):
    vs = []
    for row in case.rows:
        v = option(row.vid, row.label, row.sku, str(row.price), row.available)
        if row.options or " / " in row.label:
            v["selectedOptions"] = [{"value": x} for x in row.options or row.label.split(" / ")]
        vs.append(v)
    item = fixture(case.title, *vs)
    item["handle"] = "fixture"
    item["variants"]["pageInfo"] = {"hasNextPage": False}
    net = Network({GRAPH: graph(item)})
    api = LiveRuntime([BASE], read=net)
    rt = StorefrontRuntime(parse_catalog_csv(case.csv()))
    return api, rt, net


def inspect_case(case):
    """Observe outcomes at the consumers, independently of the selection algorithm."""
    api, rt, net = runtime(case)
    q = case.query
    shop = next(iter(api.stores.values()))
    if case.expected == BLOCK:
        methods = (
            lambda: api.preview(q),
            lambda: lowest(api, q),
            lambda: matches(api, q),
            lambda: rt.search_catalog(q),
            lambda: ucp_ids(rt, q),
            lambda: match_variants(rt.catalog["products"], q),
            lambda: shop.search(q),
        )
        rejected = 0
        for call in methods:
            try:
                call()
            except ValueError:
                rejected += 1
        return BLOCK if rejected == len(methods) and not net.calls else "length accepted"

    view = api.preview(q)[0]
    handoff = view.get("handoff")
    best = [v["variant_id"] for v in lowest(api, q)]
    selected = rt.search_catalog(q)
    if case.expected == MANUAL:
        if handoff:
            return "link " + handoff["variant_id"]
        if best:
            return "lowest " + ",".join(best)
        for result in (
            view,
            selected,
            shop.search(q, in_stock_only=True),
            rt.search_catalog(q, in_stock_only=True),
        ):
            if any(p.get("matched_by") != "manual" for p in result["products"]):
                return "firm result"
        return MANUAL

    row = case.target
    assert row is not None
    vid = str(row.vid)
    valid = [vid] if row.available else []
    if [v["variant_id"] for p in view["products"] for v in p["variants"]] != [vid]:
        return "preview choice"
    if matches(api, q) != [vid] or local_ids(rt, q) != [vid] or ucp_ids(rt, q) != [vid]:
        return "unfiltered choice"
    if any(
        result != valid
        for result in (
            matches(api, q, in_stock_only=True),
            local_ids(rt, q, in_stock_only=True),
            ucp_ids(rt, q, in_stock_only=True),
            best,
        )
    ):
        return "stock or comparison"
    if matches(api, q, max_price=row.price - 1) or local_ids(
        rt, q, max_price_cents=100 * (row.price - 1)
    ):
        return "price fallback"
    if row.available:
        if (
            not handoff
            or handoff["checkout_url"] != f"{BASE}/cart/{vid}:1"
            or handoff["opened"]
            or handoff["order_created"]
        ):
            return "wrong link"
    elif handoff or "suggestions" in view or "suggestions" in selected:
        return "sold fallback"
    return vid


def fingerprint(decisions):
    return hashlib.sha256(
        json.dumps(decisions, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class TestContract(Offline):
    def exercise(self, cases):
        for c in cases:
            with self.subTest(key=c.key, query=c.query):
                self.assertEqual(inspect_case(c), c.expected)

    def test_p0a_opaque_prose_and_sold_precedence(self):
        self.exercise(prose())

    def test_p0b_identifiers_are_opaque(self):
        self.exercise(punctuation())

    def test_p0c_all_axes_are_required(self):
        self.exercise(colors())

    def test_p1a_parent_must_be_complete(self):
        self.exercise(families())

    def test_p1b_guard_every_entry_point_before_discovery(self):
        self.exercise(lengths())

    def test_opaque_fields_and_cross_field_collisions(self):
        self.exercise(adversarial())

    def test_core_choices(self):
        self.exercise(controls())

    def test_generated_inputs(self):
        self.exercise(fuzz())

    def test_manual_results_are_actionable_by_explicit_choice_only(self):
        for c in (next(prose()), next(colors()), next(families())):
            with self.subTest(key=c.key):
                api, rt, _ = runtime(c)
                for result in (
                    api.invoke("store_search", {"query": c.query}),
                    rt.search_catalog(c.query),
                ):
                    self.assertTrue(result.get("suggestions"))
                    self.assertTrue(all(s["reason"] == "manual" for s in result["suggestions"]))
                    self.assertIn("80", [v["variant_id"] for v in result["suggestions"]])
                self.assertNotIn("handoff", api.preview(c.query)[0])
                explicit = api.invoke(
                    "store_build_checkout_link", {"items": [{"variant_id": "80", "quantity": 1}]}
                )
                self.assertEqual(explicit["checkout_url"], BASE + "/cart/80:1")
                self.assertFalse(explicit["opened"] or explicit["order_created"])

    def test_nonunique_option_does_not_become_unique_by_stock_or_price(self):
        case = Case(
            "duplicate",
            "Cup",
            (Row(80, "Purple", "A", 5), Row(81, "Purple", "B", 8, False)),
            "Purple",
        )
        self.assertEqual(inspect_case(case), MANUAL)
        api, rt, _ = runtime(case)
        for result in (
            rt.search_catalog("Purple", in_stock_only=True),
            api.invoke("store_search", {"query": "Purple", "max_price": 6}),
        ):
            self.assertTrue(all(p.get("matched_by") == "manual" for p in result["products"]))
        self.assertEqual(lowest(api, "A")[0]["variant_id"], "80")

    def test_full_title_suffix_uses_the_entire_namespace(self):
        a = fixture("Lamp", option(80, "Small", "LAMP-A"))
        b = fixture("Desk", option(81, "Large", "80"))
        b.update(id="gid://shopify/Product/45", handle="desk")
        api = LiveRuntime(
            [BASE], read=Network({GRAPH: response({"data": {"search": {"nodes": [a, b]}}})})
        )
        for query in ("80", "Lamp 80", "Lamp LAMP-A Small", "LAMP-A Lamp", "Small Lamp LAMP-A"):
            with self.subTest(q=query):
                self.assertNotIn("handoff", api.preview(query)[0])
                self.assertEqual(lowest(api, query), [])
        self.assertEqual(api.preview("Lamp LAMP-A")[0]["handoff"]["variant_id"], "80")

    def test_raw_repeated_spaces_and_entities_are_not_manufactured_ids(self):
        for i, (sku, q) in enumerate((("AA  BB", "AA BB"), ("TEA&copy2", "TEA©2"))):
            with self.subTest(sku=sku):
                case = Case(str(i), "Tea", (Row(80, "Small", sku),), q)
                self.assertEqual(inspect_case(case), MANUAL)
                self.assertEqual(inspect_case(Case(str(i), "Tea", case.rows, sku, "80")), "80")

    def test_opaque_sku_as_local_id_through_180_code_points(self):
        for n in (160, 161, 180):
            with self.subTest(length=n):
                sku = "🫖" * n
                try:
                    rt = StorefrontRuntime(
                        parse_catalog_csv("title,sku,price_usd,in_stock\nTea," + sku + ",11,true\n")
                    )
                except ValueError as error:
                    self.fail(f"Cannot import a valid {n}-code-point SKU: {error}")
                self.assertEqual(local_ids(rt, sku), [sku])
                self.assertEqual(ucp_ids(rt, sku), [sku])
                self.assertEqual(
                    rt.create_checkout([{"variant_id": sku, "quantity": 1}])["totals"][
                        "subtotal_cents"
                    ],
                    1100,
                )

    def test_stdio_never_substitutes_the_available_row(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "items.csv"
            for c in (
                next(prose()),
                next(punctuation()),
                next(colors()),
                next(families()),
                *lengths(),
            ):
                with self.subTest(key=c.key):
                    source.write_text(c.csv(), encoding="utf-8")
                    req = {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "store_search_catalog", "arguments": {"query": c.query}},
                    }
                    with (
                        patch.object(sys, "stdin", io.StringIO(json.dumps(req) + "\n")),
                        redirect_stdout(io.StringIO()) as buf,
                    ):
                        self.assertEqual(main(["mcp", "--source", str(source)]), 0)
                    data = json.loads(buf.getvalue())
                    if c.expected == BLOCK:
                        self.assertTrue(data.get("error") or data["result"].get("isError"))
                    else:
                        out = data["result"]["structuredContent"]
                        self.assertEqual(out["query"], c.query)
                        firm = [
                            v["variant_id"]
                            for p in out["products"]
                            if p.get("matched_by") != "manual"
                            for v in p["variants"]
                        ]
                        self.assertEqual(firm, [] if c.expected == MANUAL else [c.expected])


if __name__ == "__main__":
    with patch("agent_storefront.transport.time.sleep"):
        for matrix in (replay, fuzz):
            data = {case.key: inspect_case(case) for case in matrix()}
            print(matrix.__name__, len(data), fingerprint(data))
