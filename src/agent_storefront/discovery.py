"""Merchant declarations and the only remote MCP operations used by live mounts."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from .catalog import CatalogValueError, catalog_json
from .markup import policy_kinds, snippet
from .observations import document_result
from .products import many, obj, seq, text
from .scanner import DOCS, _date, _matched, _transports
from .transport import page_url

POLICY = "search_shop_policies_and_faqs"
PUBLIC_MCP = "/api/mcp"
UCP_MCP = "/api/ucp/mcp"
BUY = "dev.ucp.shopping.permalink"
INDEXES = dict(DOCS)


def state(response, verified, path):
    return document_result(response.status, path, response.error, verified)


def _valid_acp(data):
    proto = obj(data.get("protocol"))
    versions = seq(proto.get("supported_versions"))
    bindings = seq(data.get("transports"))
    services = obj(data.get("capabilities")).get("services")
    return bool(
        proto.get("name") == "acp"
        and versions
        and all(_date(v) for v in versions)
        and versions == sorted(set(versions))
        and versions[-1] == proto.get("version")
        and text(data.get("api_base_url")).startswith("https://")
        and bindings
        and all(v in ("rest", "mcp") for v in bindings)
        and len(set(bindings)) == len(bindings)
        and isinstance(services, list)
        and all(s in ("checkout", "orders", "carts", "delegate_payment") for s in services)
        and len(set(services)) == len(services)
    )


def _result(data, *, catalog=False):
    """Handle structured MCP results and JSON carried in text blocks."""
    result = obj(obj(data).get("result"))
    if result.get("isError"):
        return None
    if isinstance(result.get("structuredContent"), (dict, list)):
        return result["structuredContent"]
    rows = []
    for block in seq(result.get("content"))[:12]:
        raw = obj(block).get("text")
        if not isinstance(raw, str):
            continue
        try:
            value = catalog_json(raw) if catalog else json.loads(raw)
        except CatalogValueError:
            raise
        except (ValueError, RecursionError):
            value = {"answer": raw}
        rows.extend(many(value))
    return rows[0] if len(rows) == 1 else rows


def _policy_result(data, question, origin):
    quotes = []
    for item in many(data):
        d = obj(item)
        answer = d.get("answer") or d.get("response") or d.get("text")
        if isinstance(answer, dict):
            answer = answer.get("text") or answer.get("plain")
        if not isinstance(answer, str) or not answer.strip():
            continue
        excerpt = snippet(answer, question, 280)
        if excerpt:
            quotes.append(
                {
                    "topic": text(d.get("policy_type") or d.get("question") or d.get("title"), 100)
                    or "FAQ",
                    "excerpt": excerpt,
                    "url": page_url(origin, d.get("url") or d.get("source_url")),
                }
            )
    return quotes[:3]


class Discovery:
    def __init__(self, client, profile=None):
        self.http = client
        self.profile = profile
        self.documents = {}
        self.status = {}
        self.transports = []
        self.ucp_tools = {}
        self.public_tools = {}
        self.profile_required = None
        self.profile_source = None
        self.last_ucp = None
        self.shopify = False
        self.buy = False

    @property
    def meta(self):
        return {"meta": {"ucp-agent": {"profile": self.profile}}} if self.profile else {}

    def document(self, key):
        doc = self.http.get(key, INDEXES[key])
        # A refusal on another endpoint must not overwrite a successful observation.
        if doc.error == "stopped":
            return doc
        data = obj(doc.json())
        valid = _valid_acp(data) if key == "acp" else _matched(key, doc)
        self.status[key] = state(doc, valid, INDEXES[key])
        if valid:
            self.documents[key] = data if key != "llms" else doc.text
        else:
            self.documents.pop(key, None)
        if key == "ucp":
            self.transports = _transports(data)
            cap = obj(obj(data.get("ucp")).get("capabilities"))
            self.buy = valid and any(
                obj(obj(v).get("config")).get("endpoint")
                in (self.http.url + "/buy", self.http.url + "/buy/")
                for v in many(cap.get(BUY))
            )
            if valid:
                for row in many(obj(data["ucp"].get("services")).get("dev.ucp.shopping")):
                    endpoint = text(obj(row).get("endpoint"), 500)
                    try:
                        self.shopify |= (urlsplit(endpoint).hostname or "").endswith(
                            ".myshopify.com"
                        )
                    except ValueError:
                        continue
                self.shopify |= "dev.shopify.catalog" in cap
                if self.shopify and "mcp" in self.transports and self.profile_required is None:
                    self.profile_required, self.profile_source = True, "Shopify UCP specification"
        return doc

    def _rpc(self, label, path, name=None, args=None):
        if name and name not in (
            {POLICY} if path == PUBLIC_MCP else {"search_catalog", "get_product", "ask_business"}
        ):
            raise ValueError("Unsupported merchant operation")
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call" if name else "tools/list"}
        if name:
            body["params"] = {"name": name, "arguments": args}
        elif path == UCP_MCP and self.profile:
            body["params"] = {"arguments": self.meta}
        catalog = name in ("search_catalog", "get_product")
        doc = self.http.get(label, path, body, catalog=catalog)
        data = obj(doc.json(catalog=catalog))
        err = obj(data.get("error"))
        if path == UCP_MCP and err.get("code") == -32001:
            self.last_ucp = "profile_error"
            if "profile" in text(err.get("message")).lower():
                self.profile_required, self.profile_source = True, "merchant error -32001"
        return doc, data

    def tools(self, native=False):
        label, path = ("ucp_mcp", UCP_MCP) if native else ("policy_mcp", PUBLIC_MCP)
        if self.http.stop or (native and "mcp" not in self.transports):
            return {}
        doc, data = self._rpc(label, path)
        if doc.error == "stopped":
            return {}
        schemas = {
            t["name"]: t["inputSchema"]
            for t in seq(obj(data.get("result")).get("tools"))[:128]
            if isinstance(t, dict)
            and isinstance(t.get("name"), str)
            and isinstance(t.get("inputSchema"), dict)
            and re.fullmatch(r"[\w.-]{1,80}", t["name"])
        }
        self.status[label] = state(doc, bool(schemas), path)
        if native:
            self.ucp_tools = schemas
            for name in ("search_catalog", "ask_business", "get_product"):
                meta = obj(obj(schemas.get(name)).get("properties")).get("meta")
                agent = obj(obj(meta).get("properties")).get("ucp-agent")
                if "profile" in seq(obj(agent).get("required")):
                    self.profile_required, self.profile_source = True, "tools/list"
        else:
            self.public_tools = schemas
        return schemas

    def native(self, name, arguments):
        # Never follow a merchant-provided URL to a different host. Only the mounted origin
        # receives the operator's public profile URI, and only on this documented path.
        if self.last_ucp == "profile_error" or not self.profile or "mcp" not in self.transports:
            return None
        if name not in self.tools(native=True):
            return None
        _, data = self._rpc("ucp_" + name, UCP_MCP, name, {**self.meta, **arguments})
        result = _result(data, catalog=name in ("search_catalog", "get_product"))
        if result:
            self.last_ucp = "returned"
        elif self.last_ucp != "profile_error":
            self.last_ucp = "unavailable"
        return result

    def policy(self, question):
        native = self.native("ask_business", {"ask": {"query": question}})
        answers = _policy_result(native, question, self.http.url)
        if answers:
            return "ucp/ask_business", answers
        if POLICY not in self.tools():
            return None, []
        args = {"query": question}
        if kinds := policy_kinds(question):
            args["policy_types"] = kinds
        _, data = self._rpc("policy_answer", PUBLIC_MCP, POLICY, args)
        return POLICY, _policy_result(_result(data), question, self.http.url)

    def inspect(self):
        if self.http.stop:
            return self.summary()
        self.document("ucp")
        if "mcp" in self.transports:
            self.tools(native=True)
        self.tools()
        for key in ("acp", "mcp_index", "llms"):
            self.document(key)
        return self.summary()

    def summary(self):
        profile = obj(self.documents.get("ucp")).get("ucp", {})
        acp = obj(self.documents.get("acp"))
        return {
            "store": self.http.host,
            "ucp": {
                "status": self.status.get("ucp", "unobserved"),
                "version": profile.get("version"),
                "transports": self.transports,
                "capabilities": sorted(obj(profile.get("capabilities")))[:60],
                "profile_required": self.profile_required,
                "profile_evidence": self.profile_source,
                "profile_provided": bool(self.profile),
                "last_call": self.last_ucp,
                "buy_permalink": self.buy,
            },
            "acp": {
                "status": self.status.get("acp", "unobserved"),
                "version": obj(acp.get("protocol")).get("version"),
                "services": seq(obj(acp.get("capabilities")).get("services")),
            },
            "mcp": {
                "index": self.status.get("mcp_index", "unobserved"),
                "public_tools": sorted(self.public_tools),
                "ucp_tools": sorted(self.ucp_tools),
                "public_policy": POLICY in self.public_tools,
            },
            "llms_txt": self.status.get("llms", "unobserved"),
            "access": self.http.access,
            **self.http.limitations(),
            "observations": {
                k: v["http_status"] if v["http_status"] is not None else v["outcome"]
                for k, v in self.http.receipts.items()
            },
        }
