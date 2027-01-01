"""Round 5. All mounted traffic is an injected HTTP transcript, including cold reads."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from round5_cases import (
    GROUPS,
    MANUAL,
    boundary,
    focus,
    multiple_readings,
    mutations,
    nested,
    overlaps,
    sold,
    unicode_ids,
)
from test_live import BASE, GRAPH, Network, Offline, graph, response
from test_round2 import fixture, local_ids, lowest, matches, option, ucp_ids
from test_round4 import fingerprint

from agent_storefront import products
from agent_storefront.catalog import load_catalog_file, parse_catalog_csv
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.live import LiveRuntime


def scalars():
    """Check each non-surrogate scalar against the specified map, including uncased ones."""
    fold = getattr(products, "fold_identifier", products.normalized)
    digest = hashlib.sha256()
    count = changed = wrong = 0
    for start in range(0, 0x110000, 2048):
        if start == 0xD800:
            continue
        output = []
        for n in range(start, start + 2048):
            value = fold(chr(n))
            output.append(value)
            changed += value != chr(n)
            wrong += value != chr(n + 32 if 65 <= n <= 90 else n)
            count += 1
        digest.update("".join(output).encode("utf-32-be"))
    return {"count": count, "changed": changed, "wrong": wrong, "sha256": digest.hexdigest()}


def clients(source):
    catalog = parse_catalog_csv(source)
    nodes = []
    for n, p in enumerate(catalog["products"], 41):
        rows = []
        for v in p["variants"]:
            row = option(
                v["variant_id"], v["title"], v["sku"], str(v["price_cents"] // 100), v["in_stock"]
            )
            if v.get("option_values"):
                row["selectedOptions"] = [{"value": x} for x in v["option_values"]]
            rows.append(row)
        node = fixture(p["title"], *rows)
        node.update(id=f"gid://shopify/Product/{n}", handle=f"item-{n}")
        nodes.append(node)
    doc = response({"data": {"search": {"nodes": nodes}}})
    return StorefrontRuntime(catalog), LiveRuntime([BASE], read=Network({GRAPH: doc}))


def decision(c):
    # No row or order assumptions for suggestions. Assert at each consumer that
    # stock and price filters cannot convert an ambiguity into an offer.
    rt, api = clients(c.source)
    q = c.query
    view = api.preview(q)[0]
    linked = view.get("handoff", {}).get("variant_id")
    best = [v["variant_id"] for v in lowest(api, q)]
    local = rt.search_catalog(q)
    by_stock = rt.search_catalog(q, in_stock_only=True)
    by_price = rt.search_catalog(q, max_price_cents=2100)
    live_stock = api.invoke("store_search", {"query": q, "in_stock_only": True})
    live_price = api.invoke("store_search", {"query": q, "max_price": 21})
    if c.expected == MANUAL:
        if linked or best:
            return f"link={linked} lowest={best}"
        for out in (local, view, by_stock, by_price, live_stock, live_price):
            if any(p.get("matched_by") != "manual" for p in out["products"]):
                return "unexpected confirmation"
        if c.choices:
            for out in (view, local):
                ids = {v["variant_id"] for p in out["products"] for v in p["variants"]}
                ids.update(v["variant_id"] for v in out.get("suggestions", []))
                if ids != set(c.choices):
                    return "missing choice"
        return MANUAL
    variant = c.expected.removeprefix("click:")
    for out in (view, local):
        if (
            len(out["products"]) != 1
            or out["products"][0].get("matched_by") not in products.CONFIRMED
        ):
            return "no firm match"
    if any(ids != [variant] for ids in (local_ids(rt, q), ucp_ids(rt, q), matches(api, q))):
        return "wrong identity"
    v = next(v for p in rt.catalog["products"] for v in p["variants"] if v["variant_id"] == variant)
    stock = [variant] if v["in_stock"] else []
    for ids in (
        best,
        local_ids(rt, q, in_stock_only=True),
        ucp_ids(rt, q, in_stock_only=True),
        matches(api, q, in_stock_only=True),
        [linked] if linked else [],
    ):
        if ids != stock:
            return "stock mismatch"
    cents = v["price_cents"] - 1
    if local_ids(rt, q, max_price_cents=cents) or matches(api, q, max_price=cents / 100):
        return "price fallback"
    if linked and (
        view["handoff"]["checkout_url"] != f"{BASE}/cart/{variant}:1"
        or view["handoff"]["opened"]
        or view["handoff"]["order_created"]
    ):
        return "invalid handoff"
    return (
        "click:" if not stock and view["products"][0]["matched_by"] == "option" else ""
    ) + variant


def decisions(matrix):
    cases = list(matrix())
    outcomes = {c.key: decision(c) for c in cases}
    assert len(cases) == len(outcomes)
    failed = [k for k, c in enumerate(cases) if c.expected != outcomes[c.key]]
    return {
        "cases": len(outcomes),
        "sha256": fingerprint(outcomes),
        "failures": len(failed),
        "unexpected_offers": sum(outcomes[cases[k].key].startswith("link=") for k in failed),
    }


def tea(*, reverse=False, plan=False):
    variants = [option(80, "Small", "tea-1"), option(81, "Large", "TEA-1", "22", False)]
    if reverse:
        variants.reverse()
    result = fixture("Tea", *variants, plan=plan)
    result["handle"] = "tea"
    return result


def partial(p, path, key="search"):
    field = p if key == "product" else {"nodes": [p]}
    prefix = [key] if key == "product" else [key, "nodes", 0]
    return response(
        {
            "data": {key: field},
            "errors": [{"message": "Field temporarily unavailable", "path": prefix + path}],
        }
    )


def explicit(api, vid="80"):
    return api.invoke("store_build_checkout_link", {"items": [{"variant_id": vid, "quantity": 1}]})


class TestChoices(Offline):
    def check_cases(self, cases):
        for c in cases:
            with self.subTest(case=c.key):
                self.assertEqual(decision(c), c.expected)

    def test_overlapping_complete_titles_and_whole_readings(self):
        self.check_cases(overlaps())

    def test_simultaneous_suffix_tie_and_whole_label(self):
        self.check_cases(multiple_readings())

    def test_same_identity_multiple_readings_deduplicate(self):
        node = fixture("Set", option(80, "Blue", "Blue"))
        # Two title positions, one option. Duplicate projections are one product/variant pair.
        for query, label in (("Set Blue", "Blue"), ("Set Set", "Set")):
            node["variants"]["nodes"][0]["title"] = label
            net = Network({GRAPH: response({"data": {"search": {"nodes": [node, node]}}})})
            api = LiveRuntime([BASE], read=net)
            with self.subTest(query=query):
                self.assertEqual(api.preview(query)[0].get("handoff", {}).get("variant_id"), "80")

    def test_sold_option_and_identifier_are_distinct(self):
        self.check_cases(sold())

    def test_bom_at_field_edges_is_data(self):
        self.check_cases(boundary())

    def test_ascii_only_identifiers(self):
        self.check_cases(unicode_ids())

    def test_all_unicode_scalars(self):
        result = scalars()
        self.assertEqual(result["count"], 1112064)
        self.assertEqual(result["wrong"], 0)
        self.assertEqual(result["changed"], 26)

    def test_mutation_reconstruction(self):
        cases = list(mutations())
        self.assertEqual(Counter(c.key.partition("_")[0] for c in cases), GROUPS)
        self.assertEqual(len({c.key for c in cases}), 5983)
        self.check_cases(cases)


class TestPartial(Offline):
    def test_error_path_with_initial_literal_then_cached_replay_and_cold(self):
        for cold in (False, True):
            for reverse in (False, True):
                p = tea(reverse=reverse)
                net = Network({GRAPH: graph(p)})
                api = LiveRuntime([BASE], read=net)
                if not cold:
                    self.assertEqual(matches(api, "Tea TEA-1"), ["81"])
                n = 0 if reverse else 1
                p["variants"]["nodes"][n]["sku"] = None
                net.routes[GRAPH] = partial(p, ["variants", "nodes", n, "sku"])
                for q in ("TEA-1", "Tea TEA-1"):
                    with self.subTest(cold=cold, reverse=reverse, q=q):
                        view = api.preview(q)[0]
                        self.assertNotIn("handoff", view)
                        self.assertEqual(lowest(api, q), [])
                        self.assertEqual(view["status"], "incomplete")
                        self.assertTrue(
                            all(
                                p["incomplete"] and p["matched_by"] == "manual"
                                for p in view["products"]
                            )
                        )
                        if not cold:
                            self.assertEqual(matches(api, q), ["81"])
                            self.assertEqual(matches(api, q, in_stock_only=True), [])
                if not cold:
                    self.assertEqual(net.paths().count(GRAPH), 2)

    def test_partial_fields_preserve_known_identity_and_allow_newer_clean_recovery(self):
        for field in ("id", "title", "sku", "product_id", "product_title", "handle"):
            with self.subTest(field=field):
                p = tea()
                net = Network({GRAPH: graph(p)})
                api = LiveRuntime([BASE], read=net)
                self.assertEqual(api.preview("80")[0]["handoff"]["variant_id"], "80")
                key = field.removeprefix("product_")
                path = (
                    [key]
                    if field.startswith("product_") or key == "handle"
                    else ["variants", "nodes", 1, key]
                )
                if len(path) == 1:
                    p[key] = None
                else:
                    p["variants"]["nodes"][1][key] = None
                p["variants"]["nodes"][0].update(sku="DIFFERENT", title="New name")
                net.routes[GRAPH] = partial(p, path)
                self.assertNotIn("handoff", api.preview("tea-1")[0])
                self.assertEqual(lowest(api, "80"), [])
                shop = next(iter(api.stores.values()))
                old = next(shop.recent_products())
                self.assertTrue(old["incomplete"])
                self.assertEqual((old["product_id"], old["title"]), ("42", "Tea"))
                self.assertEqual(
                    {v["variant_id"]: (v["title"], v["sku"]) for v in old["variants"]},
                    {"80": ("Small", "tea-1"), "81": ("Large", "TEA-1")},
                )
                net.routes[GRAPH] = graph(tea())
                self.assertEqual(api.preview("Tea 80")[0]["handoff"]["variant_id"], "80")
                self.assertEqual(lowest(api, "80")[0]["variant_id"], "80")

    def test_errors_without_path_and_empty_page_never_promote_cached_observations(self):
        for field in ({"nodes": [tea()]}, {"nodes": []}, None):
            with self.subTest(empty=not field):
                net = Network({GRAPH: graph(tea())})
                api = LiveRuntime([BASE], read=net)
                self.assertEqual(matches(api, "80"), ["80"])
                net.routes[GRAPH] = response(
                    {"data": {"search": field}, "errors": [{"message": "Partial"}]}
                )
                self.assertNotIn("handoff", api.preview("tea-1")[0])
                self.assertEqual(lowest(api, "tea-1"), [])
                self.assertEqual(net.paths().count(GRAPH), 2)

    def test_partial_detail_and_search_apply_revocations(self):
        for key in ("product", "search"):
            for change in ("stock", "plan"):
                with self.subTest(field=key, change=change):
                    p = tea()
                    net = Network({GRAPH: graph(p)})
                    api = LiveRuntime([BASE], read=net)
                    self.assertFalse(api.preview("80")[0]["handoff"]["opened"])
                    if change == "stock":
                        p["variants"]["nodes"][0]["availableForSale"] = False
                    else:
                        p["requiresSellingPlan"] = True
                    p["variants"]["nodes"][1]["sku"] = None
                    net.routes[GRAPH] = partial(p, ["variants", "nodes", 1, "sku"], key)
                    shop = next(iter(api.stores.values()))
                    row = (
                        shop.catalog(detail="tea")[0]
                        if key == "product"
                        else shop.catalog("Tea")[0]
                    )
                    self.assertTrue(row.get("incomplete"))
                    if change == "stock":
                        self.assertFalse(row["variants"][0]["in_stock"])
                    else:
                        self.assertTrue(row["requires_selling_plan"])
                    with self.assertRaises(ValueError):
                        explicit(api)
                    self.assertNotIn("handoff", api.preview("80")[0])
                    self.assertEqual(lowest(api, "80"), [])

    def test_partial_with_unavailable_parent_keys_keeps_withdrawal_and_unrelated_item(self):
        p = tea()
        other = fixture("Stand", option(95, "Fixed", "MOUNT"))
        other.update(id="gid://shopify/Product/43", handle="stand")
        net = Network({GRAPH: response({"data": {"search": {"nodes": [p, other]}}})})
        api = LiveRuntime([BASE], read=net)
        self.assertFalse(api.preview("80")[0]["handoff"]["opened"])
        p.update(id=None, handle=None, requiresSellingPlan=True)
        net.routes[GRAPH] = partial(p, ["id"])
        self.assertNotIn("handoff", api.preview("tea-1")[0])
        self.assertNotIn("handoff", api.preview("80")[0])
        with self.assertRaises(ValueError):
            explicit(api)
        self.assertFalse(explicit(api, "95")["opened"])

    def test_uncached_error_and_fresh_detail_recovery(self):
        p = tea()
        net = Network({GRAPH: graph(p)})
        api = LiveRuntime([BASE], read=net, ttl=0)
        self.assertEqual(matches(api, "Tea TEA-1"), ["81"])
        p["variants"]["nodes"][1]["sku"] = None
        net.routes[GRAPH] = partial(p, ["variants", "nodes", 1, "sku"])
        self.assertNotIn("handoff", api.preview("TEA-1")[0])
        self.assertEqual(lowest(api, "TEA-1"), [])
        net.routes[GRAPH] = graph(tea())
        full = api.invoke("store_get_variants", {"product_id_or_handle": "42"})
        self.assertEqual([v["sku"] for v in full["variants"]], ["tea-1", "TEA-1"])
        self.assertFalse(explicit(api)["opened"])

    def test_incomplete_tail_never_completes_a_clean_prefix(self):
        p = fixture("Kit", *(option(i, f"Pack {i}", f"PACK-{i}") for i in range(101, 118)))
        net = Network({GRAPH: graph(p)})
        api = LiveRuntime([BASE], read=net)
        self.assertTrue(api.preview("117")[0].get("handoff"))
        p["requiresSellingPlan"] = True
        p["variants"]["nodes"] = p["variants"]["nodes"][:16]
        p["variants"]["pageInfo"]["hasNextPage"] = True
        net.routes[GRAPH] = partial(p, ["variants", "nodes", 1, "sku"])
        self.assertEqual(lowest(api, "PACK-117"), [])
        with self.assertRaises(ValueError):
            explicit(api, "117")
        p["requiresSellingPlan"] = False
        net.routes[GRAPH] = graph(p)
        self.assertNotIn("handoff", api.preview("Pack 117")[0])
        with self.assertRaises(ValueError):
            explicit(api, "117")


class TestNested(Offline):
    def test_supplied_ids_survive_compile_stdio_and_ucp(self):
        for mode in ("major", "equal", "id", "compiled", "equal_compiled", "id_compiled"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "nested.json"
                path.write_text(nested(mode))
                out = path.with_name("out")
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    status = main(["compile", str(path), "--out", str(out)])
                self.assertEqual(status, 0)
                rt = StorefrontRuntime(load_catalog_file(out / "catalog.json"))
                self.assertEqual(local_ids(rt, "81"), ["81"])
                self.assertEqual(ucp_ids(rt, "81", in_stock_only=True), [])
                with self.assertRaises(ValueError):
                    rt.create_checkout([{"variant_id": "81", "quantity": 1}])
                reqs = [
                    json.dumps(
                        {
                            "id": n,
                            "jsonrpc": "2.0",
                            "method": "tools/call",
                            "params": {
                                "name": "store_search_catalog",
                                "arguments": {"query": "81", "in_stock_only": stock},
                            },
                        }
                    )
                    for n, stock in enumerate((False, True), 1)
                ]
                with (
                    patch.object(sys, "stdin", io.StringIO("\n".join(reqs) + "\n")),
                    redirect_stdout(io.StringIO()) as buf,
                ):
                    self.assertEqual(main(["mcp", "--source", str(path)]), 0)
                first, second = [
                    json.loads(line)["result"]["structuredContent"]
                    for line in buf.getvalue().splitlines()
                ]
                (variant,) = first["products"][0]["variants"]
                self.assertEqual(
                    (variant["variant_id"], variant["sku"], variant["in_stock"]),
                    ("81", "LARGE", False),
                )
                self.assertEqual(second["products"], [])

    def test_conflicting_explicit_ids_rejected_before_writing(self):
        for mode in ("conflict", "conflict_compiled"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "nested.json"
                path.write_text(nested(mode))
                out = path.with_name("out")
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(main(["compile", str(path), "--out", str(out)]), 2)
                self.assertIn("variant_id", err.getvalue())
                self.assertFalse(out.exists())


if __name__ == "__main__":
    with patch("agent_storefront.transport.time.sleep"):
        print(
            json.dumps(
                {"focus": decisions(focus), "mutations": decisions(mutations), "scalars": scalars()}
            )
        )
