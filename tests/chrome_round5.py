"""Exercise the shipped iframe locally. Write only non-sensitive decision evidence."""

import argparse
import csv
import hashlib
import io
import json
from collections import Counter
from pathlib import Path

from chrome_round4 import ROOT, STATE, digest
from playwright.sync_api import sync_playwright
from round4_cases import Row
from round5_cases import MANUAL, focus, mutations, nested, trial

# Hash the actual sequence of folded scalar values in big-endian UTF-32.
# For the incoming build the older Unicode matcher can expand a character.
SCALARS = """async () => {
  const fold=typeof foldIdentifier==='function'?foldIdentifier:normalized;
  let changed=0,wrong=0,count=0,pos=0;
  const data=new DataView(new ArrayBuffer(0x120000*4));
  for(let n=0;n<0x110000;n++){
    if(n>=0xd800&&n<=0xdfff)continue;
    const s=String.fromCodePoint(n), v=fold(s);
    count++;changed+=Number(v!==s);
    wrong+=Number(v!==String.fromCodePoint(n>=65&&n<=90?n+32:n));
    for (const c of v){data.setUint32(pos,c.codePointAt(0));pos+=4}
  }
  const hash=await crypto.subtle.digest("SHA-256",data.buffer.slice(0,pos));
  const sha256=Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,"0")).join("");
  return {count,changed,wrong,sha256}
}"""

# Use the parser and event handlers, never resolveChoice() directly. Distinguish
# a confirmed sold-out SKU from a sold-out option chosen with a subsequent click.
SWEEP = """cases => {
  const f=$('findSku'),pay=$('pay'),result={};
  const enter=()=>f.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));
  for(const [key,csv,q,choices] of cases){
    catalog=parseCatalog(csv.replace(/^\\uFEFF/,''),true);
    i=j=0;qty=1;renderCatalog();
    f.value=q;f.dispatchEvent(new Event('input',{bubbles:true}));
    const buttons=[...$('findResults').querySelectorAll('button')];
    const ids=buttons.map(b=>b.querySelector('small').textContent.split(' · ')[0].split(' / ').at(-1));
    const complete=!choices.length||(ids.length===choices.length&&choices.every(id=>ids.includes(id)));
    const canEnter=buttons.some(b=>b.dataset.confirmed==='true');
    enter();enter();
    const pending=current().variant_id==='70'&&f.value===q&&pay.disabled&&!canEnter;
    let answer='invalid selection';
    if(!complete)answer='missing choice';
    else if(pending&&buttons.length===1&&buttons[0].dataset.matchKind==='option'){
      buttons[0].click();
      if(pay.disabled&&current().in_stock===false&&!f.value)answer='click:'+current().variant_id;
    }else if(pending)answer='manual';
    else if(canEnter&&!f.value&&pay.disabled===(current().in_stock!==true))answer=current().variant_id;
    result[key]=$('done').open||document.documentElement.scrollWidth>innerWidth?'invalid view':answer;
  }
  return result
}"""

EDIT = """(f,[type,raw])=>{
  const data=new DataTransfer();data.setData('text/plain',raw);
  const props={bubbles:true,cancelable:true};
  const e=type==='paste'?new ClipboardEvent(type,{...props,clipboardData:data}):
    type==='drop'?new DragEvent(type,{...props,dataTransfer:data}):
    new InputEvent(type,{...props,data:raw,inputType:'insertText'});
  return !f.dispatchEvent(e);
}"""


def sweep(frame, generator):
    cases = list(generator())
    output = {}
    for start in range(0, len(cases), 60):
        output.update(frame.evaluate(SWEEP, [c.input() for c in cases[start : start + 60]]))
    bad = [c.key for c in cases if output[c.key] != c.expected]
    return {
        "cases": len(output),
        "sha256": digest(output),
        "failures": len(bad),
        "groups": dict(Counter(key.partition("_")[0] for key in bad)),
        "examples": {k: output[k] for k in bad[:6]},
    }


def exercise(browser, source, width, height, *, full=True):
    context = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=width < 640,
        is_mobile=width < 640,
        offline=True,
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, external = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on(
        "request",
        lambda r: (
            external.append(r.resource_type) if r.url.startswith(("http:", "https:")) else None
        ),
    )
    page.goto(source.resolve().as_uri())
    page.click("#useCsv")
    frame = page.frames[1]
    frame.wait_for_selector("#importer[open]")
    language = "zh" if width == 390 else "en"
    if language == "zh":
        page.click("#zh")
    field = frame.locator("#findSku")
    checks, observed = {}, {}

    def state():
        return frame.evaluate(STATE)

    def load(text, kind="csv", *, conflict=False):
        if frame.is_visible("#done[open]"):
            frame.locator("#done form button").click()
        if not frame.is_visible("#importer[open]"):
            frame.locator("#open").click()
        frame.locator("#load").set_input_files(
            {
                "name": "choices." + kind,
                "mimeType": "text/csv" if kind == "csv" else "application/json",
                "buffer": text.encode(),
            }
        )
        frame.locator("#importer:not([open]), #importer[open] #loaderror:not([hidden])").wait_for(
            state="attached"
        )
        if conflict:
            return frame.is_visible("#loaderror") and "variant_id" in frame.inner_text("#loaderror")
        assert not frame.is_visible("#importer[open]") and state()["selected"] == "70"
        assert frame.is_enabled("#pay")

    def enter(q):
        field.focus()
        page.keyboard.insert_text(q)
        before = state()
        field.press("Enter")
        page.keyboard.press("Enter")
        return before, state()

    for c in focus():
        load(c.source)
        before, after = enter(c.query)
        labels = before["labels"]
        selected = after["selected"]
        ok = not after["receipt"] and not before["overflow"] and not after["overflow"]
        if c.expected == MANUAL or c.expected.startswith("click:"):
            ok &= (
                selected == "70"
                and not before["qualified"]
                and after["pending"]
                and after["disabled"]
                and after["text"] == c.query
            )
            if c.choices:
                ok &= len(labels) == len(c.choices) and all(
                    any(" / " + v + " · " in s for s in labels) for v in c.choices
                )
            if c.expected.startswith("click:"):
                if ok and len(labels) == 1:
                    frame.locator("#findResults button").click()
                    chosen = state()
                    ok &= (
                        chosen["selected"] == c.expected[6:]
                        and chosen["disabled"]
                        and not chosen["pending"]
                        and not chosen["receipt"]
                    )
                else:
                    ok = False
        else:
            ok &= (
                selected == c.expected
                and before["qualified"]
                and not after["text"]
                and after["disabled"]
                == next(
                    r["in_stock"] == "false"
                    for r in csv.DictReader(io.StringIO(c.source.lstrip("\ufeff")))
                    if r["variant_id"] == c.expected
                )
            )
        checks[c.key] = ok
        if c.key in (
            "overlap_0_0",
            "overlap_2_0",
            "overlap_3_0",
            "bom_0_0_0",
            "sold_0_0",
            "sold_direct_0",
            "unicode_0_0",
            "unicode_1_0",
        ):
            observed[c.key] = {
                "selected": selected,
                "qualified": before["qualified"],
                "disabled": after["disabled"],
                "choices": len(labels),
            }

    # A highlighted, sold-out option still needs a deliberate click.
    load(next(c for c in focus() if c.key == "sold_0_0").source)
    field.fill("Red")
    field.press("ArrowDown")
    page.keyboard.press("Enter")
    after = state()
    checks["highlighted_sold"] = (
        after["selected"] == "70"
        and after["pending"]
        and after["disabled"]
        and after["text"] == "Red"
    )

    for mode in ("major", "equal", "id", "compiled", "equal_compiled", "id_compiled"):
        load(nested(mode), "json")
        before, after = enter("81")
        checks["nested_" + mode] = (
            before["qualified"]
            and after["selected"] == "81"
            and after["disabled"]
            and not after["receipt"]
            and frame.evaluate("current().sku==='LARGE'")
        )
    for mode in ("conflict", "conflict_compiled"):
        checks[mode] = load(nested(mode), "json", conflict=True)

    title = "A" * 174
    case = trial(
        "edit",
        title,
        [
            Row(80, "Small", "TEA-1"),
            Row(81, "Large", "TEA-11", 22, False),
            Row(82, "Spaced", "TEA-1 1"),
        ],
        "",
    )
    for n, raw in enumerate(
        (
            "TEA-1\n",
            "TEA-1\r",
            "TEA-1\r\n",
            "TEA-1\n1",
            title + " TEA-1\n",
            title + " TEA-1\r",
            title + " TEA-1\r\n",
            title + " TEA-11",
            title + " TEA-1 ",
            "🍵" * 181,
        )
    ):
        for mode in ("insert", "paste", "drop", "beforeinput"):
            load(case.source)
            field.focus()
            if mode == "insert":
                page.keyboard.insert_text(raw)
                prevented = True
            else:
                prevented = field.evaluate(EDIT, [mode, raw])
            before = state()
            field.press("Enter")
            page.keyboard.press("Enter")
            frame.evaluate("$('pay').click()")
            after = state()
            key = f"raw_{n}_{mode}"
            checks[key] = (
                prevented
                and before["invalid"]
                and after["invalid"]
                and before["disabled"]
                and after["disabled"]
                and not after["receipt"]
                and after["pending"]
                and after["selected"] == "70"
                and not before["labels"]
                and bool(after["message"])
                and not after["overflow"]
            )
            if mode == "insert":
                observed[key] = {
                    "raw_points": len(raw),
                    "selected": after["selected"],
                    "alert": after["message"],
                    "disabled": after["disabled"],
                }

    # Replace part of an existing query. Invalid raw input cannot silently
    # re-enable the previous selection on blur, a locale change or a key repeat.
    load(case.source)
    field.fill("TEA-1")
    field.focus()
    page.keyboard.insert_text("\n")
    for locale in ("zh", "en"):
        page.click("#" + locale)
        page.locator("header").first.click(position={"x": 1, "y": 1})
        field.press("Enter")
        after = state()
        checks["sticky_" + locale] = (
            after["invalid"]
            and after["pending"]
            and after["disabled"]
            and not after["receipt"]
            and not after["overflow"]
            and after["selected"] == "70"
            and ("行" if locale == "zh" else "line") in after["message"]
        )
    field.press("Escape")
    after = state()
    checks["escape"] = (
        not after["text"]
        and not after["invalid"]
        and not after["pending"]
        and not after["disabled"]
        and after["selected"] == "70"
    )
    load(case.source)
    field.focus()
    page.keyboard.insert_text("TEA-1\n")
    field.fill("TEA-11")
    field.press("Enter")
    after = state()
    checks["correct"] = after["selected"] == "81" and after["disabled"] and not after["invalid"]
    for mode in ("insert", "paste", "drop", "beforeinput"):
        load(case.source)
        field.fill(title + " TEA-1")
        field.evaluate("f=>f.setSelectionRange(179,180)")
        if mode == "insert":
            page.keyboard.insert_text("11")
        else:
            field.evaluate(EDIT, [mode, "11"])
        after = state()
        checks["combined_" + mode] = after["invalid"] and after["disabled"] and not after["labels"]
    load(case.source)
    field.fill(title + " TEA-1")
    field.evaluate("f=>f.setSelectionRange(179,180)")
    page.keyboard.insert_text("1")
    field.press("Enter")
    after = state()
    checks["valid_180"] = (
        after["selected"] == "80" and not after["disabled"] and not after["invalid"]
    )
    if language == "zh":
        page.click("#zh")
    report = {
        "viewport": [width, height],
        "language": language,
        "checks": checks,
        "observed": observed,
        "scalars": frame.evaluate(SCALARS),
        "focus": sweep(frame, focus),
        "mutations": sweep(frame, mutations) if full else None,
    }
    checks["outer_width"] = page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    context.close()
    report.update(console_errors=len(errors), external_requests=len(external))
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--source", type=Path, default=ROOT / "studio-v1.html")
    p.add_argument("--chrome", type=Path)
    p.add_argument("--focus-only", action="store_true")
    opts = p.parse_args()
    config = {"executable_path": opts.chrome} if opts.chrome else {"channel": "chrome"}
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            **config, headless=True, args=["--disable-background-networking", "--disable-breakpad"]
        ) as browser,
    ):
        result = {
            "chrome": browser.version,
            "sha256": hashlib.sha256(opts.source.read_bytes()).hexdigest(),
            "runs": [],
        }
        for w, h in ((1440, 940), (390, 844), (320, 568)):
            row = exercise(browser, opts.source, w, h, full=not opts.focus_only)
            result["runs"].append(row)
            failed = [k for k, v in row["checks"].items() if not v]
            print(
                w,
                len(row["checks"]),
                "checks",
                len(failed),
                "failed",
                failed[:12],
                "scalar mismatches",
                row["scalars"]["wrong"],
                row["focus"]["groups"],
                (row["mutations"] or {}).get("groups"),
                row["console_errors"],
                "errors",
                flush=True,
            )
    opts.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert all(
        all(r["checks"].values())
        and r["scalars"]["wrong"] == 0
        and not (
            r["focus"]["failures"]
            or (r["mutations"] or {}).get("failures")
            or r["external_requests"]
            or r["console_errors"]
        )
        for r in result["runs"]
    )


if __name__ == "__main__":
    main()
