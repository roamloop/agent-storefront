"""Import, quote, compile and mount the same Round 6 fixtures without a network."""

import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from round6_cases import (
    MANUAL,
    PAIRS,
    REJECT,
    cases,
    flags,
    invalid,
    numeric,
    spellings,
    variations,
)
from test_live import BASE, GRAPH, Network, Offline, response
from test_round2 import fixture, local_ids, lowest, matches, option, ucp_ids
from test_round4 import fingerprint
from test_round5 import decisions as mounted_decisions

from agent_storefront import products
from agent_storefront.catalog import load_catalog_file
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.live import LiveRuntime


def decide(c, path):
    try:
        rt = StorefrontRuntime(load_catalog_file(path))
    except (ValueError, TypeError):
        return REJECT
    query = c.query
    result = rt.search_catalog(query)
    rows = [
        (p, v)
        for p in result["products"]
        for v in p["variants"]
        if p["matched_by"] in products.CONFIRMED
    ]
    if not rows:
        return MANUAL
    ((p, v),) = rows
    vid = v["variant_id"]
    stock = v["in_stock"]
    for ids in (local_ids, ucp_ids):
        if ids(rt, query) != [vid] or ids(rt, query, in_stock_only=True) != (
            [vid] if stock else []
        ):
            return "different filtered identity"
    try:
        session = rt.create_checkout([{"variant_id": vid, "quantity": 1}])
        total = session["totals"]["total_cents"]
    except ValueError as exc:
        if str(exc) != ("Stock unconfirmed" if stock is None else "Out of stock"):
            return "unexpected quote refusal"
        total = None
    return {
        "id": vid,
        "sku": v["sku"],
        "stock": stock,
        "shipping": v["requires_shipping"],
        "total": total,
        "kind": "id" if p["matched_by"] == "identifier" else "option",
        **({"pid": p["product_id"]} if "pid" in c.expected else {}),
    }


def decisions():
    outcomes = {}
    with tempfile.TemporaryDirectory() as tmp:
        for c in cases():
            path = Path(tmp) / ("catalog.csv" if c.csv else "catalog.json")
            path.write_text(c.source, encoding="utf-8")
            outcomes[c.key] = decide(c, path)
    return outcomes


def scalar_fields():
    """Exercise actual parent and option projections in guarded scalar blocks."""
    checked = 0
    for first in range(0, 0x110000, 2048):
        if first == 0xD800:
            continue
        text = "!" + "".join(map(chr, range(first, first + 2048))) + "!"
        expected = products.fold_identifier(text)
        assert list(products._parents([{"title": text}], expected)) == [(0, 0, len(text))]
        fields, whole = products._values({"title": text})
        assert whole == expected and set(fields) == {expected}
        assert set(products._values({"option1": text})[0]) == {expected}
        checked += 2048
    return checked


def rpc(path, q):
    messages = [
        {
            "jsonrpc": "2.0",
            "id": n,
            "method": "tools/call",
            "params": {
                "name": "store_search_catalog",
                "arguments": {"query": q, "in_stock_only": flag},
            },
        }
        for n, flag in enumerate((False, True), 1)
    ]
    with (
        patch.object(sys, "stdin", io.StringIO("".join(json.dumps(m) + "\n" for m in messages))),
        redirect_stdout(io.StringIO()) as buffer,
    ):
        assert main(["mcp", "--source", str(path)]) == 0
    replies = (
        json.loads(line)["result"]["structuredContent"] for line in buffer.getvalue().splitlines()
    )
    return [[v["variant_id"] for p in r["products"] for v in p["variants"]] for r in replies]


class TestCatalogParity(Offline):
    def matrix(self, group):
        with tempfile.TemporaryDirectory() as folder:
            for c in group:
                with self.subTest(case=c.key):
                    path = Path(folder) / ("catalog.csv" if c.csv else "catalog.json")
                    path.write_text(c.source, encoding="utf-8")
                    self.assertEqual(decide(c, path), c.expected)

    def test_a_numeric_opaque_sku_product_and_variant_ids(self):
        self.matrix(numeric())

    def test_a_invalid_type_fraction_range_and_precision(self):
        self.matrix(invalid())

    def test_a_reject_before_compile_and_mcp(self):
        for c in invalid():
            if not c.native:
                continue
            with self.subTest(case=c.key), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "input.json"
                path.write_text(c.source, encoding="utf-8")
                out = Path(folder) / "out"
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["compile", str(path), "--out", str(out)]), 2)
                    self.assertFalse(out.exists())
                    with patch.object(sys, "stdin", io.StringIO("")):
                        self.assertEqual(main(["mcp", "--source", str(path)]), 2)

    def test_abc_cli_stdio_and_compiled_round_trip(self):
        for c in cases():
            if not c.native or not isinstance(c.expected, dict):
                continue
            with self.subTest(case=c.key), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / ("source.csv" if c.csv else "source.json")
                path.write_text(c.source, encoding="utf-8")
                out = Path(folder) / "bundle"
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["compile", str(path), "--out", str(out)]), 0)
                ids = [c.expected["id"]]
                for file in (path, out / "catalog.json"):
                    self.assertEqual(rpc(file, c.query), [ids, ids if c.expected["stock"] else []])
                    self.assertEqual(decide(c, file), c.expected)

    def test_b_stock_shipping_presence_and_marked_fields(self):
        self.matrix(flags())

    def test_c_structured_fields_and_complete_titles(self):
        self.matrix(spellings())

    def test_c_same_scalar_map_for_title_option_and_declared_fields(self):
        self.assertEqual(scalar_fields(), 1112064)

    def test_c_unicode_discovery_remains_manual(self):
        # A human can still see the alternative, including its exact spelling.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "source.csv"
            for value, q in (("Straße", "STRASSE"), ("Café", "Cafe\u0301"), ("ＡＢ", "ab")):
                with self.subTest(value=value):
                    path.write_text("title,sku,price_usd,in_stock,option1\nTea,T,10,true," + value)
                    rt = StorefrontRuntime(load_catalog_file(path))
                    r = rt.search_catalog(q)
                    self.assertEqual(r["products"], [])
                    self.assertEqual([s["sku"] for s in r["suggestions"]], ["T"])

    def test_c_automatic_choices_do_not_consult_unicode_tables(self):
        node = fixture("Café 42", option(80, "12V · EU/UK plug", "PART"))
        with patch.object(products, "normalized", return_value="") as broad:
            for q in ("cAfé 42 pArt", "EU/Uk", "12v Café 42", "Café 42 EU/UK plug"):
                with self.subTest(query=q):
                    result = products.match_variants(products.shopify([node], BASE), q)
                    self.assertEqual(
                        [p["matched_by"] for p in result],
                        ["identifier" if q.endswith("pArt") else "option"],
                    )
                    broad.assert_not_called()


class TestMountedParity(Offline):
    def test_c_unconfirmed_parent_cannot_authorize_suffix(self):
        result = mounted_decisions(variations)
        self.assertEqual(result["cases"], 1152)
        self.assertEqual(result["unexpected_offers"], 0)
        self.assertEqual(result["failures"], 0)

    def test_c_mounted_option_and_parent_pairs(self):
        for a, b in PAIRS:
            for column in ("selectedOptions", "title"):
                for reverse in (False, True):
                    with self.subTest(pair=a, column=column, reverse=reverse):
                        api, q, literal = mounted(a, b, column, reverse)
                        self.assertEqual(matches(api, q), ["80"])
                        self.assertEqual(
                            api.preview(q)[0]["handoff"]["checkout_url"], BASE + "/cart/80:1"
                        )
                        self.assertEqual(
                            [(v["variant_id"], v["price"], v["currency"]) for v in lowest(api, q)],
                            [("80", "10.00", "USD")],
                        )
                        self.assertEqual(matches(api, literal), ["81"])
                        self.assertNotIn("handoff", api.preview(literal)[0])
                        self.assertEqual(lowest(api, literal), [])

    def test_c_mounted_alone_and_aliases_never_promote_a_suggestion(self):
        for ascii_value, other in (*PAIRS, ("STRASSE", "Straße"), ("A", "Ａ"), ("k", "K")):
            for column in ("selectedOptions", "title"):
                with self.subTest(pair=ascii_value, column=column):
                    api, q, literal = mounted(ascii_value, other, column, False, only_other=True)
                    self.assertNotIn("handoff", api.preview(q)[0])
                    self.assertEqual(lowest(api, q), [])
                    self.assertEqual(api.preview(literal)[0]["handoff"]["variant_id"], "81")


def mounted(a, b, column, reverse, only_other=False):
    x = option(80, "Regular", "FIRST")
    y = option(81, "Other", "SECOND", "22", only_other)
    q, literal = a.lower(), b
    if column == "title":
        x["title"] = y["title"] = "Large"
        nodes = [fixture(a, x), fixture(b, y)]
        nodes[1].update(id="gid://shopify/Product/43", handle="other")
        nodes = nodes[1:] if only_other else nodes[::-1] if reverse else nodes
        q, literal = q + " Large", literal + " Large"
    else:
        x[column] = [{"value": a}]
        y[column] = [{"value": b}]
        rows = [y] if only_other else [y, x] if reverse else [x, y]
        nodes = [fixture("Tea", *rows)]
    read = Network({GRAPH: response({"data": {"search": {"nodes": nodes}}})})
    return LiveRuntime([BASE], read=read), q, literal


if __name__ == "__main__":
    result = decisions()
    print(
        json.dumps(
            {
                "count": len(result),
                "sha256": fingerprint(result),
                "failed": [c.key for c in cases() if result[c.key] != c.expected],
            }
        )
    )
