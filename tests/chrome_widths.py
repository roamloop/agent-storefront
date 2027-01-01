"""Probe the spaces between major breakpoints in the shipped offline explorer."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from chrome_explorer import DATA, VIEW
from playwright.sync_api import sync_playwright

BOUNDARIES = (
    320,
    360,
    365,
    366,
    370,
    371,
    375,
    385,
    390,
    419,
    420,
    450,
    540,
    615,
    640,
    649,
    650,
    651,
    675,
    700,
    710,
    740,
    760,
    768,
    790,
    799,
    800,
    801,
    815,
    825,
    840,
    860,
    865,
    866,
    890,
    918,
    930,
    940,
    941,
    960,
    1000,
    1010,
    1024,
    1100,
    1150,
    1151,
    1200,
    1280,
    1366,
    1440,
)
WIDTHS = sorted(set(range(320, 1450, 9)) | set(BOUNDARIES))
EXTRA = """()=>{
  const issues=[];
  for(const key of ['.top .wrap','.aux','.listTitle','.brandCell','.spread.controls','.tabs','.entry','.targetLine','.legal div','.examples .terminal','.ownGrid','.legal',
                    '.previewNote','.starters','.samplePrint','#quickChoices','.inventoryHead','#inventoryRows .skuRow']){
    const el=document.querySelector(key);
    if(!el||!el.offsetWidth)continue;
    const children=Array.from(el.children).filter(x=>x.offsetWidth);
    if(el.scrollWidth>el.offsetWidth+2)issues.push('wide '+key);
    for(let i=0;i<children.length-1;i++){
      const r=children[i].getBoundingClientRect(),s=children[i+1].getBoundingClientRect();
      if(Math.min(r.bottom,s.bottom)-Math.max(r.top,s.top)>5&&
         Math.min(r.right,s.right)-Math.max(r.left,s.left)>2)issues.push('intersect '+key);
    }
  }
  const top=document.querySelector(".top");
  if(top){
    const area=top.getBoundingClientRect();
    for(const el of top.querySelectorAll("a,button")){
      const r=el.getBoundingClientRect();
      if(r.height && (r.top < area.top-1 || r.bottom > area.bottom+1))issues.push("header spill "+el.id)
    }
    // Native select labels can clip without changing scrollWidth. Measure every option.
    for (const select of document.querySelectorAll(".filter select")) {
      if(!select.clientWidth)continue;
      const css=getComputedStyle(select),ctx=document.createElement('canvas').getContext('2d');
      ctx.font=css.fontWeight+' '+css.fontSize+' '+css.fontFamily;
      ctx.letterSpacing=css.letterSpacing;
      const width=select.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight);
      for (const option of select.options) {
        if(ctx.measureText(option.text).width>width)issues.push("clipped "+select.id+" "+option.value);
      }
    }
    const q=document.querySelector("#q"),available=q?.clientWidth||0;
    if(available&&innerWidth<=650&&available<innerWidth-(innerWidth<420?145:100))issues.push("narrow search field");
  }
  return issues;
}"""
CASES = (
    "index",
    "setup",
    "single-match",
    "index-zh",
    "single-match-zh",
    "restricted-zh",
    "own-store-zh",
    "own-store",
    "unranked",
    "access-detail",
    "ucp-detail",
    "notices",
    "sandbox",
    "sample-order",
    "sold-out",
    "csv-zh",
    "csv",
    "sku-search",
)


def run(source, out):
    errors = []
    issues = []
    requests = []
    with sync_playwright() as p:
        b = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-breakpad"],
        )
        pg = b.new_page(offline=True)
        pg.set_default_timeout(7500)
        pg.on("pageerror", lambda err: errors.append(type(err).__name__))
        pg.on("console", lambda msg: errors.append(msg.type) if msg.type == "error" else None)
        pg.on(
            "request",
            lambda r: (
                requests.append(r.resource_type) if r.url.startswith(("http:", "https:")) else None
            ),
        )
        pg.goto(source.resolve().as_uri())
        pg.locator("#rows tr").first.wait_for()
        for name in CASES:
            if name == "setup":
                pg.locator("#setupExamples summary").click()
            elif name == "single-match":
                pg.locator("#setupExamples summary").click()
                pg.locator("#q").fill("nutri")
            elif name == "index-zh":
                pg.locator("#q").fill("")
                pg.locator("#zh").click()
            elif name == "single-match-zh":
                pg.locator("#q").fill("away")
            elif name == "restricted-zh":
                pg.locator("#q").fill("")
                pg.select_option("#status", "restricted")
            elif name == "own-store-zh":
                pg.locator("#showOwn").click()
                pg.locator("#address").fill(
                    "https://shop.example.org/products/long-test-product-name"
                )
                pg.locator("#generate").click()
            elif name == "own-store":
                pg.locator("#en").click()
            elif name == "unranked":
                pg.locator("#showIndex").click()
                pg.select_option("#status", "rate-limited")
            elif name == "access-detail":
                pg.locator(".brandBtn").first.click()
            elif name == "ucp-detail":
                pg.locator("#closeSheet").click()
                pg.select_option("#status", "ucp404")
                pg.locator(".brandBtn").first.click()
                pg.locator("#receipts summary").click()
            elif name == "notices":
                pg.locator("#closeSheet").click()
                pg.select_option("#status", "")
                pg.locator("#notice").scroll_into_view_if_needed()
            elif name == "sandbox":
                pg.locator("#showSandbox").click()
                pg.locator("#sandbox").content_frame.locator("#total").wait_for()
            elif name == "sample-order":
                pg.click("#showIndex")
                pg.click("#trySample")
            elif name == "sold-out":
                pg.frames[1].locator('[data-id="sts3215-7v-6pk"]').click()
            elif name == "csv-zh":
                frame = pg.frames[1]
                frame.locator("#open").click()
                frame.locator("#load").set_input_files(
                    {"name": "catalog.csv", "mimeType": "text/csv", "buffer": DATA.encode()}
                )
                frame.locator("#inventory").wait_for()
            elif name == "csv":
                pg.locator("#en").click()
            elif name == "sku-search":
                pg.frames[1].locator("#findSku").fill("WK-BLK")
            active = (
                pg.frames[1]
                if name in ("sandbox", "sample-order", "sold-out", "csv-zh", "csv", "sku-search")
                else pg
            )
            for width in WIDTHS:
                pg.set_viewport_size({"width": width, "height": 888})
                report = active.evaluate(VIEW)
                extra = active.evaluate(EXTRA)
                if report["overflow"] or report["issues"] or extra:
                    issues.append(
                        {"state": name, "viewport": width, "layout": report, "overlap": extra}
                    )
            print(name, len(WIDTHS), "widths", len(issues), "cumulative issues", flush=True)
        checks = {
            "file": source.name,
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "chrome": b.version,
            "widths": WIDTHS,
            "cases": CASES,
            "views": len(WIDTHS) * len(CASES),
            "issues": issues,
            "console_errors": errors,
            "external_requests": requests,
        }
        b.close()
    out.write_text(json.dumps(checks, indent=2) + "\n")
    assert not any((issues, errors, requests))


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--source", type=Path, default=Path("studio-v1.html"))
    args.add_argument("--out", type=Path, default=Path("proof/widths.json"))
    opts = args.parse_args()
    run(opts.source, opts.out)
