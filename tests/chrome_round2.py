"""Exercise the Round 2 cases in real offline Chrome, recording observed outcomes."""

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright
from round2_cases import (
    ARM,
    ARM_CSV,
    ARM_DECLARED,
    BAD_PRICES,
    BOX,
    CROSS,
    EU_ID,
    EU_QUERIES,
    EU_SKU,
    NEAR,
    TWINS,
    shop_json,
    table,
    twins,
)

ROOT = Path(__file__).resolve().parents[1]


def inspect_size(browser, path, w, h):
    ctx = browser.new_context(
        viewport={"width": w, "height": h},
        offline=True,
        is_mobile=w < 640,
        has_touch=w < 640,
        accept_downloads=True,
    )
    pg = ctx.new_page()
    pg.set_default_timeout(4000)
    problems, requests, checks = [], [], {}
    pg.on("pageerror", lambda m: problems.append("script"))
    pg.on("console", lambda m: problems.append("console") if m.type == "error" else None)
    pg.on(
        "request",
        lambda r: (
            requests.append(r.resource_type) if r.url.startswith(("http:", "https:")) else None
        ),
    )

    def check(key, value):
        assert key not in checks
        checks[key] = bool(value)

    pg.goto(path.as_uri())
    pg.click("#zh")
    check("p2_heading", pg.inner_text("#leaderTitle") == "50 家店铺的公开接口观察")
    pg.click("#en")
    pg.click("#showSandbox")
    s = pg.frames[1]
    s.wait_for_selector("#pay")
    check(
        "p2_default",
        s.inner_text("#total") == "USD 278.54" and "Featured preset" not in s.inner_text("body"),
    )
    pg.click("#showIndex")
    pg.click("#trySample")
    s.wait_for_selector("#quickChoices button")
    check("p2_preset", "Featured preset" in s.inner_text("body"))
    check("p2_reason", "Matched: EU/UK plug → " + EU_SKU in s.inner_text("#invoice"))
    check("p2_quote", EU_SKU in s.inner_text("#info") and s.inner_text("#total") == "USD 518.92")
    s.click('#quickChoices [data-id="so101-12v-us"]')
    check(
        "p2_reason_changes",
        "Matched: US plug → KRS-SO101-12V" in s.inner_text("#invoice")
        and EU_SKU not in s.inner_text("#invoice"),
    )
    s.click('#quickChoices [data-id="so101-12v-eu"]')
    s.click("#pay")
    s.wait_for_selector("#done[open]")

    def download(name):
        with pg.expect_download() as event:
            s.click(name)
        return event.value.path().read_bytes()

    geometry = {}
    s.evaluate(
        """() => {window.closedReceipts=0; document.querySelector('#done').addEventListener('close',()=>window.closedReceipts++)}"""
    )
    for label, lang, keywords in (
        ("initial", "en", ("Items", "Delivery", "Discount", "Tax", "Total", "no order or charge")),
        ("chinese", "zh", ("商品", "配送", "优惠", "税", "总价", "没有下单或扣款")),
        ("english", "en", ("Items", "Delivery", "Discount", "Tax", "Total", "no order or charge")),
    ):
        if label != "initial":
            pg.click("#" + lang)
        body = s.inner_text("#result")
        check("p2_receipt_" + label, EU_SKU in body and EU_ID not in body and "USD 518.92" in body)
        check(
            "p2_language_" + label,
            all(k in body for k in keywords)
            and s.is_visible("#done[open]")
            and s.evaluate("window.closedReceipts") == 0,
        )
        check(
            "p2_sku_line_" + label,
            s.evaluate(
                """sku=>{
          const e=document.querySelector('#result .code'),node=e?.lastChild;
          if(!node||!node.textContent.includes(sku))return false;
          const range=document.createRange();
          if(node.nodeType===Node.TEXT_NODE)range.setStart(node,node.textContent.indexOf(sku));
          else range.setStart(node,0);
          range.setEndAfter(node);
          return new Set([...range.getClientRects()].map(rect=>Math.floor(rect.top))).size===1;
        }""",
                EU_SKU,
            ),
        )
        # Measure against both overflow containers before Playwright can scroll the action.
        bounds = s.evaluate("""() => {
          const sheet=document.querySelector('#done'),a=sheet.getBoundingClientRect(),
          b=document.querySelector('#save').getBoundingClientRect();
          return {top:b.top, bottom:b.bottom, limit:Math.min(innerHeight,a.top+sheet.clientTop+sheet.clientHeight),
          left:b.left,right:b.right,width:innerWidth, scroll:sheet.scrollTop,
          clipped:sheet.scrollWidth>sheet.clientWidth, height:b.height}
        }""")
        geometry[label] = bounds
        check(
            "p2_download_visible_" + label,
            bounds["height"] >= 40
            and 0 <= bounds["top"] < bounds["bottom"] <= bounds["limit"] + 0.5
            and 0 <= bounds["left"] < bounds["right"] <= bounds["width"]
            and not bounds["clipped"]
            and bounds["scroll"] == 0,
        )
    r = json.loads(download("#save"))
    check(
        "p2_download",
        r["sku"] == EU_SKU
        and r["variant_id"] == EU_ID
        and r["currency"] == "USD"
        and r["totals"]["total_cents"] == 51892
        and r["charged"] is False,
    )
    s.click("#done form button")
    pg.click("#showIndex")
    pg.click("#useCsv")

    def load(data, raw=False):
        csv = isinstance(data, str) and not raw
        if not s.is_visible("#importer[open]"):
            s.click("#open")
        s.locator("#load").set_input_files(
            {
                "name": "input.csv" if csv else "input.json",
                "mimeType": "text/csv" if csv else "application/json",
                "buffer": (data if csv or raw else json.dumps(data, ensure_ascii=False)).encode(),
            }
        )
        s.locator("#load").evaluate("""el=>new Promise(done=>{
           const wait=()=>el.files.length ? requestAnimationFrame(wait):done(); wait();
        })""")
        return s.inner_text("#loaderror") if s.is_visible("#importer[open]") else ""

    def export():
        s.click("#tn3")
        zip_data = download("#build")
        with zipfile.ZipFile(io.BytesIO(zip_data)) as z:
            assert z.testzip() is None
            catalog = json.loads(z.read("catalog.json"))
        s.click("#tn1")
        return catalog["products"][0]

    def enter(q):
        field = s.locator("#findSku")
        field.fill(q)
        labels = s.locator("#findResults button small").all_inner_texts()
        field.press("Enter")
        return labels, field.input_value(), s.is_disabled("#pay"), s.inner_text("#info")

    for case, (title, label, sku, q) in NEAR.items():
        assert not load(table(BOX, (title, label, sku, sku, 5, "USD", True, True)))
        labels, pending, disabled, info = enter(q)
        check(
            "a_" + case,
            pending == q and disabled and "BOX-1" in info and (case != "green" or not labels),
        )
        if case == "case":
            check(
                "a_compatibility_suggestion",
                len(labels) == 1 and "CASE-L" in labels[0] and disabled,
            )
            pg.keyboard.press("Enter")
            check("a_repeated_enter", s.input_value("#findSku") == q and s.is_disabled("#pay"))
            if s.input_value("#findSku") and labels:
                s.locator("#findResults button").first.click()
            check("a_manual_choice", sku in s.inner_text("#info") and s.is_enabled("#pay"))
        labels, pending, disabled, info = enter(sku)
        check("a_exact_" + case, len(labels) == 1 and not pending and not disabled and sku in info)

    assert not load(ARM_CSV)
    for n, q in enumerate((ARM, "Follower Arm Kit", "Follower")):
        labels, pending, disabled, info = enter(q)
        check("b_title_" + str(n), len(labels) == 3 and pending == q and disabled)
    for q in (ARM + " EU/UK", "EU/UK plug", "Follower Arm Kit EU/UK", EU_SKU + " " + ARM):
        _, pending, disabled, _ = enter(q)
        assert pending == q and disabled
    assert not load(ARM_DECLARED)
    for n, q in enumerate(EU_QUERIES):
        labels, pending, disabled, info = enter(q)
        check(
            "b_eu_" + str(n), len(labels) == 1 and not pending and not disabled and EU_SKU in info
        )
    if s.is_enabled("#pay") and EU_SKU in s.inner_text("#info"):
        s.click("#plus")
        s.select_option("#delivery", "express")
        s.locator("#code").set_checked(True)
        s.click("#pay")
        receipt = json.loads(download("#save"))
        check(
            "b_eu_order",
            receipt["sku"] == EU_SKU
            and receipt["variant_id"] == EU_ID
            and receipt["totals"]["total_cents"] == 51892
            and receipt["charged"] is False,
        )
        s.click("#done form button")
    else:
        check("b_eu_order", False)

    for n, (available, sold, ambiguous) in enumerate(TWINS):
        assert not load(twins(available, sold))
        for k, q, stock, expected in (
            ("sold", sold, False, sold),
            ("available", available, True, available),
            ("embedded", "Tea " + sold, False, sold),
        ):
            labels, pending, disabled, info = enter(q)
            check(
                "c_" + k + "_" + str(n),
                len(labels) == 1
                and pending == ""
                and info.endswith(expected)
                and disabled != stock,
            )
        labels, pending, disabled, info = enter(ambiguous)
        resolved = not pending and disabled and len(labels) == 1 and info.endswith(sold)
        pending_tie = pending == ambiguous and disabled and len(labels) == 2
        check("c_folded_tie_" + str(n), resolved if ambiguous == "Strasse" else pending_tie)

    assert not load(CROSS)
    labels, pending, disabled, info = enter("TEA-1")
    check("c_cross_field", len(labels) == 2 and pending == "TEA-1" and disabled)
    labels, pending, disabled, info = enter("LARGE")
    check("c_explicit_id", len(labels) == 1 and not pending and disabled and info.endswith("TEA-1"))
    labels, pending, disabled, info = enter("sml")
    check(
        "c_unique_folded",
        len(labels) == 1 and not pending and not disabled and info.endswith("SML"),
    )

    for n, value in enumerate((*BAD_PRICES, True, [], 0.0001, 12.345)):
        error = load(shop_json(price=value, currency="USD"))
        check("e_invalid_" + str(n), "price" in error and "Product 1" in error)
    error = load(
        json.dumps(shop_json(price="amt")).replace('"amt"', "12.34000000000000001"), raw=True
    )
    check("e_precision", "price" in error)
    for n, blank in enumerate(("", "  ", None)):
        error = load(shop_json(unit="JPY", currency=blank, price="1200"))
        check("e_jpy_" + str(n), all(s in error for s in ("JPY", "USD", "CNY", "Product 1")))
        data = shop_json(price="12.34", currency=blank)
        data["products"][0]["currency"] = "EUR"
        issue = load(data)
        variant = {} if issue else export()["variants"][0]
        check(
            "e_inherit_" + str(n),
            variant.get("currency") == "EUR" and variant.get("price_cents") == 1234,
        )
    for n, fields in enumerate(
        ({}, {"price": None}, {"price": ""}, {"price": "  "}, {"price": "0"})
    ):
        issue = load(shop_json(**fields))
        check(
            "e_blank_" + str(n),
            not issue and export()["variants"][0]["price_cents"] == (0 if n == 4 else None),
        )

    for n, data in enumerate(
        (
            "title,sku,in_stock,available\nTea,T,false,true\n",
            shop_json(price="12", in_stock=False),
            [{"title": "Tea", "sku": "T", "available": True, "in_stock": "no"}],
            {
                "products": [
                    {
                        "title": "Tea",
                        "product_id": "a",
                        "variants": [
                            {
                                "variant_id": "b",
                                "price_cents": 100,
                                "in_stock": True,
                                "available": False,
                            }
                        ],
                    }
                ]
            },
        )
    ):
        error = load(data)
        check("p2_conflict_" + str(n), "in_stock" in error and "available" in error)
    check("p2_bad_quote", "row 2" in load('title,sku\n1" nut,NUT\n'))
    check(
        "p2_valid_quote", not load('title,sku\n"1"" nut",NUT\n') and export()["title"] == '1" nut'
    )
    for n, data in enumerate(
        (
            "title,sku,available,vendor,price_usd\nTea,X,true,Alto,12.5\n",
            shop_json(price="12.50", in_stock=True),
        )
    ):
        assert not load(data)
        s.fill("#findSku", "Alto")
        check("p2_vendor_lookup_" + str(n), s.locator("#findResults button").count() == 1)
        s.fill("#findSku", "")
        product = export()
        check(
            "p2_vendor_zip_" + str(n),
            product.get("vendor") == "Alto" and product["variants"][0]["in_stock"] is True,
        )
    check(
        "width",
        all(f.evaluate("document.documentElement.scrollWidth<=innerWidth") for f in (pg, s)),
    )
    ctx.close()
    return {
        "viewport": [w, h],
        "checks": checks,
        "receipt_button": geometry,
        "console_errors": len(problems),
        "external_requests": len(requests),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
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
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "chrome": browser.version,
            "runs": [],
        }
        for w, h in [(1440, 940), (390, 844), (320, 568)]:
            result = inspect_size(browser, file, w, h)
            ledger["runs"].append(result)
            failed = [k for k, value in result["checks"].items() if not value]
            print(w, len(result["checks"]), "checks,", len(failed), "failed", failed, flush=True)
    args.output.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    assert all(
        all(r["checks"].values()) and not r["console_errors"] and not r["external_requests"]
        for r in ledger["runs"]
    )


if __name__ == "__main__":
    main()
