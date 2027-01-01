"""Optional interoperability check against UCP 2026-08-25. Only reads pinned official JSON Schemas.

Install jsonschema in a test environment. The shop itself has no SDK requirement.
"""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.contracts import ROOT, ucp_search

ROOT_SCHEMA = ROOT + "/schemas/"


def run(cache, offline):
    cache.mkdir(parents=True, exist_ok=True)
    used = {}

    def retrieve(uri):
        if not uri.startswith(ROOT_SCHEMA) or not uri.endswith(".json"):
            raise ValueError("Only the pinned official schema family is allowed")
        file = cache / (uri.removeprefix(ROOT_SCHEMA).replace("/", "_"))
        if not file.exists():
            if offline:
                raise FileNotFoundError(uri)
            with urlopen(uri, timeout=15) as f:
                if f.geturl() != uri:
                    raise ValueError("Schema URL mismatch")
                file.write_bytes(f.read(1_000_000))
        data = file.read_bytes()
        parsed = json.loads(data)
        if parsed.get("$id") != uri:
            raise ValueError("Unexpected schema ID")
        used[uri] = sha256(data).hexdigest()
        return Resource.from_contents(parsed, default_specification=DRAFT202012)

    reg = Registry(retrieve=retrieve)
    rt = StorefrontRuntime()
    checks = [("ucp.json#/$defs/business_schema", rt.get_ucp_manifest()["ucp"])]
    for req in (
        {"query": ""},
        {"query": "USB-C"},
        {"query": "unlisted-item"},
        {"query": "EU/UK", "in_stock_only": True},
    ):
        checks += [
            ("shopping/catalog_search.json#/$defs/search_request", req),
            ("shopping/catalog_search.json#/$defs/search_response", ucp_search(rt, req)),
        ]
    for ref, item in checks:
        validator = Draft202012Validator(
            {"$ref": ROOT_SCHEMA + ref},
            registry=reg,
            format_checker=Draft202012Validator.FORMAT_CHECKER,
        )
        validator.validate(item)
    return {"profile_scope": "ucp.business_schema", "checks": len(checks), "schemas": used}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--offline", action="store_true")
    a = p.parse_args()
    print(json.dumps(run(a.cache, a.offline), indent=2, sort_keys=True))
