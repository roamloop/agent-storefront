"""Optional visual replay. Install Playwright and provide Chrome, no webdriver download.
Run: python tests/chrome_review.py studio.html new-folder
"""

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import NotRequired, TypedDict

from playwright.sync_api import sync_playwright


class LayoutRun(TypedDict):
    viewport: list[int]
    language: str
    external_requests: int
    total_minor_units: NotRequired[int]
    views: dict[str, dict]


MEASURE = """() => {
    const bad = new Set();
    const viewport = document.documentElement.clientWidth;
    const context = document.createElement('canvas').getContext('2d');
    const scope = document.querySelector('dialog[open]') || document.body;
    const names = el => el.id || el.className || (el.textContent||'').trim().slice(0,22);
    let elements = 0;
    for (const el of scope.querySelectorAll('*')) {
      if(el instanceof SVGElement || el.hidden || !el.getClientRects().length ||
         ['SCRIPT','STYLE','OPTION'].includes(el.tagName))continue;
      const box = el.getBoundingClientRect(), css=getComputedStyle(el);
      if (!box.width || !box.height || css.visibility!=='visible')continue;
      ++elements;
      if(box.x < -1 || box.right > viewport+1)bad.add('outside '+names(el));
      if(el.clientWidth && el.scrollWidth > el.clientWidth+1)bad.add('width '+names(el));
      if(el.clientHeight && el.scrollHeight > el.clientHeight+1 &&
         ['clip','hidden'].includes(css.overflowY))bad.add('height '+names(el));
      for(let anc=el.parentElement;anc && anc!==document.body;anc=anc.parentElement){
        const c=getComputedStyle(anc),b=anc.getBoundingClientRect();
        if(['clip','hidden'].includes(c.overflowX) && (box.x<b.x-1||box.right>b.right+1))bad.add('ancestor x '+names(el));
        if(['clip','hidden'].includes(c.overflowY) && (box.top<b.top-1||box.bottom>b.bottom+1))bad.add('ancestor y '+names(el));
      }
      if(el.tagName==='SELECT'){
        context.font=css.font;
        const avail=el.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight)-18;
        const t=el.selectedOptions[0]?.text || '';
        if(context.measureText(t).width>avail+1)bad.add('select '+el.id+' '+t);
      }
      if(el.matches('button, a, output, .code, p, h1, h2, label, .readout span, .amount')){
        for(const ch of el.childNodes){
          if(ch.nodeType!==Node.TEXT_NODE||!ch.textContent.trim())continue;
          const r=document.createRange();r.selectNodeContents(ch);
          for (const rect of r.getClientRects()) {
            if(rect.left < -1 || rect.right>viewport+1)bad.add('text '+names(el));
          }
        }
      }
    }
    return {width:viewport, horizontal:document.documentElement.scrollWidth-viewport,bad:[...bad],elements};
}"""


def exercise(browser, studio, target, width, height, lang, summary, total_issues):
    stem = f"{width}-{lang}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=1,
        is_mobile=width < 640,
        has_touch=width < 640,
        accept_downloads=True,
        offline=True,
    )
    page = ctx.new_page()
    page.set_default_timeout(5000)
    result: LayoutRun = {
        "viewport": [width, height],
        "language": lang,
        "external_requests": 0,
        "views": {},
    }
    summary["runs"].append(result)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def observe(req):
        if req.url.startswith(("http:", "https:")):
            result["external_requests"] += 1

    page.on("request", observe)

    def click(sel):
        el = page.locator(sel)
        if width < 640:
            el.tap()
        else:
            el.click()

    def check(name, shot=False, full=False):
        page.evaluate("() => document.fonts.ready")
        res = page.evaluate(MEASURE)
        result["views"][name] = res
        if res["horizontal"] or res["bad"]:
            total_issues.append((stem, name, res["horizontal"], res["bad"]))
        if shot:
            # Capture the settled interaction, after the native Android-style tap hint fades.
            page.wait_for_timeout(380)
            page.screenshot(path=target / f"{stem}-{name}.png", full_page=full)

    def fetch(sel):
        with page.expect_download() as task:
            click(sel)
        return task.value.path().read_bytes()

    page.goto(studio.resolve().as_uri() + "#" + lang)
    page.wait_for_selector("#total:has-text('278.54')")
    check("home", True)
    assert page.locator("#jump").is_visible() is (width < 640)
    click("#categories button:nth-child(2)")
    page.select_option("#variant", "1")
    assert page.locator("#pay").is_disabled()
    check("sold")
    click("#categories button:nth-child(3)")
    check("camera")
    click("#categories button:nth-child(1)")
    page.select_option("#variant", "1")
    click("#plus")
    if width < 640:
        click("#jump")
    page.select_option("#delivery", "express")
    click("#coupon")
    check("changed")
    click("#pay")
    check("receipt", width == 390)
    receipt = json.loads(fetch("#save"))
    assert receipt["quantity"] == 2 and receipt["variant_id"] == "so101-12v-eu"
    assert receipt["totals"] == {
        "subtotal_cents": 50800,
        "discount_cents": 5080,
        "shipping_cents": 2400,
        "tax_cents": 3772,
        "total_cents": 51892,
    }
    assert receipt["charged"] is False
    result["total_minor_units"] = receipt["totals"]["total_cents"]
    click("#done form button")
    click("#tn2")
    check("sites", True, True)
    for pos in (2, 3, 4, 5, 6, 7):
        click(f"#matrix button:nth-child({pos})")
        check(f"shop{pos - 1}")
    assert "429" in page.locator("#detail").inner_text()
    assert len(json.loads(fetch("#savefield"))) == 6
    click("#tn3")
    for idx in range(5):
        click(f"#docList button:nth-child({idx + 1})")
        check("export" + str(idx), idx == 0 and width == 320)
    with zipfile.ZipFile(io.BytesIO(fetch("#build"))) as archive:
        assert archive.testzip() is None and len(archive.namelist()) == 5
        assert len(json.loads(archive.read(".well-known/mcp.json"))["tools"]) == 8
        assert len(json.loads(archive.read("catalog.json"))["products"]) == 3
        assert b"Local catalog" in archive.read("llms.txt")
    click("#tn1")
    click("#open")
    check("import")
    sample = fetch("#template")
    page.set_input_files(
        "#load", {"name": "empty.csv", "mimeType": "text/csv", "buffer": b"sku\nA\n"}
    )
    page.wait_for_selector("#loaderror")
    check("invalid")
    page.set_input_files("#load", {"name": "stock.csv", "mimeType": "text/csv", "buffer": sample})
    page.wait_for_selector("#total:has-text('35.95')")
    check("own")
    page.select_option("#product", "1")
    assert page.locator("#pay").is_disabled() and page.locator("#blocked").is_visible()
    check("unknown")
    click("#tn3")
    with zipfile.ZipFile(io.BytesIO(fetch("#build"))) as archive:
        cat = json.loads(archive.read("catalog.json"))
        assert cat["products"][1]["variants"][0]["in_stock"] is None
        assert cat["products"][0]["variants"][0]["price_cents"] == 2490
    click("#tn1")
    click("#revise")
    check("setstock")
    assert page.locator("#applySKU").is_disabled()
    page.select_option("#supply", "yes")
    click("#applySKU")
    assert page.locator("#total").text_content() == "USD 18.74"
    click("#open")
    product_name = "Precision dual support camera rail for a laboratory bench, version 2"
    variant = "Long travel without motor, includes the removable carriage"
    long_row = {
        "source_type": "shopify_products_json",
        "store_name": "Local rehearsal",
        "products": [
            {
                "title": product_name,
                "product_id": "rail",
                "variants": [
                    {
                        "title": variant,
                        "price_cents": 1000,
                        "currency": None,
                        "variant_id": "test-a",
                        "in_stock": True,
                    },
                    {
                        "title": "other",
                        "price_cents": 1100,
                        "currency": None,
                        "variant_id": "test-b",
                        "in_stock": True,
                    },
                ],
            }
        ],
    }
    page.set_input_files(
        "#load",
        {
            "name": "shop.json",
            "mimeType": "application/json",
            "buffer": json.dumps(long_row).encode(),
        },
    )
    page.wait_for_selector("#blocked")
    assert page.locator("#pay").is_disabled()
    check("noCurrency")
    assert page.locator("#item").text_content() == product_name
    assert variant in page.locator("#info").text_content()
    click("#revise")
    assert page.locator("#applySKU").is_disabled()
    assert page.locator("#iso").input_value() == ""
    page.select_option("#iso", "EUR")
    page.fill("#unitPrice", "10.555")
    assert page.locator("#applySKU").is_disabled()
    page.fill("#unitPrice", "10.00")
    check("confirm", width == 390)
    click("#applySKU")
    assert page.locator("#total").text_content() == "EUR 19.83"
    check("confirmed")
    click("#pay")
    assert json.loads(fetch("#save"))["terms_source"] == "confirmed_in_tab"
    click("#done form button")
    click("#tn3")
    with zipfile.ZipFile(io.BytesIO(fetch("#build"))) as archive:
        vv = json.loads(archive.read("catalog.json"))["products"][0]["variants"]
        assert vv[0]["currency"] == "EUR" and vv[1]["currency"] is None
    click("#tn1")
    page.select_option("#variant", "1")
    assert page.locator("#pay").is_disabled()
    click("#reset")
    click("#lang-zh" if lang == "en" else "#lang-en")
    check("switched")
    assert not errors and not result["external_requests"], (
        errors,
        result["external_requests"],
    )
    ctx.close()


def review(studio, target):
    if not studio.is_file():
        raise FileNotFoundError("Provide the exported studio.html")
    target.mkdir(parents=True, exist_ok=True)
    summary = {
        "sha256": hashlib.sha256(studio.read_bytes()).hexdigest(),
        "engine": "Chrome headless",
        "network": "offline",
        "devices": "simulated touch at mobile CSS widths",
        "runs": [],
    }
    total_issues = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        summary["version"] = browser.version
        for width, height in ((1440, 900), (390, 844), (320, 568)):
            for lang in ("en", "zh"):
                exercise(browser, studio, target, width, height, lang, summary, total_issues)
        browser.close()
    (target / "chrome.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        "Chrome",
        summary["version"],
        "runs",
        len(summary["runs"]),
        "views",
        sum(len(r["views"]) for r in summary["runs"]),
    )
    if total_issues:
        print(*total_issues[:25], sep="\n")
        raise SystemExit("Review the clipped states.")
    print("No horizontal overflow, clipped states or external requests detected.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("studio", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    review(args.studio, args.output)
