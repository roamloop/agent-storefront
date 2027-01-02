"""Reconcile the local proof folder with v1 sources. This verifier makes no network requests."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import re
import struct
import sys
import tomllib
import zipfile
from collections import Counter
from datetime import datetime
from decimal import Decimal
from email import message_from_bytes
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from index import build, fingerprint, history, render_csv, report

from agent_storefront import __version__
from agent_storefront.catalog import load_catalog_file
from agent_storefront.example import BUILTIN_DEMO_CATALOG
from agent_storefront.live import SCHEMAS
from agent_storefront.scanner import DOCS
from agent_storefront.studio_html import render_explorer, render_studio

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "proof"
WHEEL = PROOF / ("agent_storefront-" + __version__ + "-py3-none-any.whl")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(name):
    return json.loads((PROOF / name).read_bytes())


def verify_handoff(alias, record):
    """The original URL was checked before removing raw IDs. Recheck the bound reference."""
    original = record["checkout_url_sha256"]
    assert re.fullmatch("[0-9a-f]{64}", original)
    expected = hashlib.sha256((alias + "\n" + original).encode()).hexdigest()
    assert expected == record["checkout_binding_sha256"]


def assert_minimized(obj):
    if isinstance(obj, list):
        for x in obj:
            assert_minimized(x)
    elif isinstance(obj, dict):
        assert not (
            set(obj)
            & {
                "command",
                "excerpt",
                "url",
                "checkout_url",
                "description",
                "next_step",
                "variant_id",
                "product_id",
                "product_id_or_handle",
                "title",
                "sku",
                "product",
                "handle",
                "query",
                "question",
                "topic",
                "error",
            }
        )
        for key, value in obj.items():
            if key.endswith("_sha256"):
                assert re.fullmatch("[0-9a-f]{64}", value)
            assert_minimized(value)


def session(filename, platform):
    record = load(filename)
    assert_minimized(record)
    start, end = [datetime.fromisoformat(record[k]) for k in ("start_utc", "end_utc")]
    assert start <= end
    assert record["server"]["version"] == __version__
    assert record["tools"] == list(SCHEMAS)
    assert "command" not in record and re.fullmatch(r"[a-f0-9]{64}", record["command_sha256"])
    assert not re.search(
        r'"(?:excerpt|url|checkout_url|description|next_step)"\s*:', json.dumps(record)
    )
    calls = {item["name"]: item for item in record["calls"]}
    assert set(calls) == set(SCHEMAS) - ({"store_compare"} if platform == "WooCommerce" else set())
    for entry in calls.values():
        assert start <= datetime.fromisoformat(entry["utc"]) <= end
        assert entry["elapsed_ms"] >= 0
        assert "error" not in entry

    def answer(name):
        return calls[name]["structuredContent"]

    search = answer("store_search")
    host = search["store"]
    assert search["status"] == "ok" and search["platform"] == platform and search["count"] > 0
    filters = calls["store_search"]["arguments"]
    assert len(search["products"]) == search["count"] and filters["store"] == host
    assert filters["query_sha256"]
    for product in search["products"]:
        assert 1 <= len(product["variants"]) <= 3
        for v in product["variants"]:
            if filters.get("in_stock_only"):
                assert v["in_stock"] is True
            if "max_price" in filters:
                assert v["currency"] and Decimal(v["price"]) <= Decimal(str(filters["max_price"]))
    detail = answer("store_get_variants")
    assert detail["store"] == host
    assert any(p["product_id_sha256"] == detail["product_id_sha256"] for p in search["products"])
    assert calls["store_get_variants"]["arguments"]["product_id_or_handle_sha256"] in (
        detail["product_id_sha256"],
        detail["handle_sha256"],
    )
    policy = answer("store_ask_policy")
    assert policy["store"] == host and policy["answers"] and policy["status"] == "ok"
    assert all(re.fullmatch("[0-9a-f]{64}", r["excerpt_sha256"]) for r in policy["answers"])
    (item,) = calls["store_build_checkout_link"]["arguments"]["items"]
    vid, n = item["variant_id_sha256"], item["quantity"]
    v = next(x for x in detail["variants"] if x["variant_id_sha256"] == vid)
    assert any(
        offer == v
        for p in search["products"]
        if p["product_id_sha256"] == detail["product_id_sha256"]
        for offer in p["variants"]
    )
    assert v["checkout_link"] and v["in_stock"] and v["currency"] and v["price"] and v["sku_sha256"]
    link = answer("store_build_checkout_link")
    assert item["store"] == link["store"] == host and n > 0 and len(vid) == 64
    assert not link["opened"] and not link["order_created"]
    proto = answer("store_protocol_info")
    assert proto["store"] == host and proto["observations"]["robots"] in (200, 404, 410)
    states = {
        "ucp": proto["ucp"]["status"],
        "acp": proto["acp"]["status"],
        "mcp_index": proto["mcp"]["index"],
        "llms": proto["llms_txt"],
    }
    for key, path in DOCS:
        code = proto["observations"][key]
        assert states[key] == ("detected" if code == 200 else f"HTTP {code} at {path}")
    if platform == "WooCommerce":
        route = f"/?add-to-cart={vid}&quantity={n}"
        assert proto["observations"]["ucp"] in (404, 410)
    else:
        route = ("/buy/" if proto["ucp"]["buy_permalink"] else "/cart/") + f"{vid}:{n}"
        assert proto["ucp"]["profile_required"] and not proto["ucp"]["profile_provided"]
        assert proto["mcp"]["public_policy"] and proto["ucp"]["status"] == "detected"
        assert "product_page" not in proto["observations"]
        compare = answer("store_compare")["stores"]
        assert len({s["store"] for s in compare}) == 2
        assert all(s["status"] == "ok" and s["lowest_in_stock"] for s in compare)
        assert (
            calls["store_compare"]["arguments"]["query_sha256"]
            == answer("store_compare")["query_sha256"]
        )
        for store in compare:
            for offer in store["lowest_in_stock"]:
                assert offer["in_stock"] and offer["variant_id_sha256"] and offer["product_sha256"]
    verify_handoff(f"https://{host}{route}", link)
    return {
        "file": filename,
        "sha256": sha(PROOF / filename),
        "store": host,
        "tools_called": len(calls),
        "sku_sha256": v["sku_sha256"],
        "variant_id_sha256": vid,
        "price": v["price"],
        "currency": v["currency"],
        "ready_and_first_four_calls_ms": record["ready_ms"]
        + sum(c["elapsed_ms"] for c in record["calls"][:4]),
        "elapsed_to_search_ms": record["ready_ms"] + calls["store_search"]["elapsed_ms"],
    }


def screens():
    page = ROOT / "studio-v1.html"
    assert page.read_text(encoding="utf-8") == render_explorer()
    browser, widths = load("browser-checks.json"), load("widths.json")
    assert browser["sha256"] == widths["sha256"] == sha(page)
    assert browser["chrome"] == widths["chrome"]
    assert not any(browser[k] for k in ("console_errors", "external_requests", "overflow_views"))
    assert not any(widths[k] for k in ("issues", "console_errors", "external_requests"))
    assert len(widths["widths"]) * len(widths["cases"]) == widths["views"]
    files = set()
    for rec in browser["runs"]:
        assert not rec["console_errors"] and not rec["external_requests"]
        assert all(v["overflow"] == 0 and not v["issues"] for v in rec["views"].values())
        if rec["viewport"][0] in (1440, 390):
            assert rec["brand_sheets_verified"] == rec["brand_sheets_verified_zh"] == 50
            assert rec["complete_exports_verified"] and rec["filtered_export_pairs"] == 8
            assert Counter(rec["clipboard_checks"]) == Counter(
                [
                    "#copyReference",
                    "#copyReference",
                    "#copyDemo",
                    "#copyExport",
                    "#copyMain",
                    "#copyOwnDemo",
                    "#copyOwn",
                    "#copyOwnPatch",
                ]
            )
        assert rec["sample"] == {
            "variant": "so101-12v-eu",
            "total_cents": 51892,
            "near_match_total_cents": 50918,
            "charged": False,
            "sold_out_disabled": True,
        }
        assert rec["csv"]["sold_out_disabled"] and rec["csv"]["unknown_stock_disabled"]
        assert rec["csv"]["total_cents"] == 7174 and not rec["csv"]["charged"]
        match = rec["csv"]["exact_sold_out"]
        assert match["sku"] == "TEA-1" and 0 < match["suggestion_bottom"] <= rec["viewport"][1]
        for name, expected in rec["screenshots"].items():
            file = PROOF / name
            assert sha(file) == expected
            assert list(struct.unpack(">II", file.read_bytes()[16:24])) == rec["viewport"]
            files.add(name)
    assert {
        "desktop-index-1440.png",
        "desktop-sample-order-1440.png",
        "desktop-exact-sku-1440.png",
        "desktop-sold-out-1440.png",
        "mobile-exact-sku-390.png",
        "mobile-sold-out-390.png",
        "mobile-exact-sku-320.png",
        "mobile-sold-out-320.png",
        "mobile-sample-order-390.png",
        "mobile-index-320.png",
        "mobile-sample-order-320.png",
        "mobile-sample-receipt-320.png",
        "mobile-sample-receipt-390.png",
        "mobile-csv-receipt-390.png",
        "desktop-brand-detail-1440.png",
        "desktop-zh-1440.png",
        "mobile-index-390.png",
        "mobile-brand-detail-390.png",
        "desktop-sandbox-tab-1440.png",
        "desktop-your-store-1440.png",
        "mobile-your-store-390.png",
        "desktop-notices-1440.png",
        "mobile-notices-390.png",
    } <= files
    assert files == {p.name for p in PROOF.glob("*.png")}
    return {
        "file_sha256": sha(page),
        "screenshot_files": len(files),
        "chrome": browser["chrome"],
        "interactive_views": sum(len(r["views"]) for r in browser["runs"]),
        "layout_sweep": widths["views"],
        "brand_drawers": sum(
            r.get(k, 0)
            for r in browser["runs"]
            for k in ("brand_sheets_verified", "brand_sheets_verified_zh")
        ),
        "filtered_export_pairs": sum(r["filtered_export_pairs"] for r in browser["runs"]),
        "clipboard_checks": sum(len(r["clipboard_checks"]) for r in browser["runs"]),
    }


def check_history(name, original_sha):
    """Reconstruct an exact historical test or source when the selection rules change."""
    content = (ROOT / name).read_bytes()
    for revision in ("round6", "round5", "round4"):
        digest = hashlib.sha256(content).hexdigest()
        if digest == original_sha:
            return
        ledger = load(revision + "-regressions.json")
        change = ledger["revised_tests"].get(name) or ledger.get("revised_runtime", {}).get(name)
        if not change:
            continue
        assert change["why"] and change["after"] == digest
        lines = content.decode("utf-8").splitlines(keepends=True)
        for start, stop, old_text in reversed(change["restore"]):
            assert 0 <= start <= stop <= len(lines)
            lines[start:stop] = old_text.splitlines(keepends=True)
        content = "".join(lines).encode()
        assert hashlib.sha256(content).hexdigest() == change["before"]
    assert hashlib.sha256(content).hexdigest() == original_sha


def round_four():
    """Replay offline decisions against independent expectations and both saved Chrome runs."""
    from unittest.mock import patch

    sys.path.insert(0, str(ROOT / "tests"))
    try:
        from round4_cases import SEED, fuzz, replay
        from test_round4 import fingerprint as decision_sha
        from test_round4 import inspect_case
    finally:
        sys.path.pop(0)

    ledger = load("round4-regressions.json")
    current = load("round6-regressions.json")["replays"]["round4"]
    assert set(ledger["inputs"]) == {
        "tests/test_round4.py",
        "tests/round4_cases.py",
        "tests/chrome_round4.py",
    }
    for name, digest in ledger["inputs"].items():
        check_history(name, digest)
    for name, change in ledger["revised_tests"].items():
        check_history(name, change["before"])
    assert set(ledger["historical_ledgers"]) == {
        "stage2-regressions.json",
        "round2-regressions.json",
        "round3-regressions.json",
    }
    for name, digest in ledger["historical_ledgers"].items():
        assert sha(PROOF / name) == digest
    assert (
        ledger["wheel_sha256"] == load("round5-regressions.json")["baseline"]["proof/" + WHEEL.name]
    )
    expected = re.findall(
        r"^    def (test_\w+)\(self\):",
        (ROOT / "tests/test_round4.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    red, green = ledger["python_before"], ledger["python_after"]
    for run in (red, green):
        assert Counter(row["test"] for row in run) == Counter(expected)
        assert not any(row["errors"] for row in run)
    assert not any(row["failures"] for row in green)
    assert {r["test"] for r in red if not r["failures"]} == {"test_core_choices"}
    probe = ledger["critic_replay"]
    assert [r[0] for r in probe["before"]] == [r[0] for r in probe["after"]]
    assert sum(bool(v) for v in probe["before_handoffs"]) == 8
    assert probe["after_handoffs"] == [None] * 9 + ["81", None, None, None]
    assert probe["after_lowest_skus"] == [None] * 9 + ["SO-101-EU", None, None, None]
    assert probe["after"][2] == ["Red", ["MUG-RED"], []]
    assert probe["after"][-1][1:] == [["TEA-11"], []]
    # The CSV matrices express decisions by construction. Recompute actual
    # choices at all consumers from synthetic HTTP responses, with sockets off.
    matrices = {}
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Offline verification")),
        patch("socket.getaddrinfo", side_effect=AssertionError("Offline verification")),
        patch("agent_storefront.transport.time.sleep"),
    ):
        for generator in (replay, fuzz):
            cases = list(generator())
            outcomes = {case.key: inspect_case(case) for case in cases}
            assert len(outcomes) == len(cases)
            assert outcomes == {case.key: case.expected for case in cases}
            matrices[generator.__name__] = {"cases": len(cases), "sha256": decision_sha(outcomes)}
    assert current["python_decisions"] == {"311": matrices, "314": matrices}
    before, primary = ledger["chrome_before"], load("round4-chrome.json")
    assert ledger["chrome_after"] == "proof/round4-chrome.json"
    assert before["sha256"] == ledger["baseline"]["studio-v1.html"] != primary["sha256"]
    assert primary["sha256"] == sha(ROOT / "studio-v1.html")
    assert primary["chrome"] == before["chrome"] == load("browser-checks.json")["chrome"]
    secondary = current["second_browser"]
    assert secondary["chrome"] != primary["chrome"]
    assert secondary["sha256"] == primary["sha256"]
    assert primary["seed"] == before["seed"] == secondary["seed"] == SEED
    for run in (before, primary, secondary):
        assert [r["viewport"] for r in run["runs"]] == [[1440, 940], [390, 844], [320, 568]]
        assert all(not r["console_errors"] and not r["external_requests"] for r in run["runs"])
    for old in before["runs"]:
        assert old["fuzz_failures"] > 0
        for key in (
            "p0a_0_word",
            "p0b_0_split_0",
            "p0c_0_0_wrong_0",
            "p1a_0_0_manual_0",
            "p1b_ascii_161",
            "p1b_ascii_181",
            "no_native_truncation",
        ):
            assert old["checks"][key] is False
        event = old["observed"]["p1b_ascii_161_typing"]
        assert event["input_length"] == 160 and event["selected"] == "80" and not event["disabled"]
    for browser in (primary, secondary):
        for old, new in zip(before["runs"], browser["runs"], strict=True):
            assert old["checks"].keys() == new["checks"].keys()
            assert all(v is True for v in new["checks"].values())
            assert new["fuzz_cases"] == matrices["fuzz"]["cases"] and not new["fuzz_failures"]
            for key in matrices:
                assert new[key + "_sha256"] == matrices[key]["sha256"]
            states = new["observed"]
            for event in states.values():
                assert event["disabled"] and event["typed_length"] == event["input_length"]
            for key in ("p0a_0_word", "p0b_0_split_0", "p0c_0_0_wrong_0", "p1a_0_0_manual_0"):
                event = states[key + "_fill"]
                assert event["decision"] == "manual" and event["selected"] == "70"
            sold = states["p0a_sold_0_0_fill"]
            assert sold["selected"] == "70" and len(sold["labels"]) == 1
            assert sold["after_click"] == sold["decision"] == "81"
            for mode in ("typing", "insert"):
                for n in (161, 180, 181):
                    event = states[f"p1b_ascii_{n}_{mode}"]
                    assert event["typed_length"] == n and event["input_tail"].endswith("TEA-11")
                    if n <= 180:
                        assert event["selected"] == event["decision"] == "81"
                    else:
                        assert event["selected"] == "70" and "180" in event["warning"]
                        assert not event["labels"] and event["decision"] == "blocked"
    captures = current["captures"]
    assert captures["html_sha256"] == primary["sha256"] and captures["chrome"] == primary["chrome"]
    folder = PROOF / "round4"
    assert set(captures["states"]) == {f.name for f in folder.glob("*.png")}
    assert len(captures["states"]) == 6
    for name, event in captures["states"].items():
        image = folder / name
        assert sha(image) == event["sha256"]
        assert list(struct.unpack(">II", image.read_bytes()[16:24])) == event["viewport"]
        assert (
            event["receipt_disabled"] and not event["console_errors"] and not event["http_requests"]
        )
        assert event["after_enter"] == ("81" if event["code_points"] == 161 else "70")
        if event["code_points"] == 181:
            assert "180" in event["validation"]
    # Extra batches use seeds fixed only after building the wheel.
    stress = current["supplemental"]
    assert stress["wheel_sha256"] == sha(WHEEL) and stress["chrome"] == primary["chrome"]
    assert stress["console_errors"] == stress["http_requests"] == 0
    for i, run in zip(range(0, 32, 8), stress["runs"], strict=True):
        assert run["seed"] == int(stress["wheel_sha256"][i : i + 8], 16)
        labels = {c.key: c.expected for c in fuzz(run["seed"])}
        assert run["cases"] == len(labels) and run["mismatches"] == 0
        assert (
            decision_sha(labels)
            == run["expected_sha256"]
            == run["python_sha256"]
            == run["chrome_sha256"]
        )
    return {
        "tests": len(green),
        "targeted_screenshots": len(captures["states"]),
        "additional_generated_decisions": sum(row["cases"] for row in stress["runs"]),
        "tests_failed_before": sum(r["failures"] > 0 for r in red),
        "prior_failed_assertions": sum(r["failures"] for r in red),
        "decisions": matrices,
        "prior_chrome_failures": sum(
            sum(not ok for ok in r["checks"].values()) for r in before["runs"]
        ),
        "prior_generated_failures_per_viewport": [r["fuzz_failures"] for r in before["runs"]],
        "chrome_checks_per_browser": sum(len(r["checks"]) for r in primary["runs"]),
        "generated_per_browser": sum(r["fuzz_cases"] for r in primary["runs"]),
        "browser_versions": [primary["chrome"], secondary["chrome"]],
        "decision_mismatches": 0,
    }


def remediation():
    """Verify the before/after ledger, current test sources and real browser observations."""
    ledger = load("stage2-regressions.json")
    assert set(ledger["inputs"]) == {
        "tests/test_stage2.py",
        "tests/csv_cases.json",
        "tests/chrome_stage2.py",
    }
    for file, digest in ledger["inputs"].items():
        check_history(file, digest)
    tests = ledger["regressions"]
    expected = re.findall(
        r"^    def (test_\d\d_\w+)\(self\):",
        (ROOT / "tests/test_stage2.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert Counter(t["test"] for t in tests) == Counter(expected)
    for test in tests:
        assert test["before"] == "fail" and test["after"] == "pass"
        assert test["id"][-2:] == test["test"][5:7]
    findings = {t["id"] for t in tests}
    assert findings == {
        "P0-01",
        *(f"P1-{n:02}" for n in range(2, 6)),
        *(f"P2-{n:02}" for n in range(6, 15)),
    }
    before = ledger["chrome_before"]
    assert ledger["chrome_after"] == "proof/stage2-chrome.json"
    after = load("stage2-chrome.json")
    assert before["sha256"] == ledger["baseline"]["studio-v1.html"]
    assert before["sha256"] != after["sha256"] == sha(ROOT / "studio-v1.html")
    assert before["chrome"] == after["chrome"] == load("browser-checks.json")["chrome"]
    sizes = [(1440, 940), (390, 844), (320, 568)]
    for run in (before, after):
        assert [(r["width"], r["height"]) for r in run["runs"]] == sizes
        assert all(not r["console_errors"] and not r["external_requests"] for r in run["runs"])
    cases = json.loads((ROOT / "tests/csv_cases.json").read_bytes())
    keys = {
        "01_partial_code",
        "01_shared_title",
        "01_no_sibling_mix",
        "02_exact_visible",
        "02_sold_out",
        "02_pending_selection",
        "02_in_view",
        "03_yen",
        "03_mixed",
        "04_composition",
        "05_quote",
        "05_receipt",
        "05_visible_sample",
        "05_preserved_csv",
        "06_history",
        "06_empty",
        "06_median",
        "07_evidence",
        "07_zero_handoff",
        "08_rank",
        "09_url_0",
        "09_url_1",
        "09_variant_limit",
        "09_file_limit",
        "14_disclosure",
        *(
            f"04_{term}_{event}"
            for term in ("gruum", "away", "nutri")
            for event in ("keyup", "escape")
        ),
    }
    failed = count = 0
    for old, new in zip(before["runs"], after["runs"], strict=True):
        checks = new["checks"]
        assert keys <= set(checks) and old["checks"].keys() <= checks.keys()
        assert {c["name"] for c in cases} <= {k[3:] for k in checks}
        for target in ("02_exact_visible", "02_sold_out", "03_yen", "04_gruum_keyup", "05_quote"):
            assert old["checks"][target] is False
        assert 0 < new["first_action_bottom"] <= new["height"]
        if new["width"] <= 640:
            assert checks["08_collapsed"] and checks["08_ucp"] and checks["08_result_in_view"]
        assert all(value is True for value in checks.values())
        failed += sum(not v for v in old["checks"].values())
        count += len(checks)
    return {
        "findings": len(findings),
        "regressions_failed_before_passed_after": len(tests),
        "shared_csv_cases": len(cases),
        "chrome_prior_failed_assertions": failed,
        "chrome_current_passed_assertions": count,
        "first_action_bottom_px": {
            str(r["width"]): r["first_action_bottom"] for r in after["runs"]
        },
    }


def round_two():
    """Match the saved before/after observations to the tests and current export."""
    ledger = load("round2-regressions.json")
    assert set(ledger["inputs"]) == {
        "tests/test_round2.py",
        "tests/round2_cases.py",
        "tests/chrome_round2.py",
    }
    for name, digest in ledger["inputs"].items():
        check_history(name, digest)
    tests = ledger["regressions"]
    expected = re.findall(
        r"^    def (test_\w+)\(self\):",
        (ROOT / "tests/test_round2.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert Counter(row["test"] for row in tests) == Counter(expected)
    assert {row["id"] for row in tests} == {"A", "B", "C", "D", "E", "P2-1", "P2-2", "P2-3"}
    for row in tests:
        assert row["test"].startswith("test_" + row["id"].lower().replace("-", "_") + "_")
        assert row["before"] == "fail" and row["after"] == "pass"
        assert row["failed_assertions"] > 0
    before = ledger["chrome_before"]
    assert ledger["chrome_after"] == "proof/round2-chrome.json"
    after = load("round2-chrome.json")
    assert before["sha256"] == ledger["baseline"]["studio-v1.html"]
    assert before["sha256"] != after["sha256"] == sha(ROOT / "studio-v1.html")
    assert before["chrome"] == after["chrome"] == load("browser-checks.json")["chrome"]
    failed = passed = 0
    for run in (before, after):
        assert [r["viewport"] for r in run["runs"]] == [[1440, 940], [390, 844], [320, 568]]
        assert all(not r["console_errors"] and not r["external_requests"] for r in run["runs"])
    for old, new in zip(before["runs"], after["runs"], strict=True):
        checks = new["checks"]
        assert old["checks"].keys() == checks.keys()
        assert {
            "a_green",
            "a_repeated_enter",
            "a_manual_choice",
            "c_cross_field",
            "e_invalid_0",
            "e_invalid_1",
            "e_invalid_2",
            "p2_bad_quote",
            "p2_download",
        } <= checks.keys()
        for k in (
            "a_red_first",
            "a_red_last",
            "a_case",
            "a_plus",
            "a_bundle",
            "b_title_0",
            "b_eu_order",
            "c_folded_tie_1",
            "e_jpy_0",
            "e_precision",
            "p2_language_chinese",
            "p2_vendor_zip_0",
        ):
            assert old["checks"][k] is False
        if new["viewport"][0] == 320:
            assert old["checks"]["p2_download_visible_initial"] is False
        assert set(new["receipt_button"]) == {"initial", "chinese", "english"}
        for bounds in new["receipt_button"].values():
            assert 0 <= bounds["top"] < bounds["bottom"] <= bounds["limit"] + 0.5
            assert 0 <= bounds["left"] < bounds["right"] <= new["viewport"][0]
            assert not bounds["clipped"] and bounds["scroll"] == 0 and bounds["height"] >= 40
        assert all(v is True for v in checks.values())
        failed += sum(v is False for v in old["checks"].values())
        passed += len(checks)
    return {
        "regressions_failed_before_passed_after": len(tests),
        "prior_failed_assertions": sum(row["failed_assertions"] for row in tests),
        "chrome_prior_failed_assertions": failed,
        "chrome_current_passed_assertions": passed,
    }


def round_three():
    """Bind the saved red/green runs to the same scenarios and current Explorer."""
    ledger = load("round3-regressions.json")
    assert set(ledger["inputs"]) == {
        "tests/test_round3.py",
        "tests/round3_cases.py",
        "tests/chrome_round3.py",
    }
    for name, digest in ledger["inputs"].items():
        check_history(name, digest)
    tests = ledger["regressions"]
    expected = re.findall(
        r"^    def (test_\w+)\(self\):",
        (ROOT / "tests/test_round3.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert Counter(row["test"] for row in tests) == Counter(expected)
    assert {row["id"] for row in tests} == {"P0-1", "P0-2", "P0-3", "P1-1"}
    for row in tests:
        assert row["test"].startswith("test_" + row["id"].lower().replace("-", "_") + "_")
        assert row["before"] == "fail" and row["after"] == "pass"
        assert row["failed_assertions"] > 0

    before, after = ledger["chrome_before"], load("round3-chrome.json")
    assert ledger["chrome_after"] == "proof/round3-chrome.json"
    assert before["sha256"] == ledger["baseline"]["studio-v1.html"]
    assert before["sha256"] != after["sha256"] == sha(ROOT / "studio-v1.html")
    assert before["chrome"] == after["chrome"] == load("browser-checks.json")["chrome"]
    second = load("round6-regressions.json")["replays"]["round3_second_browser"]
    assert second["chrome"] != after["chrome"] and second["sha256"] == after["sha256"]
    assert second["runs"] == after["runs"]
    for run in (before, after):
        assert [r["viewport"] for r in run["runs"]] == [[1440, 940], [390, 844], [320, 568]]
        assert all(not r["console_errors"] and not r["external_requests"] for r in run["runs"])
    failed = passed = 0
    for old, new in zip(before["runs"], after["runs"], strict=True):
        checks = new["checks"]
        controls = {f"literal_parent_{stock}_{n}" for n in (0, 1) for stock in ("sold", "stocked")}
        assert old["checks"].keys() | controls == checks.keys()
        assert all(v is True for v in checks.values())
        for key in (
            "p0_1_0_alone",
            "p0_1_0_sold_0",
            "p0_2_0_prefix",
            "p0_3_0_code",
            "p1_1_0_0_title",
            "p1_1_0_0_qualified",
            "p2_1_zh",
            "p2_1_en",
        ):
            assert old["checks"][key] is False
        states = new["observed"]
        assert all(not s["overflow"] and not s["receipt"] for s in states.values())
        for key in ("p0_1_0_alone", "p0_2_0_prefix", "p0_3_0_code", "p1_1_0_0_title"):
            s = states[key]
            assert s["disabled"] and s["pending"] and not s["canConfirm"]
            assert s["selected"].endswith("CONTROL")
        red = states["p0_1_0_sold_0"]
        assert red["selected"].endswith("CONTROL") and red["pending"] and not red["canConfirm"]
        assert red["after_click"]["selected"].endswith("MUG-RED")
        assert red["disabled"] and red["after_click"]["disabled"]
        assert len(states["p1_1_0_0_title"]["labels"]) == 2
        assert states["p1_1_0_0_qualified"]["selected"].endswith("SO-101-EU")
        for key, label in (
            ("p2_1_pending", "Sold out"),
            ("p2_1_zh", "缺货"),
            ("p2_1_en", "Sold out"),
        ):
            s = states[key]
            assert s["text"] == "TEA-1" and s["selected"].endswith("tea-1")
            assert s["disabled"] and s["pending"] and s["visible"]
            assert len(s["labels"]) == 1 and s["labels"][0].startswith("TEA-1 / 81 ")
            assert label in s["labels"][0]
        failed += sum(v is False for v in old["checks"].values())
        passed += len(checks)
    return {
        "regressions_failed_before_passed_after": len(tests),
        "prior_failed_assertions": sum(row["failed_assertions"] for row in tests),
        "chrome_prior_failed_assertions": failed,
        "chrome_current_passed_assertions_per_browser": passed,
        "browser_versions": [after["chrome"], second["chrome"]],
    }


def round_five():
    """Re-run the published case reconstruction with no network and compare saved browser actions."""
    from unittest.mock import patch

    sys.path.insert(0, str(ROOT / "tests"))
    try:
        from round5_cases import GROUPS, focus, mutations
        from test_round5 import decisions, scalars
    finally:
        sys.path.pop(0)

    ledger = load("round5-regressions.json")
    latest = load("round6-regressions.json")
    assert ledger["wheel_sha256"] == latest["baseline"]["proof/" + WHEEL.name]
    assert ledger["historical_ledger_sha256"] == sha(PROOF / "round4-regressions.json")
    assert set(ledger["inputs"]) == {
        "tests/" + name + ".py" for name in ("test_round5", "round5_cases", "chrome_round5")
    }
    for name, digest in {**ledger["inputs"], **ledger["runtime"]}.items():
        check_history(name, digest)
    for name, change in ledger["revised_tests"].items():
        check_history(name, change["before"])
    names = re.findall(
        r"^    def (test_\w+)\(self\):", (ROOT / "tests/test_round5.py").read_text(), re.MULTILINE
    )
    assert ledger["groups"] == GROUPS and sum(GROUPS.values()) == 5983
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Offline verification")),
        patch("socket.getaddrinfo", side_effect=AssertionError("Offline verification")),
        patch("agent_storefront.transport.time.sleep"),
    ):
        result = {
            "focus": decisions(focus),
            "mutations": decisions(mutations),
            "scalars": scalars(),
        }
    for name in ("focus", "mutations"):
        assert result[name]["failures"] == result[name]["unexpected_offers"] == 0
    assert result["mutations"]["cases"] == sum(GROUPS.values())
    assert result["scalars"]["count"] == 1112064
    assert result["scalars"]["changed"] == 26 and not result["scalars"]["wrong"]
    failed = {}
    for version in ("311", "314"):
        prior, current = (ledger[phase][version] for phase in ("before", "after"))
        for row in (prior, current):
            assert Counter(t["test"] for t in row["tests"]) == Counter(names)
            assert not any(t["errors"] for t in row["tests"])
        failed[version] = sum(t["failures"] for t in prior["tests"])
        assert failed[version] > 0 and prior["outcomes"]["scalars"]["wrong"]
        assert not any(t["failures"] for t in current["tests"])
        assert current["outcomes"] == result
        assert current["nested"] == {
            "id": "81",
            "sku": "LARGE",
            "available": False,
            "in_stock_count": 0,
        }
        # Verbatim critic replay uses one isolated stocked accessory and an ASCII control.
        assert len(prior["critic"]) == len(current["critic"]) == 8
        for n, output in enumerate(current["critic"]):
            if n in (2, 3, 5, 6):
                assert "/cart/80:1" in prior["critic"][n]
            if n in (1, 7):
                assert "/cart/80:1" in output and "('80'," in output
            else:
                assert output.endswith("None []")
        assert all("incomplete" in current["critic"][i] for i in (5, 6))
    before = ledger["chrome_before"]
    assert before["sha256"] == ledger["baseline"]["studio-v1.html"]
    replay = latest["replays"]["round5"]
    primary, other = load("round5-chrome.json"), replay["second_browser"]
    assert primary["chrome"] == load("browser-checks.json")["chrome"] != other["chrome"]
    assert primary["sha256"] == other["sha256"] == sha(ROOT / "studio-v1.html")
    for browser in (before, primary, other):
        assert [r["viewport"] for r in browser["runs"]] == [[1440, 940], [390, 844], [320, 568]]
        assert all(not r["external_requests"] and not r["console_errors"] for r in browser["runs"])
    for old in before["runs"]:
        assert old["scalars"]["wrong"] and old["focus"]["failures"]
        assert all(
            not old["checks"][k]
            for k in (
                "overlap_0_0",
                "overlap_2_0",
                "overlap_3_0",
                "sold_0_0",
                "bom_0_0_0",
                "raw_4_insert",
                "raw_5_insert",
                "raw_6_insert",
                "conflict",
                "unicode_0_0",
            )
        )
    for browser in (primary, other):
        for old, row in zip(before["runs"], browser["runs"], strict=True):
            assert old["checks"].keys() == row["checks"].keys()
            assert all(v is True for v in row["checks"].values())
            assert row["scalars"] == result["scalars"]
            for key in ("focus", "mutations"):
                assert not row[key]["failures"]
                assert row[key]["cases"] == result[key]["cases"]
                assert row[key]["sha256"] == result[key]["sha256"]
            states = row["observed"]
            for key in ("overlap_0_0", "overlap_2_0", "overlap_3_0", "sold_0_0"):
                state = states[key]
                assert state["selected"] == "70" and state["disabled"] and not state["qualified"]
                assert state["choices"] == (1 if key == "sold_0_0" else 2)
            for key in ("sold_direct_0", "bom_0_0_0"):
                assert states[key]["selected"] == "81" and states[key]["disabled"]
            for state in (states[f"raw_{n}_insert"] for n in range(10)):
                assert state["selected"] == "70" and state["disabled"] and state["alert"]
    captures = replay["captures"]
    assert captures["html_sha256"] == primary["sha256"] and captures["chrome"] == primary["chrome"]
    folder = PROOF / "round5"
    assert set(captures["states"]) == {p.name for p in folder.glob("*.png")}
    for name, event in captures["states"].items():
        image = folder / name
        assert sha(image) == event["sha256"]
        assert list(struct.unpack(">II", image.read_bytes()[16:24])) == event["viewport"]
        assert event["receipt_disabled"] and event["after_enter"] == "70"
        assert not event["console_errors"] and not event["http_requests"]
    return {
        "tests": len(names),
        "prior_failed_assertions": failed,
        "reconstructed_mutations": result["mutations"]["cases"],
        "focused_decisions": result["focus"]["cases"],
        "different_actions": 0,
        "unexpected_offers": 0,
        "ascii_fold": result["scalars"],
        "browser_versions": [primary["chrome"], other["chrome"]],
        "checks_per_browser": sum(len(row["checks"]) for row in primary["runs"]),
        "prior_failed_checks": sum(
            sum(not x for x in r["checks"].values()) for r in before["runs"]
        ),
        "targeted_screenshots": len(captures["states"]),
    }


def round_six():
    """Replay imported choices, quotes and mounted negative controls with both browsers' evidence."""
    from unittest.mock import patch

    sys.path.insert(0, str(ROOT / "tests"))
    try:
        from round6_cases import FORMATS, cases, variations
        from test_round4 import fingerprint as digest
        from test_round5 import decisions as mounted
        from test_round6 import decisions, scalar_fields
    finally:
        sys.path.pop(0)

    ledger = load("round6-regressions.json")
    assert ledger["wheel_sha256"] == sha(WHEEL)
    assert ledger["historical_ledger_sha256"] == sha(PROOF / "round5-regressions.json")
    assert set(ledger["inputs"]) == {
        "tests/" + name + ".py" for name in ("test_round6", "round6_cases", "chrome_round6")
    }
    for name, expected in {**ledger["inputs"], **ledger["runtime"]}.items():
        assert sha(ROOT / name) == expected
    for group in ("revised_tests", "revised_runtime"):
        for name, diff in ledger[group].items():
            check_history(name, diff["before"])
    tests = re.findall(
        r"^    def (test_\w+)\(self\):", (ROOT / "tests/test_round6.py").read_text(), re.MULTILINE
    )
    rows = list(cases())
    expected = {c.key: c.expected for c in rows}
    native = {c.key: c.expected for c in rows if c.native}
    assert len(expected) == len(rows) == 870 and len(native) == 86
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Offline verification")),
        patch("socket.getaddrinfo", side_effect=AssertionError("Offline verification")),
        patch("agent_storefront.transport.time.sleep"),
    ):
        assert decisions() == expected
        pairs = mounted(variations)
        assert scalar_fields() == 1112064
    assert pairs["cases"] == 1152 and pairs["unexpected_offers"] == pairs["failures"] == 0
    prior = {}
    for v in ("311", "314"):
        before, after = ledger["before"][v], ledger["after"][v]
        for row in (before, after):
            assert row["tests"].keys() == set(tests)
            assert not row["errors"]
        assert not any(after["tests"].values()) and after["pairs"] == pairs
        assert after["matrix"] == {"count": len(rows), "failed": [], "sha256": digest(expected)}
        assert {"a_major_decimal", "a_compiled_sku_2", "a_flat_zero"} <= set(
            before["matrix"]["failed"]
        )
        prior[v] = sum(before["tests"].values())
        assert prior[v] > 0 and before["pairs"]["unexpected_offers"] > 0
        assert len(after["critic"]) == 2 and all(
            "/cart/80:1" in line and "[('80', '10.00', 'USD')]" in line for line in after["critic"]
        )

    old = ledger["chrome_before"]
    primary, other = load("round6-chrome.json"), ledger["second_browser"]
    assert old["sha256"] == ledger["baseline"]["studio-v1.html"] != primary["sha256"]
    assert old["chrome"] == primary["chrome"] == load("browser-checks.json")["chrome"]
    assert primary["chrome"] != other["chrome"]
    assert primary["sha256"] == other["sha256"] == sha(ROOT / "studio-v1.html")
    for browser in (old, primary, other):
        assert [r["viewport"] for r in browser["runs"]] == [[1440, 940], [390, 844], [320, 568]]
        for run in browser["runs"]:
            assert not run["console_errors"] and not run["http_requests"]
            assert run["matrix"] == len(expected) and run["native"].keys() == native.keys()
            amounts = run["receipt_downloads"]
            if browser is old:
                assert {
                    "a_flat_reject_variant_id_0",
                    "b_csv_in_stock_0",
                    "c_csv_option1_0_0",
                    "c_csv_title_1_0",
                } <= set(run["failed"])
                assert amounts["b_csv_in_stock_0"]["total_cents"] == 1983
                assert amounts["b_csv_requires_shipping_2"]["total_cents"] == 1083
                continue
            assert run["sha256"] == digest(expected) and run["native"] == native
            assert not run["failed"] and not run["native_failed"]
            assert run["scalars"] == {"count": 1112064, "failed_blocks": 0}
            assert not run["pairs"]["failures"] and run["pairs"]["sha256"] == pairs["sha256"]
            assert run["pairs"]["cases"] == pairs["cases"]
            assert amounts.keys() == {
                k for k, v in native.items() if k.startswith("b_") and v["stock"] is True
            }
            for fmt in FORMATS:
                for n, fee in ((2, 900), (8, 0)):
                    totals = amounts[f"b_{fmt}_requires_shipping_{n}"]
                    assert (totals["shipping_cents"], totals["total_cents"]) == (fee, 1083 + fee)
    return {
        "tests": len(tests),
        "prior_failed_assertions": prior,
        "formats": list(FORMATS),
        "shared_cases": len(rows),
        "decisions_sha256": digest(expected),
        "pairs": pairs,
        "scalars_per_field": 1112064,
        "browsers": [primary["chrome"], other["chrome"]],
        "file_imports_per_browser": sum(len(row["native"]) for row in primary["runs"]),
        "receipt_downloads_per_browser": sum(
            len(row["receipt_downloads"]) for row in primary["runs"]
        ),
        "browser_mismatches": 0,
    }


def commerce_index():
    index = json.loads((ROOT / "index-2027-01.json").read_bytes())
    rows = index["brands"]
    assert {r["domain"] for r in rows} and len(rows) == 50
    assert build(json.loads(json.dumps(rows))) == index
    assert report(index, "index-2027-01.json") == (ROOT / "INDEX_2027_01.md").read_text(
        encoding="utf-8"
    )
    assert (ROOT / "index-2027-01.csv").read_bytes() == render_csv(index).encode()
    assert index == json.loads((ROOT / "src/agent_storefront/snapshot.json").read_bytes())
    samples = [part for b in rows for part in history(b)]
    receipts = [r for part in samples for r in part["receipts"].values()]
    original = load("receipt-integrity.json")
    assert (
        original["original_evidence_sha256"]
        == original["rebuilt_evidence_sha256"]
        == fingerprint(rows)
    )
    assert original["samples"] == len(samples)
    assert original["receipts"] == len(receipts) and original["stage_1_merchant_requests"] == 0
    assert original["body_digests"] == sum(bool(r["sha256"]) for r in receipts)
    codes = Counter(str(r["http_status"] or "no_http_response") for r in receipts)
    assert original["status_counts"] == codes
    for status, code in [("restricted", 403), ("rate-limited", 429)]:
        subset = [r for r in rows if r["status"] == status]
        assert len(subset) == codes[str(code)]
        assert all(
            r["status_http_code"] == r["receipts"][r["status_endpoint"]]["http_status"] == code
            for r in subset
        )
        assert all(r["score"] is r["rank"] is None for r in subset)
    for r in samples:
        if r["ucp_http_code"] in (404, 410):
            assert r["ucp_status"] == f"HTTP {r['ucp_http_code']} at /.well-known/ucp"
        if r["ucp_status"] == "detected":
            assert r["ucp_http_code"] == 200
        if "ucp" not in r["receipts"]:
            assert r["ucp_status"] == "unobserved"
    assert any(
        b["status_http_code"] == 429
        and b["status_endpoint"] == "product_page"
        and b["ucp_status"] == "detected"
        for b in rows
    )
    return {
        **index["summary"],
        "observations_including_prior": len(receipts),
        "ucp_responses": dict(Counter(r["ucp_status"] for r in rows)),
        "fingerprint_sha256": fingerprint(rows),
        "response_hashes": sum(r["sha256"] is not None for r in receipts),
    }


def patch():
    real, past = load("audit.json"), load("patch-verification.json")
    assert real["ucp_status"] == "HTTP 404 at /.well-known/ucp"
    assert real["ucp_http_code"] == real["receipts"]["ucp"]["http_status"] == 404
    assert real["score"] == sum(real["dimensions"].values())
    assert set(real["patch"]["files"]) == set(past["observed_files_sha256"])
    assert past["bridge"]["status"] == "200 OK" and past["bridge"]["products"] > 0
    assert past["bridge"]["domain"] == real["domain"]
    checks = load("patch-offline.json")
    assert checks["schemas"] == past["schemas"]
    assert checks["bridge"]["origin"] == "https://your-store.example.com/"
    assert "synthetic catalog" in checks["bridge"]["mode"]
    assert set(checks["files_sha256"]) == {
        f.relative_to(PROOF / "merchant-patch").as_posix()
        for f in (PROOF / "merchant-patch").rglob("*")
        if f.is_file()
    }
    for name, expected in checks["files_sha256"].items():
        assert sha(PROOF / "merchant-patch" / name) == expected
    bridge = checks["bridge"]
    assert bridge["status"] == "200 OK" and bridge["products"] > 0
    return {
        "example_files": len(checks["files_sha256"]),
        "schema_pins": len(checks["schemas"]),
        "validated": checks["validated"],
        "bridge_http": bridge["status"],
    }


def check_wheel(path):
    """Verify a fresh local build independently of the archived browser and network ledger."""
    pkg = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    meta = json.loads((ROOT / "server.json").read_bytes())
    assert __version__ == pkg["version"] == meta["version"] == meta["packages"][0]["version"]
    assert path.name == f"agent_storefront-{__version__}-py3-none-any.whl"
    assert pkg["name"] == meta["packages"][0]["identifier"] == "agent-storefront"
    assert not pkg.get("dependencies")
    assert meta["packages"][0]["packageArguments"][1]["default"] == "https://your-store.example.com"
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        assert len(z.namelist()) == len(set(z.namelist()))
        record_path = f"agent_storefront-{__version__}.dist-info/RECORD"
        records = list(csv.reader(io.StringIO(z.read(record_path).decode("utf-8"))))
        assert Counter(r[0] for r in records) == Counter(z.namelist())
        for name, digest, size in records:
            if name == record_path:
                assert not digest and not size
                continue
            payload = z.read(name)
            encoded = (
                base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
            )
            assert digest == "sha256=" + encoded and int(size) == len(payload)
        src = ROOT / "src"
        for file in (src / "agent_storefront").iterdir():
            if file.is_file() and not file.name.startswith("."):
                assert file.read_bytes() == z.read(file.relative_to(src).as_posix()), file.name
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            assert (
                z.read(f"agent_storefront-{__version__}.dist-info/licenses/{name}")
                == (ROOT / name).read_bytes()
            )
        raw = z.read(f"agent_storefront-{__version__}.dist-info/METADATA")
        headers = message_from_bytes(raw)
        assert headers["Name"] == pkg["name"] and headers["Version"] == __version__
        assert headers["Requires-Python"] == pkg["requires-python"]
        assert not headers.get_all("Requires-Dist")
        md = raw.decode()
        assert "License-File: THIRD_PARTY_NOTICES.md" in md
        assert "Requires-Dist:" not in md and "<!-- mcp-name: " + meta["name"] + " -->" in md
        assert (ROOT / pkg["readme"]).read_text(encoding="utf-8").strip() in md
        assert "proof/" not in md and "uvx --from ." not in md
        assert "https://github.com/roamloop/agent-storefront" in md
        assert not any("/proof/" in n or n.startswith("proof/") for n in z.namelist())
    return {
        "name": path.name,
        "bytes": path.stat().st_size,
        "sha256": sha(path),
        "record_entries": len(records),
        "runtime_dependencies": headers.get_all("Requires-Dist", []),
    }


def wheel():
    assert list(ROOT.rglob("*.whl")) == [WHEEL]
    checked = check_wheel(WHEEL)
    saved = load("package-checks.json")
    assert saved["build"]["wheel_sha256"] == sha(WHEEL)
    assert saved["build"]["wheel_bytes"] == WHEEL.stat().st_size
    assert saved["build"]["wheel_record_entries_checked"] == checked["record_entries"]
    assert saved["build"]["second_wheel_sha256"] == sha(WHEEL)
    assert saved["offline_uvx_demo"]["tools"] == 8
    assert saved["studio_sha256"] == sha(ROOT / "studio-v1.html")
    assert saved["all_package_assets_match"] and saved["pip_check"] == "ok"
    assert saved["index_offline_rebuild"] == "identical"
    assert saved["cli"] == "agent-storefront " + __version__
    runs = saved["unittests"]
    assert set(runs) == {
        f"{kind}_{v}" for kind in ("source", "wheel", "sdist") for v in ("311", "314")
    }
    for key, run in runs.items():
        assert run["result"] == "OK" and run["installed"] == key.startswith("wheel_")
        assert run["python"].startswith("Python 3." + key[-2:] + ".")
    (total,) = {r["tests"] for r in runs.values()}
    log = (PROOF / "unittest.txt").read_text()
    assert len(re.findall(r" \.\.\. ok$", log, re.MULTILINE)) == total
    assert re.search(rf"Ran {total} tests in .*?\n\nOK\n", log)
    assert {s["source"] for s in saved["sandbox"]} == {"demo", "catalog.csv"}
    assert all(s["tool_count"] == 8 and s["standalone_export"] for s in saved["sandbox"])
    return {
        "name": WHEEL.name,
        "bytes": WHEEL.stat().st_size,
        "sha256": sha(WHEEL),
        "tests_per_run": total,
        "runs": len(runs),
    }


def notices():
    """Match every release and license in the development inventory to the distributed notice."""
    notes = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    inventory = load("dev-dependencies.json")["packages"]
    entries = set()
    direct = set()
    for package in inventory:
        name, version, license_id = (package[k] for k in ("name", "version", "license"))
        assert name not in entries and re.fullmatch(r"[0-9a-f]{64}", package["metadata_sha256"])
        entries.add(name)
        if package["role"] not in ("Transitive", "Environment installer"):
            direct.add(f"{name}=={version}")
        link = f"[{name}](https://pypi.org/project/{name}/{version}/)"
        assert f"| {link} | {version} | {license_id} |" in notes
    lines = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()
    assert {line for line in lines if line and not line.startswith("#")} == direct
    return {
        "runtime_dependencies": 0,
        "dev_tools": len(direct),
        "resolved_distributions": len(entries),
    }


def mounted_replay():
    test = load("fixture-mcp.json")
    assert test["merchant_requests"] == 0 and test["version"] == __version__
    shopify, woo = test["runs"]
    assert (shopify["platform"], woo["platform"]) == ("shopify", "woo")
    assert set(shopify["methods"]) == set(SCHEMAS)
    assert set(woo["methods"]) == set(SCHEMAS) - {"store_compare"}
    assert shopify["ucp_status"] == "detected"
    assert woo["ucp_status"] == "HTTP 404 at /.well-known/ucp"
    assert not any(r["order_created"] or r["opened"] for r in test["runs"])
    return {"sdk": test["sdk"], "tools": len(shopify["methods"]), "merchant_requests": 0}


def compatibility():
    acp = load("legacy-acp.json")
    assert acp["strictly_local"] and [r["code"] for r in acp["calls"]] == [201, 200, 200, 200]
    assert acp["calls"][-1]["status"] == "canceled"
    ucp = load("legacy-ucp.json")
    assert (
        ucp["schemas"] == json.loads((ROOT / "tests/ucp-2026-08-25.json").read_bytes())["schemas"]
    )
    rpc = load("legacy-mcp.json")
    assert rpc["store"] == __version__
    assert {r["transport"] for r in rpc["tests"]} == {"stdio", "streamable-http"}
    for r in rpc["tests"]:
        assert (
            r["tools"] == 8
            and r["query"] == "EU/UK"
            and r["sku"] == "so101-12v-eu"
            and r["total_minor_units"] == 51892
            and r["protocol"] == "2025-11-25"
            and not r["charge"]
            and r["retry_rejected"]
            and r["wrong_total_rejected"]
        )
    package = load("standalone.json")
    assert package["version"] == "agent-storefront " + __version__
    assert package["chrome"] == load("browser-checks.json")["chrome"]
    for name, catalog in (
        ("demo.html", BUILTIN_DEMO_CATALOG),
        ("tea.html", load_catalog_file(ROOT / "tests/multilingual.csv")),
    ):
        assert (
            hashlib.sha256(render_studio(catalog).encode()).hexdigest()
            == package["standalone_sha256"][name]
        )
    assert [r["viewport"] for r in package["runs"]] == [[1440, 940], [390, 844], [320, 568]]
    for r in package["runs"]:
        assert (
            not r["issues"]
            and r["pending_language_switch"]
            and r["partial_color_requires_choice"]
            and r["invalid_currency_edit_refused"]
            and r["sold_out_and_unknown_refused"]
        )
        assert (r["demo_usd_cents"], r["digital_eur_cents"]) == (51892, 1028)
        assert (r["tea_cny_fen"], r["edited_cny_fen"]) == (27721, 27828)
        assert (r["zip_products"], r["zip_variants"]) == (4, 6)
    classic = load("legacy-layout.json")["runs"]
    assert all(not r["external_requests"] for r in classic)
    views = [v for r in classic for v in r["views"].values()]
    assert all(not v["bad"] and not v["horizontal"] for v in views)
    flow = load("legacy-csv.json")
    assert flow["matched_all_components"] and flow["refused_out_of_stock"]
    assert not any(flow[k] for k in ("charged", "external_http_requests", "private_column_in_zip"))
    checkout = load("legacy-chrome.json")
    assert checkout["combinations"] == checkout["quote_totals_checked_with_service"]
    assert not checkout["charged"] and not checkout["external_requests"]
    return {
        "acp_calls": len(acp["calls"]),
        "ucp_checks": ucp["checks"],
        "mcp_transports": [r["transport"] for r in rpc["tests"]],
        "standalone_receipt_downloads": len(package["runs"]) * 4,
        "classic_views": len(views),
        "quote_combinations": checkout["combinations"],
    }


def main():
    assert __debug__, "Run with Python assertions enabled"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wheel", type=Path, help="Check only the specified local wheel and source"
    )
    args = parser.parse_args()
    if args.wheel:
        print(json.dumps(check_wheel(args.wheel), indent=2))
        return
    if not WHEEL.is_file() or not (PROOF / "terminal-mount.json").is_file():
        raise SystemExit(
            "Full evidence checks require the local handoff with proof/ and its wheel. "
            "For a source archive, run python -m unittest discover -s tests with PYTHONPATH=src."
        )
    tty = load("terminal-mount.json")
    assert tty["stdout_bytes"] == tty["exit_code"] == 0 and tty["sku_lines"] == 3
    assert tty["ready"] and tty["stock_shown"] and "command" not in tty and "stderr" not in tty
    assert_minimized(tty)
    handoff = f"https://{tty['store']}/{tty['path_type']}/{tty['variant_id_sha256']}:1"
    verify_handoff(handoff, tty)
    for file, receipt in load("archive.json")["files"].items():
        assert re.fullmatch("[0-9a-f]{64}", receipt["source_sha256"])
        assert sha(PROOF / file) == receipt["current_sha256"]
        if file.startswith(("terminal-", "mcp-")):
            assert re.fullmatch("[0-9a-f]{64}", receipt["stage_1_sha256"])
            assert receipt["original_handoff_digest_verified_before_minimization"]
    result = {
        "version": __version__,
        "wheel": wheel(),
        "index": commerce_index(),
        "browser": screens(),
        "stage_2": remediation(),
        "round_2": round_two(),
        "round_3": round_three(),
        "round_4": round_four(),
        "round_5": round_five(),
        "round_6": round_six(),
        "archived_live_sessions": [
            session("mcp-shopify.json", "Shopify"),
            session("mcp-woocommerce.json", "WooCommerce"),
        ],
        "merchant_patch": patch(),
        "classic_sandbox": compatibility(),
        "license_inventory": notices(),
        "offline_mcp_replay": mounted_replay(),
        "terminal_ms": tty["through_sample_ms"],
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
