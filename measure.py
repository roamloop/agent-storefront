"""Reproduce the public shop document reads via the installed CLI, or check and render the saved run offline."""

import argparse
import concurrent.futures
import json
import subprocess
import sys
from pathlib import Path

ARCHIVED_ORDER = (
    "www.allbirds.com",
    "www.gymshark.com",
    "www.brooklinen.com",
    "www.glossier.com",
    "ruggable.com",
    "bombas.com",
)


def one(url):
    r = subprocess.run(
        ["agent-storefront", "scan", url, "--timeout", "10", "--summary"],
        timeout=135,
        check=False,
        capture_output=True,
        text=True,
    )
    domain = url.removeprefix("https://")
    if r.returncode:
        raise RuntimeError(f"{domain}: {r.stderr.splitlines()[-1][:128]}")
    doc = json.loads(r.stdout)
    doc.pop("base_url", None)
    print(
        domain,
        doc["robots"]["http_status"],
        [(key, v["http_status"], v["outcome"]) for key, v in doc["documents"].items()],
        "points",
        doc["confirmed_points"],
        "variants",
        doc["variants_found"],
        flush=True,
    )
    return doc


def get_all(out, targets):
    if out.exists():
        raise ValueError("Select a fresh output path for every network run.")
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        docs = list(pool.map(one, targets.values()))
    out.write_text(json.dumps(docs, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


ROOT = Path(__file__).resolve().parent
SAVED = ROOT / "src/agent_storefront/field.json"
REPORT = ROOT / "BENCHMARK_2026_12.md"


def render(docs):
    if [d["store_name"] for d in docs] != list(ARCHIVED_ORDER):
        raise ValueError("Shop order or denominator changed")
    rows = []
    for r in docs:
        details = r["documents"]
        points = sum(r["weights"][k] for k, signal in r["evidence"].items() if signal)
        if points != r["confirmed_points"] or "products" in r:
            raise ValueError("Unreconciled score or non-summary data")

        def cell(k, details=details):
            d = details.get(k, {})
            return d.get("http_status") or "—"

        status = r["robots"]["http_status"]
        columns = [
            status,
            *(cell(k) for k in ("ucp", "acp", "mcp_index", "llms", "products", "home")),
        ]
        if status != 200 and all(k == "—" for k in columns[1:]):
            points = "—"

        def line(v, r=r):
            return v if r["variants_found"] else "—"

        data = columns + [
            ", ".join(r["ucp_transports"]) or "—",
            line(r["variants_found"]),
            line(r["stock_and_price"]),
            points,
            f"{r['elapsed_ms'] / 1000:.2f}",
        ]
        shop = r["store_name"]
        rows.append(f"| {shop} | " + " | ".join(map(str, data)) + " |")

    def count(k):
        return sum(d["evidence"][k] for d in docs)

    n = sum(d["http_status"] is not None for r in docs for d in r["documents"].values())
    timed = sum(d["documents"]["ucp"]["http_status"] is not None for d in docs)
    totals = sum(d["variants_found"] for d in docs)
    priced = sum(d["priced_available_with_currency"] for d in docs)
    supported = [
        d["store_name"]
        for d in docs
        if "mcp" in d["ucp_transports"] and d["documents"]["mcp_index"]["http_status"] == 404
    ]
    return f"""# Where a shopping agent can find the catalog

**{len(supported)} shops advertised MCP in UCP even though the separate MCP index returned 404.** {", ".join(supported)}. Reading just the index would have missed these transport declarations. We did not invoke the services.

{len(docs)} named storefronts, {timed} UCP responses, {count("ucp")} matching UCP profiles, {count("llms")} matching text guides. The first five product rows per available feed exposed {totals} variant records. {priced} carried all three of an explicit supported currency, a usable price and an affirmative stock flag in that same feed. A storefront may disclose currency elsewhere.

| Store | Robots | UCP | ACP draft | MCP file | Text | Products | Home | UCP binding | Variants | Price + stock | Signals /100 | Wall s |
|---|---:|---:|---:|---:|---:|---:|---:|:---|---:|---:|---:|---:|
{chr(10).join(rows)}

This independent snapshot has no affiliation, sponsorship or endorsement from any named merchant or platform. Names and trademarks belong to their owners and identify the observations only. Request a re-check, correction or removal at [yorukagari@proton.me](mailto:yorukagari@proton.me).

## What the rows mean

Read on {min(d["scanned_at_utc"] for d in docs)[:10]} UTC. {len(docs)} robots responses and {n} other HTTP responses. The [receipts](src/agent_storefront/field.json) preserve paths, timestamps, status, media type, match result, successful response size and SHA-256. They omit product copy, cookies, query logs and response bodies. Web data change. The saved arithmetic is reproducible offline. Rechecking a body needs a new request.

- The [UCP profile](https://ucp.dev/2026-08-25/specification/overview/) lives at `/.well-known/ucp`. A positive read requires a dated UCP object with a recognizable shopping transport and HTTPS endpoint. The profile can itself declare MCP. [Shopify documents that route](https://shopify.dev/docs/agents/catalog/storefront-catalog).
- `/.well-known/acp.json` is a [discovery proposal](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/blob/main/rfcs/rfc.discovery.md). `/.well-known/mcp.json` is an optional local convention. An HTTP status applies to that exact document. A 404 does not establish that the merchant lacks checkout, MCP or an agent partnership.
- Text checks `/llms.txt` for a text or Markdown response with a title. Products requests `/products.json?limit=5`, falling back to the homepage for JSON-LD Product offers with an ID, unless stopped. Variant counts cover this small sample only. A catalog read is no guarantee of a shippable item.
- Signal weights retained for comparison are UCP 30, ACP draft 25, MCP binding or tool index 20, structured products 15, text guide 5 and any explicit stock plus price 5. The same document can contribute to two signals. This is a lower bound on observed document signals. It cannot rank merchants, estimate conversion, or establish compliance. A dash means unmeasured or inapplicable. No score is shown when all discovery reads were skipped.

## Reproduce

`python measure.py` verifies this archived report offline. To read your own shop, replace the reserved address in `agent-storefront scan https://your-store.example.com --timeout 10 --summary`. A maximum of three different shops are read in parallel. Within a shop, requests are sequential with at least one second in between. Robots restrictions are honored. No redirects, logins, payment attempts, merchant tool calls or retries after a restricted response, rate limit or challenge. Use your own authorized catalog for a transaction rehearsal.

## 给商家

先看 UCP 里的工具入口，再看商品条目能否给出币种和明确库存。本次 {len(supported)} 家店的独立文件返回 404，UCP 却已列出 MCP。Gymshark 的商品请求返回 403 后停止。Bombas 的 robots 请求返回 429，后续文档均未请求。Ruggable 首页虽返回 200，解析器未取到符合条件的报价。以上情况都不能据此判断商家有没有订单。

最有用的下一步是拿自家一条在售、一条缺货和一条状态缺失的真实 SKU，检查同一代理能否选对规格、报出完整总额并在库存无依据时保留待确认。样本品牌与本项目无合作关系。
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--live", metavar="NEW_FILE", type=Path)
    parser.add_argument(
        "--targets", type=Path, help="JSON map of labels to authorized HTTPS store origins"
    )
    options.add_argument("--write", action="store_true", help="Render the saved run only")
    args = parser.parse_args()
    if args.live:
        sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
        from targets import operator_targets

        get_all(args.live, operator_targets(parser, args.targets, origins_only=True))
    elif args.targets is not None:
        parser.error("--targets requires --live NEW_FILE")
    else:
        report = render(json.loads(SAVED.read_text(encoding="utf-8")))
        if args.write:
            REPORT.write_text(report, encoding="utf-8")
        if REPORT.read_text(encoding="utf-8") != report:
            raise SystemExit("Report differs from saved data")
        print("Saved run matches BENCHMARK_2026_12.md")
