"""Build the own-store example through the real CLI using only synthetic HTTP responses."""

import argparse
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from test_live import WOO, Network, response, woo

from agent_storefront.cli import main
from agent_storefront.transport import Response

ORIGIN = "https://your-store.example.com"


def catalog():
    product = dict(woo(), permalink=ORIGIN + "/product/cup")
    pages = {
        WOO + "?per_page=12": response([product]),
        WOO + "?search=cup&per_page=12": response([product]),
        "/": Response(200, b'<a href="/returns/">Returns and refunds</a>', "text/html"),
    }
    return Network(pages)


def example(destination):
    out = io.StringIO()
    net = catalog()
    argv = ["audit", ORIGIN, "--generate-ucp", "--out", str(destination), "--json"]
    with (
        patch("agent_storefront.transport._read", net),
        patch("agent_storefront.transport.time.sleep"),
        redirect_stdout(out),
    ):
        code = main(argv)
    assert code == 0
    result = json.loads(out.getvalue())
    assert result["ucp_status"] == "HTTP 404 at /.well-known/ucp"
    assert result["patch"]["ucp"] == "catalog_service"
    assert all(host == "your-store.example.com" for host, _, _ in net.calls)
    assert net.paths()[0] == "/robots.txt"
    return result["patch"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True, help="New or empty folder")
    print(json.dumps(example(parser.parse_args().out), indent=2))
