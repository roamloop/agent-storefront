# Agent Storefront

<!-- mcp-name: io.github.roamloop/agent-storefront -->

[![Agent Storefront MCP server](https://glama.ai/mcp/servers/roamloop/agent-storefront/badges/score.svg)](https://glama.ai/mcp/servers/roamloop/agent-storefront)

**See which SKU your agent picks.** Open a CSV, choose a variant and get an itemized test receipt on this device.

**[Open the live Explorer](https://roamloop.github.io/storefront/) → Try a sample order → Get test receipt.** Works offline too — save [studio-v1.html](studio-v1.html) to open locally. No account, server or upload is needed. [中文快速开始](#中文快速开始)

Two EU/UK kits with Express and 10% off come to **USD 518.92**. Choose the US plug and the total changes to USD 509.18. Pick the sold-out servo pack and the receipt button stays disabled. No payment or shipment takes place.

![Sample order with EU/UK selected, US and sold-out alternatives, and a USD 518.92 test receipt](proof/desktop-sample-order-1440.png)

[Try your CSV](#work-with-a-csv) · [Connect an MCP client](#connect-an-mcp-client) · [50 store observations](#store-observations) · [Prepare your store](#prepare-your-store)

## Run the offline demo

Use Python 3.11 or newer. For this checkout, run `uvx --from . agent-storefront export-ui --source demo --out demo.html`. Once published, the [v1.0.1 release](https://github.com/roamloop/agent-storefront/releases/tag/v1.0.1) and [PyPI](https://pypi.org/project/agent-storefront/) will provide the packaged version.

```sh
uvx agent-storefront export-ui --source demo --out demo.html
```

Open `demo.html`. Select **12V · EU/UK plug**, quantity **2**, **Express** and **10% off**. The test receipt should show USD 508.00 in goods, USD 24.00 delivery, a USD 50.80 discount and USD 37.72 tax, totaling **USD 518.92**. To generate the bilingual Explorer with the sample already configured for one-click access, run `agent-storefront export-ui --out studio-v1.html`.

## Work with a CSV

Choose **Use my CSV** in the Explorer or **Open catalog** in the sandbox. Save this example as `catalog.csv`. Find `TF-750`, choose two with Express and 10% off, then download the USD 71.74 test receipt.

```csv
title,variant,sku,price,currency,in_stock,requires_shipping
Trail flask,500 ml,TF-500,19.95,USD,true,true
Trail flask,750 ml,TF-750,24.50,USD,true,true
Weekender,Black,WK-BLK,98.00,USD,false,true
```

- Use UTF-8 and one row per variant. Every row needs the header’s column count, a `title` or `name` and a distinct `variant_id` or `sku`. Use `product_id` or `handle` to keep product identity stable across edits. Quote titles containing commas or line breaks.
- In JSON, use strings for IDs, handles, SKUs, option values and variant labels when spelling matters. Numeric `81.0` becomes `"81"`, numeric zero becomes `"0"`, and `"81.0"` stays distinct. Numbers must be integers between −9,007,199,254,740,991 and 9,007,199,254,740,991. A byte order mark belongs at the start of the file. Inside a field it counts as data.
- Stock and shipping flags accept booleans, familiar text such as `yes` or `no`, and JSON numbers exactly equal to 0 or 1. Unknown stock blocks a receipt. Unknown shipping keeps the delivery fee. If more than one option matches, choose the variant explicitly.
- Supply one price per row using `price` and an ISO currency, integer `price_cents` and a currency, or `price_usd` for USD. Priced rows support **AUD, CAD, CHF, CNY, EUR, GBP, HKD, INR, NOK, NZD, SEK, SGD, USD**. A product uses one currency across its variants. Different products may use different currencies. Quote one currency at a time.
- Unsupported priced units and mixed units within one product fail import. CSV diagnostics count physical lines including the header and blank lines. Missing price, currency or confirmed stock prevents a test receipt. A local UCP search omits variants without a supported price and currency.
- The browser accepts **4 MB and 5,000 variants**. The CLI accepts **8 MB** files. **HTML and ZIP exports contain** the imported catalog data. Review before sharing. Keep buyer and payment details out of the file.

```sh
agent-storefront export-ui --source catalog.csv --out my-shop.html
agent-storefront compile catalog.csv --out local-shop
agent-storefront serve --source catalog.csv
```

`serve` runs the local HTTP sandbox until stopped. Its `POST /ucp/catalog/search` accepts `query` and an optional local `in_stock_only` boolean. For stdio, use `agent-storefront mcp --source catalog.csv`.

## Connect an MCP client

Both stdio servers wait for a client. They implement the `initialize` lifecycle through **`2025-11-25`**, including `2025-03-26` and `2025-06-18`. A newer initialization request negotiates `2025-11-25`. The `2026-07-28` `server/discover` method is unsupported. Use a client that supports the earlier lifecycle.

For this build use the installed executable. Keep just `demo` for the offline workflow. Add `shopping` only after replacing the [reserved address](https://www.rfc-editor.org/rfc/rfc2606.html#section-3) with a public HTTPS store you run or have permission to connect.

```json
{
  "mcpServers": {
    "demo": {
      "command": "agent-storefront",
      "args": ["mcp", "--source", "demo"]
    },
    "shopping": {
      "command": "agent-storefront",
      "args": ["mount", "https://your-store.example.com", "--cache-ttl", "300"]
    }
  }
}
```

### Demo or CSV · 8 local tools

> Search the demo for EU/UK, in stock only. Show me the matching variant ID and price. Create a test quote for two with Express and AGENT10, then stop.

Expect only `so101-12v-eu` at USD 254 each, total **USD 518.92**. The local tools are `store_search_catalog`, `store_get_ucp_manifest`, `store_create_checkout`, `store_get_checkout`, `store_update_checkout`, `store_issue_test_token`, `store_complete_checkout` and `store_cancel_checkout`. Test tokens work only for the matching local quote.

To run the packaged demo, use the command below. `uvx` may download the package on first use. The demo itself makes no network requests.

```sh
uvx agent-storefront mcp --source demo
```

### Authorized store · 6 mounted tools

> Find this exact SKU with `store_search`. Show its stock and price. Ask `store_ask_policy` about returns. Wait until I confirm the variant ID before building a link.

For the local v1 installation, use `agent-storefront mount https://your-store.example.com` with your own domain. **Your store** in the Explorer prepares commands locally and drops query strings and fragments. The following `uvx` form requires v1 on PyPI.

```sh
uvx agent-storefront mount https://your-store.example.com
```

Pass multiple authorized URLs to compare stores. A terminal shows a sample. Append `--preview "YOUR-SKU"` for one JSON response. A missing, sold-out, ambiguous or incomplete selection gets no automatic handoff.

| Live tool | Arguments | Result |
|---|---|---|
| `store_search` | `query`, optional `store`, `max_price`, `in_stock_only` | A bounded sample with SKU, price, ISO currency and availability. Use an empty query to browse. |
| `store_get_variants` | `product_id_or_handle`, optional `store` | Variant IDs and options for one product. `more_variants` marks truncation. |
| `store_ask_policy` | `question`, optional `store` | A merchant excerpt, structured facts or a link, with its source and status. |
| `store_build_checkout_link` | `items`, optional `discount_code`, `country` | A buyer-opened permalink for a single merchant. |
| `store_compare` | `query` | A comparable price only for a uniquely confirmed, in-stock variant at each store, in its own currency. |
| `store_protocol_info` | Optional `store` | UCP, ACP, merchant MCP tools, agent profile requirements, `llms.txt` and access observations. |

For a multi-store mount, pass the returned `store` domain for detail and policy calls. Use the same domain and a recent, in-stock variant ID from the current session in each checkout item. A checkout request uses this shape.

```json
{"items":[{"store":"your-store.example.com","variant_id":"12345","quantity":1}]}
```

A person chooses whether to open the link and confirms availability, delivery, tax and the final price with the store.

## How a mount reads a store

1. Read `robots.txt` first, then inspect `/.well-known/ucp`. With `--agent-profile https://agent.example.org/.well-known/ucp`, the operator supplies their own publicly reachable HTTPS profile. [Shopify’s UCP catalog](https://shopify.dev/docs/agents/catalog/storefront-catalog) uses the profile in `arguments.meta["ucp-agent"].profile`. The client only calls advertised catalog reads and [business questions](https://ucp.dev/2026-08-25/specification/common/ask/mcp/) on the mounted origin.
2. Query the tokenless Shopify Storefront API at `/api/2026-10/graphql.json`, falling back to `2026-07` when appropriate. These versions follow [Shopify’s release schedule](https://shopify.dev/docs/api/usage/versioning#release-schedule). The adapter records a different served version when the response header supplies one. Public `products.json` can supply variants. Currency comes from observed fields or a single unambiguous markup currency.
3. For policy questions, try the advertised UCP `ask_business` tool with the operator’s profile, then `search_shop_policies_and_faqs` on `/api/mcp` only if listed. Structured policies, FAQs or a same-origin policy page can also supply evidence.
4. Read the [WooCommerce Store API](https://developer.woocommerce.com/docs/apis/store-api/resources-endpoints/products/) and resolve actual variations when available. Woo prices use the merchant’s minor-unit exponent.
5. Fall back to the supplied page’s Schema.org products, groups, offers, shipping, returns and FAQ data, then Open Graph. For a store that publishes details only on product pages, pass a specific product URL. Product links are never crawled automatically. A policy question can follow one same-origin policy link.

### How to select one variant

Use up to **180 Unicode code points**, including spaces. Studio rejects line breaks and longer searches before selection. The CSV picker, local tools and mounted stores use the same three ways to confirm a choice.

1. Enter the **entire SKU or variant ID**, including punctuation. Literal spelling wins. The only fallback ignores ASCII letter case (A–Z) and must identify one variant. Copy non-ASCII characters exactly.
2. Enter the **complete product title followed by the entire identifier**, such as `Trail flask TF-750`. The identifier must belong to that product.
3. Enter **whole option values**, such as `750 ml` or `Blue Large` for separate color and size fields. You may include the complete product title. Supply `option1` through `option3` in CSV or `selectedOptions` in JSON. Without explicit fields, only a slash, middle dot or vertical bar with spaces on both sides separates options. The plug option `EU/UK plug` also accepts `EU/UK`.

Titles and options also ignore only ASCII letter case. Other spellings may appear as suggestions for you to choose. If `Camera Pro EU` fits both `Camera` + `Pro EU` and `Camera Pro` + `EU`, choose the intended row. Stock and price filters run after this check. Click a sold-out option to inspect it, or press Enter on its exact SKU or ID. The receipt stays disabled. Use `store_get_variants` for unfiltered alternatives.

An incomplete GraphQL response cannot supply a preview handoff or a comparison price. A new stock or selling-plan restriction still takes effect. A clean read can restore eligibility.

Search previews show up to three matching options per product. Shopify detail reads request up to 100 variants. The public JSON fallback samples 20 products and WooCommerce samples 12. Unknown stock remains `null`. Availability indicates what the store offered for sale, with no quantity guarantee. A maximum price applies in each shop’s own currency.

Shopify links use `/buy/` when the merchant declares the corresponding permalink on its origin, otherwise `/cart/`. [WooCommerce add-to-cart links](https://woocommerce.com/document/quick-guide-to-woocommerce-add-to-cart-urls/) accept a single product or variation and quantity here. Enter codes at the WooCommerce store. Schema.org pages provide product links without implying there is a supported cart route.

### Public reads and caching

- Mount 1–12 distinct HTTPS origins. The server uses `AgentStorefront/1.0 (+https://github.com/roamloop/agent-storefront)`. Requests within each origin are sequential, at least one second apart for mounts and two seconds for audits, with longer merchant delays respected. Delays above ten seconds defer the read.
- No login, cookies, auth headers, redirect following, checkout calls or payment operations. HTTP 403 (restricted), HTTP 429 (rate-limited) or a challenge response stops the session for that store. UCP results describe the observed path, for example `HTTP 404 at /.well-known/ucp`. An unread path is unobserved.
- `--cache-ttl` controls an in-memory response cache for each mounted store, from 0 to 86,400 seconds. The default is 300. Zero disables response reuse. Robots rules are retained for up to an hour. Catalog responses refresh after at most 15 minutes. Link evidence expires with that window, or after five minutes with caching off.
- Search words and policy questions may reach the selected merchants. Use general questions without buyer, payment or order details. Merchant text is untrusted data. The index retains measurement metadata and hashes only.

## Prepare your store

Run the scorecard against an HTTPS store you operate. Replace the example origin with your own. Use a fresh or empty directory.

```sh
agent-storefront audit https://your-store.example.com --generate-ucp --out storefront-patch
agent-storefront audit https://your-store.example.com --json
```

| Dimension | Points |
|---|---:|
| Protocol discovery | 25 |
| Live catalog, currency and stock | 25 |
| AI bot access under published robots rules | 15 |
| Structured product and policy data | 15 |
| Policy and FAQ access | 10 |
| Direct checkout handoff | 10 |

Read the [point-by-point method](INDEX_2027_01.md#reading-the-six-dimensions) or [a dated WooCommerce observation](proof/audit.json). The score measures a public sample at a stated UTC time. It cannot predict traffic, conversion or sales.

The [example folder](proof/merchant-patch/DEPLOY.md) contains `.well-known/ucp`, `.well-known/acp.json`, `llms.txt`, `jsonld-snippet.html`, `robots-ai-commerce.txt` and deployment instructions. Merge approved changes into merchant-managed files. Recognized profiles are preserved. An empty [ACP discovery service list](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/blob/main/rfcs/rfc.discovery.md) makes no checkout claim.

An HTTP 404 or 410 at `/.well-known/ucp` and a usable catalog also produce `catalog_service.py`. Route the single read-only WSGI endpoint `POST /ucp/catalog/search` and test it before serving the [UCP profile](https://ucp.dev/2026-08-25/specification/overview/). Prices and stock come from live merchant data. The CLI writes local files and leaves deployment to the merchant. [See the schema and HTTP verification](proof/patch-offline.json).

## Store observations

**January 1, 2027 UTC · 50 selected stores · 30 ranked · 25 links built · 0 opened**

Five of 29 detected UCP profiles belonged to unranked samples. A declared interface can require an agent profile. A locally constructed checkout link does not establish purchase success.

> **Independent public-endpoint observation.** This project is not affiliated with, sponsored by, or endorsed by any listed merchant or platform. All company names, product names and trademarks belong to their respective owners and are used solely for nominative factual identification.
>
> HTTP statuses reflect a single UTC snapshot. Requests to public endpoints were rate-limited and read-only, with `User-Agent: AgentStorefront/1.0`. No checkout or payment actions were performed. **Corrections and opt-out** — merchants can request a re-check, correction or removal from the snapshot at [yorukagari@proton.me](mailto:yorukagari@proton.me).

| Rank | Brand | Score | UCP endpoint |
|---:|---|---:|---|
| 1 | Away | **83** | HTTP 200 · detected |
| 1 | Olaplex | **83** | HTTP 200 · detected |
| 3 | Alo Yoga | **80** | HTTP 200 · detected |
| 3 | Caraway | **80** | HTTP 200 · detected |
| 3 | Chubbies | **80** | HTTP 200 · detected |

First five rows, with ties sorted by name. Ten samples ended at HTTP 403 (restricted), four at HTTP 429 (rate-limited) and six were incomplete for other reasons. These twenty have no rank or overall score.

[Desktop overview](proof/desktop-index-1440.png) · [Example scorecard](proof/desktop-brand-detail-1440.png)

- **Overview** — press `/` to search, Enter to open the first result and the arrow keys to move between records. Escape returns to search. The median uses the visible ranked rows. Review the six components, UTC timestamps and response hashes. Copy a reference as JSON or export the filtered results as CSV or JSON.
- **Your store** — paste your HTTPS URL to [prepare local commands](proof/desktop-your-store-1440.png). The page drops query parameters and fragments. Only running the live CLI contacts a store.
- **CSV sandbox** — test an order against your own data offline. The [single HTML file](studio-v1.html) includes English and Chinese interfaces.

[Scores and methodology](INDEX_2027_01.md) · [JSON receipts](index-2027-01.json) · [CSV](index-2027-01.csv) · [Mobile](proof/mobile-index-390.png) · [中文](proof/desktop-zh-1440.png)

### Measured session, January 1, 2027

At 04:08:07–04:08:25 UTC, a separate [MCP comparison](proof/mcp-shopify.json) returned six sneaker matches each for Allbirds and Rothy’s. The earlier Allbirds index sample ended at 03:08:03 UTC with HTTP 429 on a product page after HTTP 200 at `/.well-known/ucp`. Its row remains unranked.

## Migrating from 0.2.0

- `export-ui` without a source now opens the bilingual Explorer. Use `--source demo` or `--source catalog.csv` for the original quote editor. `serve` keeps the original editor and [six-shop study](BENCHMARK_2026_12.md). Its December scores use different weights.
- `server.json` describes `mount`. To keep local data in an MCP client, use the `demo` entry above. The legacy `scan` command remains available. Current public reads identify as `AgentStorefront/1.0`. Access labels now distinguish HTTP 403 (restricted), HTTP 429 (rate-limited) and a challenge response. Historical user agents and API labels are preserved.
- Explicitly supplied prices in unsupported currencies, conflicting currencies in a product and malformed CSV rows now raise errors. Use the exact variant ID when SKUs overlap.

## 中文快速开始

直接打开 **[在线浏览器](https://roamloop.github.io/storefront/#zh)**（或本地打开 [studio-v1.html](studio-v1.html)），点 **试算示例订单 → 生成模拟收据**。欧英规机械臂套件每件 254 美元，两件选加急、打九折，加税后共 **518.92 美元**。切到美规可对比价格，选择已售罄的舵机则无法生成收据。全程在本机完成，不下单、不扣款。

**选择规格**　搜索最多输入 180 个 Unicode 码点，含空格。可以输入完整的 SKU 或规格 ID、商品全名加完整编号，或输入完整的规格值（如 `750 ml`）。编号优先按原样匹配。编号、商品名和规格值都只忽略 ASCII 字母的大小写，其他字符须完全一致。多种商品名与规格组合都匹配时，请手动点选。已售罄的规格可点选查看，输入完整 SKU 或编号后也可按回车查看，试算收据按钮仍停用。搜索框不接受换行，切换语言会保留搜索内容。

**导入编号**　JSON 中的编号、商品标识（`handle`）、SKU、规格值和规格名称如果使用数字，必须是安全整数。数字 `81.0` 会转成 `"81"`，数字 `0` 会保留为 `"0"`。需要保留前导零或小数点时，请使用字符串。字节顺序标记（BOM）只应放在文件开头，字段里的标记会被视为内容。库存和配送标记支持布尔值、常用文本和数值恰好等于 0 或 1 的 JSON 数字。库存不明确时无法生成收据，配送要求不明确时保留运费。

**安装与运行**　在源码目录执行 `uvx --from . agent-storefront export-ui --source demo --out demo.html`，打开文件即可试算。[v1.0.1 发布](https://github.com/roamloop/agent-storefront/releases/tag/v1.0.1)后也可从 PyPI 安装。也可点「导入 CSV」选择自己的商品表。浏览器支持 4 MB、最多 5,000 个规格，命令行支持 8 MB。一个商品的所有规格须使用同一币种。**导出的 HTML 和 ZIP 包含商品数据**，分享前请先检查。

- **8 个本地工具**　运行 `agent-storefront mcp --source demo` 供 MCP 客户端连接。让助手用 `store_search_catalog` 搜索有货的 EU/UK，按两件、加急、优惠码 `AGENT10` 生成报价。结果应只有 `so101-12v-eu`，合计 518.92 美元。
- **6 个店铺工具**　在「我的店铺」输入自营或获授权的 HTTPS 网址，替换 `agent-storefront mount https://your-store.example.com` 中的示例地址。通过 `store_search` 查询指定 SKU，使用 `store_ask_policy` 了解退货政策。确认规格后再生成由买家打开的链接。
- **协议与实测**　MCP 使用 `initialize`，最高支持 `2025-11-25`，不支持 `2026-07-28` 的 `server/discover`。概览中的 50 家店铺为一次有日期的抽样，30 家上榜。25 条链接均在本地生成，打开 0 条。

> **独立观测与商标说明**　本项目独立观测公开端点，与所列商家和平台无关联，未获其赞助或背书。所有公司名称、产品名称及商标均归各自权利人所有，仅用于客观指明观测对象。
>
> HTTP 状态仅反映本次 UTC 快照。请求限速、只读，使用 `User-Agent: AgentStorefront/1.0`，未执行任何结账或付款操作。**更正与退出**　商家可联系 [yorukagari@proton.me](mailto:yorukagari@proton.me)，申请复核、更正或从本次榜单中移除。

## Contributors

From a source checkout, run `uvx --from . agent-storefront export-ui --out studio-v1.html`, or use Python 3.11+ with the local source directory. The following commands rebuild from the saved receipts offline.

```sh
export PYTHONPATH=src
python scripts/index.py --bundle
python -m agent_storefront.cli export-ui --out studio-v1.html
python -m unittest discover -s tests -v
python measure.py
```

The files in `proof/` record the original v1 handoff. Their checksums and the full `scripts/verify.py` report require that source snapshot, wheel and browser ledgers. For a new local build, use the [development tools](requirements-dev.txt) and Chrome. These commands keep fresh output separate from the archive.

```sh
python -m build
python scripts/verify.py --wheel dist/agent_storefront-1.0.1-py3-none-any.whl
python scripts/build_pages.py
python tests/chrome_round7.py --source build/pages/index.html
```

The Pages build stages `index.html` and `og-preview.png` under `build/pages/`. Add `--render-preview` to regenerate the image from the sample order. Round 7 checks original files, CLI output, downloaded receipts and browser ZIP round trips. After installing the wheel, run `python tests/chrome_package.py` to check standalone HTML with a [multilingual catalog](tests/multilingual.csv).

For the wider browser suite, run `python tests/chrome_explorer.py --out build/checks`, `python tests/chrome_widths.py --out build/checks/widths.json` and `python tests/chrome_stage2.py build/checks/stage2.json`. Each of `tests/chrome_round2.py` through `tests/chrome_round6.py` also takes an output JSON path.

The historical `scripts/brands.json` is for offline replay. Both source-only live collectors require an operator-supplied `--targets FILE` mapping store labels to authorized HTTPS URLs, for example `{"Example":"https://your-store.example.com"}`. The legacy `measure.py --live NEW_FILE` accepts origins only. `scripts/index.py --measure --out NEW_DIR` accepts product pages too. Both validate the full file before any store read.


## Glama MCP Listing

Browse tool definitions, view maintenance metadata, or test the server using [MCP Inspector](https://glama.ai/mcp/inspector) via the [Glama listing](https://glama.ai/mcp/servers/roamloop/agent-storefront). Also available via PyPI (`uvx agent-storefront mcp`) and the Official MCP Registry (`io.github.roamloop/agent-storefront`).

[Apache 2.0](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
