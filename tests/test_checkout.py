"""Offline orders and grants. Test inputs are locally generated, never submitted to a PSP."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from agent_storefront.catalog import parse_catalog_csv, parse_shopify_products_json
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.contracts import ucp_search
from agent_storefront.example import BUILTIN_DEMO_CATALOG

LINE = {"variant_id": "so101-12v-eu", "quantity": 2}


class TestTill(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.rt = StorefrontRuntime(clock=lambda: self.now)
        self.session = self.rt.create_checkout(
            [LINE], shipping_tier="express", promo_code="AGENT10"
        )
        self.sid = self.session["id"]
        self.g = self.rt.issue_test_token(self.sid, 51892, "USD", ttl_seconds=3)["payment_token"]

    def test_line_amounts_and_discount_before_tax(self):
        self.assertEqual(
            self.session["totals"],
            {
                "subtotal_cents": 50800,
                "discount_cents": 5080,
                "shipping_cents": 2400,
                "tax_cents": 3772,
                "total_cents": 51892,
            },
        )
        self.session["line_items"].clear()
        self.assertEqual(len(self.rt.get_checkout(self.sid)["line_items"]), 1)

    def test_opaque_grants_and_sensitive_strings_are_never_echoed(self):
        digits = "42" * 8
        for supplied in (
            digits,
            " ".join([digits[:4]] * 4),
            "-".join([digits[:4]] * 4),
            "spt_test_" + digits * 2,
            "spt_test_" + "x" * 32,
            "spt_live_" + "z" * 32,
            self.g + " ",
            None,
            {"secret": "private"},
        ):
            with self.assertRaises(ValueError) as exc:
                self.rt.complete_checkout(self.sid, supplied)
            self.assertNotIn(digits, str(exc.exception))
            self.assertNotIn(str(supplied), str(exc.exception))
        self.assertEqual(self.rt.get_checkout(self.sid)["status"], "ready_for_payment")

    def test_revision_invalidates_even_if_final_price_returns(self):
        self.rt.update_checkout(self.sid, promo_code="")
        q = self.rt.update_checkout(self.sid, promo_code="AGENT10")
        self.assertEqual(q["totals"], self.session["totals"])
        with self.assertRaises(ValueError):
            self.rt.complete_checkout(self.sid, self.g)

    def test_expiration_inclusive(self):
        self.now = 3
        with self.assertRaises(ValueError):
            self.rt.complete_checkout(self.sid, self.g)

    def test_different_quote_and_store(self):
        q2 = self.rt.create_checkout([LINE], shipping_tier="express", promo_code="AGENT10")
        with self.assertRaises(ValueError):
            self.rt.complete_checkout(q2["id"], self.g)
        other = StorefrontRuntime()
        with self.assertRaises(ValueError):
            other.complete_checkout(other.create_checkout([LINE])["id"], self.g)
        self.rt.set_catalog(BUILTIN_DEMO_CATALOG)
        with self.assertRaises(ValueError):
            self.rt.get_checkout(self.sid)
        self.assertNotIn(self.g, self.rt._grants)

    def test_grant_must_match_amount_and_units(self):
        for cost, cur, life in (
            (51893, "USD", 4),
            (51892, "EUR", 2),
            (51892, "USD", 0),
            (51892, "USD", 301),
            (51892.0, "USD", 2),
        ):
            with self.assertRaises(ValueError):
                self.rt.issue_test_token(self.sid, cost, cur, ttl_seconds=life)

    def test_one_redemption_even_if_two_threads_race(self):
        def redeem(_):
            try:
                return self.rt.complete_checkout(self.sid, self.g)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            success = [r for r in pool.map(redeem, range(2)) if r]
        self.assertEqual(len(success), 1)
        self.assertFalse(success[0]["order"]["charged"])
        self.assertEqual(success[0]["order"]["amount_cents"], 51892)
        self.assertNotIn(self.g, str(success[0]))
        with self.assertRaises(ValueError):
            self.rt.cancel_checkout(self.sid)

    def test_cancel_terminal_and_idempotency_conflict(self):
        self.rt.cancel_checkout(self.sid)
        for f in [
            lambda: self.rt.update_checkout(self.sid),
            lambda: self.rt.complete_checkout(self.sid, self.g),
        ]:
            with self.assertRaises(ValueError):
                f()
        x = self.rt.create_checkout([LINE], idempotency_key="order-2")
        with self.assertRaises(ValueError):
            self.rt.create_checkout([dict(LINE, quantity=1)], idempotency_key="order-2")
        self.assertEqual(self.rt.create_checkout([LINE], idempotency_key="order-2")["id"], x["id"])

    def test_quantity_bounds_duplicates_and_extra_fields(self):
        for rows in (
            [],
            [LINE, LINE],
            [dict(LINE, buyer="omitted")],
            *([dict(LINE, quantity=q)] for q in [0, -1, True, 1.5, "2", 100]),
        ):
            with self.assertRaises(ValueError):
                self.rt.create_checkout(rows)
        self.assertEqual(len(self.rt.sessions), 1)
        with self.assertRaises(ValueError):
            self.rt.invoke("store_create_checkout", {"items": [LINE], "extra": 1})

    def test_mixed_currency_does_not_silently_form_a_basket(self):
        cat = deepcopy(BUILTIN_DEMO_CATALOG)
        products = cat["products"]
        assert isinstance(products, list)
        variants = products[0]["variants"]
        assert isinstance(variants, list)
        variants[0]["currency"] = "GBP"
        with self.assertRaisesRegex(ValueError, "Mixed currencies"):
            StorefrontRuntime(cat)
        # Distinct products can use different currencies. Basket and price caps still require one.
        products.append({**products[0], "product_id": "uk", "variants": [variants.pop(0)]})
        t = StorefrontRuntime(cat)
        with self.assertRaises(ValueError):
            t.create_checkout([LINE, {"variant_id": "so101-12v-us", "quantity": 1}])
        with self.assertRaises(ValueError):
            t.search_catalog(max_price_cents=25000)
        self.assertEqual(
            t.search_catalog(max_price_cents=25000, currency="GBP")["variants_found"], 1
        )
        results = ucp_search(t, {"query": "so101"})["products"]
        self.assertEqual({p["price_range"]["min"]["currency"] for p in results}, {"GBP", "USD"})

    def test_no_currency_or_stock_no_assumed_sale(self):
        p = parse_shopify_products_json(
            {
                "products": [
                    {
                        "title": "Light",
                        "id": 5,
                        "variants": [{"id": 88, "available": True, "price": "12.50"}],
                    }
                ]
            },
            "https://test.example.com",
        )
        self.assertIsNone(p[0]["variants"][0]["currency"])
        t = StorefrontRuntime({"products": p})
        self.assertEqual(ucp_search(t, {"query": "Light"})["products"], [])
        with self.assertRaises(ValueError):
            t.create_checkout([{"variant_id": "88", "quantity": 1}])
        t = StorefrontRuntime(parse_catalog_csv("title,sku,currency,price\nLight,l,USD,12.5"))
        self.assertEqual(t.search_catalog(in_stock_only=True)["count"], 0)
        with self.assertRaises(ValueError):
            t.create_checkout([{"variant_id": "l", "quantity": 1}])

    def test_fractional_cent_rejected_and_round_half_up(self):
        hdr = "title,sku,currency,price,in_stock,requires_shipping\n"
        with self.assertRaises(ValueError):
            parse_catalog_csv(hdr + "Plan,L,USD,1.234,1,0")
        t = StorefrontRuntime(parse_catalog_csv(hdr + "Plan,L,USD,2.00,1,0"))
        q = t.create_checkout([{"variant_id": "L", "quantity": 1}])
        self.assertEqual(q["totals"]["shipping_cents"], 0)
        self.assertEqual(q["totals"]["tax_cents"], 17)
        self.assertEqual(q["totals"]["total_cents"], 217)
