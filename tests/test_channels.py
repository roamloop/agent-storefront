"""Network-free shop discovery fixtures and local protocol round trips."""

import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib import request
from urllib.error import HTTPError

from agent_storefront import scanner
from agent_storefront.catalog import load_catalog_file
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime, compile_storefront_bundle
from agent_storefront.contracts import SEARCH, UCP, build_ucp_manifest
from agent_storefront.example import BUILTIN_DEMO_CATALOG
from agent_storefront.server import create_server, export_static_studio

SHOP = "https://shop.example.org"
D = scanner.Document


class TestDocuments(unittest.TestCase):
    def scan(self, *docs):
        with (
            patch.object(scanner, "_public", return_value=True),
            patch.object(scanner.time, "sleep"),
            patch.object(scanner, "_http_get", side_effect=docs) as get,
        ):
            return scanner.scan_live_store(SHOP, summary_only=True), [
                c.args[0].removeprefix(SHOP) for c in get.call_args_list
            ]

    def test_origin_and_timeout_contract(self):
        self.assertEqual(scanner.normalize_store_url("SHOP.example.org/"), SHOP)
        for url in (
            "",
            "ftp://shop.example.org",
            "http://shop.example.org",
            SHOP + "/p",
            SHOP + "?x=1",
            SHOP + "#a",
            "https://name" + "@" + "shop.example.org",
            SHOP + ":6543",
            "127.0.0.1",
            "localhost",
            "foo.internal",
            "bad origin",
            "https://",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                scanner.normalize_store_url(url)
        for value in (-1, 0, False, True, 99, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                scanner.scan_live_store(SHOP, value)

    def test_timeout_stops_following_reads(self):
        with patch.object(scanner.urllib.request, "build_opener") as mock:
            mock.return_value.open.side_effect = TimeoutError()
            doc = scanner._http_get(SHOP, 0.2)
            self.assertEqual(doc.error, "timeout")
            self.assertIsNone(doc.status)
            req = mock.return_value.open.call_args.args[0]
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.get_header("User-agent"), scanner.USER_AGENT)
            self.assertIsNone(req.get_header("Authorization"))
        r, urls = self.scan(D(404), doc)
        self.assertEqual(urls, ["/robots.txt", "/.well-known/ucp"])
        self.assertEqual(r["documents"]["acp"]["outcome"], "stopped")
        self.assertEqual(r["confirmed_points"], 0)

    def test_respect_robot_exclusions_and_rate_limit(self):
        r, urls = self.scan(
            D(200, media="text/plain", body=b"User-agent: *\nDisallow: /.well-known/*\n"),
            D(429, error="rate-limited"),
        )
        self.assertEqual(urls, ["/robots.txt", "/llms.txt"])
        self.assertEqual(r["documents"]["ucp"]["outcome"], "disallowed")
        r, urls = self.scan(D(429, error="rate-limited"))
        self.assertEqual(urls, ["/robots.txt"])
        self.assertTrue(all(d["http_status"] is None for d in r["documents"].values()))
        _, urls = self.scan(D(200, media="text/plain", body=b"User-agent: *\nCrawl-delay: 10\n"))
        self.assertEqual(urls, ["/robots.txt"])

    def test_profile_can_advertise_mcp_when_index_returns_404(self):
        data = build_ucp_manifest({}, SHOP)
        service = data["ucp"]["services"]["dev.ucp.shopping"][0]
        service.update(transport="mcp", endpoint=SHOP + "/mcp")
        doc = D(200, media="application/json", body=json.dumps(data).encode())
        not_found = D(404, error="not_found")
        report, urls = self.scan(not_found, doc, *([not_found] * 5))
        self.assertIn("/.well-known/acp.json", urls)
        self.assertNotIn("/mcp", urls)
        self.assertTrue(report["evidence"]["ucp"])
        self.assertTrue(report["evidence"]["mcp"])
        self.assertEqual(report["confirmed_points"], 50)
        self.assertNotIn("products", report)
        self.assertEqual(report["ucp_version"], UCP)

    def test_soft_200_does_not_count_as_service(self):
        page = D(200, media="text/html", body=b"<html><title>Welcome</title></html>")
        report, _ = self.scan(D(404), *([page] * 6))
        self.assertEqual(report["confirmed_points"], 0)
        self.assertEqual(report["products_found"], 0)
        malformed = D(200, media="application/json", body=b'{"ucp":{"version":"invalid"}}')
        self.assertFalse(scanner._matched("ucp", malformed))
        self.assertFalse(scanner._matched("acp", malformed))

    def test_ucp_search_only_profile_and_checkout_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = compile_storefront_bundle(BUILTIN_DEMO_CATALOG, tmp, SHOP)
            p = pack["ucp"]["ucp"]
            self.assertEqual(set(p["capabilities"]), {SEARCH})
            self.assertEqual(p["version"], UCP)
            self.assertEqual(p["payment_handlers"], {})
            (rest,) = p["services"]["dev.ucp.shopping"]
            self.assertEqual(rest["transport"], "rest")
            self.assertEqual(rest["endpoint"], SHOP + "/ucp")
            self.assertEqual(len(pack["mcp"]["tools"]), 8)
            self.assertEqual(len(pack["files"]), 5)
            self.assertTrue(pack["acp"]["openapi"].startswith("3.1."))
            self.assertNotIn("card_number", json.dumps(pack["acp"]))

    def test_catalog_selects_product_fields_only_and_escapes_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "private-input-title.json"
            item = {
                "product_id": "P",
                "title": "Demo </script><i>example</i>",
                "note": "private-note",
                "variants": [
                    {
                        "variant_id": "blue",
                        "price_cents": 123,
                        "currency": "USD",
                        "in_stock": True,
                        "address": "private-address",
                    }
                ],
            }
            file.write_text(json.dumps({"products": [item], "contact": "private-contact"}))
            catalog = load_catalog_file(file)
            html = export_static_studio(Path(tmp) / "sample.html", catalog).read_text()
            self.assertNotIn("private-", html)
            self.assertNotIn("Demo </script>", html)
            self.assertIn(r"Demo \u003c/script\u003e", html)
            self.assertNotIn("__RUNTIME__", html)
            self.assertNotIn("<script src=", html)
            self.assertIn("test-receipt.json", html)
            self.assertEqual(int(catalog["products"][0]["variants"][0]["price_cents"]), 123)


class TestChannels(unittest.TestCase):
    def test_stdio_handshake_list_and_call(self):
        messages = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "store_search_catalog",
                    "arguments": {"query": "camera", "in_stock_only": True},
                },
            },
            {
                "id": 4,
                "method": "tools/call",
                "params": {"name": "store_create_checkout", "arguments": {"items": []}},
            },
            {"id": 5, "method": "unlisted"},
        ]
        lines = "\n".join(json.dumps(dict(jsonrpc="2.0", **m)) for m in messages)
        capture = StringIO()
        with patch("sys.stdin", StringIO(lines)), redirect_stdout(capture):
            self.assertEqual(main(["mcp"]), 0)
        r = [json.loads(s) for s in capture.getvalue().splitlines()]
        self.assertEqual([x["id"] for x in r], [1, 2, 3, 4, 5])
        self.assertEqual(r[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(len(r[1]["result"]["tools"]), 8)
        out = r[2]["result"]
        self.assertEqual(json.loads(out["content"][0]["text"]), out["structuredContent"])
        self.assertEqual(out["structuredContent"]["count"], 1)
        self.assertTrue(r[3]["result"]["isError"])
        self.assertEqual(r[4]["error"]["code"], -32601)

    def test_cli_bad_origin_without_echo(self):
        capture = StringIO()
        with redirect_stderr(capture):
            self.assertEqual(
                main(["scan", "https://sample:private-value" + "@" + "shop.example.org"]), 2
            )
        self.assertNotIn("private-value", capture.getvalue())

    def test_loopback_end_to_end(self):
        with self.assertRaises(ValueError):
            create_server(host="0.0.0.0")
        rt = StorefrontRuntime()
        with create_server(port=0, runtime=rt) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"

                def body(route, payload=None, verb=None):
                    req = request.Request(
                        origin + route,
                        data=None if payload is None else json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"},
                        method=verb,
                    )
                    op = request.build_opener(request.ProxyHandler({}))
                    with op.open(req, timeout=3) as handle:
                        if route == "/":
                            return handle.read().decode()
                        return json.load(handle)

                self.assertIn(origin + "/ucp", body("/"))
                self.assertEqual(body("/.well-known/ucp"), rt.get_ucp_manifest())
                r = body("/ucp/catalog/search", {"query": "12V"})
                self.assertTrue(r["products"])
                self.assertIn(SEARCH, r["ucp"]["capabilities"])
                base = "/acp/checkout_sessions"
                q = body(base, {"items": [{"variant_id": "so101-12v-eu", "quantity": 2}]})
                s = base + "/" + q["id"]
                change = body(s, {"shipping_tier": "express", "promo_code": "AGENT10"}, "PATCH")
                self.assertEqual(change["totals"]["total_cents"], 51892)
                with self.assertRaises(HTTPError) as ctx:
                    body(s + "/complete", {"payment_token": "42" * 8})
                with ctx.exception as err:
                    self.assertEqual(err.code, 400)
                    self.assertNotIn("42" * 8, err.read().decode())
                g = body(s + "/test-grants", {"amount_cents": 51892, "currency": "USD"})
                final = body(s + "/complete", {"payment_token": g["payment_token"]})
                self.assertFalse(final["order"]["charged"])
                self.assertEqual(body(s)["status"], "completed")
                self.assertEqual(body("/api/state")["sessions_count"], 1)
            finally:
                server.shutdown()
                thread.join(timeout=2)
