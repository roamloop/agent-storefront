"""Offline Round 8 file imports, original and compiled catalogs, and browser ZIP reimports."""

import argparse
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from chrome_round7 import ROOT, VIEWPORTS, check_zip, download, import_file, search
from playwright.sync_api import sync_playwright
from test_round8_v101 import INVALID, flags_csv, products

from agent_storefront.cli import main


def exercise(browser, source, width, height, folder):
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
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on(
        "request", lambda r: errors.append(r.url) if r.url.startswith(("http:", "https:")) else None
    )
    page.goto(source.resolve().as_uri())
    page.wait_for_selector("#heroArm svg")
    if width == 390:
        page.click("#zh")
    page.click("#useCsv")
    frame = page.frames[1]
    frame.wait_for_selector("#importer[open]")
    rejected = accepted = receipts = ties = 0
    for reverse in (False, True):
        for case in INVALID:
            if not frame.is_visible("#importer[open]"):
                frame.click("#open")
            previous = frame.evaluate("catalog")
            frame.locator("#load").set_input_files(
                {
                    "name": "products.json",
                    "mimeType": "application/json",
                    "buffer": json.dumps({"products": products(case, reverse)}).encode(),
                }
            )
            frame.wait_for_selector("#importer[open] #loaderror")
            assert frame.inner_text("#loaderror") and frame.evaluate("catalog") == previous
            frame.click("#importer form button")
            rejected += 1

        for case, query, vid in (
            ("tie", "81", None),
            ("stock", "SMALL", "80"),
            ("flags", "TEA-1", "80"),
        ):
            raw = folder / ("flags.csv" if case == "flags" else "products.json")
            text = (
                flags_csv(reverse)
                if case == "flags"
                else json.dumps({"products": products(case, reverse)})
            )
            raw.write_text(text, encoding="utf-8")
            out = folder / "compiled"
            with redirect_stdout(io.StringIO()):
                assert main(["compile", str(raw), "--out", str(out)]) == 0
            zipped = folder / "browser.json"
            for path in (raw, out / "catalog.json", zipped):
                import_file(frame, path)
                accepted += 1
                search(frame, query, vid, None)
                if case == "tie":
                    ties += 1
                else:
                    assert frame.evaluate("current().in_stock") is None
                if case == "flags":
                    search(frame, "MUG-1", "81", 1983)
                    frame.click("#pay")
                    frame.wait_for_selector("#done[open]")
                    receipt = json.loads(download(page, frame, "#save"))
                    assert receipt["charged"] is False and receipt["sku"] == "MUG-1"
                    assert receipt["totals"]["shipping_cents"] == 900
                    assert receipt["totals"]["total_cents"] == 1983
                    frame.click("#done form button")
                    receipts += 1
                if path == raw:
                    check_zip(page, frame, zipped, raw, query, vid)

    if width == 320:
        csv = (
            (ROOT / "README.md")
            .read_text(encoding="utf-8")
            .split("```csv\n", 1)[1]
            .split("```", 1)[0]
        )
        path = folder / "flasks.csv"
        path.write_text(csv, encoding="utf-8")
        import_file(frame, path)
        for lang in ("en", "zh"):
            page.click("#" + lang)
            search(frame, "TF-750", "TF-750", 3552)
            for selector in ("#findSku", "#inventoryRows [aria-pressed=true]", "#jump"):
                assert frame.locator(selector).evaluate(
                    "e=>{const r=e.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight}"
                ), (lang, selector)

    context.close()
    assert not errors, errors
    print(
        width,
        "px",
        accepted,
        "imports",
        rejected,
        "rejections",
        ties,
        "ties",
        receipts,
        "uncharged receipts",
        flush=True,
    )


if __name__ == "__main__":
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
                exercise(browser, args.source, width, height, Path(tmp))
