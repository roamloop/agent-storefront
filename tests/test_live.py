"""All network reads are replaced at the single HTTP boundary, including robots.txt."""

from __future__ import annotations

import hashlib
import json
import socket
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

from agent_storefront import USER_AGENT, __version__
from agent_storefront.cli import main
from agent_storefront.contracts import build_ucp_manifest
from agent_storefront.discovery import BUY, POLICY
from agent_storefront.live import LiveRuntime
from agent_storefront.products import shopify, woocommerce
from agent_storefront.shop import Shop
from agent_storefront.transport import Origin, Response, Rules, check_profile, page_url, split_store

BASE = "https://shop.example.org"
OTHER = "https://second.example.org"
MISSING = Response(404, b"not found", "text/plain")
OK_ROBOTS = Response(200, b"User-agent: *\nDisallow: /cart/\nDisallow: /buy/\n", "text/plain")
GRAPH = "/api/2026-10/graphql.json"
OLDER = "/api/2026-07/graphql.json"
WOO = "/wp-json/wc/store/v1/products"
PROFILE = "https://agent.example.org/agent.json"


def response(value):
    return Response(200, json.dumps(value).encode(), "application/json")


def rpc(data):
    return response({"jsonrpc": "2.0", "id": 1, "result": data})


def manifest(buy=True):
    d = build_ucp_manifest({}, BASE)
    d["ucp"]["services"]["dev.ucp.shopping"][0].update(
        endpoint="https://shop.myshopify.com/api/ucp/mcp", transport="mcp"
    )
    if buy:
        d["ucp"]["capabilities"][BUY] = [{"config": {"endpoint": BASE + "/buy"}}]
    return response(d)


def gql(*, pid="42", vid="80", price="11.3", stock=True, more=False):
    return {
        "id": "gid://shopify/Product/" + pid,
        "title": "Rail Kit",
        "handle": "rail-kit",
        "onlineStoreUrl": BASE + "/products/rail-kit",
        "variants": {
            "nodes": [
                {
                    "id": "gid://shopify/ProductVariant/" + vid,
                    "sku": "RL-S",
                    "title": "Short",
                    "availableForSale": stock,
                    "price": {"amount": price, "currencyCode": "EUR"},
                },
                {
                    "id": "gid://shopify/ProductVariant/81",
                    "sku": "RL-L",
                    "title": "Long",
                    "availableForSale": False,
                    "price": {"amount": "13", "currencyCode": "EUR"},
                },
            ],
            "pageInfo": {"hasNextPage": more},
        },
    }


def graph(row=None):
    data = row or gql()
    return response(
        {"data": {"search": {"nodes": [data]}, "product": data, "products": {"nodes": [data]}}}
    )


def woo(vid=90, *, kind="simple", currency="GBP", exponent=2):
    return {
        "id": vid,
        "name": "Cup",
        "slug": "cup",
        "type": kind,
        "is_in_stock": True,
        "sku": "CUP",
        "is_purchasable": True,
        "permalink": BASE + "/product/cup",
        "prices": {"price": "2345", "currency_minor_unit": exponent, "currency_code": currency},
    }


class Network:
    def __init__(self, routes):
        self.routes = {"/robots.txt": OK_ROBOTS, **routes}
        self.calls = []

    def __call__(self, host, path, body, timeout):
        msg = json.loads(body) if body else None
        self.calls.append((host, path, msg))
        assert not path.startswith(("/cart/", "/buy/", "/checkout", "/?add-to-cart="))
        route = self.routes.get((host, path), self.routes.get(path, MISSING))
        return route(msg) if callable(route) else route

    def paths(self):
        return [c[1] for c in self.calls]


class Offline(unittest.TestCase):
    def setUp(self):
        patcher = patch("agent_storefront.transport.time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)


class TestNetwork(Offline):
    def test_origin_and_page(self):
        self.assertEqual(split_store("shop.example.org/items/a?tracking=1#top"), (BASE, "/items/a"))
        self.assertEqual(page_url(BASE, "/products/x?abc=1"), BASE + "/products/x")
        for bad in (
            "http://example.org",
            "https://user:bad" + "@" + "shop.example.org",
            "localhost",
            "127.0.0.1",
            "https://example.org:444/",
            BASE + "/account/delete",
            BASE + "/%63heckout",
            BASE + "/%252Fcart",
            BASE + "//other.example.com",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                split_store(bad)
        for url in (
            OTHER,
            "//elsewhere.example.org",
            "/buy/12:1",
            "/wp-admin/",
            "javascript:alert(1)",
        ):
            self.assertIsNone(page_url(BASE, url))
        for bad in (
            PROFILE + "?a=secret",
            "ftp://shop.example.org",
            "http://shop.example.org",
            "https://a:b" + "@" + "shop.example.org",
        ):
            with self.assertRaises(ValueError):
                check_profile(bad)

    def test_dns_and_headers(self):
        private = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.168.1.1", 443))]
        with (
            patch("socket.getaddrinfo", return_value=private),
            patch("socket.create_connection") as connect,
        ):
            with self.assertRaises(ValueError):
                check_profile(PROFILE)
            h = Origin(BASE)
            self.assertEqual(h.get("x", "/").error, "stopped")
            connect.assert_not_called()
        with (
            patch(
                "agent_storefront.transport.public_addresses",
                return_value=[(socket.AF_INET, 1, 0, "", ("93.184.216.34", 443))],
            ),
            patch("http.client.HTTPSConnection") as con,
        ):
            connection = con.return_value
            with connection.getresponse() as r:
                r.status = 200
                r.read1.return_value = b""
                r.length = None
                r.headers.get_content_type.return_value = "text/plain"
                r.headers.get.side_effect = lambda k, default: default
            Origin(BASE).get("sample", GRAPH, {"query": "{products{nodes{id}}}"})
            method, path, body, headers = connection.request.call_args.args
            self.assertEqual((method, path), ("POST", GRAPH))
            self.assertEqual(headers["User-Agent"], USER_AGENT)
            self.assertEqual(
                USER_AGENT, "AgentStorefront/1.0 (+https://github.com/roamloop/agent-storefront)"
            )
            self.assertEqual(
                set(headers),
                {"User-Agent", "Accept", "Connection", "Accept-Encoding", "Content-Type"},
            )
            self.assertNotIn(b"mutation", body)

    def test_robots_longest_path_groups_and_percent(self):
        rules = Rules("""User-agent: *
Disallow: /a*/secret$
Disallow: /priv
Allow: /private/open
Disallow: /%75cp
Crawl-delay: 2.5
Request-rate: 2/10
User-agent: OAI-SearchBot
Disallow: /
User-agent: OAI-SearchBot
Allow: /foo
""")
        self.assertFalse(rules.allows("/aaa/secret"))
        self.assertTrue(rules.allows("/aaa/secret/ok"))
        self.assertFalse(rules.allows("/ucp"))
        self.assertFalse(rules.allows("/priv"))
        self.assertTrue(rules.allows("/private/open"))
        self.assertTrue(rules.allows("/foo", "OAI-SearchBot"))
        self.assertFalse(rules.allows("/any", "OAI-SearchBot"))
        self.assertEqual(rules.delay(), 5)

    def test_robots_refusal_does_not_probe(self):
        for doc in (
            Response(403),
            Response(301),
            Response(200, b"<html>", "text/html"),
            Response(200, b"User-agent: *\nDisallow: /\n", "text/plain"),
            Response(200, b"User-agent: *\nCrawl-delay: 100\n", "text/plain"),
        ):
            net = Network({"/robots.txt": doc})
            s = Shop(BASE, read=net)
            self.assertEqual(s.search("a")["products"], [])
            self.assertEqual(net.paths(), ["/robots.txt"])

    def test_stop_without_any_retry_or_redirect(self):
        for doc in (
            Response(429),
            Response(403),
            Response(401),
            Response(503),
            Response(200, b"<title>Just a moment...</title>", "text/html"),
            Response(200, b"CAPTCHA", "text/plain"),
            response({"errors": [{"extensions": {"code": "THROTTLED"}}]}),
        ):
            net = Network({GRAPH: doc, OLDER: graph()})
            s = Shop(BASE, read=net)
            s.search("rail")
            s.search("more")
            s.ask("Returns?")
            self.assertEqual(net.paths(), ["/robots.txt", "/.well-known/ucp", GRAPH])
        net = Network({"/": Response(301)})
        doc = Origin(BASE, read=net).get("home", "/")
        self.assertEqual(doc.error, "redirect")
        self.assertEqual(net.paths(), ["/robots.txt", "/"])

    def test_disallowed_never_sent(self):
        net = Network(
            {"/robots.txt": Response(200, b"User-agent: *\nDisallow: /api/*", "text/plain")}
        )
        s = Shop(BASE, read=net)
        s.search()
        self.assertFalse(any(p.startswith("/api/") for p in net.paths()))
        self.assertEqual(s.http.receipts["graphql_2026-10"]["outcome"], "disallowed")

    def test_cache_lifetime_hash_and_rate(self):
        net = Network({"/robots.txt": MISSING, "/": response({"ok": True})})
        h = Origin(BASE, ttl=10, read=net)
        with patch("agent_storefront.transport.time.monotonic", return_value=1) as clock:
            a = h.get("home", "/")
            self.assertEqual(h.get("home", "/"), a)
            clock.return_value = 12
            h.get("home", "/")
        self.assertEqual(net.paths(), ["/robots.txt", "/", "/"])
        self.assertEqual(h.receipts["home"]["sha256"], hashlib.sha256(a.body).hexdigest())
        self.sleep.assert_called_with(1.0)
        h = Origin(BASE, ttl=0, read=net)
        h.get("home", "/")
        h.get("home", "/")
        self.assertEqual(net.paths().count("/"), 4)
        for ttl in (-1, True, 86401):
            with self.assertRaises(ValueError):
                Origin(BASE, ttl=ttl)


class TestLiveTools(Offline):
    def test_six_tools_legacy_isolation_and_search(self):
        net = Network({"/.well-known/ucp": manifest(), GRAPH: graph()})
        live = LiveRuntime([BASE], read=net)
        names = [x["name"] for x in live.tools()]
        self.assertEqual(len(names), 6)
        self.assertNotIn("store_create_checkout", names)
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in live.tools()))
        self.assertFalse(net.calls)
        data = live.invoke(
            "store_search", {"query": "rail", "max_price": 11.30, "in_stock_only": True}
        )
        (product,) = data["products"]
        (v,) = product["variants"]
        self.assertEqual(
            (v["variant_id"], v["price"], v["currency"], v["sku"]), ("80", "11.30", "EUR", "RL-S")
        )
        self.assertEqual(
            live.invoke("store_search", {"query": "rail", "max_price": 11.29})["count"], 0
        )
        self.assertEqual(
            len(
                live.invoke("store_get_variants", {"product_id_or_handle": "rail-kit"})["variants"]
            ),
            2,
        )
        link = live.invoke(
            "store_build_checkout_link",
            {
                "items": [{"variant_id": "80", "quantity": 2}],
                "discount_code": "SHOP10",
                "country": "gb",
            },
        )
        self.assertEqual(
            link["checkout_url"],
            BASE + "/buy/80:2?discounts/codes/0=SHOP10&context/address_country=GB",
        )
        self.assertFalse(link["opened"])
        self.assertEqual(net.paths(), ["/robots.txt", "/.well-known/ucp", GRAPH])

    def test_input_checks_and_cross_store_out_of_stock(self):
        net = Network({GRAPH: graph(), ("second.example.org", GRAPH): graph(gql(vid="82"))})
        api = LiveRuntime([BASE, OTHER], read=net)
        for parts in (
            {"query": "a", "max_price": float("nan")},
            {"query": "a", "max_price": True},
            {"query": "a", "max_price": -1},
            {"store": OTHER + "/abc", "query": ""},
            {"query": "a", "x": "extra"},
            {"query": "a", "store": "unknown.example.org"},
        ):
            with self.assertRaises(ValueError):
                api.invoke("store_search", parts)
        self.assertEqual(net.calls, [])
        api.invoke("store_search", {"query": "rail"})
        for items in (
            [],
            [{"variant_id": "80", "quantity": 0}],
            [{"variant_id": "80", "quantity": True}],
            [{"variant_id": "81", "quantity": 1}],
            [{"variant_id": "99", "quantity": 1}],
            [{"variant_id": "80", "quantity": 1}, {"variant_id": "82", "quantity": 1}],
            [{"variant_id": "80", "quantity": 85}, {"variant_id": "80", "quantity": 50}],
        ):
            with self.assertRaises(ValueError):
                api.invoke("store_build_checkout_link", {"items": items})
        for term in ("rail", "Rail Kit", ""):
            r = api.invoke("store_compare", {"query": term})
            self.assertEqual([s["lowest_in_stock"] for s in r["stores"]], [[], []])
        r = api.invoke("store_compare", {"query": "RL-S"})
        self.assertEqual([s["lowest_in_stock"][0]["variant_id"] for s in r["stores"]], ["80", "82"])
        with self.assertRaises(ValueError):
            api.invoke("store_ask_policy", {"question": "Who?"})

    def test_graphql_fallback_and_detail(self):
        net = Network({GRAPH: MISSING, OLDER: graph()})
        s = Shop(BASE, read=net)
        self.assertEqual(s.variants("42")["variants"][0]["variant_id"], "80")
        self.assertIn("2026-07", s.source)
        self.assertEqual(net.calls[-1][-1]["variables"], {"id": "gid://shopify/Product/42"})
        self.assertIn("{ product(", net.calls[-1][-1]["query"])
        self.assertEqual(s.link({"80": 2}, "ABC")["checkout_url"], BASE + "/cart/80:2?discount=ABC")
        self.assertNotIn("/api/mcp", net.paths())

    def test_no_sold_out_or_subscription_links(self):
        p = gql()
        p["requiresSellingPlan"] = True
        self.assertFalse(shopify([p], BASE)[0]["variants"][0]["checkout_link"])
        self.assertFalse(shopify([gql(stock=False)], BASE)[0]["variants"][0]["checkout_link"])

    def test_profile_passthrough_and_policy(self):
        def native(body):
            if body["method"] == "tools/list":
                return rpc(
                    {
                        "tools": [
                            {"name": k, "inputSchema": {}}
                            for k in ["search_catalog", "ask_business"]
                        ]
                    }
                )
            self.assertEqual(body["params"]["arguments"]["meta"]["ucp-agent"]["profile"], PROFILE)
            if body["params"]["name"] == "ask_business":
                return rpc({"structuredContent": {"answer": "Returns within 30 days."}})
            self.assertEqual(body["params"]["arguments"]["catalog"]["query"], "cup")
            return rpc(
                {
                    "structuredContent": {
                        "products": [
                            {
                                "id": "gid://shopify/Product/40",
                                "title": "Cup",
                                "variants": [
                                    {
                                        "id": "gid://shopify/ProductVariant/30",
                                        "price": {"amount": 144, "currency": "JPY"},
                                        "availability": {"available": True},
                                    }
                                ],
                            }
                        ]
                    }
                }
            )

        net = Network({"/.well-known/ucp": manifest(), "/api/ucp/mcp": native})
        with patch("agent_storefront.transport.public_addresses"):
            s = LiveRuntime([BASE], profile=PROFILE, read=net)
        p = s.invoke("store_search", {"query": "cup"})["products"][0]
        self.assertEqual(p["variants"][0]["price"], "144")
        self.assertEqual(
            s.invoke("store_ask_policy", {"question": "Returns?"})["source"], "ucp/ask_business"
        )
        self.assertNotIn(GRAPH, net.paths())
        self.assertTrue(all(host == "shop.example.org" for host, _, _ in net.calls))
        self.assertNotIn(PROFILE, json.dumps(s.invoke("store_protocol_info", {})))

    def test_profile_error_fallback_and_no_fabricated_profile(self):
        def native(body):
            if body["method"] == "tools/list":
                return rpc({"tools": [{"name": "search_catalog", "inputSchema": {}}]})
            return response({"error": {"code": -32001, "message": "Missing profile uri"}})

        net = Network({"/.well-known/ucp": manifest(), "/api/ucp/mcp": native, GRAPH: graph()})
        s = Shop(BASE, profile=PROFILE, read=net)
        self.assertEqual(s.search()["source"], "shopify_graphql_2026-10")
        self.assertTrue(s.discovery.summary()["ucp"]["profile_required"])
        self.assertEqual(s.discovery.last_ucp, "profile_error")
        net.calls.clear()
        s = Shop(BASE, read=net)
        s.search()
        self.assertNotIn("/api/ucp/mcp", net.paths())
        self.assertTrue(s.discovery.inspect()["ucp"]["profile_required"])
        self.assertFalse(any(msg and msg.get("method") == "tools/call" for _, _, msg in net.calls))

    def test_policy_api_extracts_quoted_answer(self):
        def public(body):
            if body["method"] == "tools/list":
                return rpc(
                    {"tools": [{"name": POLICY, "inputSchema": {"properties": {"query": {}}}}]}
                )
            self.assertEqual(body["params"]["name"], POLICY)
            self.assertEqual(body["params"]["arguments"]["policy_types"], ["refund"])
            answer = [
                {
                    "answer": "Our return window is 14 days.",
                    "policy_type": "refund",
                    "url": BASE + "/policies/refund-policy",
                }
            ]
            return rpc({"content": [{"type": "text", "text": json.dumps(answer)}]})

        net = Network({"/api/mcp": public})
        a = Shop(BASE, read=net).ask("How long can I return a product?")
        self.assertEqual(a["answers"][0]["excerpt"], "Our return window is 14 days.")
        self.assertNotIn(GRAPH, net.paths())

    def test_products_json_and_currency_enrichment(self):
        home = Response(
            200,
            b'<script type="application/ld+json">{"@type":"Offer","priceCurrency":"GBP"}</script>',
            "text/html",
        )
        products = {
            "products": [
                {
                    "id": 9,
                    "title": "Cup",
                    "handle": "cup",
                    "variants": [
                        {"id": 1, "price": "8", "available": True},
                        {"id": 2, "price": "9"},
                    ],
                }
            ]
        }
        net = Network({"/products.json?limit=20": response(products), "/": home})
        r = Shop(BASE, read=net).search("cup", in_stock_only=True)
        self.assertEqual(r["source"], "shopify_products_json")
        (v,) = r["products"][0]["variants"]
        self.assertEqual((v["currency"], v["price"]), ("GBP", "8.00"))
        self.assertTrue(
            net.paths().index("/api/mcp") < net.paths().index("/products.json?limit=20")
        )
        self.assertEqual(Shop(BASE, read=net).search("missing")["count"], 0)

    def test_woo_price_and_link(self):
        net = Network({WOO + "?search=cup&per_page=12": response([woo()])})
        s = Shop(BASE, read=net)
        r = s.search("cup", 23.45)
        self.assertEqual(r["platform"], "WooCommerce")
        self.assertEqual(r["products"][0]["variants"][0]["price"], "23.45")
        before = len(net.calls)
        self.assertEqual(s.link({"90": 3})["checkout_url"], BASE + "/?add-to-cart=90&quantity=3")
        self.assertEqual(len(net.calls), before)
        with self.assertRaises(ValueError):
            s.link({"90": 2}, country="DE")
        self.assertEqual(
            woocommerce([woo(currency="BHD", exponent=3)], BASE)[0]["variants"][0]["price"], "2.345"
        )
        self.assertEqual(
            woocommerce([woo(currency="JPY", exponent=0)], BASE)[0]["variants"][0]["price"], "2345"
        )

    def test_woo_variations_require_own_evidence(self):
        p = woo(kind="variable")
        p["variations"] = [{"id": 91, "attributes": [{"value": "Green"}]}, {"id": 92}]
        net = Network(
            {
                WOO + "?per_page=12": response([p]),
                WOO + "?type=variation&include=91%2C92&per_page=2": response(
                    [woo(91, kind="variation")]
                ),
            }
        )
        s = Shop(BASE, read=net)
        r = s.search()["products"][0]["variants"]
        self.assertEqual((r[0]["title"], r[0]["in_stock"], r[1]["in_stock"]), ("Green", True, None))
        self.assertTrue(s.link({"91": 2})["checkout_url"].endswith("91&quantity=2"))
        for vid in ("90", "92"):
            with self.assertRaises(ValueError):
                s.link({vid: 1})

    def test_stdio_parse_error_then_valid(self):
        lines = [
            "{",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
        capture = StringIO()
        with patch("sys.stdin", StringIO("\n".join(lines))), redirect_stdout(capture):
            self.assertEqual(main(["mount", BASE]), 0)
        rows = [json.loads(x) for x in capture.getvalue().splitlines()]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["error"]["code"], -32700)
        self.assertEqual(rows[1]["result"]["serverInfo"]["version"], __version__)
        self.assertEqual(len(rows[2]["result"]["tools"]), 6)
        with redirect_stderr(StringIO()):
            self.assertEqual(main(["mount", BASE, "--cache-ttl", "-1"]), 2)
            self.assertEqual(main(["mount", BASE, BASE]), 2)


class TestCatalogEvidence(Offline):
    def test_stale_query_does_not_renew_variant(self):
        net = Network({GRAPH: graph()})
        s = Shop(BASE, ttl=10, read=net)
        with patch("agent_storefront.transport.time.monotonic", return_value=20) as clock:
            s.search("rail")
            clock.return_value = 29
            s.search("rail")
            self.assertTrue(s.link({"80": 1}))
            clock.return_value = 30
            with self.assertRaises(ValueError):
                s.link({"80": 1})
            self.assertTrue(s.variants("42")["variants"])
        self.assertEqual(net.paths().count(GRAPH), 2)

    def test_older_read_does_not_supersede_sold_out(self):
        net = Network({GRAPH: graph()})
        s = Shop(BASE, ttl=60, read=net)
        with patch("agent_storefront.transport.time.monotonic", return_value=10) as clock:
            s.search("rail")
            net.routes[GRAPH] = graph(gql(stock=False))
            clock.return_value = 20
            s.search("short")
            clock.return_value = 30
            self.assertEqual(s.search("rail", in_stock_only=True)["count"], 0)
            with self.assertRaises(ValueError):
                s.link({"80": 1})
        self.assertEqual(net.paths().count(GRAPH), 2)

    def test_refusal_retains_profile_and_stops_reads_and_links(self):
        net = Network({"/.well-known/ucp": manifest(), GRAPH: graph(), "/api/mcp": Response(429)})
        s = Shop(BASE, read=net)
        s.search("rail")
        self.assertEqual(s.ask("Refunds?")["status"], "rate-limited")
        before = net.paths()
        info = s.discovery.inspect()
        self.assertEqual(info["ucp"]["status"], "detected")
        self.assertEqual(info["observations"]["ucp"], 200)
        self.assertEqual(info["access"], "rate-limited")
        self.assertEqual(s.search()["status"], "rate-limited")
        with self.assertRaises(ValueError):
            s.link({"80": 1})
        with self.assertRaises(ValueError):
            s.variants("rail-kit")
        self.assertEqual(before, net.paths())

    def test_classic_captcha_or_robots_stops_discovery(self):
        for page in (
            b"<html>CAPTCHA</html>",
            b'<form action="/challenge/verify"><button>test</button></form>',
        ):
            net = Network({"/.well-known/ucp": Response(200, page, "text/html")})
            self.assertEqual(Shop(BASE, read=net).search()["status"], "challenge response")
            self.assertEqual(net.paths(), ["/robots.txt", "/.well-known/ucp"])
        net = Network({"/robots.txt": Response(200, b"User-agent: *\nDisallow: /", "text/plain")})
        self.assertEqual(Shop(BASE, read=net).search()["status"], "robots-restricted")
        self.assertEqual(net.paths(), ["/robots.txt"])

    def test_woo_direct_match_beats_incidental_text_and_missing_routes_cached(self):
        extra = {
            **woo(91),
            "name": "Blender extended warranty",
            "slug": "blender-care",
            "sku": "CARE",
        }
        net = Network(
            {
                WOO + "?search=cup&per_page=12": response([extra, woo()]),
                WOO + "?search=mug&per_page=12": response([woo()]),
                WOO + "?search=shoe&per_page=12": response([]),
            }
        )
        s = Shop(BASE, read=net)
        (item,) = s.search("cup")["products"]
        self.assertEqual(item["title"], "Cup")
        self.assertEqual(s.search("mug")["products"], [])  # No unverifiable synonym substitute.
        empty = s.search("shoe")
        self.assertEqual(
            (empty["count"], empty["source"], empty["status"]), (0, "woo_store_api", "ok")
        )
        for route in (GRAPH, OLDER):
            self.assertEqual(net.paths().count(route), 1)
        self.assertNotIn("/", net.paths())

    def test_public_json_currency_from_partial_graphql(self):
        row = gql()
        del row["id"]
        data = {
            "products": [
                {
                    "id": 1,
                    "title": "Cup",
                    "handle": "cup",
                    "variants": [{"id": 7, "price": "34", "available": True}],
                }
            ]
        }
        net = Network({GRAPH: graph(row), "/products.json?limit=20": response(data)})
        s = Shop(BASE, read=net)
        v = s.search("cup")["products"][0]["variants"][0]
        self.assertEqual((v["price"], v["currency"]), ("34.00", "EUR"))
        self.assertNotIn("/", net.paths())

    def test_controls_and_quantity(self):
        p = gql()
        p["title"] = "\x1b[31mRail\x1b[0m"
        shop = Shop(BASE, read=Network({GRAPH: graph(p)}))
        self.assertNotIn("\x1b", shop.search()["products"][0]["title"])
        for val in (True, 0, 100, "1"):
            with self.assertRaises(ValueError):
                shop.link({"80": val})
        with self.assertRaises(ValueError):
            shop.link({"80": 1}, discount_code="sale&evil")

    def test_terminal_omits_ambiguous_link_and_previews_exact_selection(self):
        sold = gql(pid="12", vid="13", stock=False)
        sold["title"] = "Old kit"
        net = Network({GRAPH: response({"data": {"products": {"nodes": [sold, gql()]}}})})
        live = LiveRuntime([BASE], read=net)
        stderr, stdout = StringIO(), StringIO()
        with redirect_stderr(stderr), redirect_stdout(stdout):
            live.welcome()
        self.assertEqual(stdout.getvalue(), "")
        for token in (
            "2  Rail Kit / Short",
            "SKU RL-S",
            "EUR 11.30",
            "No automatic link",
            "Six MCP tools",
        ):
            self.assertIn(token, stderr.getvalue())
        self.assertNotIn("/cart/", stderr.getvalue())
        self.assertNotIn("handoff", live.preview()[0])
        net.routes[GRAPH] = graph()
        # The sold-out kit has the same SKU. Only the specific ID is unambiguous.
        self.assertNotIn("handoff", live.preview("RL-S")[0])
        (report,) = live.preview("80")
        self.assertEqual(report["handoff"]["variant_id"], "80")
        self.assertFalse(report["handoff"]["opened"])
        self.assertEqual(net.paths().count(GRAPH), 3)
        with self.assertRaises(ValueError):
            live.preview("x" * 181)

    def test_sse_selects_the_requested_result(self):
        stream = (
            'event: notification\r\ndata: {"method":"notifications/progress"}\r\n\r\n'
            'data: {"id":9,"result":"another call"}\n\n'
            'event: message\ndata: {"jsonrpc":"2.0","id":1,\ndata: "result":{"tools":[]}}\n\n'
            "data: [DONE]\n\n"
        )
        doc = Response(200, stream.encode(), "text/event-stream")
        self.assertEqual(doc.json()["result"], {"tools": []})

    def test_refusal_in_success_envelope_stops_the_session(self):
        for doc in (
            Response(430),
            response({"error": {"code": 429, "message": "Try later"}}),
            response({"error": {"message": "Rate limit exceeded"}}),
        ):
            net = Network({"/api/mcp": doc})
            expected = "restricted" if doc.status == 430 else "rate-limited"
            shop = Shop(BASE, read=net)
            self.assertEqual(shop.ask("Returns?")["status"], expected)
            self.assertEqual(shop.search("shoe")["status"], expected)
            self.assertEqual(net.paths()[-1], "/api/mcp")
            self.assertNotIn(GRAPH, net.paths())

    def test_partial_currency_read_refusal_suppresses_links(self):
        raw = {
            "products": [
                {
                    "id": 5,
                    "title": "Cup",
                    "handle": "cup",
                    "variants": [{"id": 24, "price": "12.00", "available": True}],
                }
            ]
        }
        shop = Shop(
            BASE, read=Network({"/products.json?limit=20": response(raw), "/": Response(403)})
        )
        result = shop.search("cup")
        self.assertEqual(result["status"], "restricted")
        self.assertFalse(result["products"][0]["variants"][0]["checkout_link"])

    def test_protocol_info_preserves_endpoint_of_refusal(self):
        for status in (403, 429):
            net = Network({"/.well-known/ucp": Response(status)})
            api = LiveRuntime([BASE], read=net)
            row = api.invoke("store_search", {"query": "shoe"})
            self.assertEqual(row["access_detail"]["ucp"]["http_status"], status)
            info = api.invoke("store_protocol_info", {})
            self.assertEqual(info["access"], "restricted" if status == 403 else "rate-limited")
            self.assertEqual(info["access_detail"], row["access_detail"])
            self.assertEqual(net.paths(), ["/robots.txt", "/.well-known/ucp"])

    def test_disallowed_profile_is_never_called_public(self):
        net = Network(
            {
                "/robots.txt": Response(
                    200, b"User-agent: *\nDisallow: /.well-known/ucp", "text/plain"
                )
            }
        )
        info = LiveRuntime([BASE], read=net).invoke("store_protocol_info", {})
        self.assertEqual(info["access"], "robots-restricted")
        self.assertEqual(info["ucp"]["status"], "disallowed")
        self.assertNotIn("/.well-known/ucp", net.paths())

    def test_interrupt_exits_without_trace_or_jsonrpc_output(self):
        error, out = StringIO(), StringIO()
        with (
            patch("agent_storefront.cli.stdio", side_effect=KeyboardInterrupt),
            redirect_stdout(out),
            redirect_stderr(error),
        ):
            self.assertEqual(main(["mcp", "--source", "demo"]), 130)
        self.assertEqual(out.getvalue() + error.getvalue(), "")

    def test_long_discovery_ttl_refreshes_expired_checkout_offers(self):
        for detail in (False, True):
            net = Network({GRAPH: graph()})
            shop = Shop(BASE, ttl=86400, read=net)
            with patch("agent_storefront.transport.time.monotonic", return_value=20) as clock:
                shop.search("rail")
                clock.return_value = 921
                with self.assertRaises(ValueError):
                    shop.link({"80": 1})
                net.routes[GRAPH] = graph(gql(price="19.05"))
                item = shop.variants("42") if detail else shop.search("rail")["products"][0]
                self.assertEqual(item["variants"][0]["price"], "19.05")
                self.assertTrue(shop.link({"80": 1}))
            self.assertEqual(net.paths().count(GRAPH), 2)
            self.assertEqual(net.paths().count("/.well-known/ucp"), 1)

    def test_incomplete_refusal_does_not_hash_a_nonexistent_body(self):
        for reason in ("size_limit", "timeout", "unavailable"):
            net = Network({GRAPH: Response(403, error=reason)})
            shop = Shop(BASE, read=net)
            self.assertEqual(shop.search("rail")["status"], "restricted")
            receipt = shop.http.receipts["graphql_2026-10"]
            self.assertEqual(receipt["http_status"], 403)
            self.assertIsNone(receipt["sha256"])
            self.assertEqual(net.paths()[-1], GRAPH)
