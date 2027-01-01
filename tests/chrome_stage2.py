"""Exercise the blind critic's actual keyboard, file-picker and download paths, offline."""

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/csv_cases.json").read_bytes())
TEA = "title,variant,sku,price,currency,in_stock,requires_shipping\n" + "".join(
    f"Tea,Size {i},TEA-{i},21,CNY,{str(i != 1).lower()},true\n" for i in (*range(11, 20), 1)
)
ORIGIN = "https://shop.example.org"
ENCODED = "/%E4%BA%A7%E5%93%81/%E8%8C%B6%E5%A3%B6"


def exercise(browser, source, w, h):
    ctx = browser.new_context(
        offline=True,
        viewport={"width": w, "height": h},
        has_touch=w < 640,
        is_mobile=w < 640,
        accept_downloads=True,
    )
    pg = ctx.new_page()
    pg.set_default_timeout(3000)
    logs, requests, checks = [], [], {}
    pg.on("pageerror", lambda _: logs.append("script"))
    pg.on("console", lambda m: logs.append("console") if m.type == "error" else None)
    pg.on(
        "request",
        lambda r: (
            requests.append(r.resource_type) if r.url.startswith(("http:", "https:")) else None
        ),
    )
    pg.goto(source.as_uri())
    pg.locator("#rows tr").first.wait_for()

    def check(name, result):
        checks[name] = bool(result)

    def fits(frame=pg):
        return frame.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        )

    def stable():
        pg.evaluate(
            "() => new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done())))"
        )

    primary = pg.locator("#trySample")
    button = primary.bounding_box() if primary.is_visible() else None
    check("05_visible_sample", button and button["y"] >= 0 and button["y"] + button["height"] <= h)
    check(
        "05_repository",
        pg.locator('header a[href="https://github.com/roamloop/agent-storefront"]').is_visible(),
    )
    check("08_initial_layout", fits())
    if w <= 640:
        check(
            "08_collapsed",
            pg.locator("summary").filter(has_text="Show setup commands").is_visible()
            and not pg.locator("#example").is_visible(),
        )
        check(
            "08_ucp",
            pg.locator("#rows tr").first.get_by_text("UCP", exact=False).first.is_visible(),
        )
    check(
        "08_rank",
        pg.locator("#rows .rank").first.inner_text().strip() == "1"
        and "Tied 1st" in pg.locator("#rows tr").first.inner_text(),
    )

    q = pg.locator("#q")
    for word, brand in (("gruum", "Grüum"), ("away", "Away"), ("nutri", "Nutribullet")):
        q.fill("")
        q.blur()
        pg.keyboard.press("/")
        focused = q.evaluate("e=>document.activeElement===e")
        pg.keyboard.type(word)
        if word == "gruum" and w <= 640:
            first = pg.locator("#rows tr").first.bounding_box()
            check(
                "08_result_in_view", first and first["y"] >= 0 and first["y"] + first["height"] <= h
            )
        pg.keyboard.down("Enter")
        pg.keyboard.up("Enter")
        stable()
        sheet = pg.locator("#sheet[open]")
        visible = sheet.is_visible()
        check(
            "04_" + word + "_keyup",
            focused and visible and pg.locator("#brandName").inner_text() == brand and fits(),
        )
        pg.keyboard.press("Escape")
        stable()
        check(
            "04_" + word + "_escape",
            visible and not sheet.is_visible() and q.evaluate("e=>document.activeElement===e"),
        )
    q.fill("gruum")
    q.evaluate(
        """node=>node.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true,isComposing:true}))"""
    )
    check("04_composition", not pg.locator("#sheet[open]").is_visible())
    if pg.locator("#sheet[open]").is_visible():
        pg.keyboard.press("Escape")
    q.fill("huel")
    pg.locator("#rows .brandBtn").first.click()
    check("06_history", "3 observations" in pg.locator(".sheetFoot").inner_text())
    labels = pg.locator("#dimensions").inner_text().lower()
    check("07_zero_handoff", "no link built" in labels and "constructed" not in labels)
    pg.locator("#closeSheet").click()
    q.fill("away")
    pg.locator("#rows .brandBtn").first.click()
    labels = pg.locator("#dimensions").inner_text().lower()
    check("07_evidence", all(s in labels for s in ("declared", "observed", "constructed")))
    pg.locator("#closeSheet").click()
    q.fill("")
    pg.select_option("#platform", "WooCommerce")
    check(
        "06_median",
        pg.locator("#median").is_visible() and "48" in pg.locator("#median").inner_text(),
    )
    q.fill("no-match-at-all")
    check("06_empty", "—" in pg.locator("#median").inner_text())
    pg.locator("#clearFilters").click()
    pg.locator("#showOwn").click()
    for n, path in enumerate(("/产品/茶壶", ENCODED + "?campaign=jan#green")):
        pg.fill("#address", ORIGIN + path)
        pg.click("#generate")
        check(
            "09_url_" + str(n),
            pg.locator("#ownMount").text_content()
            == "uvx agent-storefront mount " + ORIGIN + ENCODED
            and fits(),
        )
    for n, path in enumerate(
        (
            "/%63art/1",
            "/%2563art",
            "/my-account",
            "/%2e%2e/products",
            "/%2F%2Fhost",
            "/account%2Forders",
            "/tea%0A",
            "/tea%ZZ",
        )
    ):
        pg.fill("#address", ORIGIN + path)
        pg.click("#generate")
        check("09_invalid_" + str(n), pg.locator("#commands").is_hidden())

    pg.click("#showIndex")
    if button:
        primary.click()
    else:
        pg.click("#showSandbox")
    frame = pg.locator("#sandbox").content_frame
    frame.locator("#pay").wait_for()
    shop = pg.frames[1]
    total = frame.locator("#total").inner_text()
    check(
        "05_quote",
        total == "USD 518.92" and "EU/UK" in frame.locator("#info").inner_text() and fits(shop),
    )
    frame.locator("#pay").click()
    frame.locator("#done[open]").wait_for()
    with pg.expect_download() as event:
        frame.locator("#save").click()
    receipt = json.loads(event.value.path().read_bytes())
    check(
        "05_receipt",
        receipt["quantity"] == 2
        and receipt["variant_id"] == "so101-12v-eu"
        and receipt["totals"]["total_cents"] == 51892
        and not receipt["charged"],
    )
    if button:
        # A modal in the embedded sandbox must not cover a new order on return.
        pg.click("#showIndex")
        primary.click()
        check("05_new_order", not frame.locator("#done").is_visible())
    if frame.locator("#done[open]").is_visible():
        frame.locator("#done form button").click()
    pg.click("#showIndex")
    if pg.locator("#useCsv").is_visible():
        pg.click("#useCsv")
    else:
        pg.click("#showSandbox")
    check("05_import_action", frame.locator("#importer[open]").is_visible())

    def upload(data):
        if not frame.locator("#importer[open]").is_visible():
            frame.locator("#open").click()
        frame.locator("#load").set_input_files(
            {"name": "tea.csv", "mimeType": "text/csv", "buffer": data.encode()}
        )
        # Both the success and error handlers clear the native picker on completion.
        frame.locator("#load").evaluate("""el=>new Promise(done=>{
            const wait=()=>el.files.length ? requestAnimationFrame(wait) : done();
            wait();
        })""")
        return (
            frame.locator("#loaderror").inner_text()
            if frame.locator("#importer").is_visible()
            else ""
        )

    assert not upload(TEA)
    frame.locator("#findSku").fill("TEA-1")
    top = frame.locator("#findResults button").first
    check(
        "02_exact_visible",
        top.is_visible() and top.locator("small").inner_text().startswith("TEA-1 · Sold out"),
    )
    bounds = top.bounding_box()
    check("02_in_view", bounds and 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= h)
    check(
        "02_pending_selection",
        frame.locator("#pay").is_disabled()
        and not frame.locator("#total").is_visible()
        and not frame.locator("#jumpamt").is_visible()
        and fits(shop),
    )
    frame.locator("#findSku").press("Enter")
    check(
        "02_sold_out",
        frame.locator("#pay").is_disabled()
        and frame.locator("#info").inner_text().endswith("TEA-1")
        and fits(shop),
    )
    pg.click("#showIndex")
    if button:
        primary.click()
        check("05_sample_restores_csv", frame.locator("#total").inner_text() == "USD 518.92")
        pg.click("#showSandbox")
        check(
            "05_preserved_csv",
            frame.locator("#pay").is_disabled()
            and frame.locator("#info").inner_text().endswith("TEA-1"),
        )
    else:
        pg.click("#showSandbox")
    assert not upload(
        "title,variant,sku,price,currency,in_stock\n"
        "Tea in Blue or Purple,Blue,TEA11,5,CNY,true\n"
        "Tea in Blue or Purple,Purple,TEA12,20,CNY,false\n"
    )
    options = frame.locator("#findResults button")
    frame.locator("#findSku").fill("TEA1")
    frame.locator("#findSku").press("Enter")
    check(
        "01_partial_code",
        options.count() == 2
        and frame.locator("#findSku").input_value() == "TEA1"
        and not frame.locator("#findResults [data-confirmed]").count()
        and frame.locator("#pay").is_disabled(),
    )
    frame.locator("#findSku").fill("Tea Purple")
    check(
        "01_shared_title",
        options.count() == 1
        and options.first.locator("small").inner_text().startswith("TEA12 · Sold out"),
    )
    frame.locator("#findSku").fill("Blue Purple")
    check("01_no_sibling_mix", options.count() == 0 and frame.locator("#pay").is_disabled())
    frame.locator("#findSku").fill("")
    for case in CASES:
        error = upload(case["csv"])
        name = (
            "03_"
            if case["name"]
            in ("yen", "mixed", "multiline", "mixed_by_id", "unsupported_minor", "currency_code")
            else "09_"
        ) + case["name"]
        if "error" in case:
            check(name, all(term in error for term in case["error"]) and fits(shop))
            continue
        if error:
            check(name, False)
            continue
        frame.locator("#tn3").click()
        check("14_disclosure", "catalog data" in frame.locator("#filesub").inner_text())
        with pg.expect_download() as event:
            frame.locator("#build").click()
        with zipfile.ZipFile(io.BytesIO(event.value.path().read_bytes())) as archive:
            assert archive.testzip() is None
            products = json.loads(archive.read("catalog.json"))["products"]
        check(
            name,
            [
                [p["product_id"], v["variant_id"], v["price_cents"], v["currency"]]
                for p in products
                for v in p["variants"]
            ]
            == case["offers"],
        )
        frame.locator("#tn1").click()
    too_many = "title,sku\n" + "".join(f"Tea,T{i}\n" for i in range(5001))
    check("09_variant_limit", "5,000" in upload(too_many))
    check("09_file_limit", "4 MB" in upload(" " * 4_000_001))
    ctx.close()
    return {
        "width": w,
        "height": h,
        "first_action_bottom": round(button["y"] + button["height"]) if button else None,
        "checks": checks,
        "console_errors": len(logs),
        "external_requests": len(requests),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--source", type=Path, default=ROOT / "studio-v1.html")
    args = parser.parse_args()
    file = args.source.resolve()
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-breakpad"],
        ) as browser,
    ):
        ledger = {
            "chrome": browser.version,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "runs": [],
        }
        for w, h in [(1440, 940), (390, 844), (320, 568)]:
            run = exercise(browser, file, w, h)
            ledger["runs"].append(run)
            print(
                w,
                len(run["checks"]),
                "checks, failed",
                [k for k, v in run["checks"].items() if not v],
                flush=True,
            )
        args.out.write_text(json.dumps(ledger, indent=2) + "\n")
        assert all(
            all(r["checks"].values()) and not r["console_errors"] and not r["external_requests"]
            for r in ledger["runs"]
        )


if __name__ == "__main__":
    main()
