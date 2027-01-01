"""Reproduce saved Chrome screenshots, the clipboard checks and the CSV-to-receipt flow."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

from chrome_stage2 import TEA
from playwright.sync_api import sync_playwright

DATA = """title,variant,sku,price,currency,in_stock,requires_shipping,internal_note
Weekender,Oak,WK-OAK,98.00,USD,true,true,private-ignore
Weekender,Black,WK-BLK,98.00,USD,false,true,private-ignore
Trail flask,500 ml,TF-500,19.95,USD,true,true,private-ignore
Trail flask,750 ml,TF-750,24.50,USD,true,true,private-ignore
Leather strap,Amber,LS-AMB,15.50,USD,,true,private-ignore
"""
VIEW = """() => {
 const w=document.documentElement.clientWidth;
 const scope=document.querySelector('dialog[open]')||document.body;
 const issues=[];
 for(const x of scope.querySelectorAll('button,select,input,summary,code,td,th,a,h1,h2,h3,.terminal,.caption,.dot,.sheetBody,.sheetHead,p,textarea,.brandBtn span,.textLink,.ownNotes,.legal,.examples,.top,.tabs,.entry,.reference,#focusPath,#focusHash,#ownName,.targetLine, .receipt')){
   if(x.hidden||!x.getClientRects().length)continue;
   let box=x.getBoundingClientRect();
   if (!box.width||!box.height)continue;
   const name=x.id||x.className||x.tagName;
   if(box.left< -1 || box.right>w+1)issues.push('outside '+name+' @ '+Math.round(box.right));
   if(x.clientWidth && x.scrollWidth>x.clientWidth+2 && x.tagName!=='INPUT')
     issues.push('clipped '+name+' '+(x.scrollWidth-x.clientWidth));
 }
 return {width:w,overflow:document.documentElement.scrollWidth-w,issues:[...new Set(issues)]};
}"""


def inspect_sheets(pg, expected):
    return pg.evaluate(
        """observations=>{
        const sheet=document.querySelector('#sheet');
        const raw=s=>sheet.querySelector(s).textContent;
        for(const b of observations){
          const row=document.querySelector('#rows tr[data-domain="'+b.domain+'"]');
          const item=all.find(x=>x.domain===b.domain);
          if(JSON.stringify(item)!==JSON.stringify(b))throw Error('evidence mismatch '+b.brand);
          if(!row||row.dataset.status!==b.status)throw Error('row '+b.brand);
          openBrand(item,all);
          if(raw('#brandName')!==b.brand||sheet.querySelectorAll('#dimensions details').length!==6)throw Error('identity '+b.brand);
          const zh=document.documentElement.lang.startsWith("zh");
          const empty=zh?"未计分":"Unscored";
          const handoff=zh?"本地构建":"Constructed";
          const noLink=zh?"未生成链接":"No link built";
          for(const [key,value] of Object.entries(b.dimensions)){
            const label=raw('#dimensions [data-dimension="'+key+'"] small');
            if(!value&&!b.rank&&label!==empty)throw Error('unscored signal '+b.brand);
            if(key==='handoff'&&label!==(value?handoff:b.rank?noLink:empty))throw Error('link claim '+b.brand);
          }
          if(sheet.querySelector('a,[href],form,iframe')||sheet.querySelectorAll('.copy').length!==1||
             /(?:uvx|agent-storefront|https?:|mailto:|@|\\bmount\\b|\\baudit\\b|fixed.fee|pilot|配置服务|试点|定制|生成命令)/i.test(sheet.innerText))
             throw Error('unexpected action '+b.brand);
          if(sheet.querySelector('button.copy').id!=='copyReference')throw Error('bad action');
          if(b.status_http_code!=null&&(!raw('#detailSummary').includes('HTTP '+b.status_http_code)||
            !row.querySelector('.readiness').textContent.includes('HTTP '+b.status_http_code)))throw Error('status '+b.brand);
          if([403,404,410,429].includes(b.ucp_http_code)&&!raw('#facts').includes('HTTP '+b.ucp_http_code))
             throw Error('UCP status '+b.brand);
          if(document.documentElement.lang==='en'&&[403,429].includes(b.status_http_code)&&
             !raw('#detailSummary').includes(b.status))throw Error('outcome '+b.brand);
          if(raw('#checked').length===0||sheet.querySelector('#checked').dateTime!==b.observed_utc)throw Error('time');
          const rows=Array.from(sheet.querySelectorAll('.receipt'));
          let i=0;
          for(let sample=b;sample;sample=sample.prior)for(const r of Object.values(sample.receipts)){
            const line=rows[i++];
            if(line.querySelector('small').textContent!==r.utc||line.querySelector('code').textContent!==(r.sha256||'—'))
              throw Error('receipt mismatch '+b.brand);
            if(r.http_status!=null&&!line.querySelector('.spread span').textContent.includes('HTTP '+r.http_status))throw Error('http code '+b.brand);
          }
          if(rows.length!==i)throw Error('receipt count '+b.brand);
          sheet.querySelector('#receipts').open=true;
          if(sheet.scrollWidth>sheet.clientWidth+1)throw Error('sheet overflow '+b.brand);
          if(document.querySelector('#example').textContent!=='uvx agent-storefront mount https://your-store.example.com')
             throw Error('hero changed');
        }
        sheet.close();
        return observations.length;
    }""",
        expected,
    )


def inspect(browser, url, out, w, h, ledger):
    mobile = w <= 450
    ctx = browser.new_context(
        viewport={"width": w, "height": h},
        device_scale_factor=1,
        has_touch=mobile,
        is_mobile=mobile,
        accept_downloads=True,
        offline=True,
        permissions=["clipboard-read", "clipboard-write"],
    )
    pg = ctx.new_page()
    pg.set_default_timeout(6000)
    logs, outside = [], []
    pg.on("pageerror", lambda exc: logs.append("page " + str(exc)[:100]))
    pg.on(
        "console",
        lambda msg: logs.append("console " + msg.text[:100]) if msg.type == "error" else None,
    )
    pg.on(
        "request",
        lambda req: (
            outside.append(req.resource_type) if req.url.startswith(("http:", "https:")) else None
        ),
    )
    pg.goto(url)
    pg.locator("#rows .brandBtn").first.wait_for()
    state = {
        "viewport": [w, h],
        "views": {},
        "clipboard_checks": [],
        "screenshots": {},
        "touch_emulation": mobile,
        "console_errors": logs,
        "external_requests": outside,
    }
    ledger["runs"].append(state)
    desktop = w == 1440
    record = w in (1440, 390)
    form = "desktop" if desktop else "mobile"

    def hit(selector):
        active = pg.locator(selector).first
        if mobile:
            active.tap()
        else:
            active.click()

    def check(label, shot=False, frame=None):
        target = frame or pg
        target.evaluate("() => document.fonts.ready")
        report = target.evaluate(VIEW)
        state["views"][label] = report
        if report["overflow"] or report["issues"]:
            print("Layout", w, label, report, flush=True)
        if shot and (
            record
            or (
                w == 320
                and label in ("index", "sample-order", "sample-receipt", "exact-sku", "sold-out")
            )
        ):
            if not mobile:
                pg.mouse.move(1, 1)
            pg.wait_for_timeout(220)
            file = out / f"{form}-{label}-{w}.png"
            pg.screenshot(path=file, animations="disabled", caret="hide")
            content = file.read_bytes()
            assert struct.unpack(">II", content[16:24]) == (w, h)
            state["screenshots"][file.name] = hashlib.sha256(content).hexdigest()

    def copied(selector, value):
        hit(selector)
        pg.locator(selector + ".good").first.wait_for()
        # Read only the value just put there by this page in the headless context.
        assert pg.evaluate("() => navigator.clipboard.readText()") == value, selector
        assert "project folder" not in pg.locator("#announce").inner_text()
        state["clipboard_checks"].append(selector)

    def exported(selector, frame=None):
        with pg.expect_download() as action:
            (frame or pg).locator(selector).first.click()
        return action.value.path().read_bytes()

    data = json.loads((Path(__file__).resolve().parents[1] / "index-2027-01.json").read_bytes())
    expected = data["brands"]
    example = "uvx agent-storefront mount https://your-store.example.com"
    demo = "uvx agent-storefront mcp --source demo"

    def hero():
        assert pg.locator("#example").text_content() == example
        assert pg.locator("#demoCommand").text_content() == demo
        assert pg.locator(".hero a").count() == 0
        assert not pg.locator("#setup").is_visible()
        assert not pg.locator("#ownStore").is_visible()
        assert (
            pg.locator("#rows a, #rows .copy, #sheet a, #sheet [href], #board [href]").count() == 0
        )

    def home():
        pg.evaluate("window.scrollTo(0,0)")

    def capture(kind):
        hit("#download")
        assert pg.locator("#formats").is_visible()
        return exported("#save" + kind)

    assert pg.locator("#rows tr").count() == 50
    assert pg.locator("#rows td.brandCell strong").first.inner_text() == "Away"
    assert pg.locator("#showIndex").get_attribute("aria-pressed") == "true"
    hero()
    check("index", True)
    if record:
        assert (
            capture("Csv")
            == (Path(__file__).resolve().parents[1] / "index-2027-01.csv").read_bytes()
        )
        assert json.loads(capture("Json")) == data
        state["complete_exports_verified"] = True
    hit(".brandBtn")
    check("brand-detail", True)
    assert pg.locator("#dimensions details").count() == 6
    assert pg.locator(".huge").inner_text() == "83"
    assert pg.locator("#focusCode").inner_text() == "HTTP 200"
    assert pg.locator("#focusPath").inner_text() == "/.well-known/ucp"
    assert pg.locator("#checked").get_attribute("datetime") == expected[0]["observed_utc"]
    if record:
        copied("#copyReference", json.dumps(expected[0], ensure_ascii=False, indent=2))
    hit("#dimensions summary")
    hit("#receipts summary")
    assert len(pg.locator(".receipt code").first.inner_text()) == 64
    check("receipts")
    hit("#how")
    check("method")
    hit("#closeMethod")
    hit("#next")
    assert pg.locator("#brandName").inner_text() == "Olaplex"
    hit("#prev")
    assert pg.locator("#brandName").inner_text() == "Away"
    hit("#closeSheet")
    home()
    hit("#zh")
    assert pg.locator("#leaderTitle").inner_text() == "50 家店铺的公开接口观察"
    hero()
    check("zh", True)
    hit(".brandBtn")
    check("zh-detail")
    assert "协议发现" in pg.locator("#dimensions").inner_text()
    hit("#closeSheet")
    assert "更正" in pg.locator("#notice").inner_text()
    assert "关联" in pg.locator("#notice").inner_text()
    hit("#en")
    hit("#showMethod" if pg.locator("#showMethod").is_visible() else "#secondMethod")
    hit("#readNotice")
    assert "not affiliated" in pg.locator("#notice").inner_text()
    assert "AgentStorefront/1.0" in pg.locator("#notice").inner_text()
    assert "removal" in pg.locator("#notice").inner_text()
    assert "nominative factual identification" in pg.locator("#notice").inner_text()
    assert "checkout or payment" in pg.locator("#notice").inner_text()
    assert pg.locator("#notice a").get_attribute("href") == "mailto:yorukagari@proton.me"
    check("notices", True)
    home()
    field = pg.locator("#q")
    field.fill("allbirds")
    assert pg.locator("#rows tr").count() == 1
    hero()
    hit(".brandBtn")
    assert "429" in pg.locator("#detailSummary").inner_text()
    assert "rate-limited" in pg.locator("#detailSummary").inner_text()
    assert "Detected" in pg.locator("#detailSummary").inner_text()
    assert pg.locator("#focusCode").inner_text() == "HTTP 429"
    assert pg.locator(".huge").count() == 0
    check("allbirds-access", True)
    if record:
        sample = next(r for r in expected if r["brand"] == "Allbirds")
        copied("#copyReference", json.dumps(sample, ensure_ascii=False, indent=2))
    hit("#closeSheet")
    field.fill("wild souls")
    hit(".brandBtn")
    assert pg.locator("#focusCode").inner_text() == "HTTP 403"
    assert "restricted" in pg.locator("#detailSummary").inner_text()
    assert "Detected" not in pg.locator("#detailSummary").inner_text()
    check("restricted", True)
    hit("#closeSheet")
    field.fill("no-store-found")
    check("empty")
    hit("#clearFilters")
    field.fill(expected[0]["domain"])
    assert pg.locator("#rows strong").inner_text() == "Away"
    hero()
    field.fill("https://shop.example.org/collections/travel?utm_source=test#new")
    assert pg.locator("#rows tr").count() == 0 and pg.locator("#noResults").is_visible()
    hero()
    hit("#clearFilters")
    for filt, answer in [
        ("measured", 30),
        ("restricted", 10),
        ("rate-limited", 4),
        ("unknown", 6),
        ("checkout", 25),
        ("hasUcp", 29),
        ("ucp404", 14),
        ("ucpOther", 6),
    ]:
        pg.select_option("#status", filt)
        assert pg.locator("#rows tr").count() == answer
        check("filter-" + filt)
        hero()
        if record:
            exported_data = json.loads(capture("Json"))
            assert "summary" not in exported_data
            assert exported_data["csv_fields"] == data["csv_fields"]
            selected = exported_data["brands"]
            headers = pg.locator("#rows tr").evaluate_all("rows=>rows.map(r=>r.dataset.domain)")
            assert [r["domain"] for r in selected] == headers
            assert all(item in expected for item in selected)
            if filt in ("restricted", "rate-limited"):
                code = 403 if filt == "restricted" else 429
                assert all(
                    r["status"] == filt
                    and r["status_http_code"] == code
                    and r["receipts"][r["status_endpoint"]]["http_status"] == code
                    for r in selected
                )
            if filt == "ucp404":
                assert all(
                    r["ucp_status"] == "HTTP 404 at /.well-known/ucp" and r["ucp_http_code"] == 404
                    for r in selected
                )
            if filt == "ucpOther":
                assert all("ucp" not in r["receipts"] for r in selected)
            csv_rows = list(csv.DictReader(io.StringIO(capture("Csv").decode())))
            assert len(csv_rows) == len(selected)
            for original, flat in zip(selected, csv_rows, strict=True):
                for key, val in flat.items():
                    item = (original | original["dimensions"])[key]
                    assert val == ("" if item is None else str(item)), (key, val, item)
    state["filtered_export_pairs"] = 8 if record else 0
    pg.select_option("#status", "")
    pg.select_option("#platform", "WooCommerce")
    assert pg.locator("#rows tr").count() == 4
    field.fill("nutri")
    assert pg.locator("#rows tr").count() == 1
    field.blur()
    if w > 640:
        home()
    else:
        assert pg.locator("#rows tr").first.evaluate(
            "row => row.getBoundingClientRect().bottom <= innerHeight"
        )
    check("search", True)
    hero()
    result = json.loads(capture("Json"))
    assert [b["brand"] for b in result["brands"]] == ["Nutribullet"]
    hit(".brandBtn")
    assert pg.locator("#focusCode").inner_text() == "HTTP 404"
    assert pg.locator("#focusPath").inner_text() == "/.well-known/ucp"
    check("ucp-path", True)
    hit("#closeSheet")
    field.fill("")
    pg.select_option("#platform", "")
    hit("#sortBrand")
    assert pg.locator("#rows strong").first.inner_text() == "Aesop"
    hit("#sortScore")
    hit("#sortScore")
    assert pg.locator("#rows strong").first.inner_text() == "Vegemite"
    hit("#sortScore")
    hit("#setupExamples summary")
    check("setup-commands")
    if record:
        copied("#copyExport", "agent-storefront export-ui --source demo --out demo.html")
        copied("#copyDemo", demo)
        copied("#copyMain", example)
        if desktop:
            field.focus()
            field.press("Meta+v")
            if not field.input_value():
                field.press("Control+v")
            assert field.input_value() == example
            field.fill("")
            field.blur()
            pg.keyboard.press("/")
            assert field.evaluate("e => e === document.activeElement")
            field.fill("gruum")
            assert pg.locator("#rows tr").count() == 1
            field.press("Enter")
            assert pg.locator("#sheet[open]").is_visible()
            assert pg.locator("#brandName").inner_text() == "Grüum"
            pg.keyboard.press("Escape")
            assert field.evaluate("e => document.activeElement === e")
            field.fill("")
            hit(".chartBar")
            assert pg.locator("#brandName").inner_text() == "Away"
            hit("#closeSheet")
        state["brand_sheets_verified"] = inspect_sheets(pg, expected)
        hit("#zh")
        state["brand_sheets_verified_zh"] = inspect_sheets(pg, expected)
        hit("#en")
    home()
    hit("#toOwn")
    assert pg.locator("#setup").is_visible()
    assert pg.locator("#index [href]:visible").count() == 0
    assert pg.locator("#sheet").is_hidden()
    assert pg.locator("#setup a").get_attribute("href").startswith("mailto:yorukagari@proton.me?")
    assert "optional fixed-fee pilot" in pg.locator("#setup").inner_text()
    assert pg.locator("#address").input_value() == ""
    assert (
        pg.locator("#ownMount").text_content()
        == "uvx agent-storefront mount https://your-store.example.com"
    )
    assert not pg.locator("#notice").is_visible()
    check("own-example")
    addr = pg.locator("#address")
    for bad in [
        "http://shop.example.org",
        "https://localhost",
        "https://shop.example.org/cart/1",
        "https://shop.example.org/path;echo",
        "https://shop.example.org/a$(echo)",
        "https://shop.example.org/../test",
        "https://shop.example.org/checkout",
        "https://shop.example.org/hello`text",
        "https://172.16.0.4",
        "https://user:pw" + "@" + "shop.example.org",
        "https://shop.example.org/%63art",
        "shop.example.org",
    ]:
        addr.fill(bad)
        hit("#generate")
        assert addr.get_attribute("aria-invalid") == "true"
        assert not pg.locator("#commands").is_visible()
        assert pg.locator("#ownMount").text_content() == ""
    check("own-invalid")
    target = "https://shop.example.org/collections/travel"
    addr.fill(target + "?utm_source=test#new")
    hit("#generate")
    assert addr.input_value() == target
    assert "utm_source" not in pg.locator("#ownStore").text_content()
    assert pg.locator("#ownMount").text_content() == "uvx agent-storefront mount " + target
    assert (
        pg.locator("#ownAudit").text_content()
        == "uvx agent-storefront audit " + target + " --generate-ucp --out storefront-patch"
    )
    check("own-product")
    addr.fill("https://shop.example.org")
    addr.press("Enter")
    pg.locator("#copyOwn").blur()
    home()
    check("your-store", True)
    if record:
        copied("#copyOwnDemo", "uvx agent-storefront mcp --source demo")
        copied("#copyOwn", "uvx agent-storefront mount https://shop.example.org")
        copied(
            "#copyOwnPatch",
            "uvx agent-storefront audit https://shop.example.org --generate-ucp --out storefront-patch",
        )
    hit("#zh")
    assert "固定费用" in pg.locator("#setup").inner_text()
    assert pg.locator("#address").input_value() == "https://shop.example.org"
    check("your-store-zh", True)
    hit("#en")
    hit("#showIndex")
    hero()
    home()

    hit("#setupExamples summary")
    hit("#explore")
    assert field.evaluate("e=>document.activeElement===e")
    home()
    hit("#showSandbox")
    assert pg.locator("#announce").inner_text() == ""
    frame = pg.locator("#sandbox").content_frame
    frame.locator("#total").get_by_text("USD 278.54").wait_for()
    embedded = pg.frames[1]
    check("sandbox-tab", True, embedded)
    hit("#showIndex")
    hit("#trySample")
    assert "KRS-SO101-12V-EU" in frame.locator("#info").inner_text()
    assert frame.locator("#total").inner_text() == "USD 518.92"
    assert (
        frame.locator("#code").is_checked()
        and frame.locator("#delivery").input_value() == "express"
    )
    assert frame.locator("#qty").inner_text() == "2"
    check("sample-order", True, embedded)

    def choose(vid):
        frame.locator('#quickChoices [data-id="' + vid + '"]').click()

    choose("so101-12v-us")
    assert frame.locator("#total").inner_text() == "USD 509.18"
    assert frame.locator("#info").inner_text().endswith("KRS-SO101-12V")
    check("sample-us", frame=embedded)
    choose("sts3215-7v-6pk")
    assert frame.locator("#pay").is_disabled() and frame.locator("#total").inner_text() == "—"
    check("sample-unavailable", frame=embedded)
    choose("so101-12v-eu")
    assert frame.locator("#total").inner_text() == "USD 518.92"
    frame.locator("#pay").click()
    check("sample-receipt", True, embedded)
    sample = json.loads(exported("#save", frame))
    assert (
        sample["variant_id"] == "so101-12v-eu" and not sample["charged"] and sample["quantity"] == 2
    )
    assert (
        sample["totals"]["total_cents"] == 51892
        and sample["shipping_tier"] == "express"
        and sample["promo_code"] == "AGENT10"
    )
    state["sample"] = {
        "variant": sample["variant_id"],
        "total_cents": 51892,
        "near_match_total_cents": 50918,
        "sold_out_disabled": True,
        "charged": False,
    }
    frame.locator("#done form button").click()
    hit("#showIndex")
    hit("#useCsv")
    frame.locator("#importer[open]").wait_for()
    check("csv-importer", frame=embedded)
    frame.locator("#load").set_input_files(
        {
            "name": "bad.csv",
            "mimeType": "text/csv",
            "buffer": b"title,sku,price\nFlask,SKU-1,10,extra\n",
        }
    )
    frame.locator("#loaderror").wait_for()
    assert "row 2" in frame.locator("#loaderror").inner_text()
    frame.locator("#load").set_input_files(
        {"name": "catalog.csv", "mimeType": "text/csv", "buffer": DATA.encode()}
    )
    frame.locator("#importer").wait_for(state="hidden")
    assert frame.locator("#inventoryRows .skuRow").count() == 4
    assert frame.locator("#poster").is_hidden()
    frame.locator("#later").click()
    assert "LS-AMB" in frame.locator("#inventoryRows").inner_text()
    frame.locator("#inventoryRows .skuRow").first.click()
    assert frame.locator("#pay").is_disabled()
    check("csv-unknown", frame=embedded)
    frame.locator("#earlier").click()
    frame.locator("#inventoryRows .skuRow").nth(2).click()
    assert "TF-500" in frame.locator("#info").inner_text()
    assert frame.locator("#pay").is_enabled()
    frame.locator("#findSku").fill("WK-BLK")
    frame.locator("#findSku").press("Enter")
    assert frame.locator("#pay").is_disabled()
    check("csv-sold-out", frame=embedded)
    frame.locator("#findSku").fill("flask 750")
    assert frame.locator("#findResults button").count() == 1
    frame.locator("#findResults button").click()
    frame.locator("#plus").click()
    frame.locator("#delivery").select_option("express")
    frame.locator("#code").check()
    assert frame.locator("#total").inner_text() == "USD 71.74"
    frame.locator("#code").blur()
    if mobile:
        embedded.evaluate("window.scrollTo(0,0)")
    check("csv-input", True, embedded)
    frame.locator("#pay").click()
    frame.locator("#done[open]").wait_for()
    check("csv-receipt", True, embedded)
    receipt = json.loads(exported("#save", frame))
    assert receipt["totals"]["total_cents"] == 7174 and receipt["quantity"] == 2
    assert receipt["sku"] == "TF-750" and not receipt["charged"]
    state["csv"] = {
        "sku": receipt["sku"],
        "quantity": 2,
        "total_cents": 7174,
        "sold_out_disabled": True,
        "unknown_stock_disabled": True,
        "paged_selection": "TF-500",
        "charged": False,
    }
    frame.locator("#done form button").click()
    frame.locator("#tn3").click()
    check("csv-export", frame=embedded)
    with zipfile.ZipFile(io.BytesIO(exported("#build", frame))) as z:
        assert z.testzip() is None
        assert all(b"private-ignore" not in z.read(n) for n in z.namelist())
        state["csv"]["zip_files"] = len(z.namelist())
    frame.locator("#tn1").click()
    hit("#zh")
    frame.locator("#openlabel").get_by_text("打开商品表").wait_for()
    check("zh-csv", frame=embedded)
    hit("#showIndex")
    hit("#en")
    hit("#showSandbox")
    assert frame.locator("#total").inner_text() == "USD 71.74"
    state["csv"]["preserved_on_tab_change"] = True
    if desktop:
        frame.locator("#open").click()
        big = "title,variant,sku,price,currency,in_stock\n" + "".join(
            f"Travel kit {i // 5},Size {i % 5},TR-{i},19.00,USD,true\n" for i in range(5000)
        )
        frame.locator("#load").set_input_files(
            {"name": "large.csv", "mimeType": "text/csv", "buffer": big.encode()}
        )
        frame.locator("#importer").wait_for(state="hidden")
        frame.locator("#findSku").fill("TR-4999")
        frame.locator("#findSku").press("Enter")
        assert "TR-4999" in frame.locator("#info").inner_text()
        state["csv"]["lookup_in_5000_rows"] = "TR-4999"
    frame.locator("#open").click()
    frame.locator("#load").set_input_files(
        {"name": "tea.csv", "mimeType": "text/csv", "buffer": TEA.encode()}
    )
    frame.locator("#importer").wait_for(state="hidden")
    field = frame.locator("#findSku")
    field.fill("TEA-1")
    button = frame.locator("#findResults button")
    assert button.count() == 1 and "TEA-1 · Sold out" in button.inner_text()
    box = button.bounding_box()
    assert box and box["y"] >= 0 and box["y"] + box["height"] <= h
    assert frame.locator("#pay").is_disabled() and not frame.locator("#total").is_visible()
    assert not frame.locator("#inventory").is_visible()
    check("exact-sku", True, embedded)
    field.press("Enter")
    assert frame.locator("#info").inner_text().endswith("TEA-1")
    assert (
        frame.locator("#pay").is_disabled() and "Sold out" in frame.locator("#blocked").inner_text()
    )
    if frame.locator("#jump").is_visible():
        frame.locator("#jump").click()
    frame.locator("#variant").blur()
    check("sold-out", True, embedded)
    state["csv"]["exact_sold_out"] = {
        "sku": "TEA-1",
        "suggestion_bottom": round(box["y"] + box["height"]),
    }
    hit("#showIndex")
    check("back-at-index")
    ctx.close()
    print(
        w, "checked", len(state["views"]), "views", "console", logs, "outside", outside, flush=True
    )


def run(source, out):
    out.mkdir(exist_ok=True, parents=True)
    ledger = {
        "file": source.name,
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "runs": [],
    }
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-breakpad"],
        )
        ledger["chrome"] = chrome.version
        try:
            for w, h in [(1440, 940), (390, 844), (320, 568), (768, 1024), (1024, 768)]:
                inspect(chrome, source.resolve().as_uri(), out, w, h, ledger)
        finally:
            chrome.close()
    ledger["console_errors"] = sum(len(r["console_errors"]) for r in ledger["runs"])
    ledger["external_requests"] = sum(len(r["external_requests"]) for r in ledger["runs"])
    ledger["overflow_views"] = sum(
        bool(v["overflow"] or v["issues"]) for r in ledger["runs"] for v in r["views"].values()
    )
    (out / "browser-checks.json").write_text(json.dumps(ledger, indent=2) + "\n")
    assert not any(ledger[k] for k in ("console_errors", "external_requests", "overflow_views"))


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--source", type=Path, default=Path("studio-v1.html"))
    args.add_argument("--out", type=Path, default=Path("proof"))
    opts = args.parse_args()
    run(opts.source, opts.out)
