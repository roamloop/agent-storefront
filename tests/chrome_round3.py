"""Offline browser assertions for the same Round 3 rows as the Python tests."""

import argparse
import hashlib
import json
from pathlib import Path

from playwright.sync_api import sync_playwright
from round3_cases import (
    BOUNDARIES,
    CASE,
    COLORS,
    CUP,
    FAMILIES,
    PHRASES,
    SEPARATORS,
    TEA,
    catalog_csv,
    colors,
    family,
)

ROOT = Path(__file__).resolve().parents[1]


def exercise(browser, file, width, height):
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=width < 640,
        is_mobile=width < 640,
        offline=True,
        accept_downloads=True,
    )
    page = ctx.new_page()
    page.set_default_timeout(5000)
    problems, external, checks, observed = [], [], {}, {}
    page.on("pageerror", lambda e: problems.append("script"))
    page.on("console", lambda m: problems.append("console") if m.type == "error" else None)
    page.on(
        "request",
        lambda r: (
            external.append(r.resource_type) if r.url.startswith(("http:", "https:")) else None
        ),
    )
    page.goto(file.as_uri())
    page.click("#useCsv")
    frame = page.frames[1]
    frame.wait_for_selector("#importer[open]")
    field = frame.locator("#findSku")

    def check(name, ok):
        assert name not in checks
        checks[name] = bool(ok)

    def load(title, rows, *, control=True, source=None):
        if not frame.is_visible("#importer[open]"):
            frame.click("#open")
        raw = source or catalog_csv(title, rows, control=control)
        frame.locator("#load").set_input_files(
            {"name": "rows.csv", "mimeType": "text/csv", "buffer": raw.encode()}
        )
        frame.locator("#importer").wait_for(state="hidden")
        if control:
            assert frame.inner_text("#info").endswith("CONTROL") and frame.is_enabled("#pay")

    def state():
        return frame.evaluate("""() => {
          const get=id=>document.getElementById(id);
          const buttons=[...get('findResults').querySelectorAll('button')];
          return {
            text:get('findSku').value,
            labels:buttons.map(e=>e.querySelector('small').innerText),
            canConfirm:buttons.some(e=>e.dataset.confirmed==='true'),
            disabled:get('pay').disabled,
            pending:document.body.classList.contains('choosing'),
            selected:get('info').textContent,
            visible:buttons.every(e=>{const b=e.getBoundingClientRect(); return b.width>0 && b.height>0 && b.bottom<=innerHeight+1}),
            overflow:document.documentElement.scrollWidth>innerWidth,
            receipt:get('done').open
          };
        }""")

    def query(key, q, sku=None, *, count=None, sold=False, require_choice=False, click=False):
        if not state()["selected"].endswith("CONTROL"):
            field.fill("CONTROL")
            field.press("Enter")
        field.fill(q)
        before = state()
        field.press("Enter")
        if not sku or click:
            page.keyboard.press("Enter")
        after = state()
        common = not (after["receipt"] or after["overflow"]) and before["disabled"]
        if click:
            common &= (
                after["text"] == q
                and after["pending"]
                and after["disabled"]
                and not before["canConfirm"]
                and after["selected"].endswith("CONTROL")
                and len(before["labels"]) == 1
            )
            if common:
                frame.locator("#findResults button").click()
                after["after_click"] = state()
        if sku:
            chosen = after.get("after_click", after)
            ok = (
                len(before["labels"]) == 1
                and before["labels"][0].startswith(sku + " ")
                and not chosen["text"]
                and chosen["selected"].endswith(sku)
                and chosen["disabled"] == sold
                and not chosen["pending"]
            )
        else:
            ok = (
                after["text"] == q
                and after["pending"]
                and after["disabled"]
                and after["selected"].endswith("CONTROL")
                and not before["canConfirm"]
            )
            if count is not None:
                ok = ok and len(after["labels"]) == count
            if require_choice:
                ok = ok and any("CASE-L" in label for label in after["labels"])
        check(key, common and ok)
        if key in (
            "p0_1_0_alone",
            "p0_1_0_sold_0",
            "p0_2_0_prefix",
            "p0_3_0_code",
            "p1_1_0_0_title",
            "p1_1_0_0_qualified",
        ):
            observed[key] = after

    for n, pair in enumerate(COLORS):
        near, sold = colors(pair)
        term = pair[0]
        prefix = f"p0_1_{n}_"
        load(CUP, [near])
        query(prefix + "alone", term, count=1)
        query(prefix + "before", term + " " + CUP, count=1)
        query(prefix + "after", CUP + " " + term, count=1)
        query(prefix + "exact", pair[1], near[2])
        for rev, rows in enumerate(([near, sold], [sold, near])):
            load(CUP, rows)
            query(prefix + f"sold_{rev}", term, sold[2], sold=True, click=True)
            query(prefix + f"sold_before_{rev}", term + " " + CUP, sold[2], sold=True, click=True)
            query(prefix + f"sold_after_{rev}", CUP + " " + term, sold[2], sold=True, click=True)
            query(prefix + f"near_{rev}", near[2], near[2])

    for n, pair in enumerate(COLORS):
        near, sold = colors(pair)
        title = pair[0] + " " + CUP
        load(title, [near])
        query(f"p0_1_parent_only_{n}", pair[0], count=1)
        load(title, [near, (81, pair[0] + " · 大号", *sold[2:])])
        query(f"p0_1_parent_sold_{n}", pair[0], sold[2], sold=True, click=True)

    for n, separator in enumerate(BOUNDARIES):
        load(CUP, [(80, "海蓝" + separator + "大号", "SEA", "10", True)])
        query(f"p0_1_delimiter_{n}", "海蓝", count=1)
    load(CUP, [(80, "海蓝 / 350 ml", "SEA", "10", True)])
    query("p0_1_single_char", "蓝", count=1)
    query("p0_1_whole_segment", "海蓝", "SEA")
    for n, separator in enumerate(SEPARATORS):
        code = "TEA-1" + separator + "2"
        load("Tea", [(117, code, code, "9", True)])
        query(f"p0_2_{n}_prefix", "TEA-1")
        query(f"p0_2_{n}_prefixed", "Tea TEA-1")
        query(f"p0_2_{n}_exact", code, code)
    load("Tea", [(117, "TEA-1:2", "TEA-1:2", "9", True)])
    query("p0_2_nfkc", "ＴＥＡ－１：２", count=1)
    load("Tea", [(117, "TEA-1", "TEA-1", "9", True)])
    for n, separator in enumerate(SEPARATORS):
        query(f"p0_2_{n}_longer", "TEA-1" + separator + "2")

    for n, (title, prefix) in enumerate(
        (("Café Tea", "Cafe\u0301 Tea"), ("Office Tea", "Oﬃce Tea"))
    ):
        load(title, [(117, "Small", "TEA-1:2", "9", True), (118, "Large", "TEA-1：2", "12", False)])
        query(f"p0_2_literal_{n}", prefix + " TEA-1：2", count=2)
        query(f"p0_2_tie_{n}", prefix + " TEA-1﹕2", count=2)
        query(f"p0_2_ascii_{n}", prefix + " TEA-1:2", count=2)
        query(f"literal_parent_sold_{n}", title + " TEA-1：2", "TEA-1：2", sold=True)
        query(f"literal_parent_stocked_{n}", title + " TEA-1:2", "TEA-1:2")
    load("Adapter", [(80, "12V · EU/UK plug", "PART", "10", True)])
    query("p0_3_plug", "EU/UK", "PART")
    query("p0_3_plug_full", "EU/UK plug", "PART")
    load("Adapter", [(80, "Suits EU/UK plug", "CASE", "10", True)])
    query("p0_3_plug_in_prose", "EU/UK")
    load(
        "",
        [],
        source="title,variant,sku,variant_id,price,currency,in_stock,option1\n"
        "Desk stand,Black,CONTROL,70,6,USD,true,\n"
        "Rails,Large,RANGE,80,10,USD,true,RL-L\n",
    )
    query("p0_3_value", "RL-L", "RANGE")
    query("p0_3_value_prefix", "RL")
    for n, phrase in enumerate(PHRASES):
        load(CASE, [(80, phrase + " RL-L", "CASE-L", "10", True)])
        query(f"p0_3_{n}_code", "RL-L", count=1, require_choice=True)
        query(f"p0_3_{n}_title", CASE + " RL-L", count=1, require_choice=True)
        query(f"p0_3_{n}_own_sku", "CASE-L", "CASE-L")
    for n, title in enumerate(("Suits RL-L", "RL-L sleeve", "Clip for TEA-1:2")):
        code = "TEA-1:2" if ":" in title else "RL-L"
        load(title, [(80, "Small", "CASE-L", "10", True)])
        for m, term in enumerate((code, code + " Small")):
            query(f"p0_3_parent_{n}_{m}", term, count=1, require_choice=True)
    load(CASE, [(80, "RL-L", "CASE-L", "10", True)])
    query("p0_3_complete_label", "RL-L", "CASE-L")

    for n, (label, code) in enumerate(
        (
            ("海蓝 / 350 ml", "350"),
            ("12V · EU/UK plug", "12V"),
            ("Large · RL-L", "RL-L"),
            ("Size 17", "17"),
        )
    ):
        load("Adapter", [(80, label, "A80", "10", True)])
        query(f"p0_3_phrase_{n}_partial", code, "A80" if " · " in label else None)
        query(f"p0_3_phrase_{n}_altered", label.replace(" ", " ; "))
        for m, term in enumerate((label, "Adapter " + label, label + " Adapter")):
            query(f"p0_3_phrase_{n}_{m}", term, "A80")
    load("Adapter", [(80, "Large", "AA RL-L", "10", True)])
    query("p0_3_id_punctuation", "AA ; RL-L")
    query("p0_3_id_disjoint", "AA Adapter RL-L")
    query("p0_3_id_contiguous", "Adapter AA RL-L", "AA RL-L")

    for n, group in enumerate(FAMILIES):
        title, rows, term = family(group)
        for rev, order in enumerate((rows, rows[::-1])):
            prefix = f"p1_1_{n}_{rev}_"
            load(title, order)
            query(prefix + "title", title, count=2)
            query(prefix + "qualified", title + " " + term, rows[1][2])
            query(prefix + "front", term + " " + title, rows[1][2])
            query(prefix + "id", title + " 81", rows[1][2])
            query(prefix + "primary", rows[0][2], rows[0][2])
            query(prefix + "exact", rows[1][2], rows[1][2])
            query(prefix + "term", term, rows[1][2])
    load(
        "",
        [],
        source="title,variant,sku,variant_id,price,currency,in_stock,product_id\n"
        "Desk stand,Black,CONTROL,70,6,USD,true,d\n"
        "PRO Camera,Base,PRO,80,249,USD,true,a\nPRO Camera,Max,PRO-MAX,81,254,USD,true,a\n"
        "PRO Camera,Base,BASE,82,259,USD,true,b\n",
    )
    query("p1_1_parent_tie", "PRO Camera", count=3)
    query("p1_1_no_stock_tiebreak", "PRO Camera Max")
    query("p1_1_whole_sku", "PRO-MAX", "PRO-MAX")

    load(
        "",
        [],
        source="title,variant,sku,variant_id,price,currency,in_stock,product_id\n"
        "Desk stand,Black,CONTROL,70,6,USD,true,d\n"
        "Camera,Max,ALTERNATE,90,270,USD,true,c\n"
        "PRO Camera,Base,PRO,80,249,USD,true,a\nPRO Camera,Max,PRO-MAX,81,254,USD,true,a\n",
    )
    query("p1_1_longest", "PRO Camera", count=2)
    query("p1_1_longest_qualified", "PRO Camera Max", "PRO-MAX")
    load("Tea", TEA, control=False)
    assert state()["selected"].endswith("tea-1") and not state()["disabled"]
    field.fill("TEA-1")
    for step, lang, stock in (
        ("pending", "en", "Sold out"),
        ("zh", "zh", "缺货"),
        ("en", "en", "Sold out"),
    ):
        if step != "pending":
            page.click("#" + lang)
        value = state()
        key = "p2_1_" + step
        observed[key] = value
        check(
            key,
            value["text"] == "TEA-1"
            and value["selected"].endswith("tea-1")
            and value["disabled"]
            and value["pending"]
            and value["visible"]
            and not value["overflow"]
            and len(value["labels"]) == 1
            and value["labels"][0].startswith("TEA-1 ")
            and stock in value["labels"][0]
            and not value["receipt"],
        )
    field.press("Enter")
    check("p2_1_committed", state()["selected"].endswith("TEA-1") and state()["disabled"])
    for lang in ("zh", "en"):
        page.click("#" + lang)
        check("p2_1_sold_" + lang, state()["selected"].endswith("TEA-1") and state()["disabled"])
    field.fill("tea-1")
    field.press("Enter")
    frame.click("#pay")
    with page.expect_download() as download:
        frame.click("#save")
    receipt = json.loads(download.value.path().read_bytes())
    check(
        "p2_1_explicit_download",
        receipt["sku"] == "tea-1"
        and receipt["variant_id"] == "80"
        and receipt["totals"]["total_cents"] == 2253
        and not receipt["charged"],
    )
    check(
        "no_overflow",
        all(p.evaluate("document.documentElement.scrollWidth<=innerWidth") for p in (page, frame)),
    )
    ctx.close()
    return {
        "viewport": [width, height],
        "checks": checks,
        "observed": observed,
        "console_errors": len(problems),
        "external_requests": len(external),
    }


def main():
    arg = argparse.ArgumentParser()
    arg.add_argument("out", type=Path)
    arg.add_argument("--source", type=Path, default=ROOT / "studio-v1.html")
    arg.add_argument("--chrome", type=Path, help="Optional local Chrome executable")
    args = arg.parse_args()
    file = args.source.resolve()
    launch = {"executable_path": args.chrome} if args.chrome else {"channel": "chrome"}
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            **launch, headless=True, args=["--disable-background-networking", "--disable-breakpad"]
        ) as browser,
    ):
        record = {
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "chrome": browser.version,
            "runs": [],
        }
        for width, height in ((1440, 940), (390, 844), (320, 568)):
            row = exercise(browser, file, width, height)
            record["runs"].append(row)
            failed = [k for k, v in row["checks"].items() if not v]
            print(width, len(row["checks"]), "checks,", len(failed), "failed", failed, flush=True)
    args.out.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert all(
        all(row["checks"].values()) and not row["console_errors"] and not row["external_requests"]
        for row in record["runs"]
    )


if __name__ == "__main__":
    main()
