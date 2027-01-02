"""Offline Chrome imports, Enter, downloaded receipts and ZIP → Python → Chrome."""

import argparse
import io
import json
import sys
import tempfile
import zipfile
from contextlib import redirect_stdout
from importlib.util import find_spec
from pathlib import Path

from playwright.sync_api import sync_playwright
from round7_cases import (
    FLAGS,
    LAYOUTS,
    OPTIONS,
    UNSAFE,
    fallback_handle,
    fixture,
    flag,
    pair,
    public,
)

ROOT = Path(__file__).resolve().parents[1]
if find_spec("agent_storefront") is None:
    sys.path.insert(0, str(ROOT / "src"))

from agent_storefront.catalog import load_catalog_file
from agent_storefront.cli import main
from agent_storefront.compiler import StorefrontRuntime
from agent_storefront.contracts import ucp_search

VIEWPORTS = ((1440, 940), (390, 844), (320, 568))


def matrix():
    for reverse in (False, True):
        for field in ("id", "sku", "product_id"):
            for token in ("81.0", "81", "8100e-2", *UNSAFE):
                yield public(field, token, reverse)
        for layout in LAYOUTS:
            for field in ("in_stock", "available", "requires_shipping"):
                for token, _ in FLAGS:
                    yield flag(field, token, layout, reverse)
            for field in OPTIONS:
                for token in ("81.0", "8.10e1", '"81.0"', '"0081"', *UNSAFE):
                    yield pair(field, token, reverse, layout)
                yield pair(field, "-0.0", reverse, layout, first="0")
    for token in ("1e-2", "1e-400", "1.0000000000000001", "1.234e1", "12.34", "12.345"):
        yield fixture("stock").replace('"price_usd":"10"', '"price_usd":' + token)
    for title in ("s-X", "\ua7f1-X", "\U0001ccd6-X", "茶具, 青瓷 & Co. ☕"):
        yield fixture("stock").replace('"Tea"', json.dumps(title))
    for layout in LAYOUTS:
        for token in ("81.0", "-0.0", '"81.0"', *UNSAFE):
            yield fallback_handle(token, layout)


def projected(catalog):
    return [[p["product_id"], p["title"], p["variants"]] for p in catalog["products"]]


def compare_imports(frame, folder):
    """Compare whole variant records, including explicit nulls, in all JSON layouts."""
    sources = list(matrix())
    path = folder / "source.json"
    for start in range(0, len(sources), 80):
        batch = sources[start : start + 80]
        actual = frame.evaluate(
            """batch => batch.map(src=>{
                try {return parseCatalog(src,false).products.map(p=>[p.product_id,p.title,p.variants])}
                catch(e){if(e.name!=='Error')throw e;return null}
            })""",
            batch,
        )
        for src, browser in zip(batch, actual, strict=True):
            path.write_text(src, encoding="utf-8")
            try:
                expected = projected(StorefrontRuntime(load_catalog_file(path)).catalog)
            except ValueError:
                expected = None
            assert browser == expected, (src, browser, expected)
    return len(sources)


def scenarios():
    for reverse in (False, True):
        yield (
            "products",
            public(reverse=reverse) if reverse else fixture("products"),
            "81",
            "81",
            None,
        )
        yield "sku", public("sku", reverse=reverse), "81", "99", None
        yield (
            "stock",
            flag("in_stock", "1.0", reverse=True) if reverse else fixture("stock"),
            "TEA-1",
            "80",
            1983,
        )
        yield (
            "ship",
            flag("requires_shipping", "0.0", reverse=True) if reverse else fixture("ship"),
            "TEA-1",
            "80",
            1083,
        )
        for field in OPTIONS:
            source = pair(field, reverse=reverse)
            if field == "selectedOptions" and not reverse:
                source = fixture("pair")
            yield "pair", source, "81", None, None
    for field in ("available", "in_stock", "requires_shipping"):
        for token in ("[true]", "[false]", "1.0000000000000001", "1e-400", "0.5"):
            total = 1983 if field == "requires_shipping" else None
            yield "flag", flag(field, token), "TEA-1", "80", total
    yield "available", flag("available", "1.0"), "TEA-1", "80", 1983
    yield (
        "price",
        fixture("stock").replace('"price_usd":"10"', '"price_usd":1e-2'),
        "TEA-1",
        "80",
        901,
    )


def import_file(frame, source):
    if not frame.is_visible("#importer[open]"):
        frame.click("#open")
    frame.locator("#load").set_input_files(source)
    frame.locator("#importer:not([open]), #importer[open] #loaderror:not([hidden])").wait_for(
        state="attached"
    )
    assert not frame.is_visible("#importer[open]"), (source, frame.inner_text("#loaderror"))


def search(frame, query, vid, total):
    field = frame.locator("#findSku")
    field.fill(query)
    field.press("Enter")
    if vid is None:
        field.press("Enter")
        assert field.input_value() == query
        assert frame.evaluate("current().variant_id") == "70"
        assert frame.locator("#findResults button").count() == 2
        labels = frame.inner_text("#findResults")
        assert "SMALL / 80" in labels and "LARGE / 99" in labels
        assert frame.is_visible("#pickHint")
    else:
        assert not field.input_value()
        assert frame.evaluate("current().variant_id") == vid
        assert frame.evaluate("quote?.totals.total_cents??null") == total
        if total is not None and frame.is_visible("#jump"):
            assert frame.locator("#jump").evaluate(
                "e=>e.getBoundingClientRect().bottom<=innerHeight+1"
            )
    assert frame.is_disabled("#pay") == (total is None)
    assert frame.evaluate("document.documentElement.scrollWidth<=innerWidth")


def download(page, frame, selector):
    with page.expect_download() as task:
        frame.click(selector)
    return task.value.path().read_bytes()


def check_zip(page, frame, path, reference, query, vid):
    frame.click("#tn3")
    with zipfile.ZipFile(io.BytesIO(download(page, frame, "#build"))) as bundle:
        assert bundle.testzip() is None
        path.write_bytes(bundle.read("catalog.json"))
    rt = StorefrontRuntime(load_catalog_file(path))
    assert projected(rt.catalog) == projected(load_catalog_file(reference))
    if vid is None:
        for stock, ids in ((False, ["80", "99"]), (True, ["80"])):
            args = {"query": query, "in_stock_only": stock}
            (product,) = rt.invoke("store_search_catalog", args)["products"]
            assert product["matched_by"] == "manual"
            assert sorted(v["variant_id"] for v in product["variants"]) == ids
            assert (
                sorted(v["id"] for p in ucp_search(rt, args)["products"] for v in p["variants"])
                == ids
            )
    frame.click("#tn1")


def exercise(browser, url, width, height, folder):
    context = browser.new_context(
        offline=True,
        viewport={"width": width, "height": height},
        is_mobile=width < 640,
        has_touch=width < 640,
        accept_downloads=True,
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on(
        "request", lambda r: errors.append(r.url) if r.url.startswith(("http:", "https:")) else None
    )
    page.goto(url)
    page.wait_for_selector("#heroArm svg")
    if width == 390:
        page.click("#zh")
    label = page.locator(".compactSku" if width < 640 else ".artLabel small")
    assert label.is_visible() and label.inner_text() == "KRS-SO101-12V-EU"
    assert label.evaluate(
        "e=>e.scrollWidth<=e.clientWidth && e.getBoundingClientRect().right<=innerWidth"
    )
    assert page.inner_text("#sampleTotal") == "USD 518.92"
    page.click("#useCsv")
    frame = page.frames[1]
    frame.wait_for_selector("#importer[open]")
    count = compare_imports(frame, folder)
    files = zips = receipts = ties = 0
    for n, (name, src, query, vid, total) in enumerate(scenarios()):
        path = folder / (name + ".json")
        path.write_text(src, encoding="utf-8")
        out = folder / str(n)
        with redirect_stdout(io.StringIO()):
            assert main(["compile", str(path), "--out", str(out)]) == 0
        zipped = folder / "browser.json"
        for file in (path, zipped, out / "catalog.json"):
            import_file(frame, file)
            files += 1
            search(frame, query, vid, total)
            ties += int(vid is None)
            if total is not None:
                frame.click("#pay")
                frame.wait_for_selector("#done[open]")
                receipt = json.loads(download(page, frame, "#save"))
                assert receipt["charged"] is False and receipt["variant_id"] == vid
                assert receipt["totals"]["total_cents"] == total
                assert receipt["totals"]["shipping_cents"] == (0 if total == 1083 else 900)
                receipts += 1
                frame.click("#done form button")
            if file == path:
                check_zip(page, frame, zipped, path, query, vid)
                zips += 1
    context.close()
    assert not errors, errors
    return {
        "width": width,
        "matrix": count,
        "imports": files,
        "ties": ties,
        "zips": zips,
        "receipts": receipts,
    }


def main_browser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, default=ROOT / "studio-v1.html")
    args = cli.parse_args()
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-breakpad"],
        ) as browser,
    ):
        print("Chrome", browser.version, flush=True)
        for width, height in VIEWPORTS:
            with tempfile.TemporaryDirectory() as tmp:
                result = exercise(browser, args.source.resolve().as_uri(), width, height, Path(tmp))
                print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main_browser()
