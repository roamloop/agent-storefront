"""Offline regression cases for positive variant evidence. No DNS or store access."""

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from round3_cases import (
    BOUNDARIES,
    CASE,
    COLORS,
    CUP,
    FAMILIES,
    PHRASES,
    SEPARATORS,
    catalog_csv,
    colors,
    family,
)
from test_live import BASE, GRAPH, Network, Offline, response
from test_round2 import fixture, local_ids, lowest, matches, mount, option, ucp_ids

from agent_storefront.catalog import load_catalog_file, parse_catalog_csv
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.live import LiveRuntime


def setup_pair(title, rows):
    node = fixture(title, *(option(*row) for row in rows))
    node["handle"] = "fixture"
    return mount(node), StorefrontRuntime(parse_catalog_csv(catalog_csv(title, rows)))


class TestAllowlist(Offline):
    def negative(self, api, rt, query, *, sold=()):
        """A request for an absent or sold-out variant cannot acquire a different price."""
        self.assertEqual(matches(api, query), list(sold))
        self.assertEqual(matches(api, query, in_stock_only=True), [])
        self.assertEqual(matches(api, query, max_price=11), [])
        self.assertEqual(lowest(api, query), [])
        self.assertNotIn("handoff", api.preview(query)[0])
        self.assertEqual(local_ids(rt, query), list(sold))
        self.assertEqual(local_ids(rt, query, in_stock_only=True), [])
        self.assertEqual(local_ids(rt, query, max_price_cents=1100), [])
        self.assertEqual(ucp_ids(rt, query), list(sold))
        self.assertEqual(ucp_ids(rt, query, in_stock_only=True), [])

    def positive(self, api, rt, query, vid):
        self.assertEqual(matches(api, query, in_stock_only=True), [vid])
        self.assertEqual([v["variant_id"] for v in lowest(api, query)], [vid])
        link = api.preview(query)[0]["handoff"]
        self.assertEqual(link["checkout_url"], BASE + "/cart/" + vid + ":1")
        self.assertFalse(link["opened"] or link["order_created"])
        self.assertEqual(local_ids(rt, query, in_stock_only=True), [vid])
        self.assertEqual(ucp_ids(rt, query, in_stock_only=True), [vid])

    def test_p0_1_compounds_are_suggestions_only(self):
        for pair in COLORS:
            near, _ = colors(pair)
            api, rt = setup_pair(CUP, [near])
            for query in (pair[0], pair[0] + " " + CUP, CUP + " " + pair[0]):
                with self.subTest(query=query):
                    self.negative(api, rt, query)
                    self.assertEqual(api.preview(query)[0]["suggestions"][0]["sku"], near[2])
                    self.assertEqual(rt.search_catalog(query)["suggestions"][0]["sku"], near[2])
            self.positive(api, rt, pair[1], "80")

    def test_p0_1_sold_out_exact_precedes_filters_in_both_orders(self):
        for pair in COLORS:
            near, sold = colors(pair)
            for rows in ([near, sold], [sold, near]):
                api, rt = setup_pair(CUP, rows)
                for query in (pair[0], pair[0] + " " + CUP, CUP + " " + pair[0], sold[2]):
                    with self.subTest(first=rows[0][2], query=query):
                        self.negative(api, rt, query, sold=("81",))
                        self.assertNotIn("suggestions", api.preview(query)[0])
                        self.assertNotIn(
                            "suggestions", rt.search_catalog(query, in_stock_only=True)
                        )
                self.positive(api, rt, near[2], "80")

    def test_p0_1_only_explicit_non_ascii_boundaries(self):
        structured = (" / ", " · ", " | ")
        for delim in (*structured, *BOUNDARIES, ";", ":", "：", "+", "_", ".", "＆", "。", "！"):
            with self.subTest(delimiter=delim):
                api, rt = setup_pair(CUP, [(80, "海蓝" + delim + "大号", "SEA", "10", True)])
                if delim in structured:
                    self.positive(api, rt, "海蓝", "80")
                else:
                    self.negative(api, rt, "海蓝")
        api, rt = setup_pair(CUP, [(80, "海蓝 / 350 ml", "MUG", "10", True)])
        self.negative(api, rt, "蓝")
        self.positive(api, rt, "海蓝", "80")

    def test_p0_1_parent_word_cannot_hide_a_compound_or_segment(self):
        for pair in COLORS:
            near, sold = colors(pair)
            title = pair[0] + " " + CUP
            for delim in (" · ", "/", "，", "-"):
                with self.subTest(color=pair[0], delimiter=delim):
                    api, rt = setup_pair(title, [near])
                    self.negative(api, rt, pair[0])
                    row = (81, pair[0] + delim + "大号", *sold[2:])
                    api, rt = setup_pair(title, [near, row])
                    self.negative(api, rt, pair[0], sold=("81",) if delim == " · " else ())
                    self.positive(api, rt, pair[1], "80")

    def test_p0_1_cjk_boundary_property(self):
        # Every proper suffix remains a manual option regardless of the prefix.
        for suffix in ("红色", "蓝", "绿", "白色", "灰", "青緑", "빨강"):
            for prefix in ("深", "浅", "新", "超", "淡", "特"):
                with self.subTest(label=prefix + suffix):
                    api, rt = setup_pair(CUP, [(80, prefix + suffix, "SOLID", "10", True)])
                    self.negative(api, rt, suffix)
                    self.positive(api, rt, prefix + suffix, "80")

    def test_p0_2_code_is_indivisible_in_sku_label_and_query(self):
        for separator in SEPARATORS:
            code = "TEA-1" + separator + "2"
            for label, sku, q in (
                (code, code, "TEA-1"),
                (code, "DRINK", "TEA-1"),
                ("TEA-1", "TEA-1", code),
            ):
                with self.subTest(label=label, sku=sku, query=q):
                    api, rt = setup_pair("Tea", [(117, label, sku, "9", True)])
                    self.negative(api, rt, q)
                    self.negative(api, rt, "Tea " + q)
                    self.positive(api, rt, label, "117")
                    self.positive(api, rt, sku, "117")

    def test_p0_2_nfkc_preserves_literal_precedence(self):
        a = (117, "TEA-1:2", "TEA-1:2", "9", True)
        b = (118, "TEA-1：2", "TEA-1：2", "12", False)
        for rows in ([a, b], [b, a]):
            with self.subTest(first=rows[0][0]):
                api, rt = setup_pair("Tea", rows)
                self.negative(api, rt, "TEA-1")
                self.negative(api, rt, "Tea TEA-1：2", sold=("118",))
                self.positive(api, rt, "Tea-1:2", "117")
                self.positive(api, rt, "TEA-1:2", "117")
                self.positive(api, rt, "Tea TEA-1:2", "117")
        api, rt = setup_pair("Tea", [a])
        self.negative(api, rt, "ＴＥＡ－１：２")
        self.negative(api, rt, "Tea ＴＥＡ－１：２")

    def test_p0_2_embedded_literal_survives_length_changing_nfkc(self):
        rows = [(117, "Small", "TEA-1:2", "9", True), (118, "Large", "TEA-1：2", "12", False)]
        for title, prefix in (("Café Tea", "Cafe\u0301 Tea"), ("Office Tea", "Oﬃce Tea")):
            with self.subTest(prefix=prefix):
                api, rt = setup_pair(title, rows)
                # A length-changing rewrite of the parent can only suggest rows.
                for suffix in ("TEA-1：2", "TEA-1﹕2", "TEA-1:2"):
                    query = prefix + " " + suffix
                    self.negative(api, rt, query)
                    suggestions = rt.search_catalog(query)["suggestions"]
                    self.assertEqual([s["variant_id"] for s in suggestions], ["117", "118"])
                self.negative(api, rt, title + " TEA-1：2", sold=("118",))
                self.positive(api, rt, title + " TEA-1:2", "117")

    def test_p0_3_code_in_prose_has_no_purchase_evidence(self):
        for phrase in PHRASES:
            with self.subTest(phrase=phrase):
                api, rt = setup_pair(CASE, [(80, phrase + " RL-L", "CASE-L", "10", True)])
                self.negative(api, rt, "RL-L")
                self.negative(api, rt, CASE + " RL-L")
                self.assertEqual(api.preview("RL-L")[0]["suggestions"][0]["sku"], "CASE-L")
                self.positive(api, rt, "CASE-L", "80")

    def test_p0_3_arbitrary_prefixes_suffixes_and_model_codes(self):
        for code in ("RL-L", "TEA-1", "PRO_90", "T+L", "SE:XL", "BB/XL", "X.Y", "73"):
            for pattern in ("{code} attachment", "Extra {code} kit", "商品 {code}", "A {code} B"):
                with self.subTest(code=code, form=pattern):
                    rows = [(80, pattern.format(code=code), "CASE-L", "10", True)]
                    api, rt = setup_pair(CASE, rows)
                    self.negative(api, rt, code)
                    self.positive(api, rt, "CASE-L", "80")
            api, rt = setup_pair(CASE, [(80, code, "CASE-L", "10", True)])
            self.positive(api, rt, code, "80")

    def test_p0_3_structured_value_or_complete_label_only(self):
        for raw in ({"selectedOptions": [{"name": "Size", "value": "RL-L"}]}, {"option1": "RL-L"}):
            with self.subTest(shape=list(raw)):
                row = option(80, "Large accessory", "CASE-L")
                row.update(raw)
                api = mount(fixture(CASE, row))
                self.assertEqual(matches(api, "RL-L"), ["80"])
                self.assertEqual(api.preview("RL-L")[0]["handoff"]["variant_id"], "80")
        api, rt = setup_pair(CASE, [(80, "Works with RL-L", "CASE-L", "10", True)])
        self.negative(api, rt, "RL-L")
        self.positive(api, rt, "Works with RL-L", "80")

    def test_p0_3_preserve_complete_option_spelling(self):
        # A separator inside a pasted label matters. A bare numeric portion is not a size.
        for label, part in (
            ("海蓝 / 350 ml", "350"),
            ("12V · EU/UK plug", "12V"),
            ("Large · RL-L", "RL-L"),
            ("Size 17", "17"),
        ):
            api, rt = setup_pair("Adapter", [(80, label, "A80", "10", True)])
            with self.subTest(label=label):
                if " · " in label:
                    self.positive(api, rt, part, "80")
                else:
                    self.negative(api, rt, part)
                self.negative(api, rt, label.replace(" ", " ; "))
                for query in (label, "Adapter " + label, label + " Adapter"):
                    self.positive(api, rt, query, "80")
        api, rt = setup_pair("Adapter", [(80, "Large", "AA RL-L", "10", True)])
        self.negative(api, rt, "AA ; RL-L")
        self.negative(api, rt, "AA Adapter RL-L")
        self.positive(api, rt, "Adapter AA RL-L", "80")

    def test_p0_3_explicit_values_survive_import_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, fields in (
                ("json", {"selectedOptions": [{"name": "Size", "value": "RL-L"}]}),
                ("csv", {"option1": "RL-L"}),
            ):
                with self.subTest(name=name):
                    src = root / ("input." + name)
                    if name == "csv":
                        src.write_text(
                            "title,sku,variant_id,variant,option1,price,currency,in_stock\n"
                            "Rails,RANGE,80,Large,RL-L,10,USD,true\n"
                        )
                    else:
                        row = {
                            "id": 80,
                            "sku": "RANGE",
                            "title": "Large",
                            "price": "10",
                            "available": True,
                            **fields,
                        }
                        src.write_text(
                            json.dumps(
                                {
                                    "currency": "USD",
                                    "products": [{"title": "Rails", "id": 42, "variants": [row]}],
                                }
                            )
                        )
                    output = root / name
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["compile", str(src), "--out", str(output)]), 0)
                    for path in (src, output / "catalog.json"):
                        rt = StorefrontRuntime(load_catalog_file(path))
                        self.assertEqual(local_ids(rt, "RL-L"), ["80"])
                        self.assertEqual(ucp_ids(rt, "Rails RL-L"), ["80"])
                        self.assertEqual(local_ids(rt, "RL"), [])

    def test_p0_3_region_code_must_be_an_option_not_prose(self):
        api, rt = setup_pair("Adapter", [(80, "12V Bus · EU/UK PSU", "SKU-EU", "10", True)])
        self.negative(api, rt, "EU/UK")
        self.negative(api, rt, "EU/UK plug")
        self.positive(api, rt, "EU/UK PSU", "80")
        for label in ("12V · EU/UK plug", "EU/UK plug"):
            api, rt = setup_pair("Adapter", [(80, label, "SKU-EU", "10", True)])
            self.positive(api, rt, "EU/UK", "80")
            self.positive(api, rt, "EU/UK plug", "80")
        for phrase in PHRASES:
            with self.subTest(prefix=phrase):
                api, rt = setup_pair("Adapter", [(80, phrase + " EU/UK plug", "CASE", "10", True)])
                self.negative(api, rt, "EU/UK")

    def test_p0_3_partial_model_in_parent_cannot_qualify(self):
        for title in ("Suits RL-L", "RL-L sleeve", "Clip for TEA-1:2"):
            q = "TEA-1:2" if ":" in title else "RL-L"
            api, rt = setup_pair(title, [(80, "Small", "CASE-L", "10", True)])
            with self.subTest(title=title):
                for query in (q, q + " Small"):
                    self.negative(api, rt, query)
                    self.assertEqual(api.preview(query)[0]["suggestions"][0]["sku"], "CASE-L")
                    self.assertEqual(rt.search_catalog(query)["suggestions"][0]["sku"], "CASE-L")
                self.positive(api, rt, "CASE-L", "80")

    def test_p1_1_title_before_embedded_id_both_orders(self):
        for group in FAMILIES:
            title, rows, term = family(group)
            for order in (rows, rows[::-1]):
                api, rt = setup_pair(title, order)
                with self.subTest(title=title, first=order[0][2]):
                    expected = [str(r[0]) for r in order]
                    self.assertEqual(matches(api, title), expected)
                    self.assertEqual(local_ids(rt, title), expected)
                    self.assertEqual(ucp_ids(rt, title), expected)
                    self.assertNotIn("handoff", api.preview(title)[0])
                for q in (
                    title + " " + term,
                    term + " " + title,
                    term,
                    rows[1][2],
                    title + " " + rows[1][2],
                    title + " 81",
                ):
                    with self.subTest(query=q, first=order[0][2]):
                        self.positive(api, rt, q, "81")
                self.positive(api, rt, rows[0][2], "80")

    def test_p1_1_title_overlap_with_variant_id_and_literal_title(self):
        for group in FAMILIES:
            title, rows, term = family(group)
            rt = StorefrontRuntime(
                parse_catalog_csv(
                    catalog_csv(title, [(rows[0][2], "Base", "PART-1", "5", True), rows[1]])
                )
            )
            with self.subTest(title=title):
                self.assertEqual(local_ids(rt, title), [rows[0][2], "81"])
                self.assertEqual(local_ids(rt, title + " " + term), ["81"])
                self.assertEqual(local_ids(rt, rows[0][2]), [rows[0][2]])
            api, rt = setup_pair(title, [(80, "Base", title, "249", True), rows[1]])
            self.positive(api, rt, title, "80")
            self.positive(api, rt, title + " " + term, "81")

    def test_p1_1_longest_span_wins_over_short_alias(self):
        short = fixture("Camera", option(90, "Max", "OTHER"))
        short.update(id="gid://shopify/Product/90", handle="camera")
        title, rows, _ = family(FAMILIES[1])
        full = fixture(title, *(option(*r) for r in rows))
        for order in ([short, full], [full, short]):
            with self.subTest(first=order[0]["title"]):
                api = LiveRuntime(
                    [BASE], read=Network({GRAPH: response({"data": {"search": {"nodes": order}}})})
                )
                self.assertEqual(matches(api, title), ["80", "81"])
                self.assertNotIn("handoff", api.preview(title)[0])
                self.assertEqual(matches(api, title + " Max"), ["81"])
                self.assertEqual(api.preview(title + " Max")[0]["handoff"]["variant_id"], "81")

    def test_p1_1_shared_parent_does_not_autoselect(self):
        a = fixture("PRO Camera", option(80, "Base", "PRO"), option(81, "Max", "PRO-MAX"))
        b = fixture("PRO Camera", option(90, "Base", "OTHER"))
        b.update(id="gid://shopify/Product/90", handle="camera")
        api = LiveRuntime(
            [BASE], read=Network({GRAPH: response({"data": {"search": {"nodes": [a, b]}}})})
        )
        self.assertCountEqual(matches(api, "PRO Camera"), ["80", "81", "90"])
        self.assertNotIn("handoff", api.preview("PRO Camera")[0])
        self.assertNotIn("handoff", api.preview("PRO Camera Max")[0])
        self.assertEqual(api.preview("PRO-MAX")[0]["handoff"]["variant_id"], "81")

    def test_p1_1_local_mcp_stdio_matrix(self):
        cases = [
            (CUP, [colors(COLORS[0])[0]], "红色", []),
            ("Tea", [(117, "TEA-1:2", "TEA-1:2", "9", True)], "TEA-1", []),
            (CASE, [(80, "Suits RL-L", "CASE-L", "10", True)], "RL-L", []),
            ("SO-101 Arm Kit", family(FAMILIES[0])[1], "SO-101 Arm Kit", ["80", "81"]),
            ("SO-101 Arm Kit", family(FAMILIES[0])[1], "SO-101 Arm Kit EU/UK", ["81"]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "items.csv"
            for title, rows, q, expected in cases:
                with self.subTest(q=q):
                    file.write_text(catalog_csv(title, rows), encoding="utf-8")
                    req = {
                        "jsonrpc": "2.0",
                        "method": "tools/call",
                        "id": 1,
                        "params": {
                            "name": "store_search_catalog",
                            "arguments": {"query": q, "in_stock_only": True},
                        },
                    }
                    with (
                        patch.object(sys, "stdin", io.StringIO(json.dumps(req) + "\n")),
                        redirect_stdout(io.StringIO()) as out,
                    ):
                        self.assertEqual(main(["mcp", "--source", str(file)]), 0)
                    result = json.loads(out.getvalue())["result"]["structuredContent"]
                    self.assertEqual(
                        [v["variant_id"] for p in result["products"] for v in p["variants"]],
                        expected,
                    )
