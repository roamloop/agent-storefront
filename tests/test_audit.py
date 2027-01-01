"""Reproducible audit, HTML fallback, public index and deployment tests."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from test_live import (
    BASE,
    GRAPH,
    OTHER,
    WOO,
    Network,
    Offline,
    gql,
    graph,
    manifest,
    response,
    rpc,
    woo,
)

from agent_storefront import USER_AGENT
from agent_storefront.audit import DIMENSIONS, WEIGHTS, audit
from agent_storefront.bridge import CatalogApplication, project
from agent_storefront.cli import main
from agent_storefront.contracts import SEARCH
from agent_storefront.discovery import POLICY
from agent_storefront.markup import Page, snippet
from agent_storefront.patch import generate
from agent_storefront.products import amount, code, shopify
from agent_storefront.shop import Shop
from agent_storefront.studio_html import render_explorer
from agent_storefront.transport import Response

ROOT = Path(__file__).resolve().parents[1]
STRUCTURED = {
    "@context": "https://schema.org",
    "@graph": [
        {
            "@type": "ProductGroup",
            "productGroupID": "P",
            "name": "Ridge flask",
            "hasVariant": [{"@id": "#sky"}, {"@id": "#orange"}],
        },
        {
            "@type": "Product",
            "@id": "#sky",
            "name": "Ridge blue",
            "sku": "BLUE",
            "url": "/p/ridge",
            "offers": {"@id": "#blue-offer"},
        },
        {
            "@type": ["Product", "IndividualProduct"],
            "@id": "#orange",
            "name": "Ridge orange",
            "sku": "OR",
            "offers": {
                "@type": "Offer",
                "priceSpecification": {"price": "55.12", "priceCurrency": "GBP"},
                "availability": "https://schema.org/OutOfStock",
            },
        },
        {
            "@type": "Offer",
            "@id": "#blue-offer",
            "price": "44.90",
            "priceCurrency": "GBP",
            "availability": "https://schema.org/InStock",
            "shippingDetails": {
                "@type": "OfferShippingDetails",
                "shippingRate": {"value": "2.50", "currency": "GBP"},
                "shippingDestination": {"addressCountry": "GB"},
            },
            "image": "never-export.jpg",
        },
        {"@type": "MerchantReturnPolicy", "merchantReturnDays": 30, "applicableCountry": "GB"},
        {
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": "How long for a refund?",
                    "acceptedAnswer": {"text": "Refunds take 2 working days."},
                }
            ],
        },
    ],
}
ACP = {
    "protocol": {"name": "acp", "version": "2026-04-17", "supported_versions": ["2026-04-17"]},
    "transports": ["rest"],
    "capabilities": {"services": ["checkout"]},
    "api_base_url": BASE + "/acp",
}


def html(contents):
    return Response(200, contents.encode(), "text/html")


def ld(data):
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


def full():
    return Network(
        {
            GRAPH: graph(),
            "/": html(ld(STRUCTURED)),
            "/.well-known/ucp": manifest(),
            "/.well-known/acp.json": response(ACP),
            "/llms.txt": Response(
                200, b"# Catalog\n[Sample](https://shop.example.org)", "text/markdown"
            ),
            "/api/mcp": rpc(
                {"tools": [{"name": POLICY, "inputSchema": {"properties": {"query": {}}}}]}
            ),
        }
    )


class TestMarkup(Offline):
    def test_nested_product_group_offer_and_facts(self):
        net = Network({"/p/ridge": html(ld(STRUCTURED))})
        shop = Shop(BASE + "/p/ridge?utm_campaign=x", read=net)
        report = shop.search("blue", in_stock_only=True)
        self.assertEqual(report["source"], "json_ld")
        self.assertEqual(report["count"], 1)
        p = report["products"][0]
        self.assertEqual(p["product_id"], "P")
        self.assertEqual(p["variants"][0]["price"], "44.90")
        self.assertEqual(p["variants"][0]["sku"], "BLUE")
        self.assertFalse(p["variants"][0]["checkout_link"])
        full_p = shop.variants("ridge")
        self.assertEqual(len(full_p["variants"]), 2)
        self.assertEqual(full_p["variants"][1]["currency"], "GBP")
        self.assertFalse(full_p["variants"][1]["in_stock"])
        self.assertNotIn("utm_", str(net.calls))
        a = shop.ask("How long for a refund?")
        self.assertEqual(a["source"], "schema_org")
        self.assertEqual(a["answers"][0]["facts"][0]["merchantReturnDays"], "30")
        self.assertIn("2 working days", a["answers"][1]["excerpt"])
        self.assertEqual(shop.ask("Shipping?")["answers"][0]["facts"][0]["price"], "2.50")
        self.assertFalse(any("never-export" in u for u in net.paths()))

    def test_open_graph_and_soft_html(self):
        html_head = (
            '<meta property="og:title" content="Rain coat"><meta property="og:type" content="product">'
            '<meta property="product:price:currency" content="cad">'
            '<meta property="product:price:amount" content="42">'
            '<meta property="product:availability" content="in stock">'
            '<meta property="og:url" content="https://second.example.org/x">'
            '<script type="application/ld+json">{invalid</script>'
        )
        net = Network({"/coat": html(html_head)})
        s = Shop(BASE + "/coat", read=net)
        data = s.search("rain")
        self.assertEqual(data["source"], "open_graph")
        p = data["products"][0]
        self.assertEqual(p["url"], BASE + "/coat")
        self.assertTrue(p["variants"][0]["in_stock"])
        self.assertEqual(
            (p["variants"][0]["currency"], p["variants"][0]["price"]), ("CAD", "42.00")
        )
        self.assertFalse(s.pages[0].signals.intersection({"product", "offer"}))
        self.assertEqual(Page('<meta property="og:title" content="Home">', BASE, BASE).products, [])

    def test_unknowns_and_no_price_guess(self):
        self.assertIsNone(code("$"))
        self.assertIsNone(code("ZZZ"))
        for val in (None, "NaN", -1, "1e9", "Free", "12,500", True):
            self.assertIsNone(amount(val, "USD"))
        self.assertEqual(amount("12.000", "JPY"), "12")
        self.assertEqual(amount(999, "KWD", minor=3), "0.999")
        self.assertIsNone(amount("9.2", "GBP", minor=2))
        content = ld(
            {"@type": "Product", "name": "Case", "offers": {"@type": "Offer", "price": "12.00"}}
        )
        s = Shop(BASE, read=Network({"/": html(content)}))
        self.assertIsNone(s.search("case")["products"][0]["variants"][0]["currency"])
        self.assertEqual(s.search("case", in_stock_only=True)["products"], [])
        self.assertEqual(s.search("case", max_price=30)["products"], [])

    def test_fallback_merchant_policy_only(self):
        markup = '<a href="/returns/">Returns</a><a href="' + OTHER + '/shipping/">Shipping</a>'
        net = Network(
            {
                "/": html(markup),
                "/returns/": html(
                    "<p>Unworn items qualify for a refund within 30 days.</p><script>alert('a')</script>"
                ),
            }
        )
        s = Shop(BASE, read=net)
        self.assertEqual(s.ask("When can I get a refund?")["source"], "merchant_page")
        self.assertEqual(s.ask("Shipping?")["status"], "unanswered")
        self.assertTrue(all(h == "shop.example.org" for h, _, _ in net.calls))
        self.assertLessEqual(len(snippet("Return " * 500, "how to return?")), 360)

    def test_same_origin_product_query_never_followed(self):
        links = (
            '<a href="/?add-to-cart=1">Add</a><a href="/login">login</a><a href="/checkout">pay</a>'
        )
        net = Network({"/": html(links), "/.well-known/acp.json": html(links)})
        r = audit(Shop(BASE, read=net))
        self.assertEqual(r["status"], "partial")
        self.assertIsNone(r["score"])
        self.assertFalse(any("login" in url or "cart" in url for url in net.paths()))


class TestScore(Offline):
    def test_perfect_score_and_no_merchant_content(self):
        report = audit(Shop(BASE, read=full()))
        self.assertEqual(report["score"], 100)
        for k, (_, maximum) in DIMENSIONS.items():
            self.assertEqual(report["dimensions"][k], maximum)
            self.assertEqual(sum(WEIGHTS[k].values()), maximum)
        for private in ("Rail Kit", "BLUE", "Ridge", "variant/80", "never-export", "refund within"):
            self.assertNotIn(private, json.dumps(report))
        self.assertEqual(
            report["receipts"]["graphql_2026-10"]["sha256"],
            hashlib.sha256(graph().body).hexdigest(),
        )

    def test_ucp_path_status_is_separate_from_sample_and_redirect(self):
        cases = [
            (403, "restricted"),
            (429, "rate-limited"),
            (404, "HTTP 404 at /.well-known/ucp"),
            (410, "HTTP 410 at /.well-known/ucp"),
            (301, "redirect"),
            (200, "other-content"),
        ]
        for status, ucp in cases:
            net = Network(
                {"/.well-known/ucp": Response(status, b"sample", "text/plain"), GRAPH: graph()}
            )
            r = audit(Shop(BASE, read=net))
            self.assertEqual(r["ucp_status"], ucp)
            if status in (403, 429):
                self.assertEqual(r["status"], ucp)
                self.assertIsNone(r["score"])
                self.assertEqual(net.paths(), ["/robots.txt", "/.well-known/ucp"])
            elif status in (404, 410):
                self.assertIsNotNone(r["score"])
        net = Network({"/robots.txt": Response(403)})
        r = audit(Shop(BASE, read=net))
        self.assertEqual(r["ucp_status"], "unobserved")
        self.assertIsNone(r["score"])

    def test_late_refusal_keeps_earlier_observations(self):
        net = full()
        net.routes["/"] = Response(429)
        r = audit(Shop(BASE, read=net))
        self.assertEqual(net.paths()[-1], "/")
        self.assertEqual((r["status"], r["ucp_status"]), ("rate-limited", "detected"))
        self.assertGreater(r["confirmed_points"], 0)
        self.assertIsNone(r["score"])

    def test_coverage_and_robots_scores(self):
        net = full()
        net.routes["/robots.txt"] = Response(
            200, b"User-agent: ClaudeBot\nDisallow: /api/\n", "text/plain"
        )
        row = gql()
        row["variants"]["nodes"][1]["sku"] = ""
        net.routes[GRAPH] = graph(row)
        r = audit(Shop(BASE, read=net))
        self.assertEqual(r["checks"]["robots"]["ClaudeBot"], 0)
        self.assertEqual(r["dimensions"]["catalog"], 23)
        self.assertEqual(r["score"], 93)

    def test_legacy_marker_not_confused_with_acp_service(self):
        net = full()
        net.routes["/.well-known/acp.json"] = response({**ACP, "capabilities": {"services": []}})
        r = audit(Shop(BASE, read=net))
        self.assertEqual(r["checks"]["protocol"]["acp"], 0)
        self.assertEqual(r["score"], 95)


class TestPatch(Offline):
    def test_preserve_valid_and_protect_existing_paths(self):
        s = Shop(BASE, read=full())
        audit(s)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            result = generate(s, out)
            self.assertEqual(result["ucp"], "preserved")
            self.assertEqual(json.loads((out / ".well-known/ucp").read_text()), manifest().json())
            self.assertEqual(json.loads((out / ".well-known/acp.json").read_text()), ACP)
            self.assertFalse((out / "catalog_service.py").exists())
            with self.assertRaises(ValueError):
                generate(s, out)

    def test_cli_emit_inert_acp_and_callable_search(self):
        net = Network(
            {WOO + "?per_page=12": response([woo()]), "/": html('<a href="/returns/">Refunds</a>')}
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "brand"
            out = io.StringIO()
            with patch("agent_storefront.transport._read", net), redirect_stdout(out):
                self.assertEqual(
                    main(["audit", BASE, "--generate-ucp", "--out", str(target), "--json"]), 0
                )
            result = json.loads(out.getvalue())
            self.assertEqual(result["patch"]["ucp"], "catalog_service")
            for name in (
                ".well-known/ucp",
                ".well-known/acp.json",
                "llms.txt",
                "jsonld-snippet.html",
                "robots-ai-commerce.txt",
                "catalog_service.py",
                "DEPLOY.md",
            ):
                self.assertTrue((target / name).read_text())
            ucp = json.loads((target / ".well-known/ucp").read_text())["ucp"]
            self.assertEqual(list(ucp["capabilities"]), [SEARCH])
            self.assertEqual(ucp["payment_handlers"], {})
            self.assertEqual(
                json.loads((target / ".well-known/acp.json").read_text())["capabilities"][
                    "services"
                ],
                [],
            )
            self.assertIn(BASE + "/returns/", (target / "jsonld-snippet.html").read_text())
            self.assertNotIn("Allow: /\n", (target / "robots-ai-commerce.txt").read_text())
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["audit", BASE, "--generate-ucp", "--out", str(target)]), 2)

    def test_unavailable_store_no_advertised_routes(self):
        s = Shop(BASE, read=Network({"/robots.txt": Response(429)}))
        audit(s)
        with tempfile.TemporaryDirectory() as path:
            self.assertEqual(generate(s, path)["ucp"], "empty")
            self.assertEqual(
                json.loads((Path(path) / ".well-known/ucp").read_text())["ucp"]["services"], {}
            )

    def test_bridge_free_text_only(self):
        def call(app, body, path="/ucp/catalog/search", verb="POST"):
            status = []
            raw = json.dumps(body).encode()
            result = app(
                {
                    "REQUEST_METHOD": verb,
                    "PATH_INFO": path,
                    "CONTENT_TYPE": "application/json",
                    "CONTENT_LENGTH": str(len(raw)),
                    "wsgi.input": io.BytesIO(raw),
                },
                lambda s, _: status.append(s),
            )
            return int(status[0][:3]), json.loads(result[0])

        net = full()
        with patch("agent_storefront.transport._read", net):
            app = CatalogApplication(BASE)
        self.assertEqual(call(app, {}, verb="GET")[0], 405)
        self.assertEqual(call(app, {}, path="/checkout")[0], 404)
        self.assertEqual(call(app, {"query": "x", "redirect": OTHER})[0], 400)
        self.assertEqual(call(app, {"query": "x" * 181})[0], 400)
        self.assertEqual(net.paths(), [])
        status, body = call(app, {"query": "rail"})
        self.assertEqual(status, 200)
        self.assertEqual(
            body["products"][0]["variants"][0]["price"], {"amount": 1130, "currency": "EUR"}
        )
        self.assertNotIn("/buy/", json.dumps(body))
        self.assertEqual(project([])["products"], [])

    def test_reject_fractional_minor_unit(self):
        rows = shopify([gql(price="12.345")], BASE)
        projected = project(rows)
        self.assertEqual(len(projected["products"][0]["variants"]), 1)


class TestSnapshot(unittest.TestCase):
    def test_embedded_data_reconciles(self):
        data = json.loads((ROOT / "index-2027-01.json").read_text())
        local = json.loads((ROOT / "src/agent_storefront/snapshot.json").read_text())
        self.assertEqual(data["user_agent"], USER_AGENT)
        self.assertEqual(data["summary"], local["summary"])
        self.assertEqual(data["scoring"], WEIGHTS)
        rows = data["brands"]
        self.assertEqual(len(rows), 50)
        self.assertEqual(len({row["domain"] for row in rows}), 50)
        self.assertEqual(sum(r["rank"] is not None for r in rows), 30)
        for r, x in zip(rows, local["brands"], strict=True):
            self.assertNotIn("target", x)
            self.assertEqual(r, x)
            self.assertEqual(sum(r["dimensions"].values()), r["confirmed_points"])
            if "ucp" not in r["receipts"]:
                self.assertEqual(r["ucp_status"], "unobserved")
            if r["status"] != "measured":
                self.assertIsNone(r["rank"])
                self.assertIsNone(r["score"])
            else:
                self.assertEqual(r["score"], r["confirmed_points"])
                self.assertEqual(
                    r["rank"],
                    1 + sum(t["score"] is not None and t["score"] > r["score"] for t in rows),
                )
            stop = False
            for doc in r["receipts"].values():
                self.assertFalse(stop)
                if doc["http_status"] in (403, 429):
                    self.assertEqual(
                        r["status"], "restricted" if doc["http_status"] == 403 else "rate-limited"
                    )
                    self.assertEqual(r["status_http_code"], doc["http_status"])
                    stop = True
                if doc["sha256"]:
                    self.assertRegex(doc["sha256"], r"^[0-9a-f]{64}$")
        for token in (
            '"title": "Rail Kit"',
            '"description"',
            '"image"',
            '"sku": "',
            '"body"',
            '"raw"',
        ):
            self.assertNotIn(token, json.dumps(rows))

    def test_studio_reproducible(self):
        page = render_explorer()
        self.assertEqual((ROOT / "studio-v1.html").read_text(encoding="utf-8"), page)
        self.assertNotIn("<script src=", page)
        self.assertIn("uvx agent-storefront mount https://your-store.example.com", page)
        self.assertIn("uvx agent-storefront mcp --source demo", page)
        self.assertIn("50 家店铺的公开接口观察", page)


class TestPartialSignals(Offline):
    def test_online_only_is_not_stock(self):
        p = {
            "@type": "Product",
            "name": "Cup",
            "sku": "A",
            "offers": {"@type": "Offer", "availability": "https://schema.org/OnlineOnly"},
        }
        page = Page(ld(p), BASE, BASE)
        self.assertIsNone(page.products[0]["variants"][0]["in_stock"])

    def test_no_deployment_over_uncertain_profile(self):
        for doc in (Response(301), html("<p>Unknown discovery data</p>")):
            s = Shop(BASE, read=Network({"/.well-known/ucp": doc, GRAPH: graph()}))
            audit(s)
            with tempfile.TemporaryDirectory() as directory:
                self.assertEqual(generate(s, directory)["ucp"], "empty")
                self.assertFalse((Path(directory) / "catalog_service.py").exists())

    def test_no_route_for_unpriced_or_unidentified_stock(self):
        doc = {
            "@type": "Product",
            "name": "Mug",
            "offers": {"@type": "Offer", "price": "20", "priceCurrency": "USD"},
        }
        s = Shop(BASE, read=Network({"/": html(ld(doc))}))
        audit(s)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(generate(s, directory)["ucp"], "empty")

    def test_no_conflation_of_app_terms_and_merchant_terms(self):
        page = Page(
            '<a href="/mobile-terms/">SMS terms</a><a href="/terms-of-service/">Terms</a>',
            BASE,
            BASE,
        )
        self.assertEqual(page.policies["terms_of_service"], BASE + "/terms-of-service/")

    def test_reverse_offer_reference_and_standalone_offer(self):
        p = {"@type": "Product", "@id": "#cup", "name": "Cup", "sku": "C1"}
        offer = {
            "@type": "Offer",
            "itemOffered": {"@id": "#cup"},
            "price": "15",
            "priceCurrency": "EUR",
        }
        page = Page(ld([p, offer]), BASE, BASE)
        self.assertEqual(page.products[0]["variants"][0]["price"], "15.00")
        page = Page(ld({**offer, "sku": "C1", "name": "Cup"}), BASE, BASE)
        self.assertEqual(page.products[0]["variants"][0]["sku"], "C1")
        self.assertIn("offer", page.signals)
        self.assertNotIn("product", page.signals)

    def test_reverse_product_group(self):
        nodes = [
            {"@type": "ProductGroup", "@id": "#g", "name": "Mug"},
            {"@type": "Product", "sku": "A", "name": "Small", "isVariantOf": {"@id": "#g"}},
            {"@type": "Product", "sku": "B", "name": "Large", "isVariantOf": {"@id": "#g"}},
        ]
        page = Page(ld(nodes), BASE, BASE)
        self.assertEqual(len(page.products), 1)
        self.assertEqual([v["sku"] for v in page.products[0]["variants"]], ["A", "B"])

    def test_single_og_supplement_does_not_leak_across_sizes(self):
        tags = (
            '<meta property="og:title" content="Cup"><meta property="og:type" content="product">'
            '<meta property="product:price:currency" content="CAD">'
            '<meta property="product:price:amount" content="7">'
            '<meta property="product:availability" content="in stock">'
        )
        p = {"@type": "Product", "name": "Cup", "sku": "Small"}
        page = Page(ld(p) + tags, BASE, BASE)
        self.assertEqual(page.products[0]["variants"][0]["price"], "7.00")
        self.assertNotIn("offer", page.signals)
        page = Page(ld([p, {**p, "sku": "Large"}]) + tags, BASE, BASE)
        self.assertTrue(all(r["variants"][0]["price"] is None for r in page.products))
