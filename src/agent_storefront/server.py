"""A loopback studio and shopping sandbox. Never accepts a URL from an HTTP client."""

from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .acp import PREFIX, RESOURCE, Preview
from .compiler import StorefrontRuntime
from .contracts import (
    build_acp_openapi,
    build_llms_txt,
    build_mcp_tools_manifest,
    ucp_search,
)
from .example import BUILTIN_DEMO_CATALOG
from .studio_html import render_studio


def export_static_studio(out_path: Path, catalog=None) -> Path:
    html = render_studio(BUILTIN_DEMO_CATALOG if catalog is None else catalog)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path


def create_server(host="127.0.0.1", port=7430, runtime=None):
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("The shop simulator runs on loopback only")
    rt = runtime or StorefrontRuntime()
    preview = Preview(rt.catalog)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, format, *args):
            pass

        def send(self, code, obj, media="application/json"):
            out = (
                b""
                if obj is None
                else (
                    obj
                    if isinstance(obj, str) and media != "application/json"
                    else json.dumps(obj, ensure_ascii=False, allow_nan=False)
                ).encode("utf-8")
            )
            self.send_response(code)
            self.send_header("Content-Type", media + "; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            if not self.permitted():
                return self.send(403, {"error": "local_clients_only"})
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self.send(
                    200, render_studio(rt.catalog, served=True, base=rt.api_base), "text/html"
                )
            if path == "/.well-known/ucp":
                return self.send(200, rt.get_ucp_manifest())
            if path == "/.well-known/mcp.json":
                return self.send(200, build_mcp_tools_manifest(rt.catalog))
            if path == "/llms.txt":
                return self.send(200, build_llms_txt(rt.catalog, rt.api_base), "text/plain")
            if path in ("/acp/openapi.json", "/acp_openapi.json"):
                return self.send(200, build_acp_openapi(rt.catalog, rt.api_base))
            if path in ("/ucp/catalog", "/catalog.json"):
                return self.send(200, rt.catalog)
            if path == "/api/state":
                return self.send(
                    200,
                    {"sandbox": True, "catalog": rt.catalog, "sessions_count": len(rt.sessions)},
                )
            handle = RESOURCE.fullmatch(path)
            if handle and not handle[2]:
                try:
                    return self.send(200, preview.get(handle[1]))
                except ValueError:
                    return self.send(404, {"error": "Unknown preview"})
            match = re.fullmatch(r"/acp/checkout_sessions/([a-zA-Z0-9_-]+)", path)
            if match:
                try:
                    return self.send(200, rt.get_checkout(match[1]))
                except ValueError:
                    return self.send(404, {"error": "Unknown local quote"})
            if path == "/mcp":
                return self.send(405, {"error": "POST JSON-RPC requests only"})
            return self.send(404, {"error": "not_found"})

        def permitted(self):
            port = server.server_port
            hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (
                not origin or origin in ("http://" + h for h in hosts)
            )

        def do_POST(self):
            if not self.permitted():
                return self.send(403, {"error": "local_clients_only"})
            if self.headers.get_content_type() != "application/json":
                return self.send(415, {"error": "Send application/json"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 512000:
                    return self.send(413, {"error": "Send one bounded object"})
                data = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(data, dict):
                    return self.send(400, {"error": "Expected an object"})
                path = self.path.split("?")[0]
                if path == "/mcp" and self.command == "POST":
                    response = rt.handle_mcp(data)
                    return self.send(202 if response is None else 200, response)
                if path == "/ucp/catalog/search" and self.command == "POST":
                    return self.send(200, ucp_search(rt, data))
                if self.command == "POST" and path == PREFIX:
                    return self.send(201, preview.create(data, self.headers.get("Idempotency-Key")))
                handle = RESOURCE.fullmatch(path)
                if self.command == "POST" and handle:
                    fn = preview.cancel if handle[2] else preview.update
                    return self.send(200, fn(handle[1], data))
                if path == "/acp/checkout_sessions" and self.command == "POST":
                    return self.send(201, rt.invoke("store_create_checkout", data))
                match = re.fullmatch(
                    r"/acp/checkout_sessions/([a-zA-Z0-9_-]+)(?:/(test-grants|complete|cancel))?",
                    path,
                )
                if match:
                    actions = {
                        ("PATCH", None): "update_checkout",
                        ("POST", "complete"): "complete_checkout",
                        ("POST", "cancel"): "cancel_checkout",
                        ("POST", "test-grants"): "issue_test_token",
                    }
                    name = actions.get((self.command, match[2]))
                    if not name:
                        return self.send(405, {"error": "Unsupported verb"})
                    if "session_id" in data:
                        return self.send(400, {"error": "Use the session in the URL"})
                    return self.send(
                        200, rt.invoke("store_" + name, dict(data, session_id=match[1]))
                    )
                return self.send(404, {"error": "not_found"})
            except (ValueError, UnicodeError, KeyError, TypeError, RecursionError) as exc:
                msg = (
                    str(exc)
                    if type(exc) is ValueError and not str(exc).startswith("invalid literal")
                    else "Invalid body"
                )
                return self.send(400, {"error": msg})

        do_PATCH = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    rt.api_base = f"http://{host}:{server.server_port}"
    return server


def serve_storefront(host="127.0.0.1", port=7430, runtime=None):
    with create_server(host, port, runtime) as server:
        print(f"Local checkout sandbox · http://{host}:{server.server_port}", flush=True)
        server.serve_forever()
