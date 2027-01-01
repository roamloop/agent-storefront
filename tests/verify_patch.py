"""Optional independent schema verification of the generated files. External reads require --fetch or an explicit --live store."""

import argparse
import hashlib
import http.client
import json
import re
import threading
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

from evidence import store_origin
from jsonschema import Draft202012Validator, validators
from patch_fixture import ORIGIN, catalog
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from agent_storefront.bridge import CatalogApplication
from agent_storefront.contracts import ROOT
from agent_storefront.shop import Shop
from agent_storefront.transport import Origin, utc

ACP = "https://raw.githubusercontent.com/agentic-commerce-protocol/agentic-commerce-protocol/main/spec/2026-04-17/json-schema/schema.agentic_checkout.json"
MCP = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
UCP_BASE = ROOT + "/schemas/"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def run(cache, folder, fetch=False, exercise=False, *, live_store=None, query="cup"):
    if exercise and live_store:
        raise ValueError("Choose a synthetic or operator-supplied catalog")
    cache.mkdir(exist_ok=True, parents=True)
    expected = json.loads(Path("tests/ucp-2026-08-25.json").read_bytes())["schemas"]
    expected[ACP] = "d0e4290617d66bf05d002b8ace388732be2b3eb9a92a1003db7a2daa1e0436f2"
    expected[MCP] = "3fba09590c99f61735d234822279f4223fab9e300c0a81e81c91ab62a4114de0"
    registry = Registry()
    origins = {}
    for url, sha in expected.items():
        name = {ACP: "acp.json", MCP: "mcp.json"}.get(
            url, url.removeprefix(UCP_BASE).replace("/", "_")
        )
        f = cache / name
        if not f.exists() and fetch:
            host, path = url.split("/", 2)[2].split("/", 1)
            if host not in origins:
                origins[host] = Origin(host)
            doc = origins[host].get("schema", "/" + path)
            assert doc.ok and digest(doc.body) == sha
            f.write_bytes(doc.body)
        raw = f.read_bytes()
        assert digest(raw) == sha, name
        data = json.loads(raw)
        if url.startswith(UCP_BASE):
            registry = registry.with_resource(
                url, Resource.from_contents(data, default_specification=DRAFT202012)
            )
    fmt = Draft202012Validator.FORMAT_CHECKER

    def ucp_schema(ref, value):
        Draft202012Validator(
            {"$ref": UCP_BASE + ref}, registry=registry, format_checker=fmt
        ).validate(value)

    seller = json.loads((folder / ".well-known/ucp").read_bytes())
    ucp_schema("ucp.json#/$defs/business_schema", seller["ucp"])
    acp = json.loads((cache / "acp.json").read_bytes())
    acp["$ref"] = "#/$defs/DiscoveryResponse"
    document = json.loads((folder / ".well-known/acp.json").read_bytes())
    validators.validator_for(acp)(acp, format_checker=fmt).validate(document)
    schema = json.loads((cache / "mcp.json").read_bytes())
    validators.validator_for(schema)(schema).validate(json.loads(Path("server.json").read_bytes()))
    snippet = (folder / "jsonld-snippet.html").read_text(encoding="utf-8")
    ld = json.loads(
        re.fullmatch(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>\s*', snippet, re.DOTALL
        )[1]
    )
    assert ld["@context"] == "https://schema.org"
    assert (folder / "llms.txt").read_text().startswith("# ")
    assert (folder / "robots-ai-commerce.txt").read_text().count("Allow: ") >= 3
    proof = {
        "utc": utc(),
        "schemas": expected,
        "validated": ["UCP business profile", "ACP DiscoveryResponse", "MCP registry metadata"],
        "files_sha256": {
            str(f.relative_to(folder)): digest(f.read_bytes())
            for f in sorted(folder.rglob("*"))
            if f.is_file()
        },
    }
    if exercise or live_store:
        # The operator, never a file in a patch folder, selects the store. No imports from the patch.
        origin = (ORIGIN if exercise else store_origin(live_store)) + "/"
        assert ld["url"] == origin
        module = (folder / "catalog_service.py").read_text(encoding="utf-8")
        assert f"CatalogApplication({origin!r})" in module
        app = CatalogApplication(origin)
        if exercise:
            app.shop = Shop(origin, read=catalog())
        request = {"query": "cup" if exercise else query}
        ucp_schema("shopping/catalog_search.json#/$defs/search_request", request)
        body = json.dumps(request).encode()

        class Quiet(WSGIRequestHandler):
            def log_message(self, *args):
                pass

        with make_server("127.0.0.1", 0, app, handler_class=Quiet) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=130)
            try:
                conn.request(
                    "POST", "/ucp/catalog/search", body, {"Content-Type": "application/json"}
                )
                with conn.getresponse() as response:
                    status = f"{response.status} {response.reason}"
                    content = response.read()
                    assert response.getheader("Cache-Control") == "no-store"
            finally:
                conn.close()
                server.shutdown()
                worker.join(3)
        result = json.loads(content)
        assert status == "200 OK" and result["products"], status
        if exercise:
            assert all("cup" in p["title"].lower() for p in result["products"])
        ucp_schema("shopping/catalog_search.json#/$defs/search_response", result)
        source = "fixture" if exercise else "operator-supplied"
        proof["validated"] += ["UCP search request", f"UCP {source} catalog response"]
        proof["bridge"] = {
            "mode": (
                "loopback HTTP to WSGI, synthetic catalog, zero merchant requests"
                if exercise
                else "loopback HTTP to WSGI, live operator-supplied store"
            ),
            "origin": origin,
            "status": status,
            "products": len(result["products"]),
            "response_sha256": digest(content),
            "receipts": app.shop.http.receipts,
            "end_utc": utc(),
        }
    return proof


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--folder", type=Path, default=Path("proof/merchant-patch"))
    parser.add_argument("--fetch", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--live", action="store_true", help="Exercise a reviewed patch for your own store"
    )
    mode.add_argument(
        "--exercise",
        action="store_true",
        help="Test the example via loopback and a synthetic catalog",
    )
    parser.add_argument("--store", help="Authorized HTTPS store origin for --live")
    parser.add_argument("--query", help="Public catalog search for --live")
    args = parser.parse_args()
    if args.live and not (args.store and args.query):
        parser.error("--live requires --store and --query")
    if not args.live and (args.store or args.query):
        parser.error("--store and --query require --live")
    print(
        json.dumps(
            run(
                args.cache,
                args.folder,
                args.fetch,
                args.exercise,
                live_store=args.store,
                query=args.query,
            ),
            indent=2,
        )
    )
