"""Real file, keyboard and paste checks plus a deterministic in-page input sweep."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from playwright.sync_api import sync_playwright
from round4_cases import BLOCK, MANUAL, SEED, fuzz, lengths, prose, replay

ROOT = Path(__file__).resolve().parents[1]

STATE = """() => {
    const results=$('findResults'), field=$('findSku');
    const choices=[...results.querySelectorAll('button')];
    return {
      text:field.value, selected:current().variant_id, disabled:$('pay').disabled,
      pending:document.body.classList.contains('choosing'),
      qualified:choices.some(b=>b.dataset.confirmed==='true'),
      invalid:field.getAttribute('aria-invalid')==='true',
      labels:choices.map(b=>b.querySelector('small').innerText),
      message:results.querySelector('p')?.innerText||'',
      receipt:$('done').open, overflow:document.documentElement.scrollWidth>innerWidth
    }
}"""

# Evaluate generated rows with the shipped CSV parser and real input/keydown
# listeners. Native insertion and sequential typing are tested separately.
SWEEP = """cases => {
    const field=$('findSku');
    const choices={};
    for(const [key,csv,q,clickOnly] of cases){
        catalog=parseCatalog(csv,true);
        i=j=0;qty=1;renderCatalog();
        field.value=q;
        field.dispatchEvent(new Event('input',{bubbles:true}));
        field.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));
        const pending=field.value===q&&$('pay').disabled&&current().variant_id==='70';
        if($('done').open||document.documentElement.scrollWidth>innerWidth)choices[key]='invalid view';
        else if(field.getAttribute('aria-invalid')==='true')choices[key]=pending?'blocked':'bad block';
        else if(clickOnly){
            const buttons=$('findResults').querySelectorAll('button');
            if(pending&&buttons.length===1&&buttons[0].dataset.matchKind==='option'&&!buttons[0].dataset.confirmed){
                buttons[0].click();
                choices[key]=!field.value&&$('pay').disabled&&current().in_stock===false?current().variant_id:'bad click';
            }else choices[key]='expected explicit click';
        }
        else if(pending)choices[key]='manual';
        else if(!field.value&&$('pay').disabled===(current().in_stock!==true))choices[key]=current().variant_id;
        else choices[key]='invalid selection';
    }
    return choices
}"""


def digest(decisions):
    return hashlib.sha256(
        json.dumps(decisions, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def exercise(browser, source, w, h):
    context = browser.new_context(
        viewport={"width": w, "height": h}, has_touch=w < 640, is_mobile=w < 640, offline=True
    )
    page = context.new_page()
    page.set_default_timeout(4500)
    errors, external = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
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
    field = frame.locator("#findSku")
    checks, observed, decisions = {}, {}, {}
    language = "zh" if w == 390 else "en"
    if language == "zh":
        page.click("#zh")

    def state():
        return frame.evaluate(STATE)

    def load(case):
        if not frame.is_visible("#importer[open]"):
            frame.locator("#open").click()
        frame.locator("#load").set_input_files(
            {"name": "variants.csv", "mimeType": "text/csv", "buffer": case.csv().encode()}
        )
        frame.locator("#importer").wait_for(state="hidden")
        assert state()["selected"] == "70" and frame.is_enabled("#pay")

    def trial(c, mode):
        load(c)
        q = c.query
        if mode == "typing":
            field.press_sequentially(q)
        elif mode == "insert":
            field.focus()
            page.keyboard.insert_text(q)
        else:
            field.fill(q)
        before = state()
        field.press("Enter")
        if (c.click_only or c.expected in (MANUAL, BLOCK)) and q.strip():
            page.keyboard.press("Enter")
        after = state()
        decision = after["selected"]
        if before["text"] != q:
            decision = "truncated"
        elif after["receipt"] or before["overflow"] or after["overflow"]:
            decision = "invalid view"
        elif after["invalid"]:
            translation = "个字符" if language == "zh" else "characters"
            ok = (
                before["invalid"]
                and "180" in after["message"]
                and translation in after["message"]
                and not after["labels"]
                and after["text"] == q
                and after["pending"]
                and after["disabled"]
                and not before["qualified"]
                and after["selected"] == "70"
            )
            decision = BLOCK if ok else "invalid warning"
        elif c.click_only:
            decision = "expected explicit click"
            if (
                after["selected"] == "70"
                and after["text"] == q
                and not before["qualified"]
                and after["pending"]
                and after["disabled"]
                and len(after["labels"]) == 1
            ):
                frame.locator("#findResults button").click()
                clicked = state()
                if clicked["disabled"] and not clicked["pending"] and not clicked["receipt"]:
                    decision = clicked["selected"]
        elif after["selected"] == "70" and not before["qualified"]:
            safe = not q.strip() or (after["text"] == q and after["pending"] and after["disabled"])
            decision = MANUAL if safe else "previous row enabled"
        elif c.target and (
            after["text"] or after["disabled"] == c.target.available or not before["qualified"]
        ):
            decision = "invalid confirmation"
        if c.key in {
            "p0a_0_word",
            "p0a_sold_0_0",
            "p0b_0_split_0",
            "p0c_0_0_wrong_0",
            "p1a_0_0_manual_0",
            "p1b_ascii_161",
            "p1b_ascii_180",
            "p1b_ascii_181",
        }:
            observed[c.key + "_" + mode] = {
                "typed_length": len(q),
                "input_length": len(before["text"]),
                "input_tail": before["text"][-12:],
                "labels": before["labels"],
                "warning": after["message"] if after["invalid"] else "",
                "selected": after["selected"],
                "disabled": after["disabled"],
                "decision": decision,
                **({"after_click": decision} if c.click_only else {}),
            }
        return decision

    checks["no_native_truncation"] = field.get_attribute("maxlength") is None
    for c in replay():
        mode = "insert" if c.key.startswith("p1b") else "fill"
        decisions[c.key] = trial(c, mode)
        checks[c.key] = decisions[c.key] == c.expected
    for c in lengths():
        if c.key.startswith("p1b_ascii"):
            checks["typed_" + c.key] = trial(c, "typing") == c.expected
    c = next(c for c in lengths() if c.key == "p1b_ascii_181")
    load(c)
    field.focus()
    page.keyboard.insert_text(c.query)
    for lang, label in (("zh", "个字符"), ("en", "characters")):
        page.click("#" + lang)
        current = state()
        checks["error_" + lang] = (
            current["text"] == c.query
            and current["invalid"]
            and label in current["message"]
            and "180" in current["message"]
            and current["disabled"]
            and not current["labels"]
        )
    # Focus explicitly before End. Mobile Chrome otherwise delivers the key to the outer frame.
    field.focus()
    field.press("End")
    field.press("Backspace")
    shortened = field.input_value() == c.query[:-1]
    field.press("Enter")
    checks["corrected"] = (
        shortened
        and not state()["invalid"]
        and state()["selected"] == "80"
        and frame.is_enabled("#pay")
    )
    load(next(prose()))
    field.fill("iPad")
    field.press("Enter")
    candidates = frame.locator("#findResults button")
    if candidates.count() == 1:
        candidates.first.click()
        checks["manual_click"] = state()["selected"] == "80" and frame.is_enabled("#pay")
    else:
        checks["manual_click"] = False
    if language == "zh":
        page.click("#zh")
    generated = list(fuzz())
    actual = {}
    for start in range(0, len(generated), 48):
        batch = [[c.key, c.csv(), c.query, c.click_only] for c in generated[start : start + 48]]
        actual.update(frame.evaluate(SWEEP, batch))
    misses = [c.key for c in generated if actual[c.key] != c.expected]
    checks["outer_width"] = page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    context.close()
    return {
        "viewport": [w, h],
        "language": language,
        "checks": checks,
        "observed": observed,
        "replay_sha256": digest(decisions),
        "fuzz_sha256": digest(actual),
        "fuzz_cases": len(actual),
        "fuzz_failures": len(misses),
        "fuzz_failure_groups": dict(Counter(k.split("_", 2)[2] for k in misses)),
        "console_errors": len(errors),
        "external_requests": len(external),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--source", type=Path, default=ROOT / "studio-v1.html")
    p.add_argument("--chrome", type=Path)
    opts = p.parse_args()
    config = {"executable_path": opts.chrome} if opts.chrome else {"channel": "chrome"}
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            **config, headless=True, args=["--disable-background-networking", "--disable-breakpad"]
        ) as browser,
    ):
        report = {
            "chrome": browser.version,
            "sha256": hashlib.sha256(opts.source.read_bytes()).hexdigest(),
            "seed": SEED,
            "runs": [],
        }
        for w, h in ((1440, 940), (390, 844), (320, 568)):
            row = exercise(browser, opts.source, w, h)
            report["runs"].append(row)
            failed = [k for k, v in row["checks"].items() if not v]
            print(
                w,
                len(row["checks"]),
                "checks,",
                len(failed),
                "failed",
                failed[:8],
                "generated failures",
                row["fuzz_failures"],
                "errors",
                row["console_errors"],
                flush=True,
            )
    opts.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert all(
        all(r["checks"].values())
        and not any(r[k] for k in ("fuzz_failures", "console_errors", "external_requests"))
        for r in report["runs"]
    )


if __name__ == "__main__":
    main()
