"""Rebuild the dated public scorecard offline, or explicitly measure a new cohort."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import statistics
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_storefront import USER_AGENT
from agent_storefront.audit import DIMENSIONS, WEIGHTS, audit_url
from agent_storefront.observations import (
    ACCESS_RESULTS,
    UCP_PATH,
    access_result,
    annotate,
    describe_status,
    describe_ucp,
    document_result,
    receipt_outcome,
    status_receipt,
)
from agent_storefront.shop import VERSIONS
from agent_storefront.transport import split_store

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "scripts/brands.json"
OBSERVATIONS = {
    "robots",
    "ucp",
    "acp",
    "mcp_index",
    "llms",
    "home",
    "product_page",
    "policy_mcp",
    "ucp_mcp",
    *("graphql_" + version for version in VERSIONS),
    "graphql_2026-01",  # Historical receipt labels remain intact.
    "graphql_2025-10",
    "products_json",
    "woo",
    "woo_variations",
}


CSV_FIELDS = [
    "rank",
    "brand",
    "domain",
    "platform",
    "score",
    "status",
    "status_http_code",
    "status_endpoint",
    "ucp_status",
    "ucp_http_code",
    "observed_utc",
    *DIMENSIONS,
]


def render_csv(index):
    """The browser exports the same columns and line endings, including the original ranks."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_FIELDS)
    for row in index["brands"]:
        writer.writerow([row[k] if k in row else row["dimensions"][k] for k in CSV_FIELDS])
    return buf.getvalue()


def history(row):
    while row:
        yield row
        row = row.get("prior")


def fingerprint(rows):
    """Hash sampling identities, all scores and every HTTP code, timestamp and response hash."""
    details = []
    for row in rows:
        fixed = {
            k: row[k]
            for k in (
                "brand",
                "rank",
                "platform",
                "catalog_adapter",
                "score",
                "confirmed_points",
                "checks",
                "dimensions",
                "input_sha256",
            )
        }
        fixed["sessions"] = []
        for sample in history(row):
            fixed["sessions"].append(
                {
                    "domain": sample["domain"],
                    "started_utc": sample["started_utc"],
                    "observed_utc": sample["observed_utc"],
                    "receipts": [
                        [name, r["http_status"], r["utc"], r["sha256"]]
                        for name, r in sample["receipts"].items()
                    ],
                }
            )
        details.append(fixed)
    encoded = json.dumps(
        details, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def validate_records(r, prior=False):
    expected = {
        "domain",
        "started_utc",
        "observed_utc",
        "receipts",
        "status",
        "ucp_status",
        "ucp_http_code",
        "status_endpoint",
        "status_http_code",
        "prior",
    }
    if not prior:
        expected.update(
            {
                "rank",
                "brand",
                "platform",
                "score",
                "confirmed_points",
                "dimensions",
                "checks",
                "catalog_adapter",
                "input_sha256",
            }
        )
    assert set(r) <= expected
    assert split_store(r["domain"])[0] == "https://" + r["domain"]
    assert (
        r["receipts"]
        and next(iter(r["receipts"])) == "robots"
        and set(r["receipts"]) <= OBSERVATIONS
    )
    stop = False
    for d in r["receipts"].values():
        assert not stop, "A request was recorded after a refusal"
        assert set(d) == {"utc", "sha256", "outcome", "http_status"}
        assert d["utc"].endswith("Z") and datetime.fromisoformat(d["utc"])
        assert r["started_utc"] <= d["utc"] <= r["observed_utc"]
        assert d["sha256"] is None or re.fullmatch("[a-f0-9]{64}", d["sha256"])
        code = d["http_status"]
        outcome = d["outcome"]
        assert code is None or (type(code) is int and 100 <= code <= 599)
        assert outcome == receipt_outcome(code, outcome)
        if outcome == "ok":
            assert code == 200
        if outcome.startswith("HTTP "):
            assert code in (404, 410) and outcome == f"HTTP {code}"
        if outcome in ACCESS_RESULTS:
            assert r["status"] == outcome
            if access_result(code):
                assert outcome == access_result(code)
            stop = True
        if (code or 0) >= 500 or outcome in ("timeout", "unavailable"):
            assert r["status"] == "unavailable"
            stop = True
    label, event = status_receipt(r)
    assert r["status_endpoint"] == label
    assert r["status_http_code"] == (event["http_status"] if event else None)
    if r["status"] in (
        *ACCESS_RESULTS,
        "unavailable",
        "redirect",
        "robots-unconfirmed",
        "crawl-delay",
        "robots-restricted",
    ):
        assert event is not None
    else:
        assert r["status"] in ("measured", "partial")
    ucp = r["receipts"].get("ucp")
    assert r["ucp_http_code"] == (ucp["http_status"] if ucp else None)
    if ucp:
        assert r["ucp_status"] == document_result(
            ucp["http_status"], UCP_PATH, ucp["outcome"], r["ucp_status"] == "detected"
        )
        if not prior:
            assert (r["ucp_status"] == "detected") == bool(r["checks"]["protocol"]["ucp"])
    else:
        assert r["ucp_status"] == "unobserved"
    if "prior" in r:
        assert r["prior"]["status"] not in (*ACCESS_RESULTS, "measured")
        assert r["prior"]["observed_utc"] <= r["started_utc"]
        validate_records(r["prior"], True)


def build(rows, targets=None):
    if targets is None:
        # This manifest supplies identities for dated receipts only.
        targets = {k: "https://" + v for k, v in json.loads(ARCHIVE.read_bytes()).items()}
    assert len(rows) == len(targets) == len({r["domain"] for r in rows})
    assert {r["brand"] for r in rows} == set(targets)
    for r in rows:
        annotate(r)
        validate_records(r)
        url = targets[r["brand"]]
        assert split_store(url)[0] == "https://" + r["domain"]
        fingerprint = hashlib.sha256(url.encode()).hexdigest()
        assert r.setdefault("input_sha256", fingerprint) == fingerprint
        assert url.startswith("https://") and not set("?#").intersection(url)
        assert set(r["checks"]) == set(r["dimensions"]) == set(DIMENSIONS)
        for k, (_, maximum) in DIMENSIONS.items():
            assert set(r["checks"][k]) == set(WEIGHTS[k])
            assert all(0 <= n <= WEIGHTS[k][name] for name, n in r["checks"][k].items())
            assert sum(r["checks"][k].values()) == r["dimensions"][k] <= maximum
        assert r["confirmed_points"] == sum(r["dimensions"].values())
        assert r["score"] == (r["confirmed_points"] if r["status"] == "measured" else None)
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), r["brand"].casefold()))
    scores = [r["score"] for r in rows if r["score"] is not None]
    for r in rows:
        r["rank"] = scores.index(r["score"]) + 1 if r["score"] is not None else None
    statuses = Counter(r["status"] for r in rows)
    return {
        "title": "Agentic commerce observations · selected stores",
        "version": 1,
        "last_observation_utc": max(r["observed_utc"] for r in rows),
        "user_agent": USER_AGENT,
        "scoring": WEIGHTS,
        "csv_fields": CSV_FIELDS,
        "summary": {
            "brands": len(rows),
            "ranked": len(scores),
            "median_score": statistics.median(scores) if scores else None,
            "statuses": dict(sorted(statuses.items())),
            "ucp_detected": sum(r["ucp_status"] == "detected" for r in rows),
            "ucp_unranked": sum(r["ucp_status"] == "detected" and r["rank"] is None for r in rows),
            "links_opened": 0,
            "direct_links": sum(bool(r["dimensions"]["handoff"]) for r in rows),
        },
        "brands": rows,
    }


def report(index, filename, *, output_dir=ROOT):
    s = index["summary"]
    platforms = Counter(r["platform"] for r in index["brands"] if r["rank"] is not None)
    mix = ", ".join(f"{n} {name}" for name, n in platforms.most_common())
    platform_note = f"Ranked samples used {mix}." if mix else "No samples were ranked."
    store = "store" if s["brands"] == 1 else "stores"
    ranked = "store" if s["ranked"] == 1 else "stores"
    links = "link" if s["direct_links"] == 1 else "links"
    references = [
        ("Open the local explorer", "studio-v1.html"),
        ("UTC and SHA-256 receipts", filename),
        ("CSV", filename[:-5] + ".csv"),
    ]
    artifacts = " · ".join(
        f"[{label}]({name})" for label, name in references if (output_dir / name).is_file()
    )
    median = (
        f"The median of {s['ranked']} ranked {ranked} was **{s['median_score']:g}/100**."
        if s["median_score"] is not None
        else "No store could be ranked in this sample."
    )
    history = (
        "This sample used the listed storefront or product URLs. Each host was checked independently. "
        "Reads were sequential per host with at least two seconds between responses and the next request."
    )
    if index["last_observation_utc"] == "2027-01-01T03:18:36Z":
        history = (
            "The January field run began with storefront origins. Four early samples included an additional product-page read. "
            "After product-page rate limits, automatic product-link traversal stopped. Samples ending in HTTP 403 or 429 remain unranked. "
            "For accessible stores with no catalog on the homepage, explicitly selected public product URLs supplied additional Schema.org evidence. "
            "Canonical hosts from reviewed redirects were checked separately, starting with their own robots rules. Prior observations stay in the JSON. "
            "The first four stores had a minimum one-second delay between reads. Later audits used two seconds or longer."
        )
    lines = [
        f"# Agentic commerce observations · {index['last_observation_utc'][:10]}",
        "",
        f"**{s['brands']} selected {store} · {s['ranked']} ranked · {s['direct_links']} {links} built · {s['links_opened']} opened**",
        "",
        (
            (
                f"{s['ucp_unranked']} of {s['ucp_detected']} detected UCP profiles belonged to unranked samples. "
                if s["ucp_detected"]
                else "No UCP profile was detected in this sample. "
            )
            + f"{median} A declared interface can require a profile. A constructed link gives no evidence of a completed checkout."
        ),
        "",
        artifacts,
        "",
        (
            "> **Independent observation.** This project is not affiliated with, sponsored by, or endorsed by any listed merchant or platform. "
            "All company names, product names and trademarks belong to their respective owners and are used solely for nominative factual identification."
        ),
        ">",
        (
            "> HTTP statuses reflect a single UTC snapshot of rate-limited, read-only public endpoint requests with `User-Agent: AgentStorefront/1.0`. "
            "No checkout or payment actions were performed. **Corrections and opt-out.** Merchants may request a re-check, correction or removal from this snapshot. "
            "Contact [yorukagari@proton.me](mailto:yorukagari@proton.me)."
        ),
        "",
        "## Leaderboard",
        "",
        (
            "Equal totals share a rank. The platform is the adapter that returned the sample. "
            "The six [component scores](#reading-the-six-dimensions) are protocol, catalog, robots, schema, policy and handoff, in that order."
        ),
        "",
        "| Rank | Store | Platform | Score | UCP path | Component scores |",
        "|---:|---|---|---:|---|---|",
    ]
    for r in index["brands"]:
        if r["rank"] is not None:
            fields = " · ".join(str(r["dimensions"][k]) for k in DIMENSIONS)
            lines.append(
                f"| {r['rank']} | {r['brand']} | {r['platform']} | **{r['score']}** | {describe_ucp(r)} | {fields} |"
            )
    lines.extend(
        [
            "",
            "## Unranked observations",
            "",
            (
                "Access limits, redirects, timeouts and incomplete samples carry no numeric rank. "
                "Each code refers only to the named path. A later status does not erase a prior observation."
            ),
            "",
            "| Store | Domain | Sample status | UCP path | UTC |",
            "|---|---|---|---|---|",
        ]
    )
    for r in index["brands"]:
        if r["rank"] is None:
            status = describe_status(r)
            lines.append(
                f"| {r['brand']} | {r['domain']} | {status} | {describe_ucp(r)} | {r['observed_utc']} |"
            )
    lines += [
        "",
        "## Reading the six dimensions",
        "",
        (
            "Points reflect positive evidence from one public sample. Unconfirmed checks add no points. "
            "Only stores with a measured catalog and no terminal access failure are ranked."
        ),
        "",
        "| Dimension | Evidence and points |",
        "|---|---|",
        "| Protocol discovery · declared · 25 | UCP shopping transport 10, ACP services 5, MCP declaration or tool list 7, readable llms.txt 3. |",
        "| Catalog · observed · 25 | Identified product 5. Each of variant ID, numeric price, ISO currency, known availability and SKU contributes four times its observed share of sampled variants, rounded down separately. |",
        "| AI bot access · observed rules · 15 | Five per agent whose robots rules allow the root and sampled catalog path. OAI-SearchBot, ClaudeBot and PerplexityBot are evaluated locally. Only AgentStorefront sends requests. |",
        "| Schema · observed · 15 | Named Product or ProductGroup 5, priced Offer with currency 4, substantive return policy 3, shipping details 3. Open Graph alone earns no JSON-LD points. |",
        "| Policy · declared or observed · 10 | A declared policy query, UCP ask tool or FAQ question and answer earns 10. Structured return or shipping facts alone earn 5. A link alone earns none. |",
        "| Handoff · constructed · 10 | Generated a supported checkout permalink for a priced, in-stock variant with currency and an observed ID. No checkout URL was opened. |",
        "",
        "## Collection notes",
        "",
        (
            f"{platform_note} The selected stores and pages cannot establish market share. "
            "Geography, availability, page choice, time and bot policies can change the result. A declared interface can require an agent profile. Prices, tax, payment and fulfillment remain with the merchant."
        ),
        "",
        history,
        "",
        (
            "Each receipt includes an endpoint label, UTC timestamp, HTTP status or transport outcome, and SHA-256 of the complete response bytes when available. "
            "A blank digest means no complete response was available. No product images, descriptions, raw pages or policy text are part of this dataset. "
            "The public endpoints are read-only. Within a collection session, reads stopped on HTTP 403, HTTP 429 or a challenge response."
        ),
        "",
        "The score describes what this client observed. It does not imply merchant endorsement or participation.",
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--input", type=Path, default=ROOT / "index-2027-01.json")
    group.add_argument(
        "--measure", action="store_true", help="Opt in to real public reads for a fresh sample"
    )
    parser.add_argument("--out", type=Path, default=ROOT)
    parser.add_argument(
        "--bundle", action="store_true", help="Refresh the package snapshot for the explorer"
    )
    parser.add_argument(
        "--targets",
        type=Path,
        help="JSON map of labels to authorized HTTPS URLs. Required for --measure.",
    )
    opts = parser.parse_args()
    targets = None
    if opts.measure or opts.targets is not None:
        sys.path.insert(0, str(ROOT / "scripts"))
        from targets import operator_targets

        targets = operator_targets(parser, opts.targets)
        if opts.bundle:
            parser.error("--bundle is reserved for the archived cohort")
    if opts.measure:
        if opts.out == ROOT or (opts.out.exists() and any(opts.out.iterdir())) or opts.bundle:
            parser.error("Use --out with a new, empty directory for a new live sample")

        def collect(entry):
            brand, raw = entry
            return {"brand": brand, **audit_url(raw, timeout=12)}

        with ThreadPoolExecutor(max_workers=3) as workers:
            rows = list(workers.map(collect, targets.items()))
    else:
        src = json.loads(opts.input.read_bytes())
        rows = src if isinstance(src, list) else src["brands"]
    index = build(rows, targets)
    period = index["last_observation_utc"][:7]
    filename = f"index-{period}.json"
    opts.out.mkdir(exist_ok=True, parents=True)
    (opts.out / filename).write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (opts.out / f"index-{period}.csv").write_text(render_csv(index), encoding="utf-8", newline="")
    (opts.out / ("INDEX_" + period.replace("-", "_") + ".md")).write_text(
        report(index, filename, output_dir=opts.out), encoding="utf-8"
    )
    if opts.bundle:
        # Preserve the same factual receipts in both exports and the offline application.
        # Sampling URLs are inputs to the collector only.
        (ROOT / "src/agent_storefront/snapshot.json").write_text(
            json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8"
        )
    print(json.dumps(index["summary"], indent=2))


if __name__ == "__main__":
    main()
