"""Compare Studio imports, keyboard choices and saved receipts with the same fixture matrix."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from chrome_round4 import ROOT, digest
from chrome_round5 import sweep
from playwright.sync_api import sync_playwright
from round6_cases import REJECT, cases, variations

SCALARS = """() => {
 const saved=catalog;
 let count=0,failed=0;
 try{
   for(let start=0;start<0x110000;start+=2048){
     if(start===0xd800)continue;
     const text='!'+String.fromCodePoint(...Array.from({length:2048},(_,i)=>start+i))+'!';
     const expected=foldIdentifier(text);
     catalog={products:[{title:text}]};
     const spans=parentSpans(expected), label=optionFields({title:text});
     if(spans.length!==1||spans[0][1]!==0||spans[0][2]!==expected.length||
        label.whole!==expected||!label.fields.has(expected)||
        !optionFields({option1:text}).fields.has(expected))failed++;
     count+=2048;
   }
 }finally{catalog=saved}
 return {count,failed_blocks:failed};
}"""

# Return the selection after Enter, not just the importer's prediction. A sold-out
# option requires an explicit click. A SKU with unknown stock cannot enable a quote.
AFTER = """(q,kind,includePid) => {
 const field=$('findSku'),pay=$('pay');
 if($('done').open||document.documentElement.scrollWidth>innerWidth)return 'invalid view';
 if(!field.value&&kind==='option'&&current().in_stock===false)return 'sold option via enter';
 if(field.value){
   if(field.value!==q||!pay.disabled||current().variant_id!=='70')return 'wrong pending state';
   if(kind!=='option')return 'manual';
   const b=$('findResults').querySelector('button');
   if(b.dataset.confirmed)return 'failed enter';
   b.click();
   if(current().in_stock!==false)return 'unnecessary click';
 }
 const v=current();
 if(pay.disabled!==!quote)return 'incorrect receipt state';
 return {id:v.variant_id,sku:v.sku,stock:v.in_stock,shipping:v.requires_shipping,
    total:quote?.totals.total_cents??null,kind,...(includePid?{pid:catalog.products[i].product_id}:{})}
}"""
KIND = """() => $('findResults').querySelector('button')?.dataset.matchKind||null"""
SWEEP = """trials => {
 const f=$('findSku'),result={},inspect=FULL_STATE,kind=MATCH_KIND;
 for(const [key,src,csv,q,pid] of trials){
   try{catalog=parseCatalog(src.replace(/^\\uFEFF/,''),csv)}
   catch(e){if(e.name!=='SyntaxError'&&e.name!=='Error')throw e;result[key]='rejected';continue}
   i=j=0;qty=1;renderCatalog();
   f.value=q;f.dispatchEvent(new Event('input',{bubbles:true}));
   const k=kind();
   f.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));
   result[key]=inspect(q,k,pid);
 }
 return result;
}""".replace("FULL_STATE", AFTER).replace("MATCH_KIND", KIND)


def exercise(browser, path, width, height):
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 640,
        has_touch=width < 640,
        offline=True,
        accept_downloads=True,
    )
    page = ctx.new_page()
    page.set_default_timeout(4500)
    errors, external = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on(
        "request",
        lambda r: (
            external.append(r.resource_type) if r.url.startswith(("http:", "https:")) else None
        ),
    )
    page.goto(path.resolve().as_uri())
    page.click("#useCsv")
    frame = page.frames[1]
    frame.wait_for_selector("#importer[open]")
    if width == 390:
        page.click("#zh")
    field = frame.locator("#findSku")
    fixtures = list(cases())
    expected = {c.key: c.expected for c in fixtures}
    native, receipts = {}, {}
    for c in fixtures:
        if not c.native:
            continue
        if not frame.is_visible("#importer[open]"):
            frame.click("#open")
        frame.locator("#load").set_input_files(
            {
                "name": "source.csv" if c.csv else "source.json",
                "mimeType": "text/csv" if c.csv else "application/json",
                "buffer": c.source.encode(),
            }
        )
        frame.locator("#importer:not([open]), #importer[open] #loaderror:not([hidden])").wait_for(
            state="attached"
        )
        if frame.is_visible("#importer[open]"):
            assert frame.is_visible("#loaderror") and frame.inner_text("#loaderror")
            native[c.key] = REJECT
            page.keyboard.press("Escape")
            continue
        assert frame.evaluate("current().variant_id==='70' && !$('pay').disabled")
        field.focus()
        page.keyboard.insert_text(c.query)
        kind = frame.evaluate(KIND)
        field.press("Enter")
        page.keyboard.press("Enter")
        native[c.key] = frame.evaluate(
            "args=>(" + AFTER + ")(...args)", [c.query, kind, "pid" in c.expected]
        )
        if c.key.startswith("b_") and frame.is_enabled("#pay"):
            frame.click("#pay")
            frame.wait_for_selector("#done[open]")
            with page.expect_download() as download:
                frame.click("#save")
            record = json.loads(download.value.path().read_bytes())
            assert record["charged"] is False and record["variant_id"] == "80"
            assert record["totals"]["total_cents"] == native[c.key]["total"]
            receipts[c.key] = record["totals"]
            frame.click("#done form button")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    actual = {}
    for start in range(0, len(fixtures), 60):
        batch = [
            [c.key, c.source, c.csv, c.query, "pid" in c.expected]
            for c in fixtures[start : start + 60]
        ]
        actual.update(frame.evaluate(SWEEP, batch))
    assert actual.keys() == expected.keys()
    scalar_map = frame.evaluate(SCALARS)
    pairs = sweep(frame, variations)
    ctx.close()
    bad = [k for k in actual if actual[k] != expected[k]]
    return {
        "viewport": [width, height],
        "language": "zh" if width == 390 else "en",
        "matrix": len(actual),
        "sha256": digest(actual),
        "scalars": scalar_map,
        "pairs": pairs,
        "failed": bad,
        "failure_counts": dict(Counter(k[0] for k in bad)),
        "native": native,
        "native_failed": [k for k in native if native[k] != expected[k]],
        "receipt_downloads": receipts,
        "console_errors": len(errors),
        "http_requests": len(external),
    }


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    cli.add_argument("--source", type=Path, default=ROOT / "studio-v1.html")
    cli.add_argument("--chrome", type=Path)
    args = cli.parse_args()
    config = {"executable_path": args.chrome} if args.chrome else {"channel": "chrome"}
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            **config, headless=True, args=["--disable-background-networking", "--disable-breakpad"]
        ) as browser,
    ):
        result = {
            "chrome": browser.version,
            "sha256": hashlib.sha256(args.source.read_bytes()).hexdigest(),
            "runs": [],
        }
        for w, h in ((1440, 940), (390, 844), (320, 568)):
            r = exercise(browser, args.source, w, h)
            result["runs"].append(r)
            print(
                w,
                r["matrix"],
                "matrix",
                r["failure_counts"],
                "failures",
                len(r["native"]),
                "file imports",
                len(r["native_failed"]),
                "failed",
                len(r["receipt_downloads"]),
                "downloads",
                r["console_errors"],
                "errors",
                flush=True,
            )
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert all(
        not (
            r["failed"]
            or r["native_failed"]
            or r["http_requests"]
            or r["console_errors"]
            or r["pairs"]["failures"]
            or r["scalars"]["failed_blocks"]
        )
        for r in result["runs"]
    )


if __name__ == "__main__":
    main()
