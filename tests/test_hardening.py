"""Stage 1 invariants tested offline against the source archive and the installed wheel."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import re
import socket
import tempfile
import tomllib
import unittest
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from evidence import digest, public_record, store_origin, terminal_record
from patch_fixture import ORIGIN, example
from test_live import BASE, GRAPH, Network, graph, manifest, response

from agent_storefront import __version__
from agent_storefront.audit import audit, describe
from agent_storefront.cli import main
from agent_storefront.observations import UCP_PATH, annotate, receipt_outcome
from agent_storefront.patch import generate
from agent_storefront.shop import Shop
from agent_storefront.studio_html import render_explorer
from agent_storefront.transport import Response

ROOT = Path(__file__).resolve().parents[1]
DEMO = "uvx agent-storefront mcp --source demo"
MOUNT = "uvx agent-storefront mount " + ORIGIN
CONTACT = "yorukagari@proton.me"
INDEX = json.loads((ROOT / "index-2027-01.json").read_bytes())
spec = importlib.util.spec_from_file_location("offline_index", ROOT / "scripts/index.py")
indexer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(indexer)


class TestExamples(unittest.TestCase):
    def test_help_and_readme_use_only_the_reserved_placeholder(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for args in (["--help"], ["mount", "--help"]):
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit) as result:
                main(args)
            self.assertEqual(result.exception.code, 0)
            self.assertIn(DEMO, out.getvalue())
            self.assertIn(MOUNT, out.getvalue())
        self.assertIn(DEMO, readme.split("### Demo or CSV")[1].split("### Authorized store")[0])
        self.assertIn(MOUNT, readme.split("### Authorized store")[1])
        config = json.loads(re.search(r"```json\n(.*?)\n```", readme, re.DOTALL)[1])["mcpServers"]
        self.assertEqual(config["demo"]["args"], ["mcp", "--source", "demo"])
        self.assertEqual(config["shopping"]["args"][:2], ["mount", ORIGIN])
        for item in INDEX["brands"]:
            domain = item["domain"].removeprefix("www.")
            self.assertNotIn(domain, readme)
        for page in (
            readme,
            render_explorer(),
            (ROOT / "src/agent_storefront/explorer.html").read_text(),
        ):
            for url in re.findall(
                r"agent-storefront\s+(?:mount|audit|scan)\s+(https://[A-Za-z0-9.-]+)", page
            ):
                self.assertEqual(url, ORIGIN)

    def test_demo_stdio_uses_no_network(self):
        sequence = [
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
        ]
        stdin = io.StringIO("\n".join(json.dumps({"jsonrpc": "2.0", **msg}) for msg in sequence))
        stdout = io.StringIO()
        with (
            patch("sys.stdin", stdin),
            redirect_stdout(stdout),
            patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS request")) as dns,
            patch.object(
                socket.socket, "connect", side_effect=AssertionError("network connection")
            ) as network,
        ):
            self.assertEqual(main(["mcp", "--source", "demo"]), 0)
        dns.assert_not_called()
        network.assert_not_called()
        init, tools, search = [
            json.loads(line)["result"] for line in stdout.getvalue().splitlines()
        ]
        self.assertEqual(init["serverInfo"]["version"], __version__)
        self.assertEqual(len(tools["tools"]), 8)
        self.assertEqual(search["structuredContent"]["count"], 1)

    def test_registry_metadata(self):
        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        registry = json.loads((ROOT / "server.json").read_bytes())
        package = registry["packages"][0]
        self.assertEqual(
            {__version__, metadata["version"], registry["version"], package["version"]}, {"1.0.1"}
        )
        self.assertEqual(package["packageArguments"][1]["default"], ORIGIN)
        self.assertFalse(metadata.get("dependencies"))
        self.assertIn("THIRD_PARTY_NOTICES.md", metadata["license-files"])

    def test_legal_notices_and_contact_scope(self):
        raw = (ROOT / "README.md").read_text(encoding="utf-8")
        for doc in (
            raw,
            (ROOT / "INDEX_2027_01.md").read_text(encoding="utf-8"),
            (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"),
            render_explorer(),
        ):
            for term in (
                "not affiliated with, sponsored by, or endorsed by",
                "respective owners",
                "nominative factual identification",
                "User-Agent: AgentStorefront/1.0",
                "UTC snapshot",
                "re-check",
                "correction",
                "removal",
                CONTACT,
            ):
                self.assertIn(term, doc)
        for term in ("无关联", "赞助", "背书", "权利人", "结账", "付款", "复核", "更正", "移除"):
            self.assertIn(term, raw)
            self.assertIn(term, render_explorer())

    def test_drawer_has_one_copy_action_and_no_links(self):
        page = render_explorer()
        drawer = re.search('<dialog id="sheet".*?</dialog>', page, re.DOTALL)[0]
        self.assertEqual(drawer.count('class="copy"'), 1)
        self.assertIn('id="copyReference"', drawer)
        self.assertNotRegex(
            drawer, r"(?i)<a\b|href=|mailto:|https?://|\bmount\b|\baudit\b|pilot|fixed.fee"
        )
        self.assertEqual(page.count('href="mailto:'), 2)
        setup = re.search(r'<section id="setup">.*?</section>', page, re.DOTALL)[0]
        self.assertIn("mailto:" + CONTACT + "?subject=", setup)
        self.assertIn("optional fixed-fee pilot", page)
        self.assertTrue(page.index('id="ownStore"') < page.index(setup) < page.index('id="sheet"'))

    def test_own_store_requires_operator_input(self):
        self.assertEqual(store_origin(ORIGIN + "/"), ORIGIN)
        for value in (
            "",
            "example.org",
            "http://example.org",
            ORIGIN + "/cart",
            ORIGIN + "?tracking=x",
            ORIGIN + "#detail",
            "https://localhost",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                store_origin(value)

    def test_safe_smoke_evidence(self):
        link = BASE + "/buy/123:1"
        cmd = ["agent-storefront", "mount", BASE]
        data = {
            "command": cmd,
            "answers": [{"excerpt": "Sample text", "url": BASE}],
            "checkout_url": link,
            "next_step": "Continue",
            "opened": False,
        }
        minimized = public_record(data)
        self.assertEqual(minimized["checkout_url_sha256"], digest(link))
        self.assertFalse(minimized["opened"])
        self.assertNotIn(BASE, json.dumps(minimized))
        self.assertNotIn("Sample text", json.dumps(minimized))
        self.assertEqual(public_record({"url": None, "excerpt": "", "checkout_url": None}), {})
        terminal = terminal_record(
            {"command": cmd, "stderr": "SKU ABC in stock\n" + link + "\nCtrl-D exits."}
        )
        self.assertEqual(terminal["checkout_url_sha256"], minimized["checkout_url_sha256"])
        self.assertEqual(terminal["sku_lines"], 1)
        self.assertNotIn("stderr", terminal)
        self.assertNotIn("command", terminal)


class TestReceiptAgreement(unittest.TestCase):
    def setUp(self):
        slow = patch("agent_storefront.transport.time.sleep")
        slow.start()
        self.addCleanup(slow.stop)

    def test_403_429_and_challenge_end_the_sample(self):
        for document, expected in (
            (Response(403, b"captcha", error="challenge"), "restricted"),
            (Response(429, b"captcha", error="challenge"), "rate-limited"),
            (Response(200, b"<title>Just a moment</title>", "text/html"), "challenge response"),
            (Response(302, error="challenge"), "challenge response"),
        ):
            with self.subTest(code=document.status):
                net = Network({UCP_PATH: document})
                shop = Shop(BASE, read=net)
                result = audit(shop)
                info = shop.discovery.inspect()
                self.assertEqual(net.paths(), ["/robots.txt", UCP_PATH])
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["ucp_status"], expected)
                self.assertEqual(info["ucp"]["status"], expected)
                self.assertEqual(info["observations"]["ucp"], document.status)
                self.assertEqual(result["status_endpoint"], "ucp")
                self.assertEqual(result["status_http_code"], document.status)
                self.assertIsNone(result["score"])
                self.assertIn(f"HTTP {document.status} ({expected})", describe(result))
                with tempfile.TemporaryDirectory() as folder:
                    self.assertEqual(generate(shop, folder)["ucp"], "empty")
                    self.assertFalse((Path(folder) / "catalog_service.py").exists())

    def test_404_and_410_are_path_observations(self):
        for code in (404, 410):
            with self.subTest(code=code):
                net = Network({UCP_PATH: Response(code), GRAPH: graph()})
                shop = Shop(BASE, read=net)
                result = audit(shop)
                self.assertEqual(result["ucp_status"], f"HTTP {code} at {UCP_PATH}")
                self.assertEqual(result["ucp_http_code"], code)
                self.assertEqual(result["receipts"]["ucp"]["outcome"], f"HTTP {code}")
                self.assertEqual(shop.discovery.inspect()["ucp"]["status"], result["ucp_status"])
                with tempfile.TemporaryDirectory() as folder:
                    self.assertEqual(generate(shop, folder)["ucp"], "catalog_service")

    def test_no_ucp_inference_from_robots(self):
        for code in (403, 429):
            net = Network({"/robots.txt": Response(code)})
            result = audit(Shop(BASE, read=net))
            self.assertEqual(net.paths(), ["/robots.txt"])
            self.assertEqual(result["ucp_status"], "unobserved")
            self.assertIsNone(result["ucp_http_code"])
            self.assertEqual(result["status_endpoint"], "robots")
            self.assertEqual(result["status_http_code"], code)

    def test_app_error_in_http_200_preserves_both_protocols(self):
        for code, label in [(403, "restricted"), (429, "rate-limited")]:
            net = Network({UCP_PATH: manifest(), GRAPH: response({"errors": {"code": code}})})
            result = audit(Shop(BASE, read=net))
            self.assertEqual(result["status"], label)
            self.assertEqual(result["status_http_code"], 200)
            self.assertEqual(result["status_endpoint"], "graphql_2026-10")
            self.assertEqual(result["ucp_status"], "detected")
            self.assertEqual(result["ucp_http_code"], 200)
            self.assertNotIn(f"HTTP {code}", describe(result))
            self.assertEqual(net.paths()[-1], GRAPH)

    def test_earlier_ledger_samples_are_not_lost(self):
        samples = [s for r in INDEX["brands"] for s in indexer.history(r)]
        self.assertEqual(len(samples), 57)
        self.assertGreater(max(len(list(indexer.history(b))) for b in INDEX["brands"]), 2)
        receipts = [d for part in samples for d in part["receipts"].values()]
        self.assertEqual(len(receipts), 427)
        self.assertEqual(sum(bool(r["sha256"]) for r in receipts), 424)
        for row in samples:
            self.assertEqual(annotate(deepcopy(row)), row)
            for r in row["receipts"].values():
                code = r["http_status"]
                if code in (403, 429):
                    expected = "restricted" if code == 403 else "rate-limited"
                    self.assertEqual(r["outcome"], expected)
                    self.assertEqual(row["status"], expected)
                    self.assertEqual(row["status_http_code"], code)
                self.assertEqual(receipt_outcome(code, r["outcome"]), r["outcome"])

    def test_csv_markdown_and_json_rebuild_offline(self):
        with patch.object(indexer, "audit_url", side_effect=AssertionError("network call")):
            fresh = indexer.build(deepcopy(INDEX["brands"]))
        self.assertEqual(INDEX, fresh)
        table = indexer.render_csv(fresh)
        self.assertEqual((ROOT / "index-2027-01.csv").read_bytes(), table.encode())
        markdown = (ROOT / "INDEX_2027_01.md").read_text(encoding="utf-8")
        self.assertEqual(indexer.report(fresh, "index-2027-01.json"), markdown)
        flat = list(csv.DictReader(io.StringIO(table)))
        self.assertEqual(Counter(r["status"] for r in flat), fresh["summary"]["statuses"])
        for row, original in zip(flat, fresh["brands"], strict=True):
            for name, value in row.items():
                expected = (original | original["dimensions"])[name]
                self.assertEqual(value, "" if expected is None else str(expected))
            line = next(
                line
                for line in markdown.splitlines()
                if " | " + row["brand"] + " | " in line
                or line.startswith("| " + row["brand"] + " |")
            )
            if row["status_http_code"]:
                self.assertIn(f"HTTP {row['status_http_code']} ({row['status']})", line)
            if row["ucp_http_code"]:
                self.assertIn("HTTP " + row["ucp_http_code"], line)
            if row["ucp_http_code"] == "404":
                self.assertIn("HTTP 404 at /.well-known/ucp", line)

    def test_rebuild_derives_endpoint_labels_from_numeric_record(self):
        rows = deepcopy(INDEX["brands"])
        before = indexer.fingerprint(rows)
        for row in rows:
            for sample in indexer.history(row):
                for rec in sample["receipts"].values():
                    if rec["http_status"] in (403, 429):
                        rec["outcome"] = "unclassified"
                        sample["status"] = "unclassified"
                    elif rec["http_status"] in (404, 410):
                        rec["outcome"] = "not_found"
                for key in ("ucp_http_code", "status_endpoint", "status_http_code"):
                    sample.pop(key, None)
        rebuilt = indexer.build(rows)
        self.assertEqual(rebuilt, INDEX)
        self.assertEqual(indexer.fingerprint(rebuilt["brands"]), before)

    def test_synthetic_patch_has_only_own_store_targets(self):
        with tempfile.TemporaryDirectory() as out:
            data = example(Path(out))
            self.assertEqual(len(data["files"]), 7)
            for file in data["files"]:
                text = (Path(out) / file).read_text(encoding="utf-8")
                for row in INDEX["brands"]:
                    self.assertNotIn(row["domain"], text)
            snippet = (Path(out) / "jsonld-snippet.html").read_text()
            self.assertIn(ORIGIN + "/returns/", snippet)
            self.assertNotIn("description", snippet)
