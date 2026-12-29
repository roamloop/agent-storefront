"""Optional Chrome↔installed CLI cross-check. Traffic stays on a random loopback port."""

import io
import itertools
import json
import re
import subprocess
import zipfile
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def exercise(root):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(4000)
        outside = []

        def local_only(route):
            u = urlsplit(route.request.url)
            if u.scheme in ("http", "https") and u.netloc != urlsplit(root).netloc:
                outside.append(u.scheme)
                route.abort()
                return
            route.continue_()

        page.route("**/*", local_only)
        page.goto(root + "/#en")
        receipts = 0
        for product, variant in ((0, 0), (0, 1), (0, 2), (1, 0), (2, 0)):
            for tier, promo, qty in itertools.product(
                ("standard", "express"), (False, True), (1, 2)
            ):
                page.select_option("#product", str(product))
                page.select_option("#variant", str(variant))
                page.select_option("#delivery", tier)
                page.locator("#code").set_checked(promo)
                if qty > 1:
                    page.click("#plus")
                total = page.locator("#total").text_content()
                page.click("#pay")
                page.wait_for_selector("#done[open]")
                with page.expect_download() as d:
                    page.click("#save")
                row = json.loads(d.value.path().read_bytes())
                assert row["charged"] is False and row["order_id"].startswith("ord_sim_")
                assert "payment_token" not in row and row["quantity"] == qty
                assert total == f"USD {row['totals']['total_cents'] / 100:.2f}"
                assert row["shipping_tier"] == tier and bool(row["promo_code"]) == promo
                receipts += 1
                page.click("#done form button")
        assert page.request.get(root + "/api/state").json()["sessions_count"] == receipts
        page.click("#tn3")
        with page.expect_download() as dl:
            page.click("#build")
        with zipfile.ZipFile(io.BytesIO(dl.value.path().read_bytes())) as z:
            for file, rte in (
                (".well-known/ucp", "/.well-known/ucp"),
                (".well-known/mcp.json", "/.well-known/mcp.json"),
                ("catalog.json", "/catalog.json"),
                ("acp_openapi.json", "/acp/openapi.json"),
            ):
                assert json.loads(z.read(file)) == page.request.get(root + rte).json(), file
            assert root + "/ucp" in z.read(".well-known/ucp").decode()
            assert root + "/.well-known/ucp" in z.read("llms.txt").decode()
        assert not outside
        print(
            json.dumps(
                {
                    "chrome": browser.version,
                    "mode": "served on loopback",
                    "variants": 5,
                    "combinations": receipts,
                    "quote_totals_checked_with_service": receipts,
                    "zip_json_matches_routes": 4,
                    "external_requests": len(outside),
                    "charged": False,
                },
                indent=2,
            )
        )
        ctx.close()
        browser.close()


if __name__ == "__main__":
    with subprocess.Popen(
        ["agent-storefront", "serve", "--port", "0"], stdout=subprocess.PIPE, text=True
    ) as proc:
        try:
            assert proc.stdout is not None
            origin = re.search(r"http://127\.0\.0\.1:\d+", proc.stdout.readline())
            if not origin:
                raise RuntimeError("Start the installed storefront on loopback")
            exercise(origin.group())
        finally:
            proc.terminate()
