"""Check four HTTP exchanges against an unmodified upstream ACP OpenAPI file.

Optional dependencies: PyYAML, openapi-spec-validator and jsonschema.
Usage: python tests/official_acp.py acpcheckout.yaml
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from agent_storefront.acp import PREFIX, VERSION
from agent_storefront.server import create_server

REFERENCE = (
    "https://raw.githubusercontent.com/agentic-commerce-protocol/agentic-commerce-protocol"
    f"/main/spec/{VERSION}/openapi/openapi.agentic_checkout.yaml"
)
DIGEST = "2a0aa239b4aed50732461d9b7e443ad98d5c2d3431277899433ead07cbd4fc55"


def main(source):
    raw = Path(source).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != DIGEST:
        raise ValueError("Different official file. Review the change before updating the pin.")
    spec = yaml.safe_load(raw)
    http = build_opener(ProxyHandler({}))
    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    calls: list[dict] = []
    result = {"reference": REFERENCE, "sha256": digest, "strictly_local": True, "calls": calls}

    def send(path, body=None):
        with http.open(
            Request(
                base + path,
                None if body is None else json.dumps(body).encode(),
                {"Content-Type": "application/json"},
            ),
            timeout=5,
        ) as response:
            return response.status, json.load(response)

    def check(message, value):
        schema = message["content"]["application/json"]["schema"]
        validator = Draft202012Validator(
            {**schema, "components": spec["components"]},
            format_checker=Draft202012Validator.FORMAT_CHECKER,
        )
        validator.validate(value)
        return schema["$ref"].rsplit("/", 1)[-1]

    def exercise(suffix, sid="", body=None):
        verb = "get" if body is None else "post"
        method = spec["paths"]["/checkout_sessions" + suffix][verb]
        request_type = None
        if body is not None:
            request_type = check(method["requestBody"], body)
        code, payload = send(PREFIX + suffix.format(checkout_session_id=sid), body)
        reply_type = check(method["responses"][str(code)], payload)
        if sid:
            assert payload["id"] == sid
        state = "canceled" if suffix.endswith("/cancel") else "not_ready_for_payment"
        assert payload["status"] == state
        calls.append(
            {
                "method": verb.upper(),
                "path": "/checkout_sessions" + suffix,
                "code": code,
                "request": request_type,
                "response": reply_type,
                "status": state,
                "total_minor": payload["totals"][-1]["amount"],
            }
        )
        return payload

    try:
        _, local = send("/acp/openapi.json")
        validate(local)
        result["local_openapi_version"] = local["openapi"]
        result["local_operations"] = sum(len(ops) for ops in local["paths"].values())
        create = exercise(
            "", body={"line_items": [{"id": "so101-12v-us"}], "currency": "usd", "capabilities": {}}
        )
        sid = create["id"]
        handle = "/{checkout_session_id}"
        assert exercise(handle, sid) == create
        update = exercise(handle, sid, {"line_items": [{"id": "cam-110-usb"}]})
        assert update["totals"] != create["totals"]
        exercise(handle + "/cancel", sid, {})
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
