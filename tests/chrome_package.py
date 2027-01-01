"""Offline check of standalone demo and CSV downloads from an installed wheel."""

import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright


def exercise(browser, folder, w, h):
    ctx = browser.new_context(
        offline=True,
        viewport={"width": w, "height": h},
        has_touch=w < 640,
        is_mobile=w < 640,
        accept_downloads=True,
    )
    pg = ctx.new_page()
    pg.set_default_timeout(3500)
    issues = []
    pg.on("pageerror", lambda e: issues.append(str(e)))
    pg.on("console", lambda m: issues.append(m.text) if m.type == "error" else None)
    pg.on(
        "request",
        lambda r: issues.append("network") if r.url.startswith(("http:", "https:")) else None,
    )

    def fits():
        assert pg.evaluate("document.documentElement.scrollWidth<=innerWidth")

    def download(selector):
        with pg.expect_download() as task:
            pg.click(selector)
        return task.value.path().read_bytes()

    def receipt(vid, currency, total):
        fits()
        pg.click("#pay")
        pg.locator("#done[open]").wait_for()
        fits()
        r = json.loads(download("#save"))
        assert not r["charged"] and r["variant_id"] == vid
        assert r["totals"]["total_cents"] == total and r["currency"] == currency
        pg.click("#done form button")
        return r["totals"]["total_cents"]

    def select_sku(term):
        pg.fill("#findSku", term)
        assert pg.locator("#findResults button").count() == 1
        pg.press("#findSku", "Enter")
        fits()

    def terms():
        pg.click("#plus")
        pg.select_option("#delivery", "express")
        pg.locator("#code").set_checked(True)

    pg.goto((folder / "demo.html").as_uri() + "#en")
    pg.select_option("#variant", "1")
    terms()
    demo = receipt("so101-12v-eu", "USD", 51892)
    pg.goto((folder / "tea.html").as_uri() + "#zh")
    assert "青瓷" in pg.locator("#item").inner_text()
    # Standalone language buttons dispatch real clicks outside the SKU picker.
    pg.fill("#findSku", "杯-绿/500")
    for language, label in (("en", "Sold out"), ("zh", "缺货")):
        pg.click("#lang-" + language)
        assert pg.input_value("#findSku") == "杯-绿/500" and pg.is_disabled("#pay")
        assert pg.inner_text("#info").endswith("杯-蓝/350")
        assert label in pg.inner_text("#findResults button")
        fits()
    for sku in ("杯-绿/500", "外套-XL"):
        select_sku(sku)
        assert pg.is_disabled("#pay")
    select_sku("画-PDF")
    assert pg.is_disabled("#delivery")
    digital = receipt("画-PDF", "EUR", 1028)
    # A partial color remains a manual suggestion. Only the whole option confirms.
    select_sku("青瓷 蓝")
    assert pg.input_value("#findSku") == "青瓷 蓝" and pg.is_disabled("#pay")
    assert pg.inner_text("#info").endswith("画-PDF")
    select_sku("青瓷 海蓝")
    assert pg.input_value("#findSku") == "青瓷 海蓝" and pg.is_disabled("#pay")
    assert pg.inner_text("#info").endswith("画-PDF")
    select_sku("海蓝")
    assert pg.inner_text("#info").endswith("杯-蓝/350")
    terms()
    tea = receipt("杯-蓝/350", "CNY", 27721)
    pg.click("#revise")
    pg.select_option("#iso", "USD")
    assert pg.is_disabled("#applySKU")
    pg.select_option("#iso", "CNY")
    pg.fill("#unitPrice", "130.50")
    pg.click("#applySKU")
    edited = receipt("杯-蓝/350", "CNY", 27828)
    pg.click("#tn3")
    assert "HTML 和 ZIP" in pg.inner_text("#filesub")
    fits()
    with zipfile.ZipFile(io.BytesIO(download("#build"))) as archive:
        assert archive.testzip() is None and len(archive.namelist()) == 5
        record = json.loads(archive.read("catalog.json"))
    assert len(record["products"]) == 4
    variants = {v["variant_id"]: v for p in record["products"] for v in p["variants"]}
    assert len(variants) == 6 and variants["杯-蓝/350"]["price_cents"] == 13050
    assert variants["杯-绿/500"]["in_stock"] is False
    assert variants["外套-XL"]["in_stock"] is None
    ctx.close()
    assert not issues, issues
    return {
        "viewport": [w, h],
        "demo_usd_cents": demo,
        "digital_eur_cents": digital,
        "tea_cny_fen": tea,
        "edited_cny_fen": edited,
        "pending_language_switch": True,
        "partial_color_requires_choice": True,
        "invalid_currency_edit_refused": True,
        "sold_out_and_unknown_refused": True,
        "zip_products": 4,
        "zip_variants": 6,
        "issues": issues,
    }


def main():
    cmd = shutil.which("agent-storefront")
    assert cmd, "Install the local wheel first"
    with tempfile.TemporaryDirectory() as td:
        folder = Path(td)
        shutil.copyfile(Path(__file__).with_name("multilingual.csv"), folder / "tea.csv")
        info = {"version": subprocess.check_output([cmd, "--version"], cwd=td, text=True).strip()}
        exports = {}
        for source, target in [("demo", "demo.html"), ("tea.csv", "tea.html")]:
            subprocess.run(
                [cmd, "export-ui", "--source", source, "--out", target],
                cwd=td,
                check=True,
                capture_output=True,
            )
            exports[target] = hashlib.sha256((folder / target).read_bytes()).hexdigest()
        info["standalone_sha256"] = exports
        with (
            sync_playwright() as pw,
            pw.chromium.launch(
                channel="chrome", headless=True, args=["--disable-background-networking"]
            ) as browser,
        ):
            info["chrome"] = browser.version
            info["runs"] = [
                exercise(browser, folder, *size) for size in ((1440, 940), (390, 844), (320, 568))
            ]
        print(json.dumps(info, indent=2))


if __name__ == "__main__":
    main()
